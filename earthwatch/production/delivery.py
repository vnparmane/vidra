import hashlib
import hmac
import json
import logging
import time
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from ..common import fingerprint, relative_path
from .contracts import identifier
from .database import sqlite_connection

logger = logging.getLogger(__name__)


class WebhookOutbox:
    def __init__(self, root, tenant, endpoint, secret, *, transport=None, clock=time.time):
        address = urlsplit(endpoint)
        if address.scheme != "https" or not address.hostname or address.username or address.password or address.fragment:
            raise ValueError("Webhook destination must be operator-configured HTTPS")
        if not isinstance(secret, str) or len(secret) < 32:
            raise ValueError("Webhook signing secret must have at least 32 characters")
        self.tenant = identifier(tenant)
        self.endpoint, self.secret, self.transport, self.clock = endpoint, secret.encode(), transport, clock
        self.destination = fingerprint({"endpoint": endpoint})
        self.root = relative_path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "outbox.sqlite3"
        with self.connect() as connection:
            connection.executescript("""CREATE TABLE IF NOT EXISTS deliveries (
                delivery_id TEXT PRIMARY KEY, tenant TEXT NOT NULL, destination TEXT NOT NULL,
                body TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'queued', attempts INTEGER NOT NULL DEFAULT 0,
                available REAL NOT NULL, lease_token TEXT, lease_until REAL, last_status INTEGER);
                CREATE TABLE IF NOT EXISTS source_cursors (tenant TEXT NOT NULL, destination TEXT NOT NULL, alert_id INTEGER NOT NULL, PRIMARY KEY(tenant,destination));
                CREATE INDEX IF NOT EXISTS ready ON deliveries(tenant,destination,status,available);""")

    def connect(self):
        return sqlite_connection(self.path)

    def enqueue(self, event):
        if not isinstance(event, dict) or not event.get("event_id") or not event.get("revision") or not event.get("status"):
            raise ValueError("Revisioned event required")
        document = {"tenant": self.tenant, "event": event}
        body = json.dumps(document, sort_keys=True, separators=(",", ":"), allow_nan=False)
        if len(body.encode()) > 1024 * 1024:
            raise ValueError("Alert evidence exceeds payload budget")
        delivery_id = fingerprint({"tenant": self.tenant, "destination": self.destination,
                                   "event_id": event["event_id"], "revision": event["revision"], "status": event["status"], "alert_id": event.get("alert_id")})
        with self.connect() as connection:
            connection.execute("INSERT OR IGNORE INTO deliveries(delivery_id,tenant,destination,body,available) VALUES (?,?,?,?,?)",
                               (delivery_id, self.tenant, self.destination, body, self.clock()))
        return delivery_id

    def sync(self, store):
        with self.connect() as connection:
            cursor = connection.execute("SELECT alert_id FROM source_cursors WHERE tenant=? AND destination=?", (self.tenant, self.destination)).fetchone()
        last_id = cursor["alert_id"] if cursor else 0
        with store.database.connect() as connection:
            alerts = connection.execute("SELECT alert_id,created_at,document FROM alerts WHERE alert_id>? ORDER BY alert_id LIMIT 1000", (last_id,)).fetchall()
        for row in alerts:
            alert = json.loads(row["document"])
            with store.database.connect() as connection:
                snapshot = connection.execute("""SELECT version_id,document FROM event_versions
                    WHERE event_id=? AND json_extract(document,'$.revision')=? AND json_extract(document,'$.status')=?
                    AND created_at<=? ORDER BY version_id DESC LIMIT 1""",
                    (alert["event_id"], alert["revision"], alert["status"], row["created_at"])).fetchone()
            evidence = {}
            if snapshot:
                event = json.loads(snapshot["document"])
                evidence = {key: event.get(key) for key in ("geometry", "first_detected", "last_confirmed", "confidence", "persistence", "confirming_dates")}
                evidence["snapshot_version"] = snapshot["version_id"]
            self.enqueue({**evidence, **alert, "alert_id": row["alert_id"], "created_at": row["created_at"]})
        if alerts:
            with self.connect() as connection:
                connection.execute("INSERT INTO source_cursors VALUES (?,?,?) ON CONFLICT(tenant,destination) DO UPDATE SET alert_id=max(alert_id,excluded.alert_id)",
                                   (self.tenant, self.destination, alerts[-1]["alert_id"]))
        return len(alerts)

    def status(self):
        with self.connect() as connection:
            return [dict(row) for row in connection.execute("""SELECT delivery_id,status,attempts,last_status,available
                FROM deliveries WHERE tenant=? AND destination=? ORDER BY available,delivery_id""", (self.tenant, self.destination)).fetchall()]

    def deliver_one(self, *, lease_seconds=120, max_attempts=5):
        if not 60 <= lease_seconds <= 3600 or not 1 <= max_attempts <= 10:
            raise ValueError("Invalid delivery lease or attempt budget")
        timestamp = self.clock()
        token = uuid4().hex
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("""UPDATE deliveries SET status='failed' WHERE tenant=? AND destination=?
                AND status='running' AND lease_until<=? AND attempts>=?""", (self.tenant, self.destination, timestamp, max_attempts))
            row = connection.execute("""SELECT * FROM deliveries WHERE tenant=? AND destination=? AND attempts<?
                AND ((status='queued' AND available<=?) OR (status='running' AND lease_until<=?))
                ORDER BY available,delivery_id LIMIT 1""", (self.tenant, self.destination, max_attempts, timestamp, timestamp)).fetchone()
            if row is None:
                return None
            connection.execute("UPDATE deliveries SET status='running',attempts=attempts+1,lease_token=?,lease_until=? WHERE delivery_id=?",
                               (token, timestamp + lease_seconds, row["delivery_id"]))
        body = row["body"].encode()
        signed_at = str(int(timestamp))
        signature = hmac.new(self.secret, signed_at.encode() + b"." + body, hashlib.sha256).hexdigest()
        headers = {"Content-Type": "application/json", "Idempotency-Key": row["delivery_id"],
                   "X-Earthwatch-Timestamp": signed_at, "X-Earthwatch-Signature": "sha256=" + signature}
        code = None
        try:
            with httpx.Client(transport=self.transport, timeout=20, follow_redirects=False) as client:
                with client.stream("POST", self.endpoint, content=body, headers=headers) as response:
                    code = response.status_code
        except httpx.HTTPError as error:
            logger.warning("Webhook delivery failed for %s: %s", row["delivery_id"], type(error).__name__)
        success = code is not None and 200 <= code < 300
        retryable = code is None or code in {408, 425, 429} or code >= 500
        attempts = row["attempts"] + 1
        status = "delivered" if success else "queued" if retryable and attempts < max_attempts else "failed"
        with self.connect() as connection:
            result = connection.execute("""UPDATE deliveries SET status=?,available=?,last_status=?,lease_token=NULL,lease_until=NULL
                WHERE delivery_id=? AND lease_token=? AND lease_until>?""",
                (status, self.clock() + min(3600, 2 ** attempts), code, row["delivery_id"], token, self.clock()))
            if result.rowcount != 1:
                raise RuntimeError("Delivery lease expired; receiver must deduplicate the idempotency key")
        return {"delivery_id": row["delivery_id"], "status": status, "attempts": attempts}