import importlib.util
import json
import time

from ..common import relative_path
from .contracts import identifier
from .database import sqlite_connection


class ResourceBudget:
    def __init__(self, root, *, daily_units, clock=time.time):
        if type(daily_units) is not int or daily_units <= 0:
            raise ValueError("A positive daily work budget is required")
        self.root = relative_path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "budgets.sqlite3"
        self.limit, self.clock = daily_units, clock
        with sqlite_connection(self.path) as connection:
            connection.execute("""CREATE TABLE IF NOT EXISTS reservations (
                tenant TEXT NOT NULL, day INTEGER NOT NULL, operation_id TEXT NOT NULL,
                units INTEGER NOT NULL, PRIMARY KEY(tenant,day,operation_id))""")

    def reserve(self, tenant, operation_id, units):
        identifier(tenant)
        identifier(operation_id)
        if type(units) is not int or units <= 0:
            raise ValueError("Work units must be positive integers")
        day = int(self.clock() // 86400)
        with sqlite_connection(self.path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute("SELECT units FROM reservations WHERE tenant=? AND day=? AND operation_id=?", (tenant, day, operation_id)).fetchone()
            if existing:
                if existing[0] != units:
                    raise ValueError("Operation budget changed on retry")
                return {"duplicate": True, "units": units}
            total = connection.execute("SELECT coalesce(sum(units),0) FROM reservations WHERE tenant=? AND day=?", (tenant, day)).fetchone()[0]
            if total + units > self.limit:
                raise ValueError("Daily tenant work budget exceeded")
            connection.execute("INSERT INTO reservations VALUES (?,?,?,?)", (tenant, day, operation_id, units))
        return {"duplicate": False, "units": units, "remaining": self.limit - total - units}


def retention_plan(store, *, older_than_days=30, timestamp=None):
    if type(older_than_days) is not int or older_than_days < 7:
        raise ValueError("Orphan retention grace must be at least seven days")
    timestamp = time.time() if timestamp is None else timestamp
    referenced = set()
    with store.database.connect() as connection:
        for row in connection.execute("SELECT document FROM scenes"):
            referenced.add(json.loads(row[0])["storage_uri"])
    candidates = []
    for path in (store.root / "rasters").glob("*.npz"):
        uri = path.relative_to(store.root).as_posix()
        if path.is_symlink() or uri in referenced:
            continue
        age = timestamp - path.stat().st_mtime
        if age >= older_than_days * 86400:
            candidates.append({"uri": uri, "bytes": path.stat().st_size, "age_days": age / 86400})
    return {"dry_run": True, "candidates": candidates, "reclaimable_bytes": sum(item["bytes"] for item in candidates),
            "note": "Referenced evidence is never expired. No files were deleted."}


def metrics(store, worker):
    values = {"earthwatch_catalog_" + key: value for key, value in store.database.counts().items()}
    values.update({"earthwatch_queue_" + key: value for key, value in store.queue_repository.counts().items()})
    state = worker.status()
    values["earthwatch_worker_running"] = int(state["running"])
    values["earthwatch_worker_error"] = int(bool(state["last_error"]))
    return "".join(f"# TYPE {name} gauge\n{name} {value}\n" for name, value in sorted(values.items()))


def preflight():
    dependencies = {name: importlib.util.find_spec(name) is not None for name in ("numpy", "scipy", "httpx", "rasterio", "psycopg", "boto3")}
    return {"dependencies": dependencies, "optional_drivers_ready": all(dependencies.values()),
            "live_services_verified": False, "licensed_external_weights_present": False,
            "independent_labels_verified": False, "production_accepted": False}


class DistributedWorker:
    def __init__(self, queue, tenant, handlers):
        self.queue, self.tenant, self.handlers = queue, identifier(tenant), handlers

    def once(self):
        task = self.queue.claim(self.tenant)
        if task is None:
            return None
        payload = task["payload"]
        try:
            if not isinstance(payload, dict) or payload.get("kind") not in self.handlers:
                raise ValueError("Task kind is not registered")
            result = self.handlers[payload["kind"]](payload["document"])
        except Exception as error:
            self.queue.finish(self.tenant, task["task_id"], task["lease_token"], error=type(error).__name__)
            return {"task_id": task["task_id"], "completed": False, "error_type": type(error).__name__}
        self.queue.finish(self.tenant, task["task_id"], task["lease_token"])
        return {"task_id": task["task_id"], "completed": True, "result": result}