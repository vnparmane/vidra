import json
import time
from uuid import uuid4

from ..common import MAX_UPLOAD_BYTES, now
from ..domain.errors import Conflict, NotFound


class QueueRepository:
    def __init__(self, database, settings, clock=time.time):
        self.database = database
        self.settings = settings
        self.clock = clock

    def _public(self, row):
        return {key: value for key, value in dict(row).items() if key not in {"payload", "lease_token"}}

    def enqueue(self, payload):
        document = payload.model_dump_json()
        if len(document.encode()) > MAX_UPLOAD_BYTES:
            raise ValueError("Serialized scene exceeds the queue's 4 MiB limit")
        digest = payload.digest()
        with self.database.lock, self.database.connect(write=True) as connection:
            previous = connection.execute("SELECT * FROM queue WHERE digest=?", (digest,)).fetchone()
            if previous:
                return {**self._public(previous), "duplicate": True}
            pending = connection.execute("SELECT COUNT(*) FROM queue WHERE state IN ('queued','retry','running')").fetchone()[0]
            if pending >= 1000:
                raise Conflict("Local pending queue limit reached")
            task_id = str(uuid4())
            connection.execute("""INSERT INTO queue(task_id,digest,payload,state,available_at,created_at,updated_at)
                VALUES (?,?,?,'queued',?,?,?)""", (task_id, digest, document, self.clock(), now(), now()))
            row = connection.execute("SELECT * FROM queue WHERE task_id=?", (task_id,)).fetchone()
            return {**self._public(row), "duplicate": False}

    def claim(self):
        with self.database.lock, self.database.connect(write=True) as connection:
            current = self.clock()
            connection.execute("""UPDATE queue SET state='failed', lease_until=NULL, lease_token=NULL,
                last_error='Worker lease expired after maximum attempts', updated_at=?
                WHERE state='running' AND lease_until<=? AND attempts>=?""",
                               (now(), current, self.settings.max_attempts))
            row = connection.execute("""SELECT * FROM queue WHERE
                (state IN ('queued','retry') AND available_at<=?) OR
                (state='running' AND lease_until<=? AND attempts<?)
                ORDER BY available_at,created_at,task_id LIMIT 1""",
                                     (current, current, self.settings.max_attempts)).fetchone()
            if not row:
                return None
            token = uuid4().hex
            connection.execute("""UPDATE queue SET state='running',attempts=attempts+1,
                lease_until=?,lease_token=?,updated_at=? WHERE task_id=?""",
                               (current + self.settings.lease_seconds, token, now(), row["task_id"]))
            return dict(connection.execute("SELECT * FROM queue WHERE task_id=?", (row["task_id"],)).fetchone())

    def finish(self, task, result=None, error=None, permanent=False):
        with self.database.lock, self.database.connect(write=True) as connection:
            failed = error is not None
            state = "failed" if failed and (permanent or task["attempts"] >= self.settings.max_attempts) else "retry" if failed else "completed"
            delay = min(3600, self.settings.retry_seconds * 2 ** (task["attempts"] - 1))
            changed = connection.execute("""UPDATE queue SET state=?,available_at=?,lease_until=NULL,
                lease_token=NULL,updated_at=?,result=?,last_error=?
                WHERE task_id=? AND state='running' AND lease_token=?""",
                                         (state, self.clock() + delay if failed else self.clock(), now(),
                                          json.dumps(result) if result is not None else None,
                                          str(error)[:500] if failed else None, task["task_id"], task["lease_token"]))
            if changed.rowcount != 1:
                raise Conflict("Queue lease no longer belongs to this worker")
            if failed:
                self.record_job(connection, state, {"source": "queue", "task_id": task["task_id"],
                                                    "message": f"{type(error).__name__}: {str(error)[:400]}"})
            return state

    def retry(self, task_id):
        with self.database.lock, self.database.connect(write=True) as connection:
            row = connection.execute("SELECT * FROM queue WHERE task_id=?", (task_id,)).fetchone()
            if not row:
                raise NotFound("Queue task not found")
            if row["state"] != "failed":
                raise Conflict("Only failed tasks may be explicitly retried")
            connection.execute("""UPDATE queue SET state='queued',attempts=0,available_at=?,
                lease_until=NULL,lease_token=NULL,updated_at=?,last_error=NULL WHERE task_id=?""",
                               (self.clock(), now(), task_id))
            return {"task_id": task_id, "state": "queued"}

    def list(self, limit=100):
        with self.database.connect() as connection:
            return [self._public(row) for row in connection.execute("SELECT * FROM queue ORDER BY created_at DESC LIMIT ?", (limit,))]

    def get(self, task_id):
        with self.database.connect() as connection:
            row = connection.execute("SELECT * FROM queue WHERE task_id=?", (task_id,)).fetchone()
            if not row:
                raise NotFound("Queue task not found")
            return self._public(row)

    def counts(self):
        with self.database.connect() as connection:
            return {row["state"]: row["total"] for row in connection.execute("SELECT state,COUNT(*) AS total FROM queue GROUP BY state")}

    @staticmethod
    def record_job(connection, status, document):
        connection.execute("INSERT INTO jobs(created_at,status,document) VALUES (?,?,?)", (now(), status, json.dumps(document)))