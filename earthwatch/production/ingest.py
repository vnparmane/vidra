"""Sentinel-2 L2A COG ingestion into the Earthwatch catalog store.

Unified path:
STAC search (Earth Search v1) -> windowed COG read + SCL QA -> CogPreprocessor -> store.ingest.
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import numpy as np

from ..domain.errors import ProviderUnavailable
from ..domain.models import SiteInput
from ..providers.earth_search import EarthSearchProvider
from .gis import CogPreprocessor
from .pipeline import ingest_cog

logger = logging.getLogger(__name__)

# Earth Search v1 Sentinel-2 L2A asset keys required by Earthwatch analysis (red, green, nir, swir + SCL QA).
REQUIRED_ASSETS = {
    "red": "red",
    "green": "green",
    "nir": "nir",
    "swir": "swir16",
    "scl": "scl",
}
SENTINEL2_REFLECTANCE_SCALE = 0.0001
SENTINEL2_REFLECTANCE_OFFSET = 0.0
MAX_CLOUD_COVER = 20.0
MAX_COG_WINDOW_PIXELS = 4096 * 4096
DEFAULT_COG_ALLOWED_HOSTS = (
    "earth-search.aws.element84.com",
    "sentinel-cogs.s3.us-west-2.amazonaws.com",
    "e84-earth-search-sentinel-data.s3.us-west-2.amazonaws.com",
)


def _allowed_cog_hosts() -> set[str]:
    extra = os.environ.get("EARTHWATCH_COG_ALLOWED_HOSTS", "")
    configured = {host.strip().lower() for host in extra.split(",") if host.strip()}
    return set(DEFAULT_COG_ALLOWED_HOSTS) | configured


def _validate_cog_href(href: str) -> str:
    if not isinstance(href, str) or not href:
        raise ValueError("COG asset href must be a non-empty HTTPS URL")
    address = urlsplit(href)
    if (
        address.scheme != "https"
        or not address.hostname
        or address.username
        or address.password
        or address.fragment
    ):
        raise ValueError("COG asset href must be an HTTPS URL without credentials or fragments")
    if address.hostname.lower() not in _allowed_cog_hosts():
        raise ValueError(f"COG asset host {address.hostname!r} is not in the allowed host list")
    return href


@dataclass(frozen=True)
class SceneCandidate:
    scene_id: str
    acquired_at: datetime
    bbox: list[float]
    cloud_cover: float
    assets: dict[str, str]


def discover_scenes(
    bbox: list[float],
    start: str,
    end: str,
    *,
    cloud_cover: float = MAX_CLOUD_COVER,
    max_scenes: int = 10,
    transport=None,
) -> list[SceneCandidate]:
    """Search Earth Search STAC v1 for Sentinel-2 L2A scenes with all required spectral + QA assets."""
    SiteInput.validate_bbox(bbox)
    try:
        start_dt = datetime.fromisoformat(start.replace("Z", "+00:00"))
        end_dt = datetime.fromisoformat(end.replace("Z", "+00:00"))
    except (AttributeError, ValueError, TypeError) as error:
        raise ValueError("start and end must be valid ISO-8601 timestamps") from error
    if start_dt.tzinfo is None or end_dt.tzinfo is None or end_dt <= start_dt:
        raise ValueError("start and end must be timezone-aware with end > start")
    search_payload = {
        "collections": ["sentinel-2-l2a"],
        "bbox": bbox,
        "datetime": f"{start}/{end}",
        "limit": min(max(1, max_scenes * 2), 50),
    }
    try:
        with httpx.Client(timeout=20, follow_redirects=False, transport=transport) as client:
            with client.stream("POST", EarthSearchProvider.endpoint, json=search_payload) as response:
                response.raise_for_status()
                data = bytearray()
                for chunk in response.iter_bytes():
                    if len(data) + len(chunk) > EarthSearchProvider.metadata_limit:
                        raise ValueError("Provider metadata exceeds response limit")
                    data.extend(chunk)
        catalog = json.loads(data)
        if not isinstance(catalog, dict) or not isinstance(catalog.get("features"), list):
            raise ValueError("Invalid STAC feature collection")
    except (httpx.HTTPError, ValueError, TypeError) as error:
        raise ProviderUnavailable("Satellite catalog unavailable") from error

    candidates: list[SceneCandidate] = []
    for item in catalog["features"]:
        properties = item.get("properties") or {}
        scene_cloud = properties.get("eo:cloud_cover")
        if scene_cloud is None or not 0 <= float(scene_cloud) <= cloud_cover:
            continue
        item_assets = item.get("assets") or {}
        resolved_assets = {
            band: item_assets[asset_key]["href"]
            for band, asset_key in REQUIRED_ASSETS.items()
            if asset_key in item_assets and isinstance(item_assets[asset_key], dict) and "href" in item_assets[asset_key]
        }
        if len(resolved_assets) < len(REQUIRED_ASSETS):
            logger.warning("Skipping %s: missing one or more required assets %s", item.get("id"), tuple(REQUIRED_ASSETS.values()))
            continue
        try:
            scene_id = item["id"]
            acquired_raw = properties["datetime"]
            if not isinstance(scene_id, str) or not scene_id or not isinstance(acquired_raw, str):
                raise ValueError("Malformed STAC item identity or datetime")
            acquired_at = datetime.fromisoformat(acquired_raw.replace("Z", "+00:00"))
        except (KeyError, ValueError, TypeError) as error:
            raise ProviderUnavailable("Malformed STAC feature metadata") from error
        candidates.append(
            SceneCandidate(
                scene_id=scene_id,
                acquired_at=acquired_at,
                bbox=item.get("bbox") or bbox,
                cloud_cover=float(scene_cloud),
                assets=resolved_assets,
            )
        )
        if len(candidates) >= max_scenes:
            break

    logger.info("Discovered %d Sentinel-2 L2A candidate scenes", len(candidates))
    return candidates


def _reproject_cog_window(src, bbox: list[float], dest: Path, *, resampling_name: str = "bilinear") -> Path:
    """Reproject the intersected AOI window from an open dataset into a 64x64 local GeoTIFF."""
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.warp import reproject, transform_bounds

    resampling = getattr(Resampling, resampling_name)
    src_bounds = transform_bounds("EPSG:4326", src.crs, *bbox, densify_pts=21)
    window = src.window(*src_bounds).round_offsets().round_lengths()
    window = window.intersection(rasterio.windows.Window(0, 0, src.width, src.height))
    if window.width <= 0 or window.height <= 0:
        raise ValueError(f"Asset does not intersect AOI bbox {bbox}")
    if window.width * window.height > MAX_COG_WINDOW_PIXELS:
        raise ValueError(
            f"COG window ({int(window.width)}x{int(window.height)}) exceeds pixel budget of {MAX_COG_WINDOW_PIXELS}"
        )
    data = src.read(1, window=window)
    src_transform = src.window_transform(window)
    dst_shape = (64, 64)
    dst_transform = rasterio.transform.from_bounds(*bbox, dst_shape[1], dst_shape[0])
    if resampling_name == "bilinear":
        source = data.astype(np.float32)
        if src.nodata is not None:
            source = np.where(source == src.nodata, np.nan, source)
        dst_array = np.full(dst_shape, np.nan, dtype=np.float32)
        src_nodata = np.nan
        dst_nodata = np.nan
    else:
        source = data
        dst_array = np.zeros(dst_shape, dtype=data.dtype)
        src_nodata = src.nodata
        dst_nodata = src.nodata
    reproject(
        source=source,
        destination=dst_array,
        src_transform=src_transform,
        src_crs=src.crs,
        src_nodata=src_nodata,
        dst_transform=dst_transform,
        dst_crs="EPSG:4326",
        dst_nodata=dst_nodata,
        resampling=resampling,
    )
    profile = {
        "driver": "GTiff",
        "height": dst_shape[0],
        "width": dst_shape[1],
        "count": 1,
        "dtype": dst_array.dtype,
        "crs": "EPSG:4326",
        "transform": dst_transform,
        "nodata": dst_nodata,
    }
    with rasterio.open(dest, "w", **profile) as dst:
        dst.write(dst_array, 1)
    return dest


def _windowed_cog_subset(href: str, bbox: list[float], dest: Path, *, resampling_name: str = "bilinear") -> Path:
    """Read only the AOI window from a validated remote COG into a compact local GeoTIFF."""
    import rasterio

    _validate_cog_href(href)
    with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", GDAL_CACHEMAX=64):
        with rasterio.open(href) as src:
            return _reproject_cog_window(src, bbox, dest, resampling_name=resampling_name)


def ingest_candidate(
    store,
    site_id: str,
    candidate: SceneCandidate,
    *,
    preprocessor: CogPreprocessor | None = None,
) -> dict:
    """Window-read a STAC candidate's spectral + SCL bands, preprocess via CogPreprocessor, and ingest into store."""
    site = store.site(site_id)
    preprocessor = preprocessor or CogPreprocessor()

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        band_configs = {}
        for band in ("red", "green", "nir", "swir"):
            band_path = _windowed_cog_subset(candidate.assets[band], site["bbox"], tmp / f"{band}.tif", resampling_name="bilinear")
            band_configs[band] = {
                "path": str(band_path),
                "scale": SENTINEL2_REFLECTANCE_SCALE,
                "offset": SENTINEL2_REFLECTANCE_OFFSET,
            }
        qa_path = _windowed_cog_subset(candidate.assets["scl"], site["bbox"], tmp / "scl.tif", resampling_name="nearest")
        config = {
            "metadata": {
                "site_id": site_id,
                "scene_id": candidate.scene_id,
                "sensor": "sentinel-2-l2a",
                "acquired_at": candidate.acquired_at.isoformat(),
                "source": f"earth-search/sentinel-2-l2a/{candidate.scene_id}",
                "bbox": site["bbox"],
                "synthetic": False,
            },
            "bands": band_configs,
            "qa_path": str(qa_path),
            "qa_scheme": "sentinel-2-scl",
            "shape": [64, 64],
        }
        return ingest_cog(store, config, preprocessor=preprocessor)


def ingest_aoi(
    store,
    site_id: str,
    start: str,
    end: str,
    *,
    cloud_cover: float = MAX_CLOUD_COVER,
    max_scenes: int = 5,
    preprocessor: CogPreprocessor | None = None,
    transport=None,
) -> list[dict]:
    """Discover Sentinel-2 L2A scenes for a registered site and ingest them via CogPreprocessor."""
    site = store.site(site_id)
    candidates = discover_scenes(
        site["bbox"],
        start,
        end,
        cloud_cover=cloud_cover,
        max_scenes=max_scenes,
        transport=transport,
    )
    results = []
    for candidate in candidates:
        results.append(ingest_candidate(store, site_id, candidate, preprocessor=preprocessor))
    return results
