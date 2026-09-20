import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest

from earthwatch.domain.errors import BackendUnavailable, Conflict
from earthwatch.repositories.analysis_runs import AnalysisRunRepository
from earthwatch.production.analyst_catalog import PostgisAnalystRepository
from earthwatch.services.catalog.catalog_contracts import EditInvestigationInput, RefreshAnalysisInput
from earthwatch.services.analyst.processing import processor_manifest
from earthwatch.storage.maintenance import MaintenanceService
from earthwatch.composition import Store
from tests.test_analysis_runs import saved_series
from tests.test_catalog_production import ScriptedConnection
from tests.test_evidence_refresh import arrive


def prepare(store):
    saved = saved_series(store, 2)
    arrive(store, saved, 2)
    preview = store.analyst_repository.preview_refresh(saved["investigation_id"])
    payload = RefreshAnalysisInput(request_id=uuid4(), expected_revision=preview["revision"], preview_digest=preview["preview_digest"],
                                   scene_ids=[item["scene"]["scene_id"] for item in preview["candidates"]], note="Analyze selected new evidence")
    return saved, payload


def test_combined_action_pins_job_and_replays_after_completion_and_source_edit(workspace):
    store = Store(workspace)
    saved, payload = prepare(store)
    service = store.analyst_catalog
    receipt = service.refresh_and_analyze(saved["investigation_id"], payload, "analyst")
    assert receipt.investigation.revision == 2 and len(receipt.investigation.observations) == 3
    run = store.analysis_runs.repository.get(receipt.run_id)
    assert run["state"] == "queued" and run["investigation_revision"] == 2
    assert run["input_snapshot"] == store.analyst_repository.get(saved["investigation_id"], 2)
    assert service.refresh_and_analyze(saved["investigation_id"], payload, "analyst") == receipt
    assert store.analysis_runs.once()["state"] == "complete"
    service.edit(saved["investigation_id"], EditInvestigationInput(expected_revision=2, title="New title"), "editor")
    with patch("earthwatch.services.catalog.catalog.processor_manifest", side_effect=RuntimeError("New processor unavailable")):
        assert service.refresh_and_analyze(saved["investigation_id"], payload, "analyst") == receipt
    reopened = Store(workspace)
    assert reopened.analyst_catalog.refresh_receipt(saved["investigation_id"], payload.request_id) == receipt
    assert reopened.analysis_runs.repository.get(receipt.run_id)["source_revision_stale"]
    assert len(reopened.analyst_repository.history(saved["investigation_id"])) == 3
    assert reopened.analysis_runs.repository.stats() == {"complete": 1}
    events = reopened.analysis_runs.repository.history(receipt.run_id)["events"]
    assert [event["action"] for event in events].count("evidence_refresh_linked") == 1
    assert next(event for event in events if event["action"] == "evidence_refresh_linked")["request_id"] == str(payload.request_id)


@pytest.mark.parametrize("changed", ["actor", "note", "investigation"])
def test_receipt_identifier_rejects_changed_content_or_actor(workspace, changed):
    store = Store(workspace)
    saved, payload = prepare(store)
    store.analyst_catalog.refresh_and_analyze(saved["investigation_id"], payload, "analyst")
    supplied = payload.model_copy(update={"note": "Different intent"}) if changed == "note" else payload
    with pytest.raises(Conflict, match="different content or actor"):
        store.analyst_catalog.refresh_and_analyze("another" if changed == "investigation" else saved["investigation_id"],
                                                supplied, "another" if changed == "actor" else "analyst")
    assert store.analyst_repository.get(saved["investigation_id"])["revision"] == 2


@pytest.mark.parametrize("stage", ["queue_insert", "linked_history", "receipt_insert"])
def test_every_late_failure_rolls_back_refresh_and_run(workspace, stage):
    store = Store(workspace)
    saved, payload = prepare(store)
    repository = store.analysis_runs.repository
    original = repository.execute

    def fail(connection, sql, values=()):
        if ((stage == "queue_insert" and "INSERT INTO {runs}" in sql)
                or (stage == "linked_history" and "INSERT INTO {events}" in sql and "evidence_refresh_linked" in str(values))
                or (stage == "receipt_insert" and "INSERT INTO {refresh_requests}" in sql)):
            raise RuntimeError("Injected transaction failure")
        return original(connection, sql, values)

    with patch.object(repository, "execute", side_effect=fail):
        with pytest.raises(RuntimeError):
            store.analyst_catalog.refresh_and_analyze(saved["investigation_id"], payload, "analyst")
    assert store.analyst_repository.get(saved["investigation_id"]) == saved
    assert len(store.analyst_repository.history(saved["investigation_id"])) == 1
    assert repository.stats() == {}
    with store.database.connect() as connection:
        assert connection.execute("SELECT count(*) FROM analysis_refresh_requests").fetchone()[0] == 0
        assert connection.execute("SELECT count(*) FROM analysis_run_events").fetchone()[0] == 0
    assert store.analyst_catalog.refresh_and_analyze(saved["investigation_id"], payload, "analyst").investigation.revision == 2


def test_concurrent_duplicate_requests_create_one_revision_and_run(workspace):
    store = Store(workspace)
    saved, payload = prepare(store)

    def submit(sequence):
        return Store(workspace).analyst_catalog.refresh_and_analyze(saved["investigation_id"], payload, "analyst")

    with ThreadPoolExecutor(max_workers=4) as pool:
        receipts = list(pool.map(submit, range(4)))
    assert all(receipt == receipts[0] for receipt in receipts)
    assert store.analysis_runs.repository.stats() == {"queued": 1}
    assert len(store.analyst_repository.history(saved["investigation_id"])) == 2


@pytest.mark.parametrize("quota", ["{runs}", "{refresh_requests}"])
def test_quota_rejection_preserves_the_original_investigation(workspace, quota):
    store = Store(workspace)
    saved, payload = prepare(store)
    repository = store.analysis_runs.repository
    original = repository.execute

    def limit(connection, sql, values=()):
        if "SELECT count(*) AS count FROM " + quota in sql:
            return SimpleNamespace(fetchone=lambda: {"count": 1000})
        return original(connection, sql, values)

    with patch.object(repository, "execute", side_effect=limit):
        with pytest.raises(Conflict, match="Release limit"):
            store.analyst_catalog.refresh_and_analyze(saved["investigation_id"], payload, "analyst")
    assert store.analyst_repository.get(saved["investigation_id"]) == saved
    assert repository.stats() == {}


def test_idempotency_treats_selected_ids_as_an_unordered_set(workspace):
    store = Store(workspace)
    saved, initial = prepare(store)
    arrive(store, saved, 3)
    preview = store.analyst_repository.preview_refresh(saved["investigation_id"])
    payload = RefreshAnalysisInput(**{**initial.model_dump(), "preview_digest": preview["preview_digest"],
                                      "scene_ids": [item["scene"]["scene_id"] for item in preview["candidates"]]})
    receipt = store.analyst_catalog.refresh_and_analyze(saved["investigation_id"], payload, "analyst")
    reordered = payload.model_copy(update={"scene_ids": list(reversed(payload.scene_ids))})
    assert store.analyst_catalog.refresh_and_analyze(saved["investigation_id"], reordered, "analyst") == receipt


def test_stale_preview_and_unavailable_processor_do_not_change_evidence(workspace):
    store = Store(workspace)
    saved, payload = prepare(store)
    with patch("earthwatch.services.catalog.catalog.processor_manifest", side_effect=RuntimeError("No processor")):
        with pytest.raises(RuntimeError):
            store.analyst_catalog.refresh_and_analyze(saved["investigation_id"], payload, "analyst")
    arrive(store, saved, 3)
    with pytest.raises(Conflict, match="candidates changed"):
        store.analyst_catalog.refresh_and_analyze(saved["investigation_id"], payload, "analyst")
    assert store.analyst_repository.get(saved["investigation_id"]) == saved
    assert store.analysis_runs.repository.stats() == {}


def test_receipt_survives_backup_restore_and_running_job_requeue(workspace):
    source = Path(workspace) / "source"
    store = Store(source)
    saved, payload = prepare(store)
    receipt = store.analyst_catalog.refresh_and_analyze(saved["investigation_id"], payload, "analyst")
    store.analysis_runs.repository.claim()
    backup, restored_path = Path(workspace) / "backup", Path(workspace) / "restored"
    store.maintenance.backup(backup)
    MaintenanceService.restore(backup, restored_path)
    restored = Store(restored_path)
    assert restored.analyst_catalog.refresh_and_analyze(saved["investigation_id"], payload, "analyst") == receipt
    assert restored.analysis_runs.once()["state"] == "complete"
    assert restored.analysis_runs.once()["state"] == "idle"


def test_version_four_migration_preserves_investigation_and_run(workspace):
    store = Store(workspace)
    saved = saved_series(store, 1)
    run_id = store.analysis_runs.repository.request(saved["investigation_id"], 1, "analyst", processor_manifest())
    with closing(sqlite3.connect(store.database.path)) as connection:
        connection.execute("DROP TABLE analysis_refresh_requests")
        connection.execute("PRAGMA user_version=4")
        connection.commit()
    reopened = Store(workspace)
    assert reopened.analyst_repository.get(saved["investigation_id"]) == saved
    assert reopened.analysis_runs.repository.get(run_id)["state"] == "queued"
    with reopened.database.connect() as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 5


def test_combined_api_contract_receipt_recovery_and_unavailable_backend(client):
    store = client.app.state.store
    saved, payload = prepare(store)
    path = "/api/analyst/investigations/" + saved["investigation_id"] + "/evidence-refresh-analysis"
    body = payload.model_dump(mode="json")
    for changes in ({"actor": "forged"}, {"request_id": "invalid"}, {"scene_ids": []}):
        assert client.post(path, json={**body, **changes}).status_code == 422
    response = client.post(path, json=body)
    assert response.status_code == 202, response.text
    receipt = response.json()
    assert receipt["created_by"] == "Local analyst" and "state" not in receipt
    assert client.get(receipt["receipt_path"]).json() == receipt
    assert client.post(path, json=body).json() == receipt
    assert client.get(receipt["run_path"]).json()["state"] == "queued"
    assert client.get(receipt["receipt_path"].replace(saved["investigation_id"], "foreign")).status_code == 404
    store.analyst_catalog.analysis = None
    assert client.post(path, json=body).status_code == 503


def test_mismatched_catalog_and_run_transaction_fails_closed(workspace):
    store = Store(Path(workspace) / "first")
    other = Store(Path(workspace) / "other")
    saved, payload = prepare(store)
    store.analyst_catalog.analysis = other.analysis_runs
    with pytest.raises(BackendUnavailable, match="share a repository transaction"):
        store.analyst_catalog.refresh_and_analyze(saved["investigation_id"], payload, "analyst")
    assert store.analyst_repository.get(saved["investigation_id"]) == saved


def test_postgis_receipt_failure_rolls_back_entire_transaction(workspace):
    store = Store(workspace)
    saved, payload = prepare(store)
    scenes = store.analyst_repository._refresh_scenes
    with store.database.connect() as local:
        candidates = scenes(local, saved)
    connection = ScriptedConnection([
        ("SELECT * FROM ew_catalog_analysis_refresh_requests", []),
        ("count(*) AS count FROM ew_catalog_analysis_refresh_requests", [{"count": 0}]),
        ("SELECT document FROM ew_catalog_investigations", [{"document": saved}]),
        ("SELECT document FROM ew_catalog_observations", [{"document": scene} for scene in candidates]),
        ("INSERT INTO ew_catalog_memberships", []),
        ("UPDATE ew_catalog_investigations", []),
        ("INSERT INTO ew_catalog_versions", []), ("INSERT INTO ew_catalog_outbox", []),
        ("SELECT run_id FROM ew_catalog_analysis_runs", []),
        ("count(*) AS count FROM ew_catalog_analysis_runs", [{"count": 0}]),
        ("EXTRACT(EPOCH FROM clock_timestamp())", [{"timestamp": 100.0}]),
        ("INSERT INTO ew_catalog_analysis_runs", []),
        ("coalesce(max(sequence),0)+1", [{"sequence": 1}]), ("INSERT INTO ew_catalog_analysis_run_events", []),
        ("coalesce(max(sequence),0)+1", [{"sequence": 2}]), ("INSERT INTO ew_catalog_analysis_run_events", []),
        ("INSERT INTO ew_catalog_analysis_refresh_requests", RuntimeError("receipt failed")),
    ])
    catalog = PostgisAnalystRepository(SimpleNamespace(connect=lambda: connection), "alpha")
    repository = AnalysisRunRepository(catalog, postgres=True)
    with pytest.raises(BackendUnavailable):
        repository.refresh_and_request(saved["investigation_id"], payload, "analyst", processor_manifest)
    assert connection.rolled_back and not connection.committed
    inserts = [(sql, values) for sql, values in connection.calls if sql.startswith("INSERT INTO") and "ew_catalog_scopes" not in sql]
    assert all(values[0] == "alpha" for sql, values in inserts)