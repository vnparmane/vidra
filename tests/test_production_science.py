from datetime import datetime, timedelta, timezone

import httpx
import numpy as np
import pytest

from earthwatch.production.learning import ModelRegistry, predict, reliability, train_model
from earthwatch.production.retrieval import EmbeddingSpace, JsonService, QdrantIndex, QueryPlanner, RemoteEmbedder, retrieval_metrics
from earthwatch.production.verification import associate, change_objects, detection_delay, reviewer_agreement, seasonal_anomaly


def training_input():
    partitions = {}
    for index, split in enumerate(("train", "calibration", "test")):
        partitions[split] = [{"features": [.2, -.1, -.2, -.3 if sample % 2 else .1, .2 if sample % 2 else -.1, 0],
                              "changed": bool(sample % 2), "region": split,
                              "acquired_at": f"{2020 + index}-01-{sample + 1:02d}T00:00:00Z"} for sample in range(12)]
    return {**partitions, "label_source": "Synthetic unit-test labels", "data_license": "Synthetic test fixture", "synthetic": True, "iterations": 100}


def test_learning_training_persistence_and_holdout_evaluation(workspace):
    artifact = train_model(training_input())
    registry = ModelRegistry(workspace)
    registry.save(artifact)
    restored = registry.load(artifact["model_id"])
    output = predict(restored, [[.2, -.1, -.2, -.3, .2, 0], [.2, -.1, -.2, .1, -.1, 0]])
    assert output[0] > output[1]
    assert artifact["test_calibrated"]["count"] == 12
    assert artifact["auto_promote_events"] is False
    artifact["weights"][0] += 1
    with pytest.raises(ValueError, match="identity"):
        predict(artifact, [[0] * 6])


@pytest.mark.parametrize("failure", ["region", "time", "labels", "range"])
def test_training_rejects_leakage_and_invalid_labels(failure):
    payload = training_input()
    if failure == "region":
        payload["test"][0]["region"] = "train"
    elif failure == "time":
        payload["test"][0]["acquired_at"] = "2019-01-01T00:00:00Z"
    elif failure == "labels":
        for sample in payload["calibration"]:
            sample["changed"] = True
    else:
        payload["train"][0]["features"][0] = 1e300
    with pytest.raises(ValueError):
        train_model(payload)


def test_reliability_empty_bins_and_zero_denominators():
    report = reliability([0, 1, .5, .5], [0, 1, 1, 0])
    assert report["brier_score"] == pytest.approx(.125)
    assert sum(row["count"] for row in report["reliability_bins"]) == 4
    assert reliability([0, 0], [0, 0])["precision"] is None
    with pytest.raises(ValueError):
        reliability([float("nan")], [0])


def test_seasonal_reference_no_future_leakage():
    start = datetime(2020, 1, 1, tzinfo=timezone.utc)
    dates = [start + timedelta(days=30 * index) for index in range(25)]
    values = [.5 + .2 * np.sin(2 * np.pi * ((date - start).days / 365.2425)) for date in dates]
    report = seasonal_anomaly(dates, values, start + timedelta(days=760), .1)
    assert report["difference"] < -.3
    assert report["calibrated_probability"] is None
    with pytest.raises(ValueError, match="historical"):
        seasonal_anomaly(dates, values, dates[-1], .1)


def test_multiple_objects_one_to_one_and_unknown_pixels():
    mask = np.zeros((16, 16), bool)
    mask[1:4, 1:4] = True
    mask[10:13, 10:13] = True
    valid = np.ones_like(mask)
    objects = change_objects(mask, valid)
    assert len(objects) == 2
    result = associate(objects, objects)
    assert len(result["matches"]) == 2
    assert all(match["iou"] == 1 for match in result["matches"])
    valid[10:13, 10:13] = False
    assert len(change_objects(mask, valid)) == 1
    assert associate([], objects)["unmatched_current"] == [0, 1]


def test_detection_delay_reports_missed_events_and_agreement():
    timestamp = datetime(2024, 1, 1, tzinfo=timezone.utc)
    report = detection_delay({"first": timestamp, "second": timestamp}, {"first": timestamp + timedelta(days=12)})
    assert report["missed_events"] == 1
    assert report["median_signed_delay_days"] == 12
    assert reviewer_agreement([0, 1, 1, 0], [0, 1, 0, 0])["agreement"] == .75


def test_embedding_space_and_tenant_hybrid_filters():
    space = EmbeddingSpace("compatible-model", "weights-sha", 3, "rgb-224-v1")
    calls = []

    def respond(request):
        body = __import__("json").loads(request.content)
        calls.append(body)
        return httpx.Response(200, json={"result": {"points": [{"score": .9, "payload": {"tenant": "tenant", "space": space.digest, "tile_id": "tile"}}]}})

    index = QdrantIndex(JsonService("https://vector.example", transport=httpx.MockTransport(respond)), "tiles", space)
    assert index.search("tenant", [1, 0, 0], ["tile"])[0]["tile_id"] == "tile"
    assert len(calls[0]["filter"]["must"]) == 3
    assert index.search("tenant", [1, 0, 0], []) == []
    with pytest.raises(ValueError):
        space.validate([1, 0])
    with pytest.raises(ValueError):
        space.validate([0, 0, 0])


def test_vector_service_cannot_leak_other_tenant():
    space = EmbeddingSpace("model", "revision", 3, "preprocess")
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"result": {"points": [{"score": 1, "payload": {"tenant": "other", "space": space.digest, "tile_id": "tile"}}]}}))
    index = QdrantIndex(JsonService("https://vector.example", transport=transport), "tiles", space)
    with pytest.raises(ValueError, match="out-of-scope"):
        index.search("tenant", [1, 0, 0], ["tile"])


def test_embedding_service_must_match_space_and_modality():
    space = EmbeddingSpace("model", "revision", 3, "preprocess")
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"space_digest": "different", "modality": "image", "vector": [1, 0, 0]}))
    embedder = RemoteEmbedder(JsonService("https://embedding.example", transport=transport), space)
    with pytest.raises(ValueError, match="space"):
        embedder.embed("text", "dense construction")


def test_query_plan_requires_approval_and_rejects_unknown_constraints(client):
    preview = client.post("/api/research/query-plan", json={"question": "persistent construction since 2025"})
    assert preview.status_code == 200
    assert preview.json()["requires_human_approval"]
    filters = preview.json()["filters"]
    assert client.post("/api/research/query-plan/execute", json={"filters": filters}).status_code == 422
    assert client.post("/api/research/query-plan/execute", json={"filters": filters, "approved": True}).status_code == 200
    assert client.post("/api/research/query-plan", json={"question": "construction within 5 km of protected forests"}).status_code == 422
    with pytest.raises(ValueError):
        QueryPlanner().execute(None, {"sql": "drop table scenes"}, approved=True)
    assert retrieval_metrics(["a", "b"], ["b", "c"], cutoff=2)["recall_at_k"] == .5


def test_research_model_api_and_candidate_compare(client):
    result = client.post("/api/research/models/train", json=training_input())
    assert result.status_code == 200, result.text
    model_id = result.json()["model_id"]
    assert client.get(f"/api/research/models/{model_id}").status_code == 200
    client.post("/api/demo")
    site = client.get("/api/sites").json()[0]
    scenes = client.get(f"/api/sites/{site['site_id']}/scenes").json()
    result = client.post(f"/api/research/models/{model_id}/compare", json={"before_scene": scenes[0]["scene_id"], "after_scene": scenes[-1]["scene_id"]})
    assert result.status_code == 200, result.text
    assert result.json()["event_updates"] is False
    assert len(result.json()["valid_mask"]) > 0


def test_unconfigured_semantic_api_fails_without_fake_results(client):
    result = client.post("/api/research/semantic", json={"name": "search", "question": "dense construction", "bbox": [72, 23, 73, 24],
                                                        "start": "2024-01-01T00:00:00Z", "end": "2025-01-01T00:00:00Z"})
    assert result.status_code == 503
    assert "Configure" in result.json()["detail"]


def test_semantic_pipeline_returns_only_spatial_catalog_evidence():
    from earthwatch.production.retrieval import SemanticSearch
    space = EmbeddingSpace("model", "revision", 3, "preprocess")

    class Catalog:
        def tiles(self, tenant, bbox, start, end, max_cloud):
            assert tenant == "tenant" and max_cloud == 30
            return [{"tile_id": "tile", "checksum": "verified-source"}]

    class Embedder:
        def embed(self, modality, content):
            assert modality == "text"
            return [1, 0, 0]

    class Index:
        def search(self, tenant, vector, allowed, limit):
            assert allowed == ["tile"]
            return [{"tile_id": "tile", "score": .9}]

    embedder, index = Embedder(), Index()
    embedder.space = index.space = space
    result = SemanticSearch(Catalog(), embedder, index).search("tenant", "construction", [72, 23, 73, 24], None, None)
    assert result["items"][0]["tile"]["checksum"] == "verified-source"
    assert result["candidate_count"] == 1