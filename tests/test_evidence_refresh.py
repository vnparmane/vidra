from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest

from earthwatch.demo import scene_payload
from earthwatch.domain.errors import BackendUnavailable, Conflict
from earthwatch.domain.evidence_refresh import apply_refresh, preview_refresh
from earthwatch.domain.models import SceneInput, SiteInput
from earthwatch.production.analyst_catalog import PostgisAnalystRepository
from earthwatch.services.catalog.catalog_contracts import EditInvestigationInput, RefreshEvidenceInput, SaveInvestigationInput
from earthwatch.composition import Store
from tests.test_analysis_runs import request_run, review_payload, saved_series
from tests.test_catalog_production import ScriptedConnection


def arrive(store, saved, sequence):
    site = store.site(saved["scenes"][0]["site_id"])
    return store.ingest(SceneInput.model_validate(scene_payload(site, sequence, size=8)))["scene"]


def accept_payload(preview, scene_ids=None):
    return RefreshEvidenceInput(expected_revision=preview["revision"], preview_digest=preview["preview_digest"],
                                scene_ids=scene_ids or [item["scene"]["scene_id"] for item in preview["candidates"]], note="Include newly available evidence")


def test_refresh_preserves_old_evidence_runs_and_reviews(workspace):
    store = Store(workspace)
    saved = saved_series(store, 1)
    run = request_run(store, saved)
    store.analysis_runs.once()
    completed = store.analysis_runs.repository.get(run["run_id"])
    store.analysis_runs.repository.review(run["run_id"], review_payload(completed), "reviewer")
    added = arrive(store, saved, 1)
    assert not store.analysis_runs.repository.get(run["run_id"])["source_revision_stale"]
    preview = store.analyst_repository.preview_refresh(saved["investigation_id"])
    assert preview["candidates"][0]["reason"] == "later_acquisition"
    updated = store.analyst_repository.refresh(saved["investigation_id"], accept_payload(preview), "author")
    assert updated["revision"] == 2 and len(updated["scenes"]) == 2
    assert updated["evidence_update"]["added_scene_ids"] == [added["scene_id"]]
    assert store.analyst_repository.get(saved["investigation_id"], 1) == saved
    stale = store.analysis_runs.repository.get(run["run_id"])
    assert stale["source_revision_stale"] and stale["review"]["revision"] == 1
    assert stale["result_digest"] == completed["result_digest"]
    assert store.analysis_runs.repository.stats() == {"complete": 1}
    new_run = request_run(store, updated)
    assert new_run["run_id"] != run["run_id"]
    reopened = Store(workspace)
    assert reopened.analyst_repository.get(saved["investigation_id"]) == updated
    assert reopened.analyst_catalog.export(saved["investigation_id"], 1)["investigation"].evidence_update is None


def test_backfill_records_changed_metadata_baseline(workspace):
    store = Store(workspace)
    site = store.create_site(SiteInput(name="Backfill", bbox=[1, 1, 2, 2]))
    scenes = [store.ingest(SceneInput.model_validate(scene_payload(site, sequence, size=8)))["scene"] for sequence in (1, 2)]
    saved = store.analyst_repository.save(SaveInvestigationInput(request_id=uuid4(), title="Later evidence", scene_ids=[scene["scene_id"] for scene in scenes]), "author")
    early = arrive(store, saved, 0)
    preview = store.analyst_repository.preview_refresh(saved["investigation_id"])
    assert preview["candidates"][0]["reason"] == "backfill_or_gap"
    updated = store.analyst_catalog.refresh(saved["investigation_id"], accept_payload(preview), "author")
    change = updated.evidence_update.baseline_changes[0]
    assert change.before == [scene["scene_id"] for scene in scenes]
    assert change.after == [early["scene_id"], scenes[0]["scene_id"]]
    edited = store.analyst_catalog.edit(saved["investigation_id"], EditInvestigationInput(expected_revision=2, title="Notes only"), "author")
    assert edited.evidence_update is None
    assert store.analyst_catalog.get(saved["investigation_id"], 2).evidence_update is not None


def test_stale_preview_and_concurrent_acceptance_are_safe(workspace):
    store = Store(workspace)
    saved = saved_series(store, 1)
    arrive(store, saved, 1)
    preview = store.analyst_repository.preview_refresh(saved["investigation_id"])
    arrive(store, saved, 2)
    with pytest.raises(Conflict, match="candidates changed"):
        store.analyst_repository.refresh(saved["investigation_id"], accept_payload(preview), "author")
    fresh = store.analyst_repository.preview_refresh(saved["investigation_id"])
    payload = accept_payload(fresh)

    def accept(actor):
        try:
            return Store(workspace).analyst_repository.refresh(saved["investigation_id"], payload, actor)["revision"]
        except Conflict:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(accept, ["first", "second"]))
    assert outcomes.count(2) == outcomes.count("conflict") == 1
    assert len(store.analyst_repository.history(saved["investigation_id"])) == 2


def test_domain_excludes_incompatible_unpinned_and_same_day(workspace):
    store = Store(workspace)
    saved = saved_series(store, 1)
    initial = saved["scenes"][0]
    candidate = arrive(store, saved, 1)
    candidates = []
    for index, update in enumerate(({"sensor": "other"}, {"shape": [16, 16]}, {"synthetic": False},
                                     {"storage_checksum": None}, {"acquired_at": initial["acquired_at"]}, {"site_id": "foreign"})):
        candidates.append({**candidate, **update, "scene_id": "excluded-" + str(index)})
    preview = preview_refresh(saved, [initial, candidate, *candidates])
    assert [item["scene"]["scene_id"] for item in preview["candidates"]] == [candidate["scene_id"]]
    assert preview["excluded"] == {"incompatible": 4, "missing_checksum": 1, "same_day": 1}
    assert preview_refresh(saved, [initial, candidate])["preview_digest"] == preview["preview_digest"]


def test_refresh_rejects_unknown_selection_and_rolls_back_archive_failure(workspace):
    store = Store(workspace)
    saved = saved_series(store, 1)
    arrive(store, saved, 1)
    preview = store.analyst_repository.preview_refresh(saved["investigation_id"])
    with pytest.raises(Conflict, match="current evidence preview"):
        store.analyst_repository.refresh(saved["investigation_id"], accept_payload(preview, ["foreign"]), "author")
    with patch.object(store.analyst_repository, "_archive", side_effect=RuntimeError("archive failed")):
        with pytest.raises(RuntimeError):
            store.analyst_repository.refresh(saved["investigation_id"], accept_payload(preview), "author")
    assert store.analyst_repository.get(saved["investigation_id"]) == saved


def test_preview_budgets_do_not_silently_truncate(workspace):
    store = Store(workspace)
    saved = saved_series(store, 1)
    first = saved["scenes"][0]
    with pytest.raises(Conflict, match="scan budget"):
        preview_refresh(saved, [first] * 10001)
    candidates = [{**first, "scene_id": "arrival-" + str(index),
                   "acquired_at": (datetime.fromisoformat(first["acquired_at"]) + timedelta(days=index + 1)).isoformat()}
                  for index in range(201)]
    with pytest.raises(Conflict, match="candidate budget"):
        preview_refresh(saved, candidates)


def test_refresh_enforces_day_and_snapshot_capacity_limits(workspace):
    store = Store(workspace)
    saved = saved_series(store, 1)
    candidate = arrive(store, saved, 1)
    same_day = {**candidate, "scene_id": "another-same-day"}
    preview = preview_refresh(saved, [candidate, same_day])
    with pytest.raises(Conflict, match="per UTC day"):
        apply_refresh(saved, [candidate, same_day], accept_payload(preview), "author")
    first = saved["scenes"][0]
    full = {**saved, "scenes": [{**first, "scene_id": "pinned-" + str(index),
                                "acquired_at": (datetime.fromisoformat(first["acquired_at"]) - timedelta(days=index)).isoformat()}
                               for index in range(200)]}
    preview = preview_refresh(full, [candidate])
    assert preview["available_slots"] == 0
    with pytest.raises(Conflict, match="at most 200"):
        apply_refresh(full, [candidate], accept_payload(preview), "author")


@pytest.mark.parametrize("failure", [False, True])
def test_postgis_refresh_commits_membership_revision_and_outbox_together(workspace, failure):
    store = Store(workspace)
    saved = saved_series(store, 1)
    candidate = arrive(store, saved, 1)
    preview = preview_refresh(saved, [*saved["scenes"], candidate])
    connection = ScriptedConnection([
        ("SELECT document FROM ew_catalog_investigations", [{"document": saved}]),
        ("SELECT document FROM ew_catalog_observations", [{"document": scene} for scene in [*saved["scenes"], candidate]]),
        ("INSERT INTO ew_catalog_memberships", []),
        ("UPDATE ew_catalog_investigations", []),
        ("INSERT INTO ew_catalog_versions", []),
        ("INSERT INTO ew_catalog_outbox", RuntimeError("failed outbox") if failure else []),
    ])
    repository = PostgisAnalystRepository(SimpleNamespace(connect=lambda: connection), "alpha")
    if failure:
        with pytest.raises(BackendUnavailable):
            repository.refresh(saved["investigation_id"], accept_payload(preview), "author")
        assert connection.rolled_back
    else:
        assert repository.refresh(saved["investigation_id"], accept_payload(preview), "author")["revision"] == 2
        assert connection.committed
    query = next(values for sql, values in connection.calls if "SELECT document FROM ew_catalog_observations" in sql)
    assert query == ("alpha", candidate["site_id"], 10001)


def test_refresh_http_contract_and_no_automatic_analysis(client):
    store = client.app.state.store
    saved = saved_series(store, 1)
    candidate = arrive(store, saved, 1)
    endpoint = "/api/analyst/investigations/" + saved["investigation_id"]
    preview = client.get(endpoint + "/evidence-preview").json()
    assert preview["candidates"][0]["observation"]["scene_id"] == candidate["scene_id"]
    payload = {"expected_revision": 1, "preview_digest": preview["preview_digest"], "scene_ids": [candidate["scene_id"]], "note": "New evidence"}
    for changes in ({"note": " "}, {"actor": "forged"}, {"scene_ids": []}, {"scene_ids": [candidate["scene_id"]] * 2}):
        assert client.post(endpoint + "/evidence-refresh", json={**payload, **changes}).status_code == 422
    response = client.post(endpoint + "/evidence-refresh", json=payload)
    assert response.status_code == 200, response.text
    assert response.json()["evidence_update"]["previous_revision"] == 1
    assert client.post(endpoint + "/evidence-refresh", json=payload).status_code == 409
    assert store.analysis_runs.repository.stats() == {}