import hashlib
import secrets
import threading
import time
from dataclasses import dataclass
from uuid import uuid4

from ..common import data_path
from ..config import Settings
from ..services.worker import IngestionWorker
from ..composition import Store
from .contracts import identifier
from .database import sqlite_connection


@dataclass(frozen=True)
class TenantIdentity:
    tenant: str
    name: str
    role: str
    key_id: str


class IdentityRegistry:
    def __init__(self, root, *, clock=time.time):
        self.root = data_path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "identities.sqlite3"
        self.clock = clock
        with self.connect() as connection:
            connection.executescript("""CREATE TABLE IF NOT EXISTS tenants (
                tenant TEXT PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 1);
                CREATE TABLE IF NOT EXISTS access_keys (
                key_id TEXT PRIMARY KEY, tenant TEXT NOT NULL REFERENCES tenants(tenant),
                name TEXT NOT NULL, role TEXT NOT NULL, digest TEXT UNIQUE NOT NULL,
                expires REAL NOT NULL, revoked INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS identity_audit (
                sequence INTEGER PRIMARY KEY, timestamp REAL NOT NULL, tenant TEXT NOT NULL,
                actor TEXT NOT NULL, action TEXT NOT NULL, key_id TEXT);
                CREATE TABLE IF NOT EXISTS request_budget (
                tenant TEXT NOT NULL, window INTEGER NOT NULL, count INTEGER NOT NULL,
                PRIMARY KEY(tenant,window));""")
        self.path.chmod(0o600)

    def connect(self):
        return sqlite_connection(self.path)

    def _issue(self, connection, tenant, name, role, ttl_days, actor):
        if role not in {"viewer", "analyst", "admin"} or not isinstance(name, str) or not 1 <= len(name.strip()) <= 80 or not 1 <= ttl_days <= 365:
            raise ValueError("Invalid key identity, role or expiration")
        enabled = connection.execute("SELECT enabled FROM tenants WHERE tenant=?", (tenant,)).fetchone()
        if not enabled or not enabled["enabled"]:
            raise ValueError("Tenant unavailable")
        active = connection.execute("SELECT count(*) FROM access_keys WHERE tenant=? AND revoked=0 AND expires>?", (tenant, self.clock())).fetchone()[0]
        if active >= 100:
            raise ValueError("Active access-key budget reached; revoke unused keys")
        token = secrets.token_urlsafe(48)
        key_id = uuid4().hex
        expires = self.clock() + ttl_days * 86400
        connection.execute("INSERT INTO access_keys(key_id,tenant,name,role,digest,expires) VALUES (?,?,?,?,?,?)",
                           (key_id, tenant, name.strip(), role, hashlib.sha256(token.encode()).hexdigest(), expires))
        connection.execute("INSERT INTO identity_audit(timestamp,tenant,actor,action,key_id) VALUES (?,?,?,?,?)",
                           (self.clock(), tenant, actor, "issue", key_id))
        return {"key_id": key_id, "token": token, "expires": expires, "tenant": tenant, "role": role, "name": name.strip()}

    def provision(self, tenant, name, *, ttl_days=30):
        identifier(tenant)
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if connection.execute("SELECT count(*) FROM tenants").fetchone()[0] >= 16:
                raise ValueError("Local tenant runtime limit reached")
            connection.execute("INSERT INTO tenants(tenant) VALUES (?)", (tenant,))
            return self._issue(connection, tenant, name, "admin", ttl_days, "operator")

    def issue(self, tenant, name, role, *, actor, ttl_days=30):
        identifier(tenant)
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            return self._issue(connection, tenant, name, role, ttl_days, actor)

    def authenticate(self, token):
        if not isinstance(token, str) or not 32 <= len(token) <= 1024:
            return None
        digest = hashlib.sha256(token.encode()).hexdigest()
        with self.connect() as connection:
            row = connection.execute("""SELECT access_keys.* FROM access_keys JOIN tenants USING(tenant)
                WHERE digest=? AND revoked=0 AND expires>? AND enabled=1""", (digest, self.clock())).fetchone()
        return TenantIdentity(row["tenant"], row["name"], row["role"], row["key_id"]) if row else None

    def list_keys(self, tenant):
        with self.connect() as connection:
            return [dict(row) for row in connection.execute("SELECT key_id,name,role,expires,revoked FROM access_keys WHERE tenant=? ORDER BY name,key_id", (tenant,)).fetchall()]

    def revoke(self, tenant, key_id, *, actor):
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM access_keys WHERE tenant=? AND key_id=?", (tenant, key_id)).fetchone()
            if row is None:
                raise ValueError("Unknown access key")
            if row["role"] == "admin" and not row["revoked"] and row["expires"] > self.clock():
                others = connection.execute("""SELECT count(*) FROM access_keys WHERE tenant=? AND key_id<>?
                    AND role='admin' AND revoked=0 AND expires>?""", (tenant, key_id, self.clock())).fetchone()[0]
                if not others:
                    raise ValueError("Issue a replacement before revoking the last active administrator")
            connection.execute("UPDATE access_keys SET revoked=1 WHERE tenant=? AND key_id=?", (tenant, key_id))
            connection.execute("INSERT INTO identity_audit(timestamp,tenant,actor,action,key_id) VALUES (?,?,?,?,?)",
                               (self.clock(), tenant, actor, "revoke", key_id))
        return {"key_id": key_id, "revoked": True}

    def set_enabled(self, tenant, enabled):
        with self.connect() as connection:
            result = connection.execute("UPDATE tenants SET enabled=? WHERE tenant=?", (bool(enabled), tenant))
            if result.rowcount != 1:
                raise ValueError("Unknown tenant")
            connection.execute("INSERT INTO identity_audit(timestamp,tenant,actor,action) VALUES (?,?,?,?)",
                               (self.clock(), tenant, "operator", "enable" if enabled else "disable"))

    def consume_request(self, tenant, limit=600):
        window = int(self.clock() // 60)
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("DELETE FROM request_budget WHERE window<?", (window - 1,))
            connection.execute("INSERT INTO request_budget VALUES (?,?,1) ON CONFLICT(tenant,window) DO UPDATE SET count=count+1", (tenant, window))
            count = connection.execute("SELECT count FROM request_budget WHERE tenant=? AND window=?", (tenant, window)).fetchone()[0]
        return count <= limit


class TenantManager:
    def __init__(self, root, *, watch=True, poll_seconds=5):
        self.root = data_path(root)
        self.identities = IdentityRegistry(self.root / "control")
        self.watch, self.poll_seconds = watch, poll_seconds
        self.lock = threading.RLock()
        self.runtimes = {}

    def runtime(self, tenant):
        identifier(tenant)
        with self.lock:
            if tenant not in self.runtimes:
                if len(self.runtimes) >= 16:
                    raise RuntimeError("Tenant runtime capacity reached")
                settings = Settings(data_dir=str(self.root / "tenants" / tenant), watch=self.watch, poll_seconds=self.poll_seconds)
                store = Store(settings=settings)
                worker = IngestionWorker(store.queue, settings, analysis_runs=store.analysis_runs)
                self.runtimes[tenant] = (store, worker)
                worker.start()
            return self.runtimes[tenant]

    def start(self):
        with self.identities.connect() as connection:
            tenants = connection.execute("SELECT tenant FROM tenants WHERE enabled=1").fetchall()
        for row in tenants:
            self.runtime(row["tenant"])

    def close(self):
        with self.lock:
            for store, worker in self.runtimes.values():
                worker.stop()
            self.runtimes.clear()