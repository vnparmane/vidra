"""Tests for the Sentinel-2 geospatial intelligence & multi-class change-detection pipeline."""
import json
from pathlib import Path

import httpx
import numpy as np
from fastapi.testclient import TestClient

from vidra.api.app import create_app
from vidra.services.geo_intelligence import (
    CHANGE_CLASSES,
    GeoIntelligenceService,
    compute_aoi_area_ha,
    compute_spectral_products,
    detect_multiclass_changes,
    polygon_to_bbox,
    rasterize_polygon_mask,
    render_layer_png,
)


AOI_POLY = {
    "type": "Polygon",
    "coordinates": [[[77.58, 12.94], [77.62, 12.94], [77.62, 12.98], [77.58, 12.98], [77.58, 12.94]]],
}


def _make_scene_arrays(mode: str, shape=(64, 64)):
    h, w = shape
    scl = np.full(shape, 4, dtype=np.uint8)
    # Base healthy vegetation everywhere
    red = np.full(shape, 400, dtype=np.float32)
    green = np.full(shape, 650, dtype=np.float32)
    blue = np.full(shape, 350, dtype=np.float32)
    nir = np.full(shape, 3800, dtype=np.float32)
    swir = np.full(shape, 1200, dtype=np.float32)

    if mode == "baseline":
        # Water pond in bottom-right quadrant
        red[40:56, 40:56] = 300
        green[40:56, 40:56] = 900
        blue[40:56, 40:56] = 700
        nir[40:56, 40:56] = 200
        swir[40:56, 40:56] = 150
        scl[40:56, 40:56] = 6
        # Built-up structure in top-right quadrant (demolished in 'changed')
        red[8:16, 40:48] = 2100
        green[8:16, 40:48] = 2000
        blue[8:16, 40:48] = 1900
        nir[8:16, 40:48] = 1800
        swir[8:16, 40:48] = 2900
        scl[8:16, 40:48] = 5
    elif mode == "changed":
        # Urban expansion + new construction + vegetation loss + infrastructure in top-left quadrant
        red[8:28, 8:28] = 1800
        green[8:28, 8:28] = 1700
        blue[8:28, 8:28] = 1600
        nir[8:28, 8:28] = 1900
        swir[8:28, 8:28] = 2900
        scl[8:28, 8:28] = 5
        # Water body expansion in bottom-right
        red[34:58, 34:58] = 280
        green[34:58, 34:58] = 950
        blue[34:58, 34:58] = 750
        nir[34:58, 34:58] = 180
        swir[34:58, 34:58] = 120
        scl[34:58, 34:58] = 6

    return {"red": red, "green": green, "blue": blue, "nir": nir, "swir": swir, "scl": scl}


def test_polygon_bbox_area_and_mask():
    bbox = polygon_to_bbox(AOI_POLY)
    assert bbox == [77.58, 12.94, 77.62, 12.98]
    area_ha = compute_aoi_area_ha(AOI_POLY, bbox)
    assert 1800 < area_ha < 2100
    mask = rasterize_polygon_mask(AOI_POLY, bbox, (64, 64))
    assert mask.shape == (64, 64)
    assert mask.all()


def test_multiclass_change_detection_and_png_rendering():
    bbox = polygon_to_bbox(AOI_POLY)
    poly_mask = rasterize_polygon_mask(AOI_POLY, bbox, (64, 64))

    def _scale(raw):
        out = {k: v / 10000.0 for k, v in raw.items() if k != "scl"}
        out["scl"] = raw["scl"]
        out["valid"] = np.isin(raw["scl"], [4, 5, 6, 7, 11]) & poly_mask
        return out

    base_arr = _scale(_make_scene_arrays("baseline"))
    tgt_arr = _scale(_make_scene_arrays("changed"))
    base_prod = compute_spectral_products(base_arr)
    tgt_prod = compute_spectral_products(tgt_arr)

    masks, metrics = detect_multiclass_changes(base_arr, base_prod, tgt_arr, tgt_prod, poly_mask, bbox)
    for key in CHANGE_CLASSES:
        assert key in masks
        assert metrics[key]["pixels"] > 0, f"Expected {key} to detect synthetic change"
        assert metrics[key]["area_ha"] > 0

    for layer in ["true_color", "false_color", "ndvi", "ndwi", "ndbi", *CHANGE_CLASSES.keys()]:
        png = render_layer_png(layer, tgt_arr, tgt_prod, polygon_mask=poly_mask, change_masks=masks)
        assert png.startswith(b"\x89PNG")


def test_geo_api_routes_end_to_end(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("VIDRA_ALLOW_INSECURE_DEV", "1")
    stac_response = {
        "type": "FeatureCollection",
        "features": [
            {
                "id": "S2A_TEST_20250110",
                "collection": "sentinel-2-l2a",
                "bbox": [77.5, 12.9, 77.7, 13.0],
                "properties": {
                    "datetime": "2025-01-10T05:15:00Z",
                    "eo:cloud_cover": 4.2,
                    "platform": "sentinel-2a",
                    "view:sun_elevation": 52.1,
                },
                "assets": {
                    k: {"href": f"https://earth-search.aws.element84.com/test/20250110/{k}.tif"}
                    for k in ("red", "green", "blue", "nir", "swir16", "scl")
                },
            },
            {
                "id": "S2B_TEST_20260115",
                "collection": "sentinel-2-l2a",
                "bbox": [77.5, 12.9, 77.7, 13.0],
                "properties": {
                    "datetime": "2026-01-15T05:15:00Z",
                    "eo:cloud_cover": 6.8,
                    "platform": "sentinel-2b",
                    "view:sun_elevation": 51.4,
                },
                "assets": {
                    k: {"href": f"https://earth-search.aws.element84.com/test/20260115/{k}.tif"}
                    for k in ("red", "green", "blue", "nir", "swir16", "scl")
                },
            },
        ],
    }

    transport = httpx.MockTransport(lambda req: httpx.Response(200, json=stac_response))
    base_raw = _make_scene_arrays("baseline", shape=(160, 160))
    chg_raw = _make_scene_arrays("changed", shape=(160, 160))

    def fake_reader(href: str, bbox, shape, resampling_name):
        dataset = base_raw if "20250110" in href else chg_raw
        band_name = Path(href).stem
        if band_name == "swir16":
            band_name = "swir"
        return dataset[band_name]

    app = create_app(data_dir=tmp_path / "data", watch=False)
    app.state.geo_service = GeoIntelligenceService(
        cache_dir=tmp_path / "cache",
        transport=transport,
        band_reader=fake_reader,
    )

    with TestClient(app) as client:
        disc_res = client.post(
            "/api/geo/discover",
            json={
                "geometry": AOI_POLY,
                "start": "2025-01-01T00:00:00Z",
                "end": "2026-12-01T00:00:00Z",
                "max_cloud": 20,
            },
        )
        assert disc_res.status_code == 200
        disc_data = disc_res.json()
        assert len(disc_data["scenes"]) == 2

        an_res = client.post(
            "/api/geo/analyze",
            json={"geometry": AOI_POLY, "scenes": disc_data["scenes"]},
        )
        assert an_res.status_code == 200
        an_data = an_res.json()
        aid = an_data["analysis_id"]
        assert len(an_data["observations"]) == 2

        lyr_res = client.get(
            f"/api/geo/analyses/{aid}/layers/urban_expansion",
            params={"scene_id": "S2B_TEST_20260115"},
        )
        assert lyr_res.status_code == 200
        assert lyr_res.headers["content-type"] == "image/png"
        assert lyr_res.content.startswith(b"\x89PNG")

        exp_res = client.get(f"/api/geo/analyses/{aid}/export")
        assert exp_res.status_code == 200
        fc = json.loads(exp_res.content)
        assert fc["type"] == "FeatureCollection"
        assert len(fc["features"]) >= 1


def test_nl_query_parser_and_semantic_search_and_reviews(tmp_path: Path, monkeypatch):
    import io
    from PIL import Image
    from vidra.services.semantic_geo import parse_geo_query

    monkeypatch.setenv("VIDRA_ALLOW_INSECURE_DEV", "1")
    parsed = parse_geo_query("Find newly constructed buildings near rivers between January 2023 and December 2025")
    assert "new_construction" in parsed["intents"]
    assert "near_water" in parsed["spatial_context"]
    assert parsed["start_date"].startswith("2023-01-01")
    assert parsed["end_date"].startswith("2025-12-31")

    stac_response = {
        "type": "FeatureCollection",
        "features": [
            {
                "id": "S2A_TEST_20230210",
                "collection": "sentinel-2-l2a",
                "bbox": [77.5, 12.9, 77.7, 13.0],
                "properties": {"datetime": "2023-02-10T05:15:00Z", "eo:cloud_cover": 3.0, "platform": "sentinel-2a"},
                "assets": {k: {"href": f"https://earth-search.aws.element84.com/test/20230210/{k}.tif"} for k in ("red", "green", "blue", "nir", "swir16", "scl")},
            },
            {
                "id": "S2B_TEST_20251115",
                "collection": "sentinel-2-l2a",
                "bbox": [77.5, 12.9, 77.7, 13.0],
                "properties": {"datetime": "2025-11-15T05:15:00Z", "eo:cloud_cover": 5.0, "platform": "sentinel-2b"},
                "assets": {k: {"href": f"https://earth-search.aws.element84.com/test/20251115/{k}.tif"} for k in ("red", "green", "blue", "nir", "swir16", "scl")},
            },
        ],
    }
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json=stac_response))
    base_raw = _make_scene_arrays("baseline", shape=(160, 160))
    chg_raw = _make_scene_arrays("changed", shape=(160, 160))

    def fake_reader(href: str, bbox, shape, resampling_name):
        dataset = base_raw if "20230210" in href else chg_raw
        band_name = Path(href).stem
        return dataset["swir" if band_name == "swir16" else band_name]

    app = create_app(data_dir=tmp_path / "data", watch=False)
    app.state.geo_service = GeoIntelligenceService(cache_dir=tmp_path / "cache", transport=transport, band_reader=fake_reader)

    with TestClient(app) as client:
        # 1. Discover & analyze to populate patch embeddings
        disc = client.post("/api/geo/discover", json={"geometry": AOI_POLY, "start": "2023-01-01T00:00:00Z", "end": "2025-12-31T23:59:59Z"}).json()
        an = client.post("/api/geo/analyze", json={"geometry": AOI_POLY, "scenes": disc["scenes"]}).json()
        aid = an["analysis_id"]
        assert an["indexed_patches"] > 0
        latest = an["observations"][-1]
        assert len(latest["ranked_changes"]) > 0
        assert 0.0 < latest["ranked_changes"][0]["confidence_score"] <= 1.0
        assert latest["ranked_changes"][0]["first_appeared_at"] == "2025-11-15"

        # 2. Natural-language search
        s_res = client.post("/api/geo/search", json={
            "query": "Find newly constructed buildings near rivers between January 2023 and December 2025",
            "geometry": AOI_POLY,
        })
        assert s_res.status_code == 200
        s_data = s_res.json()
        assert "new_construction" in s_data["parsed_query"]["intents"]
        assert len(s_data["patch_matches"]) > 0

        # 3. Reference-image upload search
        buf = io.BytesIO()
        Image.new("RGB", (64, 64), color=(140, 120, 110)).save(buf, format="PNG")
        buf.seek(0)
        img_res = client.post(
            "/api/geo/search/by-image",
            content=buf.getvalue(),
            headers={"Content-Type": "image/png"},
        )
        assert img_res.status_code == 200
        assert len(img_res.json()["matches"]) > 0

        # 4. Similarity clustering
        clust_res = client.post("/api/geo/similarity/discover")
        assert clust_res.status_code == 200
        assert len(clust_res.json()["clusters"]) >= 2

        # 5. Confirm/Reject review & Markdown report
        rev_res = client.post(f"/api/geo/analyses/{aid}/reviews", json={
            "change_class": "new_construction",
            "decision": "confirmed",
            "note": "Verified new structures near river",
            "confidence_score": 0.91,
        })
        assert rev_res.status_code == 201
        rep_res = client.get(f"/api/geo/analyses/{aid}/report")
        assert rep_res.status_code == 200
        assert "CONFIRMED" in rep_res.text


def test_semantic_geo_parser_variants():
    import pytest
    from vidra.services.semantic_geo import parse_geo_query

    iso_range = parse_geo_query(
        "Detect new construction near water from 2023-02-01 to 2024-06-30"
    )
    assert "new_construction" in iso_range["intents"]
    assert "near_water" in iso_range["spatial_context"]
    assert iso_range["start_date"] == "2023-02-01T00:00:00Z"
    assert iso_range["end_date"] == "2024-06-30T23:59:59Z"

    full_range = parse_geo_query(
        "Find deforestation between January 15, 2022 and December 31, 2024"
    )
    assert "vegetation_loss" in full_range["intents"]
    assert full_range["start_date"] == "2022-01-15T00:00:00Z"
    assert full_range["end_date"] == "2024-12-31T23:59:59Z"

    same_year = parse_geo_query("monitor urban expansion from March to June 2024")
    assert same_year["start_date"] == "2024-03-01T00:00:00Z"
    assert same_year["end_date"] == "2024-06-30T23:59:59Z"

    quarter = parse_geo_query("highway construction in Q2 2024")
    assert "infrastructure_development" in quarter["intents"]
    assert "new_construction" in quarter["intents"]
    assert quarter["start_date"] == "2024-04-01T00:00:00Z"
    assert quarter["end_date"] == "2024-06-30T23:59:59Z"

    single_year = parse_geo_query("logging in forests during 2023")
    assert "vegetation_loss" in single_year["intents"]
    assert "vegetated" in single_year["spatial_context"]
    assert single_year["start_date"] == "2023-01-01T00:00:00Z"
    assert single_year["end_date"] == "2023-12-31T23:59:59Z"

    iso_year = parse_geo_query("2024-2025 flood changes near the coast")
    assert iso_year["start_date"] == "2024-01-01T00:00:00Z"
    assert iso_year["end_date"] == "2025-12-31T23:59:59Z"
    assert "water_body_change" in iso_year["intents"]
    assert "near_water" in iso_year["spatial_context"]

    relative = parse_geo_query("past six months of road construction near the river")
    assert relative["start_date"] < relative["end_date"]
    assert relative["end_date"].endswith("T23:59:59Z")
    assert "near_water" in relative["spatial_context"]

    after_before = parse_geo_query("urban sprawl after 2020 before 2024")
    assert after_before["start_date"] == "2021-01-01T00:00:00Z"
    assert after_before["end_date"] == "2023-12-31T23:59:59Z"

    landsat = parse_geo_query("Landsat land use change since June 2023")
    assert landsat["sensor"] == "landsat-c2-l2"
    assert landsat["start_date"] == "2023-06-01T00:00:00Z"

    with pytest.raises(ValueError):
        parse_geo_query("")
    with pytest.raises(ValueError):
        parse_geo_query("before 2020 after 2024")
    with pytest.raises(ValueError):
        parse_geo_query("x" * 2001)
