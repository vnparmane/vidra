import json
import time
from contextlib import contextmanager, nullcontext
from uuid import uuid4

from ..common import fingerprint, now
from ..domain.errors import Conflict, NotFound


class AnalysisRunRepository:
    def __init__(self, catalog, *, postgres=False, clock=time.time):
        self.catalog = catalog
        self.postgres = postgres
        self.tenant = catalog.tenant if postgres else "local"
        self.clock = clock
        self.prefix = "ew_catalog_" if postgres else ""

    @contextmanager
    def transaction(self, write=False):
        if self.postgres:
            with self.catalog.transaction(write=write) as connection:
                yield connection
        else:
            with self.catalog.database.lock if write else nullcontext():
                with self.catalog.database.connect(write=write) as connection:
                    yield connection

    def execute(self, connection, sql, values=()):
        sql = sql.replace("{runs}", self.prefix + "analysis_runs").replace("{events}", self.prefix + "analysis_run_events").replace("{reviews}", self.prefix + "analysis_run_reviews")
        sql = sql.replace("{refresh_requests}", self.prefix + "analysis_refresh_requests")
        return connection.execute(sql.replace("?", "%s") if self.postgres else sql, values)

    def timestamp(self, connection):
        if self.postgres:
            return float(connection.execute("SELECT EXTRACT(EPOCH FROM clock_timestamp()) AS timestamp").fetchone()["timestamp"])
        return self.clock()

    def _get(self, connection, run_id):
        row = self.execute(connection, "SELECT * FROM {runs} WHERE tenant_id=? AND run_id=?", (self.tenant, run_id)).fetchone()
        if row is None:
            raise NotFound("Analysis run not found")
        return row

    def _event(self, connection, run_id, action, actor, **details):
        sequence = self.execute(connection, "SELECT coalesce(max(sequence),0)+1 AS sequence FROM {events} WHERE tenant_id=? AND run_id=?",
                                (self.tenant, run_id)).fetchone()["sequence"]
        if sequence > 1000:
            raise Conflict("Analysis run history limit reached")
        document = {"sequence": sequence, "action": action, "actor": actor, "recorded_at": now(), **details}
        self.execute(connection, "INSERT INTO {events}(tenant_id,run_id,sequence,document) VALUES (?,?,?,?)",
                     (self.tenant, run_id, sequence, json.dumps(document)))

    def request(self, investigation_id, revision, actor, manifest):
        with self.transaction(write=True) as connection:
            snapshot = self.catalog._get(connection, investigation_id, revision)
            return self._request(connection, snapshot, actor, manifest)

    def _request(self, connection, snapshot, actor, manifest):
        if any(not scene.get("storage_checksum") for scene in snapshot["scenes"]):
            raise ValueError("Analysis requires checksum-pinned input rasters")
        specification = {"investigation_id": snapshot["investigation_id"], "investigation_revision": snapshot["revision"],
                         "manifest": manifest, "input_snapshot": snapshot}
        run_id = fingerprint(specification)
        existing = self.execute(connection, "SELECT run_id FROM {runs} WHERE tenant_id=? AND run_id=?", (self.tenant, run_id)).fetchone()
        if existing:
            return run_id
        if self.execute(connection, "SELECT count(*) AS count FROM {runs} WHERE tenant_id=?", (self.tenant,)).fetchone()["count"] >= 1000:
            raise Conflict("Release limit: 1000 analysis runs")
        self.execute(connection, """INSERT INTO {runs}(tenant_id,run_id,investigation_id,investigation_revision,state,
            attempts,available_at,document) VALUES (?,?,?,?,'queued',0,?,?)""",
            (self.tenant, run_id, snapshot["investigation_id"], snapshot["revision"], self.timestamp(connection),
             json.dumps({**specification, "created_by": actor, "created_at": now()})))
        self._event(connection, run_id, "requested", actor)
        return run_id

    def _receipt(self, connection, row):
        snapshot = self.catalog._get(connection, row["investigation_id"], row["investigation_revision"])
        return {"request_id": row["request_id"], "created_by": row["created_by"], "created_at": row["created_at"],
                "investigation": snapshot, "run_id": row["run_id"]}

    def refresh_receipt(self, investigation_id, request_id):
        with self.transaction() as connection:
            row = self.execute(connection, "SELECT * FROM {refresh_requests} WHERE tenant_id=? AND request_id=? AND investigation_id=?",
                               (self.tenant, str(request_id), investigation_id)).fetchone()
            if row is None:
                raise NotFound("Refresh-and-analysis request not found")
            return self._receipt(connection, row)

    def refresh_and_request(self, investigation_id, payload, actor, manifest_factory):
        content = payload.model_dump(mode="json", exclude={"request_id"})
        content["scene_ids"] = sorted(content["scene_ids"])
        digest = fingerprint({"investigation_id": investigation_id, "actor": actor, "payload": content})
        with self.transaction(write=True) as connection:
            existing = self.execute(connection, "SELECT * FROM {refresh_requests} WHERE tenant_id=? AND request_id=?",
                                    (self.tenant, str(payload.request_id))).fetchone()
            if existing is not None:
                if existing["request_digest"] != digest:
                    raise Conflict("Refresh request identifier already binds different content or actor")
                return self._receipt(connection, existing)
            if self.execute(connection, "SELECT count(*) AS count FROM {refresh_requests} WHERE tenant_id=?", (self.tenant,)).fetchone()["count"] >= 1000:
                raise Conflict("Release limit: 1000 refresh-and-analysis receipts")
            manifest = manifest_factory()
            snapshot = self.catalog.refresh_in_transaction(connection, investigation_id, payload, actor)
            run_id = self._request(connection, snapshot, actor, manifest)
            self._event(connection, run_id, "evidence_refresh_linked", actor, request_id=str(payload.request_id),
                        previous_revision=payload.expected_revision, preview_digest=payload.preview_digest)
            receipt = {"request_id": str(payload.request_id), "created_by": actor, "created_at": now(),
                       "investigation": snapshot, "run_id": run_id}
            self.execute(connection, """INSERT INTO {refresh_requests}(tenant_id,request_id,request_digest,investigation_id,
                investigation_revision,run_id,created_by,created_at) VALUES (?,?,?,?,?,?,?,?)""",
                (self.tenant, receipt["request_id"], digest, investigation_id, snapshot["revision"], run_id, actor, receipt["created_at"]))
            return receipt

    def _public(self, connection, row):
        document = json.loads(row["document"])
        latest = self.catalog._get(connection, row["investigation_id"])
        review_rows = self.execute(connection, "SELECT document FROM {reviews} WHERE tenant_id=? AND run_id=? ORDER BY revision DESC LIMIT 1",
                                   (self.tenant, row["run_id"])).fetchone()
        return {**document, "run_id": row["run_id"], "state": row["state"], "attempts": row["attempts"],
                "last_error": row["last_error"], "result": json.loads(row["result"]) if row["result"] else None,
                "result_digest": row["result_digest"], "source_revision_stale": latest["revision"] != row["investigation_revision"],
                "review": json.loads(review_rows["document"]) if review_rows else None}

    def get(self, run_id):
        with self.transaction() as connection:
            return self._public(connection, self._get(connection, run_id))

    def list(self, investigation_id, *, offset=0, limit=20):
        with self.transaction() as connection:
            self.catalog._get(connection, investigation_id)
            rows = self.execute(connection, """SELECT run_id,state,investigation_revision,document FROM {runs}
                WHERE tenant_id=? AND investigation_id=? ORDER BY available_at DESC,run_id LIMIT ? OFFSET ?""",
                (self.tenant, investigation_id, limit, offset))
            return [{"run_id": row["run_id"], "state": row["state"], "investigation_revision": row["investigation_revision"],
                     "created_at": json.loads(row["document"])["created_at"]} for row in rows]

    def claim(self, lease_seconds=60):
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 3600:
            raise ValueError("Invalid analysis lease duration")
        with self.transaction(write=True) as connection:
            timestamp = self.timestamp(connection)
            expired = self.execute(connection, """SELECT run_id FROM {runs} WHERE tenant_id=? AND state='running'
                AND lease_until<=? AND attempts>=3""", (self.tenant, timestamp))
            for row in list(expired):
                self.execute(connection, "UPDATE {runs} SET state='failed',lease_token=NULL,lease_until=NULL,last_error=? WHERE tenant_id=? AND run_id=?",
                             ("LeaseExpired", self.tenant, row["run_id"]))
                self._event(connection, row["run_id"], "failed", "worker", reason="maximum_expired_leases")
            row = self.execute(connection, """SELECT * FROM {runs} WHERE tenant_id=? AND attempts<3 AND
                ((state IN ('queued','retry') AND available_at<=?) OR (state='running' AND lease_until<=?))
                ORDER BY available_at,run_id LIMIT 1""", (self.tenant, timestamp, timestamp)).fetchone()
            if row is None:
                return None
            token = uuid4().hex
            self.execute(connection, "UPDATE {runs} SET state='running',attempts=attempts+1,lease_token=?,lease_until=? WHERE tenant_id=? AND run_id=?",
                         (token, timestamp + lease_seconds, self.tenant, row["run_id"]))
            self._event(connection, row["run_id"], "claimed", "worker", attempt=row["attempts"] + 1)
            return {"run_id": row["run_id"], "lease_token": token, **json.loads(row["document"])}

    def _owned(self, connection, claim):
        row = self._get(connection, claim["run_id"])
        if row["state"] != "running" or row["lease_token"] != claim["lease_token"] or row["lease_until"] <= self.timestamp(connection):
            raise Conflict("Analysis lease expired, cancelled or replaced")
        return row

    def renew(self, claim, lease_seconds=60):
        if not 1 <= lease_seconds <= 3600:
            raise ValueError("Lease must be between 1 and 3600 seconds")
        with self.transaction(write=True) as connection:
            self._owned(connection, claim)
            self.execute(connection, "UPDATE {runs} SET lease_until=? WHERE tenant_id=? AND run_id=?",
                         (self.timestamp(connection) + lease_seconds, self.tenant, claim["run_id"]))

    def complete(self, claim, result, metrics=None):
        encoded = json.dumps(result, allow_nan=False)
        if len(encoded.encode()) > 4 * 1024 * 1024:
            raise ValueError("Analysis result exceeds metadata budget")
        with self.transaction(write=True) as connection:
            self._owned(connection, claim)
            self._event(connection, claim["run_id"], "completed", "worker", result_digest=fingerprint(result), metrics=metrics)
            self._owned(connection, claim)
            updated = self.execute(connection, """UPDATE {runs} SET state='complete',result=?,result_digest=?,last_error=NULL,
                lease_token=NULL,lease_until=NULL WHERE tenant_id=? AND run_id=? AND lease_token=? AND lease_until>?""",
                (encoded, fingerprint(result), self.tenant, claim["run_id"], claim["lease_token"], self.timestamp(connection)))
            if updated.rowcount != 1:
                raise Conflict("Analysis lease lost before result publication")

    def fail(self, claim, error):
        with self.transaction(write=True) as connection:
            row = self._owned(connection, claim)
            state = "failed" if row["attempts"] >= 3 else "retry"
            self._event(connection, claim["run_id"], state, "worker", error_type=type(error).__name__)
            self.execute(connection, "UPDATE {runs} SET state=?,last_error=?,available_at=?,lease_token=NULL,lease_until=NULL WHERE tenant_id=? AND run_id=?",
                         (state, type(error).__name__, self.timestamp(connection) + min(300, 2 ** row["attempts"]), self.tenant, claim["run_id"]))

    def cancel(self, run_id, actor):
        with self.transaction(write=True) as connection:
            row = self._get(connection, run_id)
            if row["state"] not in {"queued", "retry", "running"}:
                raise Conflict("Only pending or running analysis can be cancelled")
            self.execute(connection, "UPDATE {runs} SET state='cancelled',lease_token=NULL,lease_until=NULL WHERE tenant_id=? AND run_id=?", (self.tenant, run_id))
            self._event(connection, run_id, "cancelled", actor)

    def retry(self, run_id, actor):
        with self.transaction(write=True) as connection:
            row = self._get(connection, run_id)
            if row["state"] not in {"failed", "cancelled"}:
                raise Conflict("Only failed or cancelled analysis can be retried")
            self.execute(connection, "UPDATE {runs} SET state='queued',attempts=0,available_at=?,last_error=NULL WHERE tenant_id=? AND run_id=?",
                         (self.timestamp(connection), self.tenant, run_id))
            self._event(connection, run_id, "manual_retry", actor)

    def review(self, run_id, payload, actor):
        with self.transaction(write=True) as connection:
            row = self._get(connection, run_id)
            if row["state"] != "complete" or row["result_digest"] != payload.result_digest:
                raise Conflict("Review requires the completed immutable result digest")
            latest = self.execute(connection, "SELECT coalesce(max(revision),0) AS revision FROM {reviews} WHERE tenant_id=? AND run_id=?",
                                  (self.tenant, run_id)).fetchone()["revision"]
            if latest != payload.expected_review_revision or latest >= 100:
                raise Conflict("Review changed or revision limit reached")
            review = {"revision": latest + 1, "actor": actor, "decision": payload.decision, "note": payload.note,
                      "result_digest": payload.result_digest, "created_at": now()}
            self.execute(connection, "INSERT INTO {reviews}(tenant_id,run_id,revision,document) VALUES (?,?,?,?)",
                         (self.tenant, run_id, latest + 1, json.dumps(review)))
            self._event(connection, run_id, "reviewed", actor, review_revision=latest + 1)
            return review

    def history(self, run_id):
        with self.transaction() as connection:
            self._get(connection, run_id)
            events = self.execute(connection, "SELECT document FROM {events} WHERE tenant_id=? AND run_id=? ORDER BY sequence", (self.tenant, run_id))
            event_documents = [json.loads(row["document"]) for row in events]
            reviews = self.execute(connection, "SELECT document FROM {reviews} WHERE tenant_id=? AND run_id=? ORDER BY revision", (self.tenant, run_id))
            return {"events": event_documents, "reviews": [json.loads(row["document"]) for row in reviews]}

    def stats(self):
        with self.transaction() as connection:
            rows = self.execute(connection, "SELECT state,count(*) AS count FROM {runs} WHERE tenant_id=? GROUP BY state", (self.tenant,))
            return {row["state"]: row["count"] for row in rows}

    def export(self, run_id, review_revision=None):
        with self.transaction() as connection:
            run = self._public(connection, self._get(connection, run_id))
            if run["state"] != "complete":
                raise Conflict("Only completed runs can be exported")
            if review_revision == 0:
                run["review"] = None
            elif review_revision is not None:
                row = self.execute(connection, "SELECT document FROM {reviews} WHERE tenant_id=? AND run_id=? AND revision=?",
                                   (self.tenant, run_id, review_revision)).fetchone()
                if row is None:
                    raise NotFound("Review revision not found")
                run["review"] = json.loads(row["document"])
            return {"format": "earthwatch-analysis-export-v1", "run": run,
                    "notice": "Immutable prepared-grid evidence and pinned review; not an operational change declaration."}