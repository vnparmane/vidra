import json
from typing import Any
from uuid import uuid4

from ..domain.errors import Conflict, NotFound
from ..domain.series import observation_series
from .analyst_catalog import document_from


CONSUMER = "temporal-v1"


class CatalogOutbox:
    def __init__(self, repository):
        self.repository = repository
        self.tenant = repository.tenant

    def claim(self, *, lease_seconds=60):
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 3600:
            raise ValueError("Lease must be between 1 and 3600 seconds")
        with self.repository.transaction(write=True) as connection:
            connection.execute("""INSERT INTO ew_catalog_deliveries(tenant_id,consumer_id,record_id)
                SELECT source.tenant_id,%s,source.record_id FROM ew_catalog_outbox source
                WHERE source.tenant_id=%s AND source.event_type IN ('observation_published','investigation_revision')
                AND NOT EXISTS (SELECT 1 FROM ew_catalog_deliveries delivery WHERE delivery.tenant_id=source.tenant_id
                    AND delivery.consumer_id=%s AND delivery.record_id=source.record_id)
                ORDER BY source.created_at,source.record_id LIMIT 1000 ON CONFLICT DO NOTHING""", (CONSUMER, self.tenant, CONSUMER))
            connection.execute("""UPDATE ew_catalog_deliveries SET state='failed',lease_token=NULL,lease_until=NULL,
                last_error='Lease expired after maximum attempts' WHERE tenant_id=%s AND consumer_id=%s
                AND state='running' AND lease_until<=clock_timestamp() AND attempts>=3""", (self.tenant, CONSUMER))
            row = connection.execute("""SELECT record_id FROM ew_catalog_deliveries WHERE tenant_id=%s AND consumer_id=%s
                AND attempts<3 AND ((state IN ('queued','retry') AND available_at<=clock_timestamp())
                OR (state='running' AND lease_until<=clock_timestamp())) ORDER BY available_at,record_id LIMIT 1 FOR UPDATE SKIP LOCKED""",
                (self.tenant, CONSUMER)).fetchone()
            if row is None:
                return None
            token = uuid4().hex
            connection.execute("""UPDATE ew_catalog_deliveries SET state='running',attempts=attempts+1,
                lease_token=%s,lease_until=clock_timestamp()+%s*interval '1 second' WHERE tenant_id=%s AND consumer_id=%s AND record_id=%s""",
                (token, lease_seconds, self.tenant, CONSUMER, row["record_id"]))
            return {"record_id": row["record_id"], "lease_token": token, "consumer_id": CONSUMER}

    def _owned(self, connection, claim):
        row = connection.execute("""SELECT attempts FROM ew_catalog_deliveries WHERE tenant_id=%s AND consumer_id=%s
            AND record_id=%s AND state='running' AND lease_token=%s AND lease_until>clock_timestamp() FOR UPDATE""",
            (self.tenant, CONSUMER, claim["record_id"], claim["lease_token"])).fetchone()
        if row is None:
            raise Conflict("Outbox lease expired or was replaced")
        return row

    def process(self, claim):
        with self.repository.transaction(write=True) as connection:
            self._owned(connection, claim)
            row = connection.execute("SELECT event_type,aggregate_id FROM ew_catalog_outbox WHERE tenant_id=%s AND record_id=%s",
                                     (self.tenant, claim["record_id"])).fetchone()
            if row["event_type"] == "observation_published":
                scene = self.repository._scene(connection, row["aggregate_id"])
                rows = connection.execute("SELECT document FROM ew_catalog_observations WHERE tenant_id=%s AND site_id=%s",
                                          (self.tenant, scene["site_id"]))
                groups = observation_series([document_from(item) for item in rows])
                for group in groups:
                    connection.execute("""INSERT INTO ew_catalog_series(tenant_id,consumer_id,series_id,site_id,document)
                        VALUES (%s,%s,%s,%s,%s::jsonb) ON CONFLICT(tenant_id,consumer_id,series_id)
                        DO UPDATE SET document=EXCLUDED.document""", (self.tenant, CONSUMER, group["series_id"], scene["site_id"], json.dumps(group)))
                result = {"site_id": scene["site_id"], "series_count": len(groups)}
            elif row["event_type"] == "investigation_revision":
                current = self.repository._get(connection, row["aggregate_id"])
                document = {"investigation_id": current["investigation_id"], "revision": current["revision"],
                            "observation_count": len(current["scenes"]), "selection": "pinned"}
                connection.execute("""INSERT INTO ew_catalog_investigation_views(tenant_id,consumer_id,investigation_id,document)
                    VALUES (%s,%s,%s,%s::jsonb) ON CONFLICT(tenant_id,consumer_id,investigation_id)
                    DO UPDATE SET document=EXCLUDED.document""", (self.tenant, CONSUMER, current["investigation_id"], json.dumps(document)))
                result = document
            else:
                raise ValueError("Unsupported subscribed outbox event")
            updated = connection.execute("""UPDATE ew_catalog_deliveries SET state='complete',lease_token=NULL,lease_until=NULL,
                last_error=NULL WHERE tenant_id=%s AND consumer_id=%s AND record_id=%s AND lease_token=%s
                AND lease_until>clock_timestamp()""", (self.tenant, CONSUMER, claim["record_id"], claim["lease_token"]))
            if updated.rowcount != 1:
                raise Conflict("Outbox lease expired during projection; effects rolled back")
            return result

    def fail(self, claim, error):
        with self.repository.transaction(write=True) as connection:
            owned = self._owned(connection, claim)
            state = "failed" if owned["attempts"] >= 3 else "retry"
            connection.execute("""UPDATE ew_catalog_deliveries SET state=%s,last_error=%s,lease_token=NULL,lease_until=NULL,
                available_at=clock_timestamp()+%s*interval '1 second' WHERE tenant_id=%s AND consumer_id=%s AND record_id=%s""",
                (state, type(error).__name__, min(300, 2 ** owned["attempts"]), self.tenant, CONSUMER, claim["record_id"]))

    def once(self):
        claim = self.claim()
        if claim is None:
            return {"state": "idle"}
        try:
            return {"state": "complete", "record_id": claim["record_id"], "result": self.process(claim)}
        except Conflict:
            return {"state": "lease_lost", "record_id": claim["record_id"]}
        except Exception as error:
            try:
                self.fail(claim, error)
            except Conflict:
                return {"state": "lease_lost", "record_id": claim["record_id"]}
            return {"state": "error", "record_id": claim["record_id"], "error_type": type(error).__name__}

    def status(self):
        with self.repository.transaction() as connection:
            rows = connection.execute("SELECT state,count(*) AS count FROM ew_catalog_deliveries WHERE tenant_id=%s AND consumer_id=%s GROUP BY state",
                                      (self.tenant, CONSUMER))
            counts = {row["state"]: row["count"] for row in rows}
            pending = connection.execute("""SELECT count(*) AS count FROM ew_catalog_outbox source WHERE source.tenant_id=%s
                AND source.event_type IN ('observation_published','investigation_revision') AND NOT EXISTS
                (SELECT 1 FROM ew_catalog_deliveries delivery WHERE delivery.tenant_id=source.tenant_id
                 AND delivery.consumer_id=%s AND delivery.record_id=source.record_id)""", (self.tenant, CONSUMER)).fetchone()["count"]
            return {"consumer_id": CONSUMER, "counts": counts, "undispatched": pending}

    def retry(self, record_id):
        with self.repository.transaction(write=True) as connection:
            updated = connection.execute("""UPDATE ew_catalog_deliveries SET state='queued',attempts=0,last_error=NULL,
                available_at=clock_timestamp() WHERE tenant_id=%s AND consumer_id=%s AND record_id=%s AND state='failed'""",
                (self.tenant, CONSUMER, record_id))
            if updated.rowcount != 1:
                raise NotFound("Failed delivery not found")
        return {"record_id": record_id, "state": "queued"}

    def series(self, site_id):
        with self.repository.transaction() as connection:
            rows = connection.execute("SELECT document FROM ew_catalog_series WHERE tenant_id=%s AND consumer_id=%s AND site_id=%s ORDER BY series_id",
                                      (self.tenant, CONSUMER, site_id))
            return {"data_mode": "catalog", "projection": CONSUMER, "items": [document_from(row) for row in rows],
                    "notice": "Asynchronous metadata projection; inspect outbox status for lag. Saved selections remain pinned."}


VECTOR_CONSUMER = "vector-v1"


class VectorOutboxConsumer:
    """Incremental outbox consumer (vector-v1) encoding tile_batch_ready events into Qdrant/local vector store."""

    def __init__(self, raster_catalog, vector_store, embedder, *, tenant_id: str = "local"):
        self.raster_catalog = raster_catalog
        self.vector_store = vector_store
        self.embedder = embedder
        self.tenant_id = tenant_id

    def process_pending(self) -> dict[str, Any]:
        pending = self.raster_catalog.claim_pending_outbox(tenant_id=self.tenant_id)
        if not pending:
            return {"consumer_id": VECTOR_CONSUMER, "state": "idle", "indexed_tiles": 0}
        total_indexed = 0
        for item in pending:
            tile_ids = item["payload"].get("tile_ids", [])
            tiles = []
            vectors = []
            for tid in tile_ids:
                tile = self.raster_catalog.get_tile(tid, tenant_id=self.tenant_id)
                if tile is None:
                    continue
                vec = self.embedder.read_and_encode_tile(tile)
                tiles.append(tile)
                vectors.append(vec)
            if tiles:
                self.vector_store.upsert_tiles(tiles, vectors, tenant_id=self.tenant_id)
            self.raster_catalog.mark_tiles_indexed(
                item["record_id"],
                [t["tile_id"] for t in tiles],
                self.embedder.model_name,
                self.embedder.backend,
                tenant_id=self.tenant_id,
            )
            total_indexed += len(tiles)
        return {"consumer_id": VECTOR_CONSUMER, "state": "complete", "indexed_tiles": total_indexed}