import json
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from earthwatch.api.app import create_app
from earthwatch.config import Principal, Settings
from earthwatch.production.tenancy import TenantManager
from earthwatch.services.shell.contracts import SearchInput
from earthwatch.services.shell.services import AnalystWorkspaces, MockAnalystBackend
from earthwatch.web.assets import ANALYST_ASSETS


BASE = "/api/analyst"


def test_shell_assets_are_offline_and_legacy_catalog_unchanged(client):
    response = client.get("/analyst")
    assert response.status_code == 200
    assert "MOCK WORKSPACE" in response.text
    assert "Content-Security-Policy" in response.headers
    assert "script-src 'self'" in response.headers["Content-Security-Policy"]
    for name in ANALYST_ASSETS:
        if name == "index.html":
            continue
        asset = client.get("/analyst-assets/" + name)
        assert asset.status_code == 200
        assert "https://" not in asset.text
    assert client.get("/analyst-assets/missing.js").status_code == 404
    assert client.get("/analyst-assets/%2e%2e%2fapi.js").status_code == 404
    metadata = client.get(BASE + "/workspace").json()
    assert metadata["data_mode"] == "mock"
    assert metadata["scene_count"] == 24
    assert metadata["live_services_used"] is False
    assert client.get("/api/health").json()["counts"]["scenes"] == 0
    assert client.get("/api/events").json()["events"] == []


def test_search_contract_and_metadata_filters(client):
    result = client.post(BASE + "/search", json={"query": "new construction"}).json()
    assert result["total"] == 1
    assert result["ranking_method"] == "fixture-tag-order"
    hit = result["items"][0]
    assert hit["event"]["category"] == "construction"
    assert hit["event"]["confidence"] is None
    assert hit["similarity"] is None
    assert hit["event"]["synthetic"]
    response = client.post(BASE + "/search", json={"area_id": "riverbend", "start": "2024-01-01T00:00:00Z", "end": "2025-01-01T00:00:00Z"})
    assert len(response.json()["items"][0]["matching_scene_ids"]) == 2
    assert client.post(BASE + "/search", json={"sensor": "Landsat example"}).json()["total"] == 1
    assert client.post(BASE + "/search", json={"bbox": [0, 0, 1, 1]}).json()["total"] == 0
    assert client.post(BASE + "/search", json={"offset": 2, "limit": 1}).json()["items"][0]["rank"] == 3


@pytest.mark.parametrize("payload", [
    {"query": "construction near rivers in Pune between 2024 and 2026"},
    {"query": "not water"}, {"query": "anything unknown"}, {"area_id": "private-area"}, {"sensor": "unknown"},
    {"start": "2024-01-01T00:00:00"}, {"start": "2025-01-01T00:00:00Z", "end": "2024-01-01T00:00:00Z"},
    {"bbox": [181, 1, 182, 2]}, {"tenant": "other"}, {"limit": 1000},
])
def test_unsupported_or_invalid_search_constraints_are_not_ignored(client, payload):
    assert client.post(BASE + "/search", json=payload).status_code == 422


def test_image_reference_search_is_labeled_and_validated(client):
    original = client.post(BASE + "/search", json={}).json()["items"][0]["event"]
    result = client.post(BASE + "/search", json={"reference_tile_id": original["reference_tile_id"]}).json()
    assert result["ranking_method"] == "fixture-reference-order"
    assert original["event_id"] not in {hit["event"]["event_id"] for hit in result["items"]}
    assert all(hit["similarity"] is None for hit in result["items"])
    assert client.post(BASE + "/search", json={"reference_tile_id": "unknown"}).status_code == 404
    assert client.post(BASE + "/search", json={"reference_tile_id": original["reference_tile_id"], "query": "water"}).status_code == 422


def test_timeline_scene_and_preview_contracts(client):
    detail = client.get(BASE + "/events/demo-foothills").json()
    observations = detail["observations"]
    assert len(observations) == 6
    assert detail["versions"]["model"] is None
    assert len(detail["baseline_scene_ids"]) == 2
    assert observations[3]["support"] == "unknown"
    timeline = client.get(BASE + "/events/demo-foothills/timeline", params={"operation": "pair", "timestamp": "2025-02-12T10:30:00Z"}).json()
    assert [item["scene"]["scene_id"] for item in timeline["observations"]] == [observations[1]["scene"]["scene_id"], observations[2]["scene"]["scene_id"]]
    assert timeline["earliest_supported"] == observations[2]["scene"]["acquisition_time"]
    assert client.get(BASE + "/events/demo-foothills/timeline", params={"operation": "before"}).status_code == 422
    scene = observations[-1]["scene"]
    assert client.get(BASE + "/scenes/" + scene["scene_id"]).json()["tile_id"] == scene["tile_id"]
    before = client.get(observations[0]["scene"]["preview_path"]).content
    after = client.get(scene["preview_path"]).content
    mask = client.get(scene["preview_path"], params={"product": "change"}).content
    assert before != after and mask != after
    assert Image.open(BytesIO(mask)).size == (600, 420)
    assert client.get(scene["preview_path"], params={"product": "arbitrary"}).status_code == 422
    assert client.get(BASE + "/scenes/unknown/preview").status_code == 404


def test_review_revision_history_and_scoped_arrival(client):
    event_id = "demo-riverbend"
    before = client.get(BASE + "/events/" + event_id).json()
    another = client.get(BASE + "/events/demo-corridor").json()
    revision = before["event"]["evidence_revision"]
    payload = {"decision": "accept", "note": "Illustrative fixture reviewed", "evidence_revision": revision}
    reviewed = client.post(BASE + f"/events/{event_id}/reviews", json=payload).json()
    assert reviewed["event"]["review_status"] == "accepted"
    assert reviewed["event"]["machine_status"] == before["event"]["machine_status"]
    assert client.post(BASE + "/search", json={"review_status": "pending"}).json()["total"] == 3
    saved_history = client.get(BASE + f"/events/{event_id}/history").json()["versions"]
    result = client.post(BASE + f"/events/{event_id}/simulate-arrival").json()
    assert result["processing_executed"] is False
    assert result["full_archive_recomputed"] is False
    assert len(result["affected_pairs"]) == 1
    after = client.get(BASE + "/events/" + event_id).json()
    assert after["review_stale"] and after["event"]["review_status"] == "stale"
    assert after["event"]["evidence_revision"] != revision
    assert after["event"]["observation_count"] == 7
    assert client.get(BASE + "/events/demo-corridor").json() == another
    assert client.post(BASE + f"/events/{event_id}/reviews", json=payload).status_code == 409
    assert client.get(BASE + f"/events/{event_id}/history").json()["versions"][:2] == saved_history
    assert client.post(BASE + f"/events/{event_id}/simulate-arrival").json()["duplicate"]
    assert client.get(BASE + "/workspace").json()["scene_count"] == 25
    assert client.get("/api/health").json()["counts"]["scenes"] == 0
    assert client.post(BASE + "/search", json={"review_status": "pending"}).json()["total"] == 4


def test_provenance_is_complete_for_fixture_and_export_consistent(client):
    result = client.get(BASE + "/events/demo-riverbend/provenance").json()
    identifiers = {node["node_id"] for node in result["nodes"]}
    assert {node["kind"] for node in result["nodes"]} == {"event", "candidate", "analysis", "observation", "scene", "source_product", "raster"}
    assert all(edge["source"] in identifiers and edge["target"] in identifiers for edge in result["edges"])
    assert result["data_mode"] == "mock" and result["versions"]["model"] is None
    exported = client.get(BASE + "/events/demo-riverbend/export").json()
    assert exported["investigation"]["event"]["evidence_revision"] == exported["provenance"]["revision"]
    assert exported["data_mode"] == "mock"


def test_read_only_role_can_search_but_cannot_review_or_simulate(workspace):
    tokens = {role: role.ljust(40, "_") for role in ("viewer", "analyst", "admin")}
    settings = Settings(data_dir=workspace, watch=False, enable_demo_routes=True, principals=tuple(Principal(name=role, role=role, token=token) for role, token in tokens.items()))
    with TestClient(create_app(settings=settings)) as client:
        assert client.get("/analyst").status_code == 200
        assert client.get(BASE + "/workspace").status_code == 401
        headers = {"Authorization": "Bearer " + tokens["viewer"]}
        assert client.post(BASE + "/search", json={}, headers=headers).status_code == 200
        revision = client.get(BASE + "/events/demo-riverbend", headers=headers).json()["event"]["evidence_revision"]
        payload = {"decision": "accept", "note": "Checked fixture", "evidence_revision": revision}
        assert client.post(BASE + "/events/demo-riverbend/reviews", json=payload, headers=headers).status_code == 403
        headers = {"Authorization": "Bearer " + tokens["analyst"]}
        review = client.post(BASE + "/events/demo-riverbend/reviews", json=payload, headers=headers)
        assert review.json()["review"]["actor"] == "analyst"
        assert client.post(BASE + "/events/demo-riverbend/simulate-arrival", headers=headers).status_code == 403
        assert client.post(BASE + "/search", json={}, headers={**headers, "Origin": "https://evil.example"}).status_code == 403


def test_mock_state_is_tenant_scoped_and_resets_on_restart(workspace):
    manager = TenantManager(Path(workspace) / "tenants", watch=False)
    first = manager.identities.provision("alpha", "Alpha owner")
    second = manager.identities.provision("beta", "Beta owner")
    with TestClient(create_app(settings=Settings(data_dir=str(Path(workspace) / "system"), watch=False, enable_demo_routes=True), tenancy=manager)) as client:
        headers = {"Authorization": "Bearer " + first["token"]}
        event = client.get(BASE + "/events/demo-riverbend", headers=headers).json()["event"]
        client.post(BASE + "/events/demo-riverbend/reviews", headers=headers, json={"decision": "accept", "note": "Tenant-specific note", "evidence_revision": event["evidence_revision"]})
        private = client.get(BASE + "/events/demo-riverbend", headers=headers).json()
        assert private["review"]["note"] == "Tenant-specific note"
        other = client.get(BASE + "/events/demo-riverbend", headers={"Authorization": "Bearer " + second["token"]}).json()
        assert other["review"] is None and other["event"]["review_status"] == "unreviewed"
    with TestClient(create_app(settings=Settings(data_dir=str(Path(workspace) / "standalone"), watch=False, allow_insecure_local_dev=True, enable_demo_routes=True))) as client:
        assert client.get(BASE + "/events/demo-riverbend").json()["review"] is None


def test_backend_can_be_injected_and_records_are_not_mutable_aliases(client):
    backend = MockAnalystBackend()
    record = backend.repository.get("demo-riverbend")
    record["event"].title = "External mutation"
    assert backend.investigation("demo-riverbend").event.title != "External mutation"
    instance = AnalystWorkspaces(builder=lambda: backend)
    assert instance.get("local") is backend
    schema = client.get("/openapi.json").json()
    assert schema["paths"][BASE + "/search"]["post"]["responses"]["200"]["content"]["application/json"]["schema"]["$ref"].endswith("SearchResult")
    assert "AnalystReviewInput" in schema["components"]["schemas"]
    assert "ReviewInput" in schema["components"]["schemas"]