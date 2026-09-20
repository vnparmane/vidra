import json
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime
from uuid import uuid4

from ..common import MAX_UPLOAD_BYTES, fingerprint
from ..domain.errors import BackendUnavailable, Conflict, IntegrityFailure, NotFound
from ..domain.investigations import new_investigation, revise_investigation
from ..domain.evidence_refresh import SCAN_LIMIT, apply_refresh, preview_refresh
from ..domain.models import SiteInput
from .contracts import identifier


def document_from(row):
    return json.loads(row["document"]) if isinstance(row["document"], str) else deepcopy(row["document"])


class PostgisAnalystRepository:
    def __init__(self, catalog, tenant):
        self.catalog = catalog
        self.tenant = identifier(tenant)

    @contextmanager
    def transaction(self, *, write=False):
        try:
            with self.catalog.connect() as connection:
                if getattr(connection, "autocommit", False):
                    raise ValueError("Catalog transactions require autocommit disabled")
                connection.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED" if write else
                                   "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                connection.execute("SELECT set_config('earthwatch.tenant',%s,true)", (self.tenant,))
                if write:
                    connection.execute("INSERT INTO ew_catalog_scopes(tenant_id) VALUES (%s) ON CONFLICT DO NOTHING", (self.tenant,))
                    connection.execute("SELECT tenant_id FROM ew_catalog_scopes WHERE tenant_id=%s FOR UPDATE", (self.tenant,)).fetchone()
                yield connection
        except (Conflict, NotFound, ValueError, IntegrityFailure):
            raise
        except Exception as error:
            raise BackendUnavailable("PostGIS catalog operation failed") from error

    def _scene(self, connection, scene_id):
        row = connection.execute("SELECT document FROM ew_catalog_observations WHERE tenant_id=%s AND scene_id=%s",
                                 (self.tenant, scene_id)).fetchone()
        if row is None:
            raise NotFound("Catalog observation not found")
        return document_from(row)

    def scene(self, scene_id):
        with self.transaction() as connection:
            return self._scene(connection, scene_id)

    def publish(self, scene, asset):
        SiteInput.validate_bbox(scene["bbox"])
        acquired_at = datetime.fromisoformat(scene["acquired_at"])
        if acquired_at.tzinfo is None or len(json.dumps(scene)) > MAX_UPLOAD_BYTES:
            raise ValueError("Invalid acquisition time or metadata budget")
        if scene["storage_uri"] != asset["storage_uri"] or scene["storage_checksum"] != asset["checksum"]:
            raise ValueError("Observation and asset references differ")
        digest = fingerprint(scene)
        with self.transaction(write=True) as connection:
            existing = connection.execute("SELECT digest FROM ew_catalog_observations WHERE tenant_id=%s AND scene_id=%s",
                                          (self.tenant, scene["scene_id"])).fetchone()
            if existing:
                if existing["digest"] != digest:
                    raise Conflict("Conflicting immutable catalog observation")
                return {"scene_id": scene["scene_id"], "duplicate": True, "digest": digest}
            connection.execute("""INSERT INTO ew_catalog_assets(tenant_id,checksum,storage_uri,byte_size)
                VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING""", (self.tenant, asset["checksum"], asset["storage_uri"], asset["bytes"]))
            stored = connection.execute("SELECT storage_uri,byte_size FROM ew_catalog_assets WHERE tenant_id=%s AND checksum=%s",
                                        (self.tenant, asset["checksum"])).fetchone()
            if stored["storage_uri"] != asset["storage_uri"] or stored["byte_size"] != asset["bytes"]:
                raise Conflict("Conflicting immutable catalog asset")
            connection.execute("""INSERT INTO ew_catalog_observations
                (tenant_id,scene_id,site_id,acquired_at,sensor,synthetic,footprint,checksum,digest,document)
                VALUES (%s,%s,%s,%s,%s,%s,ST_MakeEnvelope(%s,%s,%s,%s,4326),%s,%s,%s::jsonb)""",
                (self.tenant, scene["scene_id"], scene["site_id"], acquired_at, scene["sensor"], scene["synthetic"],
                 *scene["bbox"], asset["checksum"], digest, json.dumps(scene)))
            self._outbox(connection, scene["scene_id"], "observation_published", 1, {"scene_id": scene["scene_id"], "digest": digest})
        return {"scene_id": scene["scene_id"], "duplicate": False, "digest": digest}

    def search(self, query):
        clauses, parameters = ["tenant_id=%s"], [self.tenant]
        for field, value in (("site_id", query.site_id), ("sensor", query.sensor), ("synthetic", query.synthetic)):
            if value is not None:
                clauses.append(field + "=%s")
                parameters.append(value)
        for operator, value in ((">=", query.start), ("<", query.end)):
            if value is not None:
                clauses.append("acquired_at" + operator + "%s")
                parameters.append(value)
        if query.bbox is not None:
            clauses.append("ST_Intersects(footprint,ST_MakeEnvelope(%s,%s,%s,%s,4326))")
            parameters.extend(query.bbox)
        where = " AND ".join(clauses)
        with self.transaction() as connection:
            total = connection.execute("SELECT count(*) AS count FROM ew_catalog_observations WHERE " + where, parameters).fetchone()["count"]
            rows = connection.execute("SELECT document FROM ew_catalog_observations WHERE " + where +
                                      " ORDER BY acquired_at DESC,scene_id ASC LIMIT %s OFFSET %s", [*parameters, query.limit, query.offset])
            return [document_from(row) for row in rows], total

    def _get(self, connection, investigation_id, revision=None):
        if revision is None:
            row = connection.execute("SELECT document FROM ew_catalog_investigations WHERE tenant_id=%s AND investigation_id=%s",
                                     (self.tenant, investigation_id)).fetchone()
        else:
            row = connection.execute("SELECT document FROM ew_catalog_versions WHERE tenant_id=%s AND investigation_id=%s AND revision=%s",
                                     (self.tenant, investigation_id, revision)).fetchone()
        if row is None:
            raise NotFound("Saved investigation or revision not found")
        return document_from(row)

    def get(self, investigation_id, revision=None):
        with self.transaction() as connection:
            return self._get(connection, investigation_id, revision)

    def _outbox(self, connection, aggregate_id, event_type, revision, document):
        connection.execute("""INSERT INTO ew_catalog_outbox(tenant_id,record_id,aggregate_id,event_type,revision,document)
            VALUES (%s,%s,%s,%s,%s,%s::jsonb)""", (self.tenant, str(uuid4()), aggregate_id, event_type, revision, json.dumps(document)))

    def _archive(self, connection, document):
        connection.execute("INSERT INTO ew_catalog_versions(tenant_id,investigation_id,revision,document) VALUES (%s,%s,%s,%s::jsonb)",
                           (self.tenant, document["investigation_id"], document["revision"], json.dumps(document)))
        self._outbox(connection, document["investigation_id"], "investigation_revision", document["revision"],
                     {"investigation_id": document["investigation_id"], "revision": document["revision"]})

    def save(self, payload, actor):
        digest = fingerprint({"payload": payload.model_dump(mode="json"), "actor": actor})
        with self.transaction(write=True) as connection:
            row = connection.execute("SELECT investigation_id,request_digest FROM ew_catalog_investigations WHERE tenant_id=%s AND request_id=%s",
                                     (self.tenant, str(payload.request_id))).fetchone()
            if row:
                if row["request_digest"] != digest:
                    raise Conflict("Save request identifier was already used for a different request")
                return self._get(connection, row["investigation_id"])
            if connection.execute("SELECT count(*) AS count FROM ew_catalog_investigations WHERE tenant_id=%s", (self.tenant,)).fetchone()["count"] >= 1000:
                raise Conflict("Release limit: 1000 saved investigations")
            scenes = [self._scene(connection, scene_id) for scene_id in payload.scene_ids]
            document = new_investigation(payload, actor, scenes)
            connection.execute("""INSERT INTO ew_catalog_investigations(tenant_id,investigation_id,request_id,request_digest,created_at,document)
                VALUES (%s,%s,%s,%s,%s,%s::jsonb)""", (self.tenant, document["investigation_id"], str(payload.request_id),
                                                     digest, document["created_at"], json.dumps(document)))
            for scene in scenes:
                connection.execute("INSERT INTO ew_catalog_memberships(tenant_id,investigation_id,scene_id) VALUES (%s,%s,%s)",
                                   (self.tenant, document["investigation_id"], scene["scene_id"]))
            self._archive(connection, document)
            return document

    def edit(self, investigation_id, payload, actor):
        with self.transaction(write=True) as connection:
            document = revise_investigation(self._get(connection, investigation_id), payload, actor)
            connection.execute("UPDATE ew_catalog_investigations SET document=%s::jsonb WHERE tenant_id=%s AND investigation_id=%s",
                               (json.dumps(document), self.tenant, investigation_id))
            self._archive(connection, document)
            return document

    def list(self, offset, limit):
        with self.transaction() as connection:
            total = connection.execute("SELECT count(*) AS count FROM ew_catalog_investigations WHERE tenant_id=%s", (self.tenant,)).fetchone()["count"]
            rows = connection.execute("""SELECT document FROM ew_catalog_investigations WHERE tenant_id=%s
                ORDER BY created_at DESC,investigation_id ASC LIMIT %s OFFSET %s""", (self.tenant, limit, offset))
            return [document_from(row) for row in rows], total

    def history(self, investigation_id):
        with self.transaction() as connection:
            self._get(connection, investigation_id)
            rows = connection.execute("SELECT document FROM ew_catalog_versions WHERE tenant_id=%s AND investigation_id=%s ORDER BY revision",
                                      (self.tenant, investigation_id))
            return [document_from(row) for row in rows]

    def _refresh_scenes(self, connection, document):
        sites = sorted({scene["site_id"] for scene in document["scenes"]})
        placeholders = ",".join("%s" for site in sites)
        rows = connection.execute("SELECT document FROM ew_catalog_observations WHERE tenant_id=%s AND site_id IN (" + placeholders + ") LIMIT %s",
                                  (self.tenant, *sites, SCAN_LIMIT + 1))
        return [document_from(row) for row in rows]

    def preview_refresh(self, investigation_id):
        with self.transaction() as connection:
            document = self._get(connection, investigation_id)
            return preview_refresh(document, self._refresh_scenes(connection, document))

    def refresh(self, investigation_id, payload, actor):
        with self.transaction(write=True) as connection:
            return self.refresh_in_transaction(connection, investigation_id, payload, actor)

    def refresh_in_transaction(self, connection, investigation_id, payload, actor):
        document = self._get(connection, investigation_id)
        updated = apply_refresh(document, self._refresh_scenes(connection, document), payload, actor)
        for scene_id in payload.scene_ids:
            connection.execute("INSERT INTO ew_catalog_memberships(tenant_id,investigation_id,scene_id) VALUES (%s,%s,%s)",
                               (self.tenant, investigation_id, scene_id))
        connection.execute("UPDATE ew_catalog_investigations SET document=%s::jsonb WHERE tenant_id=%s AND investigation_id=%s",
                           (json.dumps(updated), self.tenant, investigation_id))
        self._archive(connection, updated)
        return updated