import json

from ..common import fingerprint, now
from ..domain.errors import NotFound


class EventRepository:
    def __init__(self, database, catalog):
        self.database = database
        self.catalog = catalog

    def get(self, connection, event_id):
        row = connection.execute("SELECT document FROM events WHERE event_id=?", (event_id,)).fetchone()
        if not row:
            raise NotFound("Event not found")
        return json.loads(row["document"])

    def list(self, site_id=None, event_type=None, status=None, since=None, bbox=None, offset=0, limit=200):
        clauses, parameters = [], []
        for key, value in [("site_id", site_id), ("event_type", event_type), ("status", status)]:
            if value:
                clauses.append(f"{key}=?")
                parameters.append(value)
        if since:
            clauses.append("first_detected>=?")
            parameters.append(since)
        if bbox:
            clauses.append("east>=? AND north>=? AND west<=? AND south<=?")
            parameters.extend(bbox)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self.database.connect() as connection:
            return [json.loads(row["document"]) for row in connection.execute(
                "SELECT document FROM events" + where + " ORDER BY first_detected DESC,event_id LIMIT ? OFFSET ?",
                [*parameters, limit, offset])]

    def site_events(self, connection, site_id):
        return {row["event_id"]: json.loads(row["document"]) for row in connection.execute(
            "SELECT event_id,document FROM events WHERE site_id=?", (site_id,))}

    def replace_candidates(self, connection, site_id, candidates):
        connection.execute("DELETE FROM candidates WHERE site_id=?", (site_id,))
        connection.executemany("INSERT INTO candidates VALUES (?,?,?)",
                               [(candidate["candidate_id"], site_id, json.dumps(candidate)) for candidate in candidates])

    def candidates(self, site_id, event_type=None, offset=0, limit=200):
        with self.database.connect() as connection:
            self.catalog.site(site_id, connection)
            results = [json.loads(row["document"]) for row in connection.execute(
                "SELECT document FROM candidates WHERE site_id=? ORDER BY rowid LIMIT ? OFFSET ?", (site_id, limit, offset))]
            return [item for item in results if not event_type or item["event_type"] == event_type]

    def latest_review(self, connection, event_id):
        row = connection.execute("SELECT document FROM reviews WHERE event_id=? ORDER BY review_id DESC LIMIT 1", (event_id,)).fetchone()
        return json.loads(row["document"]) if row else None

    def detail(self, event_id, connection=None):
        if connection is None:
            with self.database.connect() as current:
                return self.detail(event_id, current)
        event = self.get(connection, event_id)
        event["scenes"] = self.catalog.scenes(connection, event["site_id"])
        event["reviews"] = [json.loads(row["document"]) for row in connection.execute(
            "SELECT document FROM reviews WHERE event_id=? ORDER BY review_id DESC", (event_id,))]
        candidates = [json.loads(row["document"]) for row in connection.execute(
            "SELECT document FROM candidates WHERE site_id=?", (event["site_id"],))]
        event["candidates"] = [item for item in candidates if item["event_type"] == event["event_type"]]
        return event

    def write(self, connection, event, reason):
        connection.execute("""INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(event_id) DO UPDATE SET status=excluded.status,
            first_detected=excluded.first_detected, west=excluded.west,south=excluded.south,
            east=excluded.east,north=excluded.north,document=excluded.document""",
                           (event["event_id"], event["site_id"], event["event_type"], event["status"],
                            event["first_detected"], *event["bbox"], json.dumps(event)))
        snapshot = self.detail(event["event_id"], connection)
        digest = fingerprint(snapshot)
        previous = connection.execute("SELECT snapshot_hash FROM event_versions WHERE event_id=? ORDER BY version_id DESC LIMIT 1", (event["event_id"],)).fetchone()
        if not previous or previous["snapshot_hash"] != digest:
            connection.execute("INSERT INTO event_versions(event_id,snapshot_hash,created_at,reason,document) VALUES (?,?,?,?,?)",
                               (event["event_id"], digest, now(), reason, json.dumps(snapshot)))

    def alert(self, connection, event, previous, reason):
        document = {"event_id": event["event_id"], "site_name": event["site_name"],
                    "event_type": event["event_type"], "previous_status": previous,
                    "status": event["status"], "reason": reason,
                    "synthetic": event["synthetic"], "revision": event["revision"]}
        connection.execute("INSERT INTO alerts(event_id,created_at,document) VALUES (?,?,?)",
                           (event["event_id"], now(), json.dumps(document)))

    def history(self, event_id):
        with self.database.connect() as connection:
            self.get(connection, event_id)
            rows = connection.execute("SELECT * FROM event_versions WHERE event_id=? ORDER BY version_id DESC", (event_id,))
            return [{"version_id": row["version_id"], "snapshot_hash": row["snapshot_hash"],
                     "created_at": row["created_at"], "reason": row["reason"],
                     "status": json.loads(row["document"])["status"],
                     "revision": json.loads(row["document"])["revision"]} for row in rows]

    def version(self, event_id, version_id):
        with self.database.connect() as connection:
            row = connection.execute("SELECT document FROM event_versions WHERE event_id=? AND version_id=?", (event_id, version_id)).fetchone()
            if not row:
                raise NotFound("Event version not found")
            return json.loads(row["document"])

    def activity(self):
        with self.database.connect() as connection:
            alerts = []
            rows = connection.execute("""SELECT alerts.*,ack.actor,ack.acknowledged_at
                FROM alerts LEFT JOIN alert_acknowledgments ack USING(alert_id)
                ORDER BY alert_id DESC LIMIT 100""")
            for row in rows:
                item = {"alert_id": row["alert_id"], "created_at": row["created_at"],
                        "acknowledged_by": row["actor"], "acknowledged_at": row["acknowledged_at"],
                        **json.loads(row["document"])}
                current = self.get(connection, row["event_id"])
                item.update(current_status=current["status"], current_revision=current["revision"])
                alerts.append(item)
            jobs = [{"job_id": row["job_id"], "created_at": row["created_at"], "status": row["status"],
                     **json.loads(row["document"])} for row in connection.execute("SELECT * FROM jobs ORDER BY job_id DESC LIMIT 100")]
            return {"alerts": alerts, "jobs": jobs}

    def acknowledge(self, alert_id, actor):
        with self.database.lock, self.database.connect(write=True) as connection:
            if not connection.execute("SELECT 1 FROM alerts WHERE alert_id=?", (alert_id,)).fetchone():
                raise NotFound("Alert not found")
            connection.execute("INSERT OR IGNORE INTO alert_acknowledgments VALUES (?,?,?)", (alert_id, actor, now()))
            return dict(connection.execute("SELECT * FROM alert_acknowledgments WHERE alert_id=?", (alert_id,)).fetchone())