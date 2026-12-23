import json

import numpy as np

from ..common import now
from ..domain.errors import Conflict
from ..domain.spectral import summarize


class IngestionService:
    def __init__(self, database, catalog, storage, analyzer, events):
        self.database = database
        self.catalog = catalog
        self.storage = storage
        self.analyzer = analyzer
        self.events = events

    def ingest(self, payload):
        digest = payload.digest()
        with self.database.lock, self.database.connect(write=True) as connection:
            existing = connection.execute("SELECT digest,document FROM scenes WHERE scene_id=?", (payload.scene_id,)).fetchone()
            if existing:
                if existing["digest"] != digest:
                    raise Conflict("scene_id already exists with different content; corrections require a new identifier/date")
                return {"duplicate": True, "scene": json.loads(existing["document"])}
            site = self.catalog.site(payload.site_id, connection)
            if not np.allclose(site["bbox"], payload.bbox, rtol=0, atol=1e-9):
                raise Conflict("Scene bbox must exactly match the site's analysis grid")
            history = self.catalog.scenes(connection, payload.site_id)
            if len(history) >= 200:
                raise Conflict("Local release limit: 200 observations per site")
            day = payload.acquired_at.date().isoformat()
            if any(scene["acquired_at"][:10] == day for scene in history):
                raise Conflict("Only one independent acquisition per UTC day per site is supported")
            shape = list(np.asarray(payload.bands["red"]).shape)
            if history and any(history[0][key] != value for key, value in
                               [("sensor", payload.sensor), ("shape", shape), ("synthetic", payload.synthetic)]):
                raise Conflict("Do not mix sensors, grids, or synthetic/real data in one site")
            arrays = {name: np.asarray(values, dtype=np.float32) for name, values in payload.bands.items()}
            arrays["valid_mask"] = np.asarray(payload.valid_mask, dtype=bool)
            summary = summarize(arrays)
            uri, checksum = self.storage.write(digest, arrays)
            metadata = payload.model_dump(mode="json", exclude={"bands", "valid_mask"})
            metadata.update(acquired_at=payload.acquired_at.isoformat(), digest=digest,
                            shape=shape, storage_uri=uri, storage_checksum=checksum, summary=summary,
                            ingested_at=now(), bands=list(payload.bands),
                            pixel_size_degrees=[(payload.bbox[2] - payload.bbox[0]) / shape[1],
                                                (payload.bbox[3] - payload.bbox[1]) / shape[0]])
            observation = {"observation_id": payload.scene_id, "scene_id": payload.scene_id,
                           "site_id": payload.site_id, "timestamp": metadata["acquired_at"],
                           "spectral_features": summary, "source": payload.source}
            self.catalog.insert(connection, metadata, observation)
            scenes = self.catalog.scenes(connection, payload.site_id, arrays=True)
            candidates, events = self.analyzer.analyze(site, scenes)
            self.events.reconcile(connection, site, candidates, events, scenes)
            connection.execute("INSERT INTO jobs(created_at,status,document) VALUES (?,?,?)",
                               (now(), "completed", json.dumps({"scene_id": payload.scene_id, "source": "ingestion", "message": "Validated, indexed, and analyzed"})))
        return {"duplicate": False, "scene": metadata, "candidate_count": len(candidates), "event_count": len(events)}

    def reanalyze(self, site_id):
        with self.database.lock, self.database.connect(write=True) as connection:
            site = self.catalog.site(site_id, connection)
            scenes = self.catalog.scenes(connection, site_id, arrays=True)
            candidates, events = self.analyzer.analyze(site, scenes)
            self.events.reconcile(connection, site, candidates, events, scenes)
            return {"site_id": site_id, "scene_count": len(scenes), "candidate_count": len(candidates), "event_count": len(events)}