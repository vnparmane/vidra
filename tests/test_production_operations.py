import hashlib
import hmac
import json
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from earthwatch.api.app import create_app
from earthwatch.demo import seed_demo
from earthwatch.production.delivery import WebhookOutbox
from earthwatch.production.operations import DistributedWorker, ResourceBudget, preflight, retention_plan
from earthwatch.production.tenancy import IdentityRegistry, TenantManager
from earthwatch.composition import Store


def authorization(token):
    return {"Authorization": "Bearer " + token}


def test_identity_hashing_revocation_expiration_and_last_admin(workspace):
    clock = [1000.0]
    registry = IdentityRegistry(workspace, clock=lambda: clock[0])
    admin = registry.provision("alpha", "Owner")
    analyst = registry.issue("alpha", "Reviewer", "analyst", actor="Owner", ttl_days=1)
    assert registry.authenticate(analyst["token"]).role == "analyst"
    with registry.connect() as connection:
        assert admin["token"] not in str([dict(row) for row in connection.execute("SELECT * FROM access_keys")])
    assert "digest" not in str(registry.list_keys("alpha"))
    with pytest.raises(ValueError, match="last active"):
        registry.revoke("alpha", admin["key_id"], actor="Owner")
    replacement = registry.issue("alpha", "Backup", "admin", actor="Owner")
    registry.revoke("alpha", admin["key_id"], actor="Backup")
    assert registry.authenticate(admin["token"]) is None
    clock[0] += 86401
    assert registry.authenticate(analyst["token"]) is None
    registry.set_enabled("alpha", False)
    assert registry.authenticate(replacement["token"]) is None


def test_tenant_end_to_end_isolation_roles_key_lifecycle_and_restart(workspace):
    root = Path(workspace)
    manager = TenantManager(root / "runtime", watch=False)
    first = manager.identities.provision("alpha", "Owner A")
    second = manager.identities.provision("beta", "Owner B")
    from earthwatch.config import Settings
    with TestClient(create_app(settings=Settings(data_dir=str(root / "system"), watch=False, enable_demo_routes=True), tenancy=manager)) as client:
        assert client.get("/api/capabilities").json()["auth_required"]
        assert client.get("/api/sites").status_code == 401
        assert client.post("/api/demo", headers=authorization(first["token"])).status_code == 200
        sites = client.get("/api/sites", headers=authorization(first["token"])).json()
        assert sites
        assert client.get("/api/sites", headers=authorization(second["token"])).json() == []
        site_id = sites[0]["site_id"]
        assert client.get(f"/api/sites/{site_id}/scenes", headers=authorization(second["token"])).status_code == 404
        event = client.get("/api/events", headers=authorization(first["token"])).json()["events"][0]
        for suffix in ("", "/export", "/history", "/graph"):
            assert client.get(f"/api/events/{event['event_id']}{suffix}", headers=authorization(second["token"])).status_code == 404
        key = client.post("/api/access/keys", headers=authorization(first["token"]), json={"name": "Read only", "role": "viewer"}).json()
        assert client.get("/api/access/keys", headers=authorization(key["token"])).status_code == 403
        assert client.post("/api/demo", headers=authorization(key["token"])).status_code == 403
        assert client.get("/api/health", headers=authorization(key["token"])).json()["actor"] == "Read only"
        assert client.post(f"/api/access/keys/{key['key_id']}/revoke", headers=authorization(second["token"])).status_code == 422
        assert client.post(f"/api/access/keys/{key['key_id']}/revoke", headers=authorization(first["token"])).status_code == 200
        assert client.get("/api/sites", headers=authorization(key["token"])).status_code == 401
        assert "earthwatch_catalog_scenes" in client.get("/api/metrics", headers=authorization(first["token"])).text
    restarted = TenantManager(root / "runtime", watch=False)
    with TestClient(create_app(root / "system", watch=False, tenancy=restarted)) as client:
        assert client.get("/api/health", headers=authorization(first["token"])).json()["counts"]["scenes"] == 18
        assert client.get("/api/health", headers=authorization(second["token"])).json()["counts"]["scenes"] == 0


def test_durable_rate_and_work_budgets(workspace):
    registry = IdentityRegistry(Path(workspace) / "identity", clock=lambda: 120.0)
    assert registry.consume_request("tenant", 1)
    assert not registry.consume_request("tenant", 1)
    budget = ResourceBudget(Path(workspace) / "budget", daily_units=10, clock=lambda: 120.0)
    assert budget.reserve("tenant", "scene", 8)["remaining"] == 2
    assert budget.reserve("tenant", "scene", 8)["duplicate"]
    with pytest.raises(ValueError, match="exceeded"):
        budget.reserve("tenant", "another", 3)
    with pytest.raises(ValueError, match="changed"):
        budget.reserve("tenant", "scene", 7)
    assert budget.reserve("other", "scene", 8)["remaining"] == 2


def test_outbox_deduplicates_signs_retries_and_restarts(workspace):
    clock = [1000.0]
    requests = []
    secret = "test-signing-secret" * 3

    def respond(request):
        requests.append(request)
        stamp = request.headers["X-Earthwatch-Timestamp"]
        expected = hmac.new(secret.encode(), stamp.encode() + b"." + request.content, hashlib.sha256).hexdigest()
        assert request.headers["X-Earthwatch-Signature"] == "sha256=" + expected
        return httpx.Response(503 if len(requests) == 1 else 204)

    transport = httpx.MockTransport(respond)
    outbox = WebhookOutbox(workspace, "tenant", "https://receiver.example/events", secret, transport=transport, clock=lambda: clock[0])
    event = {"event_id": "event", "revision": "version", "status": "confirmed"}
    delivery_id = outbox.enqueue(event)
    assert outbox.enqueue(event) == delivery_id
    assert outbox.deliver_one()["status"] == "queued"
    assert outbox.deliver_one() is None
    clock[0] += 3
    restarted = WebhookOutbox(workspace, "tenant", "https://receiver.example/events", secret, transport=transport, clock=lambda: clock[0])
    assert restarted.deliver_one()["status"] == "delivered"
    assert restarted.deliver_one() is None
    assert requests[0].headers["Idempotency-Key"] == requests[1].headers["Idempotency-Key"]
    assert len(outbox.status()) == 1


@pytest.mark.parametrize("code", [301, 400, 401, 403, 404])
def test_webhooks_do_not_follow_redirects_or_retry_permanent_failures(workspace, code):
    outbox = WebhookOutbox(workspace, "tenant", "https://receiver.example/events", "s" * 40,
                           transport=httpx.MockTransport(lambda request: httpx.Response(code, headers={"Location": "https://private.example"})))
    outbox.enqueue({"event_id": "event", "revision": "version", "status": "withdrawn"})
    assert outbox.deliver_one()["status"] == "failed"
    assert outbox.deliver_one() is None


def test_webhook_sync_replays_durable_alerts_not_only_latest_events(workspace):
    store = Store(Path(workspace) / "catalog")
    seed_demo(store)
    outbox = WebhookOutbox(Path(workspace) / "delivery", "tenant", "https://receiver.example/events", "s" * 40)
    with store.database.connect() as connection:
        count = connection.execute("SELECT count(*) FROM alerts").fetchone()[0]
    assert outbox.sync(store) == count
    assert outbox.sync(store) == 0
    assert len(outbox.status()) == count


def test_retention_only_lists_old_unreferenced_rasters(workspace):
    store = Store(workspace)
    seed_demo(store)
    orphan = Path(workspace) / "rasters" / ("a" * 64 + ".npz")
    orphan.write_bytes(b"unreferenced")
    os.utime(orphan, (0, 0))
    report = retention_plan(store, timestamp=100 * 86400)
    assert report["dry_run"] is True
    assert report["candidates"] == [{"uri": "rasters/" + orphan.name, "bytes": len(b"unreferenced"), "age_days": 100.0}]
    assert orphan.exists()


def test_distributed_worker_rejects_unregistered_task_kind():
    class Queue:
        def claim(self, tenant):
            return {"task_id": "task", "lease_token": "lease", "payload": {"kind": "shell", "document": "rm files"}}

        def finish(self, tenant, task, token, error=None):
            self.error = error

    queue = Queue()
    report = DistributedWorker(queue, "tenant", {}).once()
    assert report["completed"] is False
    assert queue.error == "ValueError"


def test_preflight_does_not_claim_services_or_production_acceptance():
    result = preflight()
    assert result["dependencies"]["numpy"]
    assert result["production_accepted"] is False
    assert result["live_services_verified"] is False


def test_production_cli_preflight_and_provision(workspace):
    command = [sys.executable, "-m", "earthwatch.production", "--data", workspace]
    result = subprocess.run(command + ["preflight"], capture_output=True, text=True, check=True)
    assert json.loads(result.stdout)["production_accepted"] is False
    result = subprocess.run(command + ["provision", "--tenant", "cli-tenant", "--name", "Operator"], capture_output=True, text=True, check=True)
    token = json.loads(result.stdout)["token"]
    assert IdentityRegistry(Path(workspace) / "control").authenticate(token).tenant == "cli-tenant"


def test_tenant_workers_start_and_stop_with_lifespan(workspace):
    import time
    manager = TenantManager(Path(workspace) / "runtime", watch=True, poll_seconds=.05)
    manager.identities.provision("alpha", "Owner")
    with TestClient(create_app(Path(workspace) / "system", watch=False, tenancy=manager)):
        store, worker = manager.runtime("alpha")
        deadline = time.monotonic() + 5
        while not worker.status()["last_success"] and time.monotonic() < deadline:
            time.sleep(.02)
        assert worker.status()["running"]
        assert worker.status()["last_success"]
    assert not worker.status()["running"]


def test_expired_delivery_lease_cannot_acknowledge(workspace):
    clock = [1000.0]

    def slow_response(request):
        clock[0] += 61
        return httpx.Response(204)

    outbox = WebhookOutbox(workspace, "tenant", "https://receiver.example/events", "s" * 40,
                           transport=httpx.MockTransport(slow_response), clock=lambda: clock[0])
    outbox.enqueue({"event_id": "event", "revision": "revision", "status": "confirmed"})
    with pytest.raises(RuntimeError, match="lease expired"):
        outbox.deliver_one(lease_seconds=60)
    assert outbox.status()[0]["status"] == "running"


def test_model_registry_rejects_symlink_directory(workspace):
    from earthwatch.production.learning import ModelRegistry
    root = Path(workspace)
    (root / "elsewhere").mkdir()
    try:
        (root / "models").symlink_to("elsewhere", target_is_directory=True)
    except (OSError, NotImplementedError) as error:
        # Creating symlinks needs Developer Mode or elevation on Windows.
        pytest.skip(f"Symlinks are unavailable on this platform: {error}")
    with pytest.raises(ValueError, match="Symlink"):
        ModelRegistry(root)


def test_failed_tenant_startup_still_closes_started_workers(workspace):
    class Manager:
        closed = False

        def start(self):
            raise RuntimeError("A tenant catalog could not open")

        def close(self):
            self.closed = True

    manager = Manager()
    with pytest.raises(RuntimeError, match="could not open"):
        with TestClient(create_app(workspace, watch=False, tenancy=manager)):
            pass
    assert manager.closed