import json
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from ..common import fingerprint
from ..domain.errors import BackendUnavailable, Conflict, IntegrityFailure, NotFound
from ..domain.models import SiteInput
from .contracts import SceneRecord, TileRecord, identifier


# Applied in this order on a single connection, so a failed migration leaves no
# partially-applied schema behind.
SCHEMA_FILES = ("schema.sql.txt", "catalog_schema.sql.txt", "workflow_schema.sql.txt")


class PostgisCatalog:
    def __init__(self, dsn=None, *, connect=None):
        if connect is None:
            try:
                import psycopg
                from psycopg.rows import dict_row
            except ImportError as error:
                raise RuntimeError("PostGIS adapter requires the optional psycopg driver") from error
            if not dsn:
                raise ValueError("PostgreSQL DSN is required")
            connect = lambda: psycopg.connect(dsn, row_factory=dict_row)
        self.connect = connect

    def migrate(self):
        with self.connect() as connection:
            for name in SCHEMA_FILES:
                connection.execute(Path(__file__).with_name(name).read_text(encoding="utf-8"))

    @contextmanager
    def transaction(self, tenant):
        identifier(tenant)
        try:
            with self.connect() as connection:
                connection.execute("SELECT set_config('earthwatch.tenant',%s,true)", (tenant,))
                yield connection
        except (ValueError, RuntimeError, Conflict, NotFound, IntegrityFailure):
            raise
        except Exception as error:
            raise BackendUnavailable("PostGIS catalog operation failed") from error

    def put_scene(self, tenant, scene):
        scene = SceneRecord.model_validate(scene)
        document = scene.model_dump(mode="json")
        digest = fingerprint(document)
        with self.transaction(tenant) as connection:
            connection.execute("""INSERT INTO ew_scenes
                (tenant_id,collection,scene_id,acquired_at,sensor,cloud_cover,footprint,digest,document)
                VALUES (%s,%s,%s,%s,%s,%s,ST_MakeEnvelope(%s,%s,%s,%s,4326),%s,%s::jsonb)
                ON CONFLICT DO NOTHING""", (tenant, scene.collection, scene.scene_id, scene.acquired_at,
                    scene.sensor, scene.cloud_cover, *scene.bbox, digest, json.dumps(document)))
            stored = connection.execute("SELECT digest FROM ew_scenes WHERE tenant_id=%s AND collection=%s AND scene_id=%s",
                                        (tenant, scene.collection, scene.scene_id)).fetchone()
            if stored["digest"] != digest:
                raise ValueError("Conflicting immutable scene identity")
        return digest

    def put_tile(self, tenant, tile):
        tile = TileRecord.model_validate(tile)
        document = tile.model_dump(mode="json")
        digest = fingerprint(document)
        with self.transaction(tenant) as connection:
            connection.execute("""INSERT INTO ew_tiles(tenant_id,tile_id,collection,scene_id,footprint,digest,document)
                VALUES (%s,%s,%s,%s,ST_MakeEnvelope(%s,%s,%s,%s,4326),%s,%s::jsonb) ON CONFLICT DO NOTHING""",
                (tenant, tile.tile_id, tile.collection, tile.scene_id, *tile.bbox, digest, json.dumps(document)))
            stored = connection.execute("SELECT digest FROM ew_tiles WHERE tenant_id=%s AND tile_id=%s", (tenant, tile.tile_id)).fetchone()
            if stored["digest"] != digest:
                raise ValueError("Conflicting immutable tile identity")
        return digest

    def scenes(self, tenant, bbox, start, end, *, limit=100):
        SiteInput.validate_bbox(bbox)
        if start.tzinfo is None or end.tzinfo is None or end <= start or not 1 <= limit <= 1000:
            raise ValueError("Invalid temporal range or result budget")
        with self.transaction(tenant) as connection:
            return [row["document"] for row in connection.execute("""SELECT document FROM ew_scenes
                WHERE tenant_id=%s AND acquired_at >= %s AND acquired_at < %s
                AND ST_Intersects(footprint,ST_MakeEnvelope(%s,%s,%s,%s,4326))
                ORDER BY acquired_at,collection,scene_id LIMIT %s""", (tenant, start, end, *bbox, limit)).fetchall()]


    def tiles(self, tenant, bbox, start, end, *, max_cloud=30):
        SiteInput.validate_bbox(bbox)
        if start.tzinfo is None or end.tzinfo is None or end <= start or not 0 <= max_cloud <= 100:
            raise ValueError("Invalid temporal range or cloud limit")
        with self.transaction(tenant) as connection:
            rows = connection.execute("""SELECT tiles.document FROM ew_tiles AS tiles JOIN ew_scenes AS scenes
                ON tiles.tenant_id=scenes.tenant_id AND tiles.collection=scenes.collection AND tiles.scene_id=scenes.scene_id
                WHERE tiles.tenant_id=%s AND scenes.acquired_at>=%s AND scenes.acquired_at<%s AND scenes.cloud_cover<=%s
                AND ST_Intersects(tiles.footprint,ST_MakeEnvelope(%s,%s,%s,%s,4326))
                ORDER BY tiles.tile_id LIMIT 1001""", (tenant, start, end, max_cloud, *bbox)).fetchall()
            if len(rows) > 1000:
                raise ValueError("More than 1000 spatial candidates; narrow the AOI/time range")
            return [row["document"] for row in rows]


class PostgresTaskQueue:
    def __init__(self, catalog):
        self.catalog = catalog

    def enqueue(self, tenant, payload, *, max_attempts=3):
        if not 1 <= max_attempts <= 10:
            raise ValueError("Invalid attempt limit")
        encoded = json.dumps(payload, allow_nan=False)
        if len(encoded.encode()) > 4 * 1024 * 1024:
            raise ValueError("Task exceeds payload budget")
        task_id = fingerprint(payload)
        with self.catalog.transaction(tenant) as connection:
            connection.execute("""INSERT INTO ew_tasks(tenant_id,task_id,payload,max_attempts)
                VALUES (%s,%s,%s::jsonb,%s) ON CONFLICT DO NOTHING""", (tenant, task_id, encoded, max_attempts))
        return task_id

    def claim(self, tenant, *, lease_seconds=300):
        if not 1 <= lease_seconds <= 86400:
            raise ValueError("Invalid lease")
        with self.catalog.transaction(tenant) as connection:
            connection.execute("""UPDATE ew_tasks SET status='failed',last_error='Lease attempts exhausted',lease_token=NULL
                WHERE tenant_id=%s AND status='running' AND lease_until<now() AND attempts>=max_attempts""", (tenant,))
            return connection.execute("""WITH next_task AS (
                SELECT task_id FROM ew_tasks WHERE tenant_id=%s AND attempts<max_attempts AND
                ((status='queued' AND available_at<=now()) OR (status='running' AND lease_until<now()))
                ORDER BY available_at,task_id FOR UPDATE SKIP LOCKED LIMIT 1)
                UPDATE ew_tasks SET status='running',attempts=attempts+1,lease_token=%s,
                lease_until=now()+(%s * interval '1 second') FROM next_task
                WHERE ew_tasks.tenant_id=%s AND ew_tasks.task_id=next_task.task_id RETURNING ew_tasks.*""",
                (tenant, uuid4().hex, lease_seconds, tenant)).fetchone()

    def finish(self, tenant, task_id, lease_token, *, error=None):
        with self.catalog.transaction(tenant) as connection:
            result = connection.execute("""UPDATE ew_tasks SET
                status=CASE WHEN %s::text IS NULL THEN 'complete' WHEN attempts>=max_attempts THEN 'failed' ELSE 'queued' END,
                available_at=now()+(LEAST(3600,power(2,attempts))*interval '1 second'),
                last_error=%s,lease_token=NULL,lease_until=NULL
                WHERE tenant_id=%s AND task_id=%s AND status='running' AND lease_token=%s AND lease_until>now()""",
                (error, str(error)[:500] if error else None, tenant, task_id, lease_token))
            if result.rowcount != 1:
                raise RuntimeError("Stale or expired worker lease")