import json
from uuid import uuid4

from ..common import now
from ..domain.errors import Conflict, NotFound


class CatalogRepository:
    def __init__(self, database, storage):
        self.database = database
        self.storage = storage

    def create_site(self, payload, site_id=None):
        site = {"site_id": site_id or str(uuid4()), **payload.model_dump(), "created_at": now()}
        with self.database.lock, self.database.connect(write=True) as connection:
            existing = connection.execute("SELECT document FROM sites WHERE site_id=?", (site["site_id"],)).fetchone()
            if existing:
                existing = json.loads(existing["document"])
                if existing["name"] != site["name"] or existing["bbox"] != site["bbox"]:
                    raise Conflict("Site identifier already exists with different metadata")
                return existing
            if connection.execute("SELECT COUNT(*) FROM sites").fetchone()[0] >= 100:
                raise Conflict("Local release limit: 100 sites")
            connection.execute("INSERT INTO sites VALUES (?,?)", (site["site_id"], json.dumps(site)))
        return site

    def site(self, site_id, connection=None):
        if connection is None:
            with self.database.connect() as current:
                return self.site(site_id, current)
        row = connection.execute("SELECT document FROM sites WHERE site_id=?", (site_id,)).fetchone()
        if not row:
            raise NotFound("Site not found")
        return json.loads(row["document"])

    def sites(self, offset=0, limit=200):
        with self.database.connect() as connection:
            rows = connection.execute("""SELECT sites.document, COUNT(scenes.scene_id) AS scene_count
                FROM sites LEFT JOIN scenes USING(site_id) GROUP BY sites.site_id ORDER BY sites.rowid LIMIT ? OFFSET ?""",
                                      (limit, offset))
            return [{**json.loads(row["document"]), "scene_count": row["scene_count"]} for row in rows]

    def scenes(self, connection, site_id, arrays=False):
        rows = connection.execute("SELECT document FROM scenes WHERE site_id=? ORDER BY acquired_at", (site_id,))
        scenes = [json.loads(row["document"]) for row in rows]
        if arrays:
            for scene in scenes:
                scene["arrays"] = self.storage.read(scene["storage_uri"], scene.get("storage_checksum"))
        return scenes

    def list_scenes(self, site_id, offset=0, limit=200):
        with self.database.connect() as connection:
            self.site(site_id, connection)
            rows = connection.execute("SELECT document FROM scenes WHERE site_id=? ORDER BY acquired_at LIMIT ? OFFSET ?",
                                      (site_id, limit, offset))
            return [json.loads(row["document"]) for row in rows]

    def scene(self, scene_id, connection=None):
        if connection is None:
            with self.database.connect() as current:
                return self.scene(scene_id, current)
        row = connection.execute("SELECT document FROM scenes WHERE scene_id=?", (scene_id,)).fetchone()
        if not row:
            raise NotFound("Scene not found")
        return json.loads(row["document"])

    def observations(self, site_id, offset=0, limit=200):
        with self.database.connect() as connection:
            self.site(site_id, connection)
            rows = connection.execute("""SELECT observations.document FROM observations JOIN scenes USING(scene_id)
                WHERE scenes.site_id=? ORDER BY scenes.acquired_at LIMIT ? OFFSET ?""", (site_id, limit, offset))
            return [json.loads(row["document"]) for row in rows]

    def insert(self, connection, metadata, observation):
        connection.execute("INSERT INTO scenes VALUES (?,?,?,?,?,?)",
                           (metadata["scene_id"], metadata["site_id"], metadata["acquired_at"],
                            metadata["acquired_at"][:10], metadata["digest"], json.dumps(metadata)))
        connection.execute("INSERT INTO observations VALUES (?,?)", (metadata["scene_id"], json.dumps(observation)))