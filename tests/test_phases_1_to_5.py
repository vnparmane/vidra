"""End-to-end tests for Phases 1-5: multi-sensor COG ingest, embeddings/outbox, clustering, quality/SAR/change, Rocchio rerank & eval."""
import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import rasterio
from fastapi.testclient import TestClient
from rasterio.transform import from_bounds

from vidra.api.app import create_app
from vidra.domain.change_classifier import classify_change_stack, estimate_earliest_observation, sar_change_signals
from vidra.domain.quality import (
    mask_landsat_qa_pixel,
    mask_sentinel2_scl,
    radiometric_normalize,
    seasonal_confounder_guard,
    suppress_registration_artifacts,
)
from vidra.production.ingest import ingest_local_geotiff
from vidra.production.outbox import VectorOutboxConsumer
from vidra.services.embedding_service import EmbeddingService, compute_sar_feature_vector, percentile_stretch_rgb
from vidra.services.raster_catalog import RasterCatalogService
from vidra.services.rerank import FeedbackRerankService
from vidra.services.vector_store import TileVectorStore


def _create_geotiff(path: Path, bbox: list[float], data: np.ndarray, crs: str = "EPSG:4326") -> None:
    count, h, w = data.shape
    transform = from_bounds(*bbox, width=w, height=h)
    with rasterio.open(
        path, "w", driver="GTiff", height=h, width=w, count=count, dtype=data.dtype, crs=crs, transform=transform
    ) as dst:
        dst.write(data)


def test_phase1_local_geotiff_ingest_and_synthetic_separation(tmp_path: Path):
    rcat = RasterCatalogService(tmp_path / "geo.db")
    tif_real = tmp_path / "s2_real.tif"
    arr = np.full((3, 512, 512), 1200, dtype=np.uint16)
    _create_geotiff(tif_real, [77.5, 12.9, 77.6, 13.0], arr)
    res = ingest_local_geotiff(rcat, tif_real, site_id="site-blr", sensor="sentinel-2-l2a")
    assert res["tile_count"] == 4  # 512x512 -> 4 tiles of 256x256

    # Synthetic scene must be excluded from default queries
    tif_syn = tmp_path / "s2_syn.tif"
    _create_geotiff(tif_syn, [77.5, 12.9, 77.6, 13.0], arr)
    tif_syn.with_suffix(".json").write_text(json.dumps({"scene_id": "SYN_1", "synthetic": True}), encoding="utf-8")
    ingest_local_geotiff(rcat, tif_syn, site_id="site-blr", sensor="sentinel-2-l2a")
    scenes = rcat.list_scenes(include_synthetic=False)
    assert len(scenes) == 1
    assert scenes[0]["scene_id"] == "s2_real"


def test_phase2_embedding_outbox_search_and_clustering(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("VIDRA_ALLOW_INSECURE_DEV", "1")
    monkeypatch.setenv("VIDRA_EMBEDDING_BACKEND", "test-deterministic")

    # Optical + SAR preprocessing helpers
    rgb = percentile_stretch_rgb(np.ones((32, 32)), np.ones((32, 32)) * 2, np.ones((32, 32)) * 3)
    assert rgb.shape == (32, 32, 3) and rgb.dtype == np.uint8
    sar_vec = compute_sar_feature_vector(np.ones((32, 32)) * 0.2, np.ones((32, 32)) * 0.05)
    assert sar_vec.shape == (32,)

    tif = tmp_path / "optical_tile_scene.tif"
    arr = np.full((3, 512, 512), 1400, dtype=np.uint16)
    _create_geotiff(tif, [77.55, 12.92, 77.65, 13.02], arr)

    app = create_app(data_dir=tmp_path / "data", watch=False)
    with TestClient(app) as client:
        ing = client.post("/api/geo/ingest", json={"path": str(tif), "site_id": "site-1", "sensor": "sentinel-2-l2a"})
        assert ing.status_code == 201
        assert ing.json()["vector_indexing"]["indexed_tiles"] == 4

        txt = client.post("/api/geo/search/text", json={"query": "newly built structures near a river"})
        assert txt.status_code == 200
        hits = txt.json()["hits"]
        assert len(hits) == 4

        sim = client.post("/api/geo/search/similar", json={"tile_id": hits[0]["tile_id"]})
        assert sim.status_code == 200
        assert len(sim.json()["hits"]) == 3

        cl = client.post("/api/geo/discover/clusters", json={"min_cluster_size": 2})
        assert cl.status_code == 200
        assert len(cl.json()["clusters"]) >= 1

        exp = client.post("/api/geo/discover/expand", json={"seed_tile_id": hits[0]["tile_id"], "min_similarity": 0.5})
        assert exp.status_code == 200
        assert len(exp.json()["neighbors"]) >= 1


def test_phase3_quality_sar_and_change_classifier():
    scl = np.full((16, 16), 4, dtype=np.uint8)
    scl[8, 8] = 9  # cloud
    s2_valid = mask_sentinel2_scl(scl, dilate_pixels=1)
    assert not s2_valid[7, 7]  # dilated around cloud

    qa = np.zeros((16, 16), dtype=np.uint16)
    qa[4, 4] = 1 << 3  # Landsat cloud bit
    ls_valid = mask_landsat_qa_pixel(qa, dilate_pixels=1)
    assert not ls_valid[4, 4]

    # Seasonal confounder guard suppresses phenology without structural drift
    dates = [datetime(2024, m, 15, tzinfo=timezone.utc) for m in range(1, 7)]
    guard = seasonal_confounder_guard(dates, [0.55] * 6, datetime(2025, 4, 15, tzinfo=timezone.utc), 0.30, structural_drift=0.02)
    assert guard["suppressed"] is True
    assert guard["status"] == "SEASONAL_VARIATION"

    # SAR orbit mismatch vs matching orbit
    vv_base = np.full((32, 32), 0.05, dtype=np.float32)
    vv_post = np.full((32, 32), 0.05, dtype=np.float32)
    vv_post[8:20, 8:20] = 0.25  # > +2.5 dB double bounce
    assert not sar_change_signals(vv_base, vv_post, base_orbit="ascending", target_orbit="descending")["compatible"]
    sar_ok = sar_change_signals(vv_base, vv_post, base_orbit="descending", target_orbit="descending")
    assert sar_ok["compatible"] and sar_ok["double_bounce_mask"].any()

    # Optical + SAR classification + earliest observation estimator
    base = {
        "red": np.full((32, 32), 0.05, dtype=np.float32),
        "green": np.full((32, 32), 0.08, dtype=np.float32),
        "nir": np.full((32, 32), 0.40, dtype=np.float32),
        "swir": np.full((32, 32), 0.12, dtype=np.float32),
    }
    tgt = {k: v.copy() for k, v in base.items()}
    tgt["red"][8:20, 8:20] = 0.22
    tgt["nir"][8:20, 8:20] = 0.18
    tgt["swir"][8:20, 8:20] = 0.32
    valid = np.ones((32, 32), dtype=bool)
    norm_red = radiometric_normalize(base["red"], tgt["red"], valid)
    assert norm_red.shape == (32, 32)
    res = classify_change_stack(base, tgt, valid, embedding_drift=0.25, sar_signals=sar_ok, persistence_count=2, total_post_dates=2)
    assert any(d["category"] == "construction" and d["confidence"] > 0.5 for d in res["detections"])

    earliest = estimate_earliest_observation([
        {"date": "2024-01-10", "usable_fraction": 0.9, "detected": False},
        {"date": "2024-06-15", "usable_fraction": 0.05, "detected": False},
        {"date": "2024-11-20", "usable_fraction": 0.85, "detected": True},
    ])
    assert earliest["last_clean_unchanged_date"] == "2024-01-10"
    assert earliest["earliest_supported_date"] == "2024-11-20"
    assert earliest["obscured_gap_count"] == 1


def test_phase4_rocchio_reranking(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("VIDRA_ALLOW_INSECURE_DEV", "1")
    monkeypatch.setenv("VIDRA_EMBEDDING_BACKEND", "test-deterministic")
    tif = tmp_path / "rerank_scene.tif"
    arr = np.full((3, 512, 512), 1000, dtype=np.uint16)
    arr[0, 0:128, 0:128] = 2500
    arr[1, 256:384, 0:128] = 2200
    arr[2, 0:128, 256:384] = 2000
    _create_geotiff(tif, [77.5, 12.9, 77.6, 13.0], arr)

    app = create_app(data_dir=tmp_path / "data", watch=False)
    with TestClient(app) as client:
        client.post("/api/geo/ingest", json={"path": str(tif), "site_id": "site-rr", "sensor": "sentinel-2-l2a"})
        hits = client.post("/api/geo/search/text", json={"query": "construction"}).json()["hits"]
        pos_id, neg_id = hits[0]["tile_id"], hits[-1]["tile_id"]

        fb1 = client.post("/api/geo/feedback", json={"investigation_id": "inv-1", "decision": "confirm", "tile_id": pos_id})
        fb2 = client.post("/api/geo/feedback", json={"investigation_id": "inv-1", "decision": "reject", "tile_id": neg_id})
        assert fb1.status_code == 201 and fb2.status_code == 201

        rr = client.post("/api/geo/search/rerank", json={"investigation_id": "inv-1", "query": "construction"})
        assert rr.status_code == 200
        reranked = rr.json()["hits"]
        assert reranked[0]["tile_id"] == pos_id
        assert any(h["suppressed_by_feedback"] for h in reranked)


def test_retrieval_metrics_math_precision_vs_recall():
    from vidra.services.evaluation import compute_retrieval_metrics

    # 10 results returned, 20 total relevant in corpus, 3 hits in top 5 and 6 hits in top 10
    rels = [1, 0, 1, 0, 1, 1, 0, 1, 1, 0]
    m = compute_retrieval_metrics(rels, total_relevant=20)
    assert abs(m["precision_at_5"] - 3 / 5) < 1e-6
    assert abs(m["precision_at_10"] - 6 / 10) < 1e-6
    assert abs(m["recall_at_5"] - 3 / 20) < 1e-6
    assert abs(m["recall_at_10"] - 6 / 20) < 1e-6
    assert m["recall_at_10"] >= m["recall_at_5"]
    assert m["hit_rate_at_5"] == 1.0 and m["hit_rate_at_10"] == 1.0
    assert m["mrr"] == 1.0
