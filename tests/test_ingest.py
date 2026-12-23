from datetime import datetime, timezone
import json

import httpx
import numpy as np
import pytest

from earthwatch.domain.errors import ProviderUnavailable
from earthwatch.production.ingest import (
    MAX_COG_WINDOW_PIXELS,
    SceneCandidate,
    _reproject_cog_window,
    _validate_cog_href,
    _windowed_cog_subset,
    discover_scenes,
    ingest_aoi,
    ingest_candidate,
)


@pytest.mark.parametrize(
    "bad_href",
    [
        "",
        "/etc/passwd",
        "file:///etc/passwd",
        "http://earth-search.aws.element84.com/scene.tif",
        "https://user:pass@earth-search.aws.element84.com/scene.tif",
        "https://earth-search.aws.element84.com/scene.tif#frag",
        "https://169.254.169.254/latest/meta-data/",
        "https://untrusted.example.com/scene.tif",
    ],
)
def test_validate_cog_href_rejects_unsafe_or_untrusted_urls(bad_href, tmp_path):
    with pytest.raises(ValueError):
        _validate_cog_href(bad_href)
    with pytest.raises(ValueError):
        _windowed_cog_subset(bad_href, [77.5, 12.9, 77.6, 13.0], tmp_path / "out.tif")


def test_validate_cog_href_accepts_default_and_configured_hosts(monkeypatch):
    allowed = "https://sentinel-cogs.s3.us-west-2.amazonaws.com/sentinel-s2-l2a-cogs/1/B04.tif"
    assert _validate_cog_href(allowed) == allowed

    monkeypatch.setenv("EARTHWATCH_COG_ALLOWED_HOSTS", "cogs.internal.example")
    custom = "https://cogs.internal.example/tile.tif"
    assert _validate_cog_href(custom) == custom


def test_reproject_cog_window_rejects_oversized_window(tmp_path):
    class FakeWindow:
        width = 5000
        height = 5000

        def round_offsets(self):
            return self

        def round_lengths(self):
            return self

        def intersection(self, other):
            return self

    class FakeSrc:
        crs = "EPSG:4326"
        width = 5000
        height = 5000

        def window(self, *args):
            return FakeWindow()

    rasterio = pytest.importorskip("rasterio")
    assert MAX_COG_WINDOW_PIXELS == 4096 * 4096
    with pytest.raises(ValueError, match="exceeds pixel budget"):
        _reproject_cog_window(FakeSrc(), [77.5, 12.9, 77.6, 13.0], tmp_path / "out.tif")


def test_reproject_cog_window_masks_nodata_for_bilinear(tmp_path):
    rasterio = pytest.importorskip("rasterio")
    from rasterio.transform import from_bounds

    bbox = [77.5, 12.9, 77.6, 13.0]
    src_path = tmp_path / "src.tif"
    dst_path = tmp_path / "dst.tif"
    data = np.full((64, 64), 2000, dtype=np.uint16)
    data[:, :32] = 0

    with rasterio.open(
        src_path,
        "w",
        driver="GTiff",
        height=64,
        width=64,
        count=1,
        dtype="uint16",
        crs="EPSG:4326",
        transform=from_bounds(*bbox, 64, 64),
        nodata=0,
    ) as src:
        src.write(data, 1)

    with rasterio.open(src_path) as src:
        _reproject_cog_window(src, bbox, dst_path, resampling_name="bilinear")

    with rasterio.open(dst_path) as dst:
        out = dst.read(1)
        assert dst.nodata is None or np.isnan(dst.nodata)
        assert np.isnan(out[:, :30]).all()
        assert np.allclose(out[:, 34:], 2000.0)


def test_discover_scenes_validates_timestamps_and_malformed_items():
    with pytest.raises(ValueError, match="ISO-8601"):
        discover_scenes([77.5, 12.9, 77.6, 13.0], "not-a-date", "2024-06-01T00:00:00Z")
    with pytest.raises(ValueError, match="timezone-aware"):
        discover_scenes([77.5, 12.9, 77.6, 13.0], "2024-06-01T00:00:00Z", "2024-01-01T00:00:00Z")

    def bad_item(_request):
        payload = {
            "type": "FeatureCollection",
            "features": [
                {
                    "id": "",
                    "properties": {"eo:cloud_cover": 5.0, "datetime": "2024-03-01T00:00:00Z"},
                    "assets": {
                        key: {"href": f"https://earth-search.aws.element84.com/{key}.tif"}
                        for key in ("red", "green", "nir", "swir16", "scl")
                    },
                }
            ],
        }
        return httpx.Response(200, json=payload)

    with pytest.raises(ProviderUnavailable, match="Malformed STAC"):
        discover_scenes(
            [77.5, 12.9, 77.6, 13.0],
            "2024-01-01T00:00:00Z",
            "2024-06-01T00:00:00Z",
            transport=httpx.MockTransport(bad_item),
        )


def test_ingest_candidate_and_ingest_aoi_with_mocked_cog(monkeypatch, tmp_path):
    rasterio = pytest.importorskip("rasterio")
    from rasterio.transform import from_bounds
    from earthwatch.composition import Store
    from earthwatch.config import Settings
    from earthwatch.domain.models import SiteInput

    store = Store(settings=Settings(data_dir=str(tmp_path / "data"), watch=False))
    site = store.create_site(SiteInput(name="Test AOI", bbox=[77.5, 12.9, 77.6, 13.0]))

    def fake_subset(href, bbox, dest, *, resampling_name="bilinear"):
        data = np.full((64, 64), 4 if resampling_name == "nearest" else 2000, dtype=np.uint16)
        with rasterio.open(
            dest,
            "w",
            driver="GTiff",
            height=64,
            width=64,
            count=1,
            dtype="uint16",
            crs="EPSG:4326",
            transform=from_bounds(*bbox, 64, 64),
        ) as dst:
            dst.write(data, 1)
        return dest

    monkeypatch.setattr("earthwatch.production.ingest._windowed_cog_subset", fake_subset)

    candidate = SceneCandidate(
        scene_id="S2A_TEST_001",
        acquired_at=datetime(2024, 3, 1, tzinfo=timezone.utc),
        bbox=site["bbox"],
        cloud_cover=5.0,
        assets={
            band: f"https://earth-search.aws.element84.com/{band}.tif"
            for band in ("red", "green", "nir", "swir", "scl")
        },
    )
    single = ingest_candidate(store, site["site_id"], candidate)
    assert single["scene"]["scene_id"] == "S2A_TEST_001"

    def stac_response(_request):
        return httpx.Response(
            200,
            json={
                "type": "FeatureCollection",
                "features": [
                    {
                        "id": "S2A_TEST_002",
                        "bbox": site["bbox"],
                        "properties": {"eo:cloud_cover": 4.0, "datetime": "2024-03-10T00:00:00Z"},
                        "assets": {
                            key: {"href": f"https://earth-search.aws.element84.com/{key}.tif"}
                            for key in ("red", "green", "nir", "swir16", "scl")
                        },
                    }
                ],
            },
        )

    results = ingest_aoi(
        store,
        site["site_id"],
        "2024-01-01T00:00:00Z",
        "2024-06-01T00:00:00Z",
        transport=httpx.MockTransport(stac_response),
    )
    assert len(results) == 1
    assert results[0]["scene"]["scene_id"] == "S2A_TEST_002"
    assert results[0]["scene"]["sensor"] == "sentinel-2-l2a"
