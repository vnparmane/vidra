import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from earthwatch.api.app import create_app
from earthwatch.config import Principal, Settings
from earthwatch.demo import scene_payload
from earthwatch.domain.errors import Conflict
from earthwatch.domain.models import SceneInput, SiteInput
from earthwatch.production.tenancy import TenantManager
from earthwatch.repositories.analyst_catalog import AnalystCatalogRepository
from earthwatch.services.catalog.catalog_contracts import EditInvestigationInput, SaveInvestigationInput
from earthwatch.storage.maintenance import MaintenanceService
from earthwatch.composition import Store


BASE = "/api/analyst"


def ingest(client, site, sequence=0, headers=None, synthetic=True):
    payload = scene_payload(site, sequence, size=8)
    payload["synthetic"] = synthetic
    response = client.post("/api/scenes", json=payload, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()["scene"]


def save_payload(scene_ids, **overrides):
    return {"request_id": str(uuid4()), "title": "Pinned observations", "notes": "Test grids, not scientific evidence",
            "scene_ids": scene_ids, **overrides}


def test_catalog_is_empty_not_fixture_backed(client):
    assert client.get("/catalog").status_code == 200
    assert client.post(BASE + "/search", json={}).json()["total"] == 4
    result = client.post(BASE + "/catalog/search", json={}).json()
    assert result["items"] == [] and result["data_mode"] == "catalog"
    assert client.get(BASE + "/investigations").json()["total"] == 0
    metadata = client.get(BASE + "/catalog/workspace").json()
    assert metadata["persistent"] and metadata["capabilities"]["semantic_search"] == "unavailable"
    assert client.get(BASE + "/catalog/scenes/demo-riverbend").status_code == 404
    assert client.get("/api/health").json()["counts"]["scenes"] == 0


def test_search_filters_sort_and_pagination(client, site):
    first = ingest(client, site)
    last = ingest(client, site, 1)
    assert client.post(BASE + "/catalog/search", json={}).json()["total"] == 0
    result = client.post(BASE + "/catalog/search", json={"synthetic": True, "limit": 1}).json()
    assert result["total"] == 2 and result["items"][0]["scene_id"] == last["scene_id"]
    result = client.post(BASE + "/catalog/search", json={"synthetic": None, "offset": 1, "limit": 1}).json()
    assert result["items"][0]["scene_id"] == first["scene_id"]
    query = {"synthetic": True, "bbox": site["bbox"], "sensor": first["sensor"],
             "start": first["acquired_at"], "end": last["acquired_at"]}
    assert client.post(BASE + "/catalog/search", json=query).json()["total"] == 1
    for changes in ({"bbox": [1, 1, 2, 2]}, {"sensor": "' OR 1=1 --"}, {"site_id": "missing"}):
        assert client.post(BASE + "/catalog/search", json={**query, **changes}).json()["total"] == 0


def test_non_synthetic_label_is_preserved_not_source_verification(client, site):
    scene = ingest(client, site, synthetic=False)
    result = client.post(BASE + "/catalog/search", json={}).json()
    assert result["total"] == 1 and not result["items"][0]["synthetic"]
    assert result["items"][0]["source"] == scene["source"]
    assert "not independently verified" in client.get(BASE + "/catalog/workspace").json()["notice"]


@pytest.mark.parametrize("query", [
    {"query": "new buildings"}, {"reference_tile_id": "fake"}, {"bbox": [179, -1, -179, 1]},
    {"start": "2025-01-01T00:00:00"}, {"start": "2025-02-01T00:00:00Z", "end": "2025-01-01T00:00:00Z"},
    {"limit": 101}, {"offset": -1},
])
def test_catalog_rejects_unsupported_or_invalid_filters(client, query):
    assert client.post(BASE + "/catalog/search", json=query).status_code == 422


def test_observation_preview_and_integrity_failure(client, site):
    scene = ingest(client, site)
    observation = client.get(BASE + "/catalog/scenes/" + scene["scene_id"]).json()
    assert observation["input_digest"] == scene["digest"]
    assert observation["asset"]["checksum"] == scene["storage_checksum"]
    assert observation["asset"]["checksum_status"] == "recorded_not_verified"
    assert observation["analysis_run_id"] is None
    assert client.get(observation["asset"]["preview_path"]).content.startswith(b"\x89PNG")
    (client.app.state.store.root / scene["storage_uri"]).write_bytes(b"corrupt")
    assert client.get(observation["asset"]["preview_path"]).status_code == 503
    assert client.get(BASE + "/catalog/scenes/missing/preview").status_code == 404


def test_saved_snapshot_replay_edits_history_and_pinned_export(client, site):
    scene = ingest(client, site)
    payload = save_payload([scene["scene_id"]])
    first = client.post(BASE + "/investigations", json=payload)
    assert first.status_code == 201
    saved = first.json()
    endpoint = BASE + "/investigations/" + saved["investigation_id"]
    assert saved["evidence_status"] == "observations_only" and saved["analysis_run_id"] is None
    assert saved["created_by"] == "Local analyst"
    assert client.post(BASE + "/investigations", json=payload).json() == saved
    assert client.post(BASE + "/investigations", json={**payload, "title": "Other content"}).status_code == 409
    ingest(client, site, 1)
    assert client.get(endpoint).json() == saved
    edit = {"expected_revision": 1, "title": "Revised title", "notes": "Updated annotation"}
    updated = client.patch(endpoint, json=edit).json()
    assert updated["revision"] == 2 and updated["observations"] == saved["observations"]
    assert client.patch(endpoint, json=edit).status_code == 409
    assert client.get(endpoint + "/history").json()["versions"] == [saved, updated]
    assert client.get(endpoint + "/export?revision=1").json()["investigation"] == saved
    assert client.get(endpoint + "?revision=1").json() == saved
    assert client.get(endpoint + "/export").json()["investigation"] == updated
    assert client.get(endpoint + "?revision=999").status_code == 404
    assert client.get(BASE + "/investigations?offset=1&limit=1").json()["items"] == []
    assert client.get(BASE + "/events/demo-riverbend").json()["review"] is None


@pytest.mark.parametrize("changes", [{"scene_ids": []}, {"scene_ids": ["same", "same"]}, {"scene_ids": ["x"] * 201},
                                     {"request_id": "not-a-uuid"}, {"created_by": "spoofed"}, {"title": "   "}])
def test_save_contract_rejects_invalid_or_spoofed_data(client, changes):
    payload = {**save_payload(["missing"]), **changes}
    assert client.post(BASE + "/investigations", json=payload).status_code == 422


def test_save_missing_scene_and_transaction_failure_leave_no_partial_state(client, site):
    scene = ingest(client, site)
    assert client.post(BASE + "/investigations", json=save_payload([scene["scene_id"], "missing"])).status_code == 404
    store = client.app.state.store
    payload = SaveInvestigationInput.model_validate(save_payload([scene["scene_id"]]))
    with patch.object(store.analyst_repository, "_archive", side_effect=RuntimeError("archive failed")):
        with pytest.raises(RuntimeError, match="archive failed"):
            store.analyst_catalog.save(payload, "Actor")
    assert store.analyst_catalog.list(0, 20).total == 0
    saved = store.analyst_catalog.save(payload, "Actor")
    with patch.object(store.analyst_repository, "_archive", side_effect=RuntimeError("archive failed")):
        with pytest.raises(RuntimeError):
            store.analyst_catalog.edit(saved.investigation_id, EditInvestigationInput(expected_revision=1, title="Failed edit"), "Actor")
    assert store.analyst_catalog.get(saved.investigation_id) == saved
    assert len(store.analyst_catalog.history(saved.investigation_id).versions) == 1


def test_restart_backup_restore_and_version_two_migration(workspace):
    source = str(Path(workspace) / "source")
    store = Store(source)
    site = store.create_site(SiteInput(name="Archive", bbox=[1, 1, 2, 2]))
    scene = store.ingest(SceneInput.model_validate(scene_payload(site, 0, size=8)))["scene"]
    with closing(sqlite3.connect(store.database.path)) as connection:
        connection.execute("DROP TABLE investigation_versions")
        connection.execute("DROP TABLE investigations")
        connection.execute("PRAGMA user_version=2")
        connection.commit()
    store = Store(source)
    assert store.catalog.scene(scene["scene_id"]) == scene
    with closing(sqlite3.connect(store.database.path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 5
    saved = store.analyst_catalog.save(SaveInvestigationInput.model_validate(save_payload([scene["scene_id"]])), "Archivist")
    assert Store(source).analyst_catalog.get(saved.investigation_id) == saved
    backup = str(Path(workspace) / "backup")
    restored_path = str(Path(workspace) / "restored")
    store.maintenance.backup(backup)
    MaintenanceService.restore(backup, restored_path)
    restored = Store(restored_path)
    assert restored.analyst_catalog.get(saved.investigation_id) == saved
    assert restored.analyst_catalog.history(saved.investigation_id) == store.analyst_catalog.history(saved.investigation_id)
    assert restored.analyst_catalog.preview(scene["scene_id"]).startswith(b"\x89PNG")


def test_concurrent_replay_and_revision_fencing_use_database_transactions(workspace):
    first, second = Store(workspace), Store(workspace)
    site = first.create_site(SiteInput(name="Concurrent", bbox=[1, 1, 2, 2]))
    scene = first.ingest(SceneInput.model_validate(scene_payload(site, 0, size=8)))["scene"]
    payload = SaveInvestigationInput.model_validate(save_payload([scene["scene_id"]]))
    with ThreadPoolExecutor(max_workers=2) as executor:
        saved = list(executor.map(lambda store: store.analyst_catalog.save(payload, "Actor"), [first, second]))
    assert saved[0] == saved[1]
    assert first.analyst_catalog.list(0, 20).total == 1
    edit = EditInvestigationInput(expected_revision=1, title="Concurrent edit")

    def attempt(store):
        try:
            return store.analyst_catalog.edit(saved[0].investigation_id, edit, "Actor").revision
        except Conflict:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(attempt, [first, second]))
    assert results.count(2) == 1 and results.count("conflict") == 1
    assert len(first.analyst_catalog.history(saved[0].investigation_id).versions) == 2


def test_named_roles_actor_binding_and_cross_origin(workspace):
    tokens = {role: role.ljust(40, "_") for role in ("viewer", "analyst", "admin")}
    settings = Settings(data_dir=workspace, watch=False,
                        principals=tuple(Principal(name=role, role=role, token=token) for role, token in tokens.items()))
    with TestClient(create_app(settings=settings)) as client:
        assert client.get(BASE + "/catalog/workspace").status_code == 401
        admin = {"Authorization": "Bearer " + tokens["admin"]}
        analyst = {"Authorization": "Bearer " + tokens["analyst"]}
        viewer = {"Authorization": "Bearer " + tokens["viewer"]}
        site = client.post("/api/sites", json={"name": "Roles", "bbox": [1, 1, 2, 2]}, headers=admin).json()
        scene = ingest(client, site, headers=admin)
        assert client.post(BASE + "/catalog/search", json={"synthetic": True}, headers=viewer).status_code == 200
        payload = save_payload([scene["scene_id"]])
        assert client.post(BASE + "/investigations", json=payload, headers=viewer).status_code == 403
        saved = client.post(BASE + "/investigations", json=payload, headers=analyst).json()
        assert saved["created_by"] == "analyst"
        assert client.post(BASE + "/investigations", json=payload, headers=admin).status_code == 409
        endpoint = BASE + "/investigations/" + saved["investigation_id"]
        assert client.patch(endpoint, json={"expected_revision": 1, "title": "Forbidden"}, headers=viewer).status_code == 403
        assert client.get(endpoint + "/export", headers=viewer).status_code == 200
        preview = client.get(endpoint + "/evidence-preview", headers=viewer)
        assert preview.status_code == 200
        assert client.post(endpoint + "/evidence-refresh", headers=viewer, json={}).status_code == 403
        assert client.post(endpoint + "/evidence-refresh-analysis", headers=viewer, json={}).status_code == 403
        request = {"investigation_revision": 1}
        assert client.post(endpoint + "/analysis-runs", headers=viewer, json=request).status_code == 403
        run = client.post(endpoint + "/analysis-runs", headers=analyst, json=request)
        assert run.status_code == 202 and run.json()["created_by"] == "analyst"
        run_path = BASE + "/analysis-runs/" + run.json()["run_id"]
        assert client.get(run_path, headers=viewer).status_code == 200
        assert client.post(run_path + "/cancel", headers=viewer).status_code == 403
        assert client.post(run_path + "/cancel", headers=analyst).status_code == 200
        assert client.post(run_path + "/retry", headers=analyst).status_code == 403
        assert client.post(run_path + "/retry", headers=admin).status_code == 200
        assert client.post(run_path + "/reviews", headers=viewer, json={}).status_code == 403
        arrival = ingest(client, site, sequence=1, headers=admin)
        preview = client.get(endpoint + "/evidence-preview", headers=viewer).json()
        combined = {"request_id": str(uuid4()), "expected_revision": 1, "preview_digest": preview["preview_digest"],
                    "scene_ids": [arrival["scene_id"]], "note": "Additional evidence"}
        receipt = client.post(endpoint + "/evidence-refresh-analysis", headers=analyst, json=combined)
        assert receipt.status_code == 202, receipt.text
        assert receipt.json()["created_by"] == "analyst"
        assert client.get(receipt.json()["receipt_path"], headers=viewer).status_code == 200
        assert client.post(BASE + "/catalog/search", json={}, headers={**viewer, "Origin": "https://evil.example"}).status_code == 403


def test_tenant_data_assets_and_investigations_are_isolated(workspace):
    manager = TenantManager(Path(workspace) / "tenants", watch=False)
    alpha = {"Authorization": "Bearer " + manager.identities.provision("alpha", "Alpha")["token"]}
    beta = {"Authorization": "Bearer " + manager.identities.provision("beta", "Beta")["token"]}
    with TestClient(create_app(Path(workspace) / "system", watch=False, tenancy=manager)) as client:
        site = client.post("/api/sites", headers=alpha, json={"name": "Private", "bbox": [1, 1, 2, 2]}).json()
        scene = ingest(client, site, headers=alpha)
        saved = client.post(BASE + "/investigations", headers=alpha, json=save_payload([scene["scene_id"]])).json()
        endpoint = BASE + "/investigations/" + saved["investigation_id"]
        arrival = ingest(client, site, sequence=1, headers=alpha)
        preview = client.get(endpoint + "/evidence-preview", headers=alpha).json()
        combined = {"request_id": str(uuid4()), "expected_revision": 1, "preview_digest": preview["preview_digest"],
                    "scene_ids": [arrival["scene_id"]], "note": "Additional evidence"}
        receipt = client.post(endpoint + "/evidence-refresh-analysis", headers=alpha, json=combined)
        assert receipt.status_code == 202, receipt.text
        assert client.get(receipt.json()["receipt_path"], headers=beta).status_code == 404
        assert client.post(endpoint + "/evidence-refresh-analysis", headers=beta, json=combined).status_code == 404
        run = client.post(BASE + "/investigations/" + saved["investigation_id"] + "/analysis-runs", headers=alpha,
                          json={"investigation_revision": 1}).json()
        for suffix in ("", "/history", "/export", "/artifacts/0"):
            assert client.get(BASE + "/analysis-runs/" + run["run_id"] + suffix, headers=beta).status_code == 404
        assert client.post(BASE + "/analysis-runs/" + run["run_id"] + "/cancel", headers=beta).status_code == 404
        assert client.post(BASE + "/catalog/search", headers=beta, json={"synthetic": None}).json()["total"] == 0
        assert client.get(BASE + "/investigations", headers=beta).json()["total"] == 0
        for suffix in ("", "/history", "/export", "/evidence-preview"):
            assert client.get(BASE + "/investigations/" + saved["investigation_id"] + suffix, headers=beta).status_code == 404
        for suffix in ("", "/preview"):
            assert client.get(BASE + "/catalog/scenes/" + scene["scene_id"] + suffix, headers=beta).status_code == 404
        assert client.post(BASE + "/investigations", headers=beta, json=save_payload([scene["scene_id"]])).status_code == 404
        assert client.app.state.store.database.counts()["scenes"] == 0
        assert client.app.state.store.analyst_catalog.list(0, 20).total == 0


def test_repository_factory_is_used_without_replacing_mock_backend(workspace):
    built = []

    def factory(database, catalog):
        repository = AnalystCatalogRepository(database, catalog)
        built.append(repository)
        return repository

    with TestClient(create_app(settings=Settings(data_dir=workspace, watch=False, allow_insecure_local_dev=True, enable_demo_routes=True), analyst_repository_factory=factory)) as client:
        assert client.app.state.store.analyst_repository is built[0]
        assert client.post(BASE + "/catalog/search", json={}).json()["items"] == []
        assert client.post(BASE + "/search", json={}).json()["total"] == 4
        schema = client.get("/openapi.json").json()
        assert schema["paths"][BASE + "/investigations"]["post"]["responses"]["201"]["content"]["application/json"]["schema"]["$ref"].endswith("SavedInvestigation")