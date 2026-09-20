from uuid import uuid4

from pydantic import ValidationError

from ..common import MAX_UPLOAD_BYTES
from ..domain.errors import Conflict, NotFound
from ..domain.models import SceneInput


class QueueService:
    def __init__(self, repository, ingestion, catalog, settings):
        self.repository = repository
        self.ingestion = ingestion
        self.catalog = catalog
        self.settings = settings
        self.database = repository.database
        for folder in ("inbox", "processed", "failed"):
            (self.database.root / folder).mkdir(parents=True, exist_ok=True)

    def enqueue(self, payload):
        self.catalog.site(payload.site_id)
        return self.repository.enqueue(payload)

    def stage_inbox(self):
        staged = 0
        with self.database.lock:
            for path in sorted((self.database.root / "inbox").glob("*.json"))[:self.settings.queue_batch]:
                if path.is_symlink() or not path.is_file():
                    continue
                destination = "processed"
                try:
                    if path.stat().st_size > MAX_UPLOAD_BYTES:
                        raise ValueError("Input exceeds 4 MiB limit")
                    payload = SceneInput.model_validate_json(path.read_bytes())
                    self.enqueue(payload)
                    staged += 1
                except Conflict:
                    break
                except (ValueError, NotFound) as error:
                    destination = "failed"
                    with self.database.connect(write=True) as connection:
                        self.repository.record_job(connection, "failed", {"source": "inbox", "filename": path.name,
                                                                          "message": f"{type(error).__name__}: {str(error)[:500]}"})
                path.replace(self.database.root / destination / f"{uuid4().hex}-{path.name}")
        return staged

    def process(self):
        staged = self.stage_inbox()
        outcomes = []
        for _ in range(self.settings.queue_batch):
            task = self.repository.claim()
            if task is None:
                break
            try:
                result = self.ingestion.ingest(SceneInput.model_validate_json(task["payload"]))
            except (Conflict, NotFound, ValidationError) as error:
                outcomes.append(self.repository.finish(task, error=error, permanent=True))
            except Exception as error:
                outcomes.append(self.repository.finish(task, error=error))
            else:
                outcomes.append(self.repository.finish(task, result={"scene_id": result["scene"]["scene_id"], "duplicate": result["duplicate"]}))
        return {"staged": staged, "processed": len(outcomes), "outcomes": outcomes}