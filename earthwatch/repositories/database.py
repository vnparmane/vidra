import sqlite3
import threading
from contextlib import contextmanager

from ..common import relative_path


MIGRATIONS = (
    (1, """
    CREATE TABLE IF NOT EXISTS sites (site_id TEXT PRIMARY KEY, document TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS scenes (
        scene_id TEXT PRIMARY KEY, site_id TEXT NOT NULL REFERENCES sites(site_id),
        acquired_at TEXT NOT NULL, acquired_day TEXT NOT NULL, digest TEXT NOT NULL,
        document TEXT NOT NULL, UNIQUE(site_id, acquired_day));
    CREATE INDEX IF NOT EXISTS scene_timeline ON scenes(site_id, acquired_at);
    CREATE TABLE IF NOT EXISTS observations (
        scene_id TEXT PRIMARY KEY REFERENCES scenes(scene_id), document TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS candidates (
        candidate_id TEXT PRIMARY KEY, site_id TEXT NOT NULL REFERENCES sites(site_id), document TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS events (
        event_id TEXT PRIMARY KEY, site_id TEXT NOT NULL REFERENCES sites(site_id),
        event_type TEXT NOT NULL, status TEXT NOT NULL, first_detected TEXT NOT NULL,
        west REAL NOT NULL, south REAL NOT NULL, east REAL NOT NULL, north REAL NOT NULL, document TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS event_filters ON events(site_id, event_type, status, first_detected);
    CREATE TABLE IF NOT EXISTS reviews (
        review_id INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT NOT NULL, document TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS alerts (
        alert_id INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT NOT NULL, created_at TEXT NOT NULL, document TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS jobs (
        job_id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL, status TEXT NOT NULL, document TEXT NOT NULL);
    """),
    (2, """
    CREATE TABLE IF NOT EXISTS event_versions (
        version_id INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT NOT NULL,
        snapshot_hash TEXT NOT NULL, created_at TEXT NOT NULL, reason TEXT NOT NULL,
        document TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS event_version_history ON event_versions(event_id, version_id);
    CREATE TABLE IF NOT EXISTS queue (
        task_id TEXT PRIMARY KEY, digest TEXT NOT NULL UNIQUE, payload TEXT NOT NULL,
        state TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
        available_at REAL NOT NULL, lease_until REAL, lease_token TEXT,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL, result TEXT, last_error TEXT);
    CREATE INDEX IF NOT EXISTS queue_ready ON queue(state, available_at);
    CREATE TABLE IF NOT EXISTS alert_acknowledgments (
        alert_id INTEGER PRIMARY KEY REFERENCES alerts(alert_id), actor TEXT NOT NULL, acknowledged_at TEXT NOT NULL);
    """),
    (3, """
    CREATE TABLE IF NOT EXISTS investigations (
        investigation_id TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE,
        request_digest TEXT NOT NULL, document TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS investigation_versions (
        investigation_id TEXT NOT NULL REFERENCES investigations(investigation_id),
        revision INTEGER NOT NULL, document TEXT NOT NULL,
        PRIMARY KEY(investigation_id, revision));
    """),
    (4, """
    CREATE TABLE IF NOT EXISTS analysis_runs (
        tenant_id TEXT NOT NULL, run_id TEXT NOT NULL,
        investigation_id TEXT NOT NULL REFERENCES investigations(investigation_id),
        investigation_revision INTEGER NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('queued','running','retry','complete','failed','cancelled')),
        attempts INTEGER NOT NULL DEFAULT 0, available_at REAL NOT NULL,
        lease_token TEXT, lease_until REAL, document TEXT NOT NULL,
        result TEXT, result_digest TEXT, last_error TEXT,
        PRIMARY KEY(tenant_id,run_id));
    CREATE INDEX IF NOT EXISTS analysis_runs_ready ON analysis_runs(tenant_id,state,available_at);
    CREATE TABLE IF NOT EXISTS analysis_run_events (
        tenant_id TEXT NOT NULL, run_id TEXT NOT NULL, sequence INTEGER NOT NULL, document TEXT NOT NULL,
        PRIMARY KEY(tenant_id,run_id,sequence),
        FOREIGN KEY(tenant_id,run_id) REFERENCES analysis_runs(tenant_id,run_id));
    CREATE TABLE IF NOT EXISTS analysis_run_reviews (
        tenant_id TEXT NOT NULL, run_id TEXT NOT NULL, revision INTEGER NOT NULL, document TEXT NOT NULL,
        PRIMARY KEY(tenant_id,run_id,revision),
        FOREIGN KEY(tenant_id,run_id) REFERENCES analysis_runs(tenant_id,run_id));
    """),
    (5, """
    CREATE TABLE IF NOT EXISTS analysis_refresh_requests (
        tenant_id TEXT NOT NULL, request_id TEXT NOT NULL, request_digest TEXT NOT NULL,
        investigation_id TEXT NOT NULL, investigation_revision INTEGER NOT NULL,
        run_id TEXT NOT NULL, created_by TEXT NOT NULL, created_at TEXT NOT NULL,
        PRIMARY KEY(tenant_id,request_id),
        FOREIGN KEY(investigation_id,investigation_revision) REFERENCES investigation_versions(investigation_id,revision),
        FOREIGN KEY(tenant_id,run_id) REFERENCES analysis_runs(tenant_id,run_id));
    """),
)


class Database:
    def __init__(self, root):
        self.root = relative_path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "catalog.sqlite3"
        self.lock = threading.RLock()
        self.migrate()

    def migrate(self):
        connection = sqlite3.connect(self.path, timeout=30)
        try:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA foreign_keys=ON")
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version > MIGRATIONS[-1][0]:
                raise ValueError("Catalog schema is newer than this application; refusing downgrade")
            for target, script in MIGRATIONS:
                if target > version:
                    connection.executescript(f"BEGIN IMMEDIATE;\n{script}\nPRAGMA user_version={target};\nCOMMIT;")
        finally:
            connection.close()

    @contextmanager
    def connect(self, write=False):
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        try:
            with connection:
                connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield connection
        finally:
            connection.close()

    def counts(self):
        with self.connect() as connection:
            return {name: connection.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
                    for name in ("sites", "scenes", "observations", "candidates", "events")}