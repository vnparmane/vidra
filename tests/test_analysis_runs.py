from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
import json
import subprocess
import sys
from unittest.mock import patch
from uuid import uuid4

import pytest

from earthwatch.demo import scene_payload
from earthwatch.domain.errors import Conflict, IntegrityFailure
from earthwatch.domain.models import SceneInput, SiteInput
from earthwatch.repositories.analysis_runs import AnalysisRunRepository
from earthwatch.services.catalog.analysis_runs import AnalysisRequest, AnalysisReview
from earthwatch.services.catalog.catalog_contracts import EditInvestigationInput, SaveInvestigationInput
from earthwatch.services.analyst.processing import processor_manifest, process_snapshot
from earthwatch.storage.maintenance import MaintenanceService
from earthwatch.storage.analysis_artifacts import AnalysisArtifacts
from earthwatch.production.object_store import S3ObjectStore
from earthwatch.composition import Store


BASE = "/api/analyst"


def saved_series(store, count=5, mode="persistent"):
    site = store.create_site(SiteInput(name="Analysis fixture", bbox=[1, 1, 2, 2]))
    scenes = [store.ingest(SceneInput.model_validate(scene_payload(site, sequence, mode=mode, size=8)))["scene"] for sequence in range(count)]
    payload = SaveInvestigationInput(request_id=uuid4(), title="Pinned analysis", notes="Synthetic test only",
                                     scene_ids=[scene["scene_id"] for scene in scenes])
    return store.analyst_repository.save(payload, "author")


def request_run(store, saved):
    return store.analysis_runs.request(saved["investigation_id"], AnalysisRequest(investigation_revision=saved["revision"]), "author")


def review_payload(run, revision=0, decision="uncertain"):
    return AnalysisReview(result_digest=run["result_digest"], expected_review_revision=revision,
                          decision=decision, note="Synthetic acceptance test, not ground truth")


def test_analysis_complete_review_export_restart_and_restore(workspace):
    store = Store(str(Path(workspace) / "source"))
    saved = saved_series(store)
    run = request_run(store, saved)
    assert request_run(store, saved)["run_id"] == run["run_id"]
    assert store.analysis_runs.once()["state"] == "complete"
    assert store.analysis_runs.once()["state"] == "idle"
    repository = store.analysis_runs.repository
    completed = repository.get(run["run_id"])
    assert completed["result"]["outcome"] == "CHANGE_SUPPORTED"
    assert completed["result"]["confidence"] is None
    assert not completed["result"]["operational_event_publication"]
    assert store.analysis_runs.reproduce(run["run_id"])["matches"]
    assert completed["result"]["series"][0]["event_hypotheses"][0]["operational_status"] == "unreviewed_hypothesis"
    assert store.analysis_runs.preview(run["run_id"], 0, "built_up_signal").startswith(b"\x89PNG")
    review = repository.review(run["run_id"], review_payload(completed), "reviewer")
    assert review["actor"] == "reviewer"
    with pytest.raises(Conflict):
        repository.review(run["run_id"], review_payload(completed), "another")
    exported = repository.export(run["run_id"], 1)
    assert repository.export(run["run_id"], 0)["run"]["review"] is None
    store.analyst_repository.edit(saved["investigation_id"], EditInvestigationInput(expected_revision=1, title="New context", notes="changed"), "author")
    assert repository.get(run["run_id"])["source_revision_stale"]
    assert repository.get(run["run_id"])["result_digest"] == completed["result_digest"]
    reopened = Store(store.root)
    assert reopened.analysis_runs.repository.export(run["run_id"], 1)["run"]["review"] == exported["run"]["review"]
    backup = str(Path(workspace) / "backup")
    destination = str(Path(workspace) / "restore")
    reopened.maintenance.backup(backup)
    MaintenanceService.restore(backup, destination)
    restored = Store(destination)
    assert restored.analysis_runs.repository.get(run["run_id"])["result"] == completed["result"]
    assert restored.analysis_runs.preview(run["run_id"], 0, "vegetation_loss").startswith(b"\x89PNG")
    assert restored.maintenance.reconcile()["healthy"]
    assert [item["action"] for item in repository.history(run["run_id"])["events"]] == ["requested", "claimed", "completed", "reviewed"]


def test_lease_replacement_cancel_and_fenced_publication(workspace):
    store = Store(workspace)
    run = request_run(store, saved_series(store, 1))
    clock = [100.0]
    repository = AnalysisRunRepository(store.analyst_repository, clock=lambda: clock[0])
    with store.database.connect(write=True) as connection:
        connection.execute("UPDATE analysis_runs SET available_at=0")
    old = repository.claim(lease_seconds=1)
    clock[0] = 102
    replacement = repository.claim()
    with pytest.raises(Conflict):
        repository.complete(old, {"outcome": "UNCERTAIN"})
    with pytest.raises(Conflict):
        repository.renew(old)
    repository.cancel(run["run_id"], "analyst")
    with pytest.raises(Conflict):
        repository.complete(replacement, {})
    assert not any(item["action"] == "completed" for item in repository.history(run["run_id"])["events"])
    repository.retry(run["run_id"], "operator")
    assert repository.get(run["run_id"])["state"] == "queued"


def test_manifest_mismatch_and_corrupt_inputs_do_not_publish(workspace):
    store = Store(workspace)
    saved = saved_series(store, 1)
    run = request_run(store, saved)
    with patch("earthwatch.services.catalog.analysis_runs.processor_manifest", return_value={}):
        result = store.analysis_runs.once()
    assert result["state"] == "retry" and result["error_type"] == "ValueError"
    repository = store.analysis_runs.repository
    assert repository.get(run["run_id"])["result"] is None
    store.storage.path(saved["scenes"][0]["storage_uri"]).write_bytes(b"corrupt")
    with store.database.connect(write=True) as connection:
        connection.execute("UPDATE analysis_runs SET available_at=0")
    assert store.analysis_runs.once()["error_type"] == "IntegrityFailure"
    assert repository.get(run["run_id"])["result"] is None


def test_concurrent_request_and_review_are_serialized(workspace):
    store = Store(workspace)
    saved = saved_series(store, 1)
    with ThreadPoolExecutor(max_workers=4) as pool:
        runs = list(pool.map(lambda _: request_run(store, saved), range(4)))
    assert len({run["run_id"] for run in runs}) == 1
    assert store.analysis_runs.once()["state"] == "complete"
    run = store.analysis_runs.repository.get(runs[0]["run_id"])
    assert run["result"]["outcome"] == "UNCERTAIN"

    def review(actor):
        try:
            return store.analysis_runs.repository.review(run["run_id"], review_payload(run), actor)
        except Conflict:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(review, ["first", "second"]))
    assert sum(value is not None for value in outcomes) == 1


def test_quality_and_incompatible_sensor_series_abstain(workspace):
    store = Store(workspace)
    saved = saved_series(store, 3)
    split = deepcopy(saved)
    split["scenes"][-1]["sensor"] = "incompatible-sensor"
    result = process_snapshot(split, store.storage, store.analysis_runs.artifacts, lambda: None)
    assert result["outcome"] == "UNCERTAIN" and len(result["series"]) == 2
    duplicate = deepcopy(saved)
    duplicate["scenes"][1]["acquired_at"] = duplicate["scenes"][0]["acquired_at"]
    with pytest.raises(ValueError, match="independent acquisition days"):
        process_snapshot(duplicate, store.storage, store.analysis_runs.artifacts, lambda: None)


def test_artifact_integrity_is_part_of_recovery_health(workspace):
    store = Store(workspace)
    run = request_run(store, saved_series(store, 3))
    assert store.analysis_runs.once()["state"] == "complete"
    artifact = store.analysis_runs.repository.get(run["run_id"])["result"]["artifacts"][0]
    store.analysis_runs.artifacts.path(artifact["storage_uri"]).write_bytes(b"broken")
    assert not store.maintenance.reconcile()["healthy"]
    with pytest.raises(IntegrityFailure):
        store.analysis_runs.preview(run["run_id"], 0, "valid_mask")


def test_catalog_analysis_api_contracts(client):
    store = client.app.state.store
    saved = saved_series(store, 1)
    path = BASE + "/investigations/" + saved["investigation_id"] + "/analysis-runs"
    assert client.post(path, json={"investigation_revision": 0}).status_code == 422
    response = client.post(path, json={"investigation_revision": 1})
    assert response.status_code == 202, response.text
    run_path = BASE + "/analysis-runs/" + response.json()["run_id"]
    assert client.get(path).status_code == 200
    assert client.get(run_path + "/export").status_code == 409
    assert store.analysis_runs.once()["state"] == "complete"
    completed = client.get(run_path).json()
    assert client.post(run_path + "/reviews", json=review_payload(completed).model_dump()).status_code == 201
    assert client.get(run_path + "/export?review_revision=1").status_code == 200
    assert client.get(run_path + "/history").json()["reviews"][0]["revision"] == 1
    assert client.get(run_path + "/artifacts/99").status_code == 404
    assert client.get(BASE + "/catalog/processing").json()["analysis_runs"]["complete"] == 1
    assert client.get(BASE + "/catalog/sites/" + saved["scenes"][0]["site_id"] + "/series").json()["items"]


def test_no_change_and_unusable_are_distinct(workspace):
    store = Store(workspace)
    site = store.create_site(SiteInput(name="Unchanged fixture", bbox=[1, 1, 2, 2]))
    scenes = []
    for sequence in range(3):
        payload = scene_payload(site, sequence, size=8)
        payload["bands"] = scene_payload(site, 0, size=8)["bands"]
        scenes.append(store.ingest(SceneInput.model_validate(payload))["scene"])
    snapshot = {"scenes": scenes}
    result = process_snapshot(snapshot, store.storage, store.analysis_runs.artifacts, lambda: None)
    assert result["outcome"] == "NO_CHANGE_DETECTED"
    original = store.storage.read

    def masked(uri, checksum):
        arrays = original(uri, checksum)
        arrays["valid_mask"][:] = False
        return arrays

    with patch.object(store.storage, "read", side_effect=masked):
        result = process_snapshot(snapshot, store.storage, store.analysis_runs.artifacts, lambda: None)
    assert result["outcome"] == "UNCERTAIN" and not result["artifacts"]


def test_restore_requeues_exhausted_active_lease_with_history(workspace):
    store = Store(str(Path(workspace) / "source"))
    run = request_run(store, saved_series(store, 1))
    store.analysis_runs.repository.claim()
    with store.database.connect(write=True) as connection:
        connection.execute("UPDATE analysis_runs SET attempts=3")
    backup = str(Path(workspace) / "backup")
    destination = str(Path(workspace) / "restored")
    store.maintenance.backup(backup)
    MaintenanceService.restore(backup, destination)
    restored = Store(destination)
    assert restored.analysis_runs.once()["state"] == "complete"
    assert "restore_requeued" in [item["action"] for item in restored.analysis_runs.repository.history(run["run_id"])["events"]]


def test_worker_cli_and_reproduction_report(workspace):
    store = Store(workspace)
    run = request_run(store, saved_series(store, 3))
    command = [sys.executable, "-m", "earthwatch.production", "--data", workspace]
    worker = subprocess.run(command + ["analysis-once"], capture_output=True, text=True, timeout=30)
    assert worker.returncode == 0, worker.stderr
    assert json.loads(worker.stdout)["state"] == "complete"
    replay = subprocess.run(command + ["analysis-reproduce", "--run-id", run["run_id"]], capture_output=True, text=True, timeout=30)
    assert replay.returncode == 0, replay.stderr
    report = json.loads(replay.stdout)
    assert report["matches"] and not report["scientific_accuracy_measured"]
    assert report["elapsed_seconds"] >= 0


def test_s3_mask_artifacts_verify_bytes_and_tenant_prefix(workspace):
    from tests.test_catalog_production import MemoryObjects
    store = Store(workspace)
    run = request_run(store, saved_series(store, 3))
    store.analysis_runs.once()
    reference = store.analysis_runs.repository.get(run["run_id"])["result"]["artifacts"][0]
    masks = store.analysis_runs.artifacts.read(reference)
    client = MemoryObjects()
    remote = AnalysisArtifacts(objects=S3ObjectStore("test-bucket", "alpha", client=client))
    asset = remote.put(masks)
    assert remote.read(asset)["valid_mask"].shape == (8, 8)
    other = AnalysisArtifacts(objects=S3ObjectStore("test-bucket", "beta", client=client))
    with pytest.raises(IntegrityFailure):
        other.read(asset)
    assert len(client.data) == 1


def test_unavailable_analysis_does_not_fall_back_to_fixtures(client):
    client.app.state.store.analyst_catalog.analysis = None
    assert client.get(BASE + "/analysis-runs/missing").status_code == 503
    assert client.get(BASE + "/catalog/workspace").json()["capabilities"]["snapshot_analysis"] == "unavailable"