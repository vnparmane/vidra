import json
from datetime import datetime
from ..common import fingerprint
from ..domain.errors import Conflict, NotFound
from ..domain.investigations import new_investigation, revise_investigation
from ..domain.evidence_refresh import SCAN_LIMIT, apply_refresh, preview_refresh


class AnalystCatalogRepository:
    def __init__(self, database, catalog):
        self.database = database
        self.catalog = catalog

    def scene(self, scene_id):
        return self.catalog.scene(scene_id)

    def search(self, query):
        predicates, parameters = [], []
        if query.site_id is not None:
            predicates.append("site_id=?")
            parameters.append(query.site_id)
        if query.sensor is not None:
            predicates.append("json_extract(document,'$.sensor')=?")
            parameters.append(query.sensor)
        if query.synthetic is not None:
            predicates.append("json_extract(document,'$.synthetic')=?")
            parameters.append(int(query.synthetic))
        if query.bbox is not None:
            west, south, east, north = query.bbox
            predicates += ["json_extract(document,'$.bbox[0]')<=?", "json_extract(document,'$.bbox[2]')>=?",
                           "json_extract(document,'$.bbox[1]')<=?", "json_extract(document,'$.bbox[3]')>=?"]
            parameters += [east, west, north, south]
        if query.start is not None:
            predicates.append("acquired_at>=?")
            parameters.append(query.start.isoformat(timespec="microseconds"))
        if query.end is not None:
            predicates.append("acquired_at<?")
            parameters.append(query.end.isoformat(timespec="microseconds"))
        where = " WHERE " + " AND ".join(predicates) if predicates else ""
        with self.database.connect() as connection:
            total = connection.execute("SELECT COUNT(*) FROM scenes" + where, parameters).fetchone()[0]
            rows = connection.execute(
                "SELECT document FROM scenes" + where + " ORDER BY acquired_at DESC, scene_id ASC LIMIT ? OFFSET ?",
                [*parameters, query.limit, query.offset],
            )
            scenes = [json.loads(row["document"]) for row in rows]
        return scenes, total

    def _get(self, connection, investigation_id, revision=None):
        if revision is None:
            row = connection.execute("SELECT document FROM investigations WHERE investigation_id=?", (investigation_id,)).fetchone()
        else:
            row = connection.execute("SELECT document FROM investigation_versions WHERE investigation_id=? AND revision=?",
                                     (investigation_id, revision)).fetchone()
        if row is None:
            raise NotFound("Saved investigation or revision not found")
        return json.loads(row["document"])

    def get(self, investigation_id, revision=None):
        with self.database.connect() as connection:
            return self._get(connection, investigation_id, revision)

    def _archive(self, connection, document):
        connection.execute("INSERT INTO investigation_versions(investigation_id,revision,document) VALUES (?,?,?)",
                           (document["investigation_id"], document["revision"], json.dumps(document)))

    def save(self, payload, actor):
        digest = fingerprint({"payload": payload.model_dump(mode="json"), "actor": actor})
        with self.database.lock, self.database.connect(write=True) as connection:
            existing = connection.execute("SELECT investigation_id,request_digest FROM investigations WHERE request_id=?",
                                          (str(payload.request_id),)).fetchone()
            if existing is not None:
                if existing["request_digest"] != digest:
                    raise Conflict("Save request identifier was already used for a different request")
                return self._get(connection, existing["investigation_id"])
            if connection.execute("SELECT count(*) FROM investigations").fetchone()[0] >= 1000:
                raise Conflict("Local release limit: 1000 saved investigations")
            scenes = [self.catalog.scene(scene_id, connection) for scene_id in payload.scene_ids]
            document = new_investigation(payload, actor, scenes)
            connection.execute("INSERT INTO investigations(investigation_id,request_id,request_digest,document) VALUES (?,?,?,?)",
                               (document["investigation_id"], str(payload.request_id), digest, json.dumps(document)))
            self._archive(connection, document)
            return document

    def list(self, offset, limit):
        with self.database.connect() as connection:
            total = connection.execute("SELECT count(*) FROM investigations").fetchone()[0]
            rows = connection.execute("SELECT document FROM investigations ORDER BY rowid DESC LIMIT ? OFFSET ?", (limit, offset))
            return [json.loads(row["document"]) for row in rows], total

    def edit(self, investigation_id, payload, actor):
        with self.database.lock, self.database.connect(write=True) as connection:
            document = self._get(connection, investigation_id)
            document = revise_investigation(document, payload, actor)
            connection.execute("UPDATE investigations SET document=? WHERE investigation_id=?", (json.dumps(document), investigation_id))
            self._archive(connection, document)
            return document

    def history(self, investigation_id):
        with self.database.connect() as connection:
            self._get(connection, investigation_id)
            rows = connection.execute("SELECT document FROM investigation_versions WHERE investigation_id=? ORDER BY revision", (investigation_id,))
            return [json.loads(row["document"]) for row in rows]

    def _refresh_scenes(self, connection, document):
        sites = sorted({scene["site_id"] for scene in document["scenes"]})
        placeholders = ",".join("?" for site in sites)
        rows = connection.execute("SELECT document FROM scenes WHERE site_id IN (" + placeholders + ") LIMIT ?", (*sites, SCAN_LIMIT + 1))
        return [json.loads(row["document"]) for row in rows]

    def preview_refresh(self, investigation_id):
        with self.database.connect() as connection:
            document = self._get(connection, investigation_id)
            return preview_refresh(document, self._refresh_scenes(connection, document))

    def refresh(self, investigation_id, payload, actor):
        with self.database.lock, self.database.connect(write=True) as connection:
            return self.refresh_in_transaction(connection, investigation_id, payload, actor)

    def refresh_in_transaction(self, connection, investigation_id, payload, actor):
        document = self._get(connection, investigation_id)
        updated = apply_refresh(document, self._refresh_scenes(connection, document), payload, actor)
        connection.execute("UPDATE investigations SET document=? WHERE investigation_id=?", (json.dumps(updated), investigation_id))
        self._archive(connection, updated)
        return updated