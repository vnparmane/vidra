"""Real Sentinel-2 L2A geospatial intelligence & multi-class change detection service.

Connects to Element 84 Earth Search STAC v1, performs windowed COG reads of
Sentinel-2 L2A spectral bands + Scene Classification Layer (SCL), clips to
analyst-defined AOI polygons, and computes 6 change-detection layers + PNG
raster overlays + GeoJSON hotspot clusters.
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import math
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import numpy as np
from PIL import Image
from scipy import ndimage

from ..domain.errors import NotFound, ProviderUnavailable
from ..domain.models import SiteInput
from ..domain.quality import mask_sentinel2_scl, reproject_to_canonical_grid
from ..domain.spectral import normalized_difference
from ..production.gis import measure_registration, shift_grid
from ..production.ingest import (
    SENTINEL2_REFLECTANCE_OFFSET,
    SENTINEL2_REFLECTANCE_SCALE,
    _validate_cog_href,
)
from ..providers.earth_search import EarthSearchProvider

logger = logging.getLogger(__name__)

GEO_ASSETS = {
    "red": "red",
    "green": "green",
    "blue": "blue",
    "nir": "nir",
    "swir": "swir16",
    "scl": "scl",
}

CHANGE_CLASSES: dict[str, dict[str, Any]] = {
    "urban_expansion": {
        "label": "Urban Expansion",
        "color": [249, 115, 22, 215],  # Tactical Orange
        "hex": "#f97316",
        "description": "Sustained impervious built-up expansion into vegetated or pervious land (ΔNDBI ≥ +0.10, ΔNDVI ≤ -0.06).",
    },
    "new_construction": {
        "label": "New Construction",
        "color": [239, 68, 68, 220],  # Alert Red
        "hex": "#ef4444",
        "description": "Active clearing, grading, or new structure signatures (ΔBSI ≥ +0.10 or ΔNDBI ≥ +0.14 with albedo rise).",
    },
    "vegetation_loss": {
        "label": "Vegetation Loss",
        "color": [234, 179, 8, 210],  # Amber Gold
        "hex": "#eab308",
        "description": "Significant canopy or vegetation cover decline (ΔNDVI ≤ -0.16 from vegetated baseline).",
    },
    "land_use_change": {
        "label": "Land-Use Change",
        "color": [168, 85, 247, 200],  # Violet
        "hex": "#a855f7",
        "description": "Discrete land-cover class transition across water, dense/sparse vegetation, bare soil, and built-up classes.",
    },
    "water_body_change": {
        "label": "Water-Body Changes",
        "color": [6, 182, 212, 220],  # Cyan
        "hex": "#06b6d4",
        "description": "Surface water expansion, shoreline shift, or reservoir recession (|ΔNDWI| ≥ 0.14).",
    },
    "infrastructure_development": {
        "label": "Infrastructure Development",
        "color": [59, 130, 246, 215],  # Cobalt Blue
        "hex": "#3b82f6",
        "description": "Cleared corridors, paved surfaces, roads, and high-albedo impervious pads (ΔNDBI ≥ +0.09, ΔAlbedo ≥ +0.02).",
    },
    "feature_disappearance": {
        "label": "Feature Disappearance",
        "color": [236, 72, 153, 215],  # Magenta Pink
        "hex": "#ec4899",
        "description": "Demolished structures, removed built-up footprints, or cleared impervious features (ΔNDBI ≤ -0.12, ΔAlbedo ≤ -0.02).",
    },
}

MAX_AOI_SPAN_DEG = 0.6
DEFAULT_GRID_SHAPE = (160, 160)


def polygon_to_bbox(geometry: dict[str, Any]) -> list[float]:
    if not isinstance(geometry, dict) or geometry.get("type") != "Polygon":
        raise ValueError("AOI geometry must be a GeoJSON Polygon")
    rings = geometry.get("coordinates")
    if not isinstance(rings, list) or not rings or not isinstance(rings[0], list) or len(rings[0]) < 4:
        raise ValueError("AOI Polygon must have at least 4 coordinates in its outer ring")
    xs = [float(pt[0]) for pt in rings[0]]
    ys = [float(pt[1]) for pt in rings[0]]
    bbox = [min(xs), min(ys), max(xs), max(ys)]
    SiteInput.validate_bbox(bbox)
    if (bbox[2] - bbox[0]) > MAX_AOI_SPAN_DEG or (bbox[3] - bbox[1]) > MAX_AOI_SPAN_DEG:
        raise ValueError(f"AOI span must be <= {MAX_AOI_SPAN_DEG}° (~65 km) for interactive COG analysis")
    return bbox


def compute_aoi_area_ha(geometry: dict[str, Any], bbox: list[float]) -> float:
    """Approximate geodesic area of a WGS84 polygon in hectares via shoelace on local meters."""
    rings = geometry["coordinates"][0]
    mid_lat = math.radians((bbox[1] + bbox[3]) / 2.0)
    m_per_deg_lat = 111_132.92 - 559.82 * math.cos(2 * mid_lat)
    m_per_deg_lon = 111_412.84 * math.cos(mid_lat)
    pts = [(float(p[0]) * m_per_deg_lon, float(p[1]) * m_per_deg_lat) for p in rings]
    area_m2 = 0.5 * abs(sum(pts[i][0] * pts[i + 1][1] - pts[i + 1][0] * pts[i][1] for i in range(len(pts) - 1)))
    return round(area_m2 / 10_000.0, 2)


def rasterize_polygon_mask(geometry: dict[str, Any], bbox: list[float], shape: tuple[int, int]) -> np.ndarray:
    """Rasterize a GeoJSON Polygon into a boolean mask of shape (H, W) aligned to EPSG:4326 bbox."""
    from rasterio.features import geometry_mask
    from rasterio.transform import from_bounds

    transform = from_bounds(*bbox, width=shape[1], height=shape[0])
    # geometry_mask returns True *outside* geometry when invert=False; invert=True gives True inside
    return geometry_mask([geometry], out_shape=shape, transform=transform, invert=True, all_touched=True)


def pixel_area_ha(bbox: list[float], shape: tuple[int, int]) -> float:
    mid_lat = math.radians((bbox[1] + bbox[3]) / 2.0)
    m_per_deg_lat = 111_132.92 - 559.82 * math.cos(2 * mid_lat)
    m_per_deg_lon = 111_412.84 * math.cos(mid_lat)
    width_m = (bbox[2] - bbox[0]) * m_per_deg_lon
    height_m = (bbox[3] - bbox[1]) * m_per_deg_lat
    return (width_m * height_m) / (shape[0] * shape[1]) / 10_000.0


def discover_aoi_scenes(
    geometry: dict[str, Any],
    start: str,
    end: str,
    *,
    max_cloud: float = 25.0,
    max_scenes: int = 12,
    transport=None,
) -> dict[str, Any]:
    """Query Element 84 Earth Search STAC v1 for real Sentinel-2 L2A scenes covering the AOI."""
    bbox = polygon_to_bbox(geometry)
    try:
        start_dt = datetime.fromisoformat(start.replace("Z", "+00:00"))
        end_dt = datetime.fromisoformat(end.replace("Z", "+00:00"))
    except (AttributeError, ValueError, TypeError) as error:
        raise ValueError("start and end must be valid ISO-8601 timestamps") from error
    if start_dt.tzinfo is None:
        start_dt = start_dt.replace(tzinfo=timezone.utc)
    if end_dt.tzinfo is None:
        end_dt = end_dt.replace(tzinfo=timezone.utc)
    if end_dt <= start_dt:
        raise ValueError("end date must be after start date")

    search_payload = {
        "collections": ["sentinel-2-l2a"],
        "intersects": geometry,
        "datetime": f"{start_dt.isoformat()}/{end_dt.isoformat()}",
        "query": {"eo:cloud_cover": {"lte": float(max_cloud)}},
        "limit": 60,
        "sortby": [{"field": "properties.datetime", "direction": "asc"}],
    }
    try:
        with httpx.Client(timeout=25, follow_redirects=False, transport=transport) as client:
            with client.stream("POST", EarthSearchProvider.endpoint, json=search_payload) as response:
                response.raise_for_status()
                data = bytearray()
                for chunk in response.iter_bytes():
                    if len(data) + len(chunk) > EarthSearchProvider.metadata_limit:
                        raise ValueError("STAC provider response exceeded limit")
                    data.extend(chunk)
        catalog = json.loads(data)
        if not isinstance(catalog, dict) or not isinstance(catalog.get("features"), list):
            raise ValueError("Invalid STAC feature collection")
    except (httpx.HTTPError, ValueError, TypeError) as error:
        raise ProviderUnavailable(f"Satellite STAC catalog unavailable: {error}") from error

    by_date: dict[str, dict[str, Any]] = {}
    for item in catalog["features"]:
        props = item.get("properties") or {}
        assets = item.get("assets") or {}
        resolved = {}
        for band, key in GEO_ASSETS.items():
            entry = assets.get(key)
            if isinstance(entry, dict) and isinstance(entry.get("href"), str):
                resolved[band] = entry["href"]
        if len(resolved) < len(GEO_ASSETS):
            continue
        cloud = props.get("eo:cloud_cover")
        if cloud is None:
            continue
        cloud = float(cloud)
        if not (0.0 <= cloud <= max_cloud):
            continue
        acquired_raw = props.get("datetime")
        scene_id = item.get("id")
        if not scene_id or not acquired_raw:
            continue
        day_key = acquired_raw[:10]
        # Keep the clearest scene per UTC day
        if day_key in by_date and by_date[day_key]["cloud_cover"] <= cloud:
            continue
        mgrs = props.get("s2:mgrs_tile") or (
            f"{props.get('mgrs:utm_zone', '')}{props.get('mgrs:latitude_band', '')}{props.get('mgrs:grid_square', '')}"
        )
        by_date[day_key] = {
            "scene_id": scene_id,
            "acquired_at": acquired_raw,
            "date": day_key,
            "cloud_cover": round(cloud, 2),
            "platform": props.get("platform", "sentinel-2"),
            "constellation": props.get("constellation", "sentinel-2"),
            "sun_elevation": props.get("view:sun_elevation"),
            "sun_azimuth": props.get("view:sun_azimuth"),
            "mgrs_tile": mgrs or None,
            "processing_baseline": props.get("s2:processing_baseline"),
            "bbox": item.get("bbox") or bbox,
            "collection": item.get("collection", "sentinel-2-l2a"),
            "provider": "Element 84 Earth Search STAC v1",
            "assets": resolved,
        }

    scenes = sorted(by_date.values(), key=lambda s: s["acquired_at"])
    if len(scenes) > max_scenes:
        # Evenly sample across the full historical range so baseline & recent dates are represented
        indices = np.linspace(0, len(scenes) - 1, max_scenes, dtype=int)
        scenes = [scenes[int(i)] for i in dict.fromkeys(indices)]

    return {
        "bbox": bbox,
        "aoi_area_ha": compute_aoi_area_ha(geometry, bbox),
        "provider": "Element 84 Earth Search STAC v1",
        "collection": "sentinel-2-l2a",
        "total_matched": len(by_date),
        "scenes": scenes,
    }


def _read_cog_band(href: str, bbox: list[float], shape: tuple[int, int], resampling_name: str) -> np.ndarray:
    _validate_cog_href(href)
    return reproject_to_canonical_grid(href, bbox, shape, resampling_name=resampling_name, windowed=True)


def load_scene_arrays(
    scene_meta: dict[str, Any],
    bbox: list[float],
    polygon_mask: np.ndarray,
    *,
    shape: tuple[int, int] = DEFAULT_GRID_SHAPE,
    cache_dir: Path | None = None,
    band_reader=None,
) -> dict[str, np.ndarray]:
    """Load, scale, cloud-mask, and cache Sentinel-2 L2A bands for an AOI."""
    bbox_hash = hashlib.sha256(json.dumps([round(v, 6) for v in bbox]).encode()).hexdigest()[:12]
    cache_path = cache_dir / f"{scene_meta['scene_id']}_{bbox_hash}_{shape[0]}x{shape[1]}.npz" if cache_dir else None

    raw_bands: dict[str, np.ndarray] = {}
    if cache_path is not None and cache_path.exists():
        with np.load(cache_path) as data:
            for key in GEO_ASSETS:
                raw_bands[key] = data[key]
    else:
        reader = band_reader or _read_cog_band
        assets = scene_meta["assets"]
        with ThreadPoolExecutor(max_workers=6) as pool:
            futures = {
                band: pool.submit(
                    reader,
                    assets[band],
                    bbox,
                    shape,
                    "nearest" if band == "scl" else "bilinear",
                )
                for band in GEO_ASSETS
            }
            for band, fut in futures.items():
                raw_bands[band] = fut.result()
        if cache_path is not None:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            np.savez_compressed(cache_path, **raw_bands)

    scl = raw_bands["scl"]
    scl_valid = mask_sentinel2_scl(scl, dilate_pixels=0)
    valid = scl_valid & polygon_mask
    scaled: dict[str, np.ndarray] = {}
    for band in ("red", "green", "blue", "nir", "swir"):
        arr = raw_bands[band].astype(np.float32) * SENTINEL2_REFLECTANCE_SCALE + SENTINEL2_REFLECTANCE_OFFSET
        finite = np.isfinite(arr) & (arr >= 0.0) & (arr <= 1.2)
        valid &= finite
        scaled[band] = np.clip(np.where(finite, arr, 0.0), 0.0, 1.0).astype(np.float32)

    # Additional false-positive gates: atmospheric haze (high blue, low NIR-red contrast) and deep cloud shadow
    haze_mask = (scaled["blue"] > 0.22) & (scaled["nir"] - scaled["red"] < 0.08) & (scl != 5)
    shadow_mask = (scaled["nir"] < 0.035) & (scaled["swir"] < 0.035) & (scl != 6)
    valid &= ~haze_mask & ~shadow_mask

    scaled["scl"] = scl
    scaled["valid"] = valid
    return scaled


def compute_spectral_products(arrays: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    """Compute NDVI, NDBI, NDWI, MNDWI, BSI, albedo, and discrete land-cover classification."""
    red = arrays["red"]
    green = arrays["green"]
    blue = arrays["blue"]
    nir = arrays["nir"]
    swir = arrays["swir"]
    valid = arrays["valid"]

    ndvi = normalized_difference(nir, red)
    ndbi = normalized_difference(swir, nir)
    ndwi = normalized_difference(green, nir)
    mndwi = normalized_difference(green, swir)
    bsi_num = (swir + red) - (nir + blue)
    bsi_den = (swir + red) + (nir + blue)
    bsi = np.divide(bsi_num, bsi_den, out=np.zeros_like(bsi_den, dtype=np.float32), where=np.abs(bsi_den) > 1e-6)
    albedo = ((red + green + blue) / 3.0).astype(np.float32)

    # Discrete land cover: 1=water, 2=dense_veg, 3=sparse_veg, 4=built_up, 5=bare_soil
    land_cover = np.zeros(red.shape, dtype=np.uint8)
    land_cover[valid] = 5  # bare soil default
    land_cover[valid & (ndbi >= 0.0) & (ndvi < 0.25)] = 4
    land_cover[valid & (ndvi >= 0.20) & (ndvi < 0.45)] = 3
    land_cover[valid & (ndvi >= 0.45)] = 2
    land_cover[valid & ((ndwi >= 0.05) | (mndwi >= 0.10))] = 1

    return {
        "ndvi": ndvi,
        "ndbi": ndbi,
        "ndwi": ndwi,
        "mndwi": mndwi,
        "bsi": bsi,
        "albedo": albedo,
        "land_cover": land_cover,
    }


def _extract_clusters(mask: np.ndarray, bbox: list[float], min_pixels: int = 4, limit: int = 8) -> list[dict[str, Any]]:
    labeled, count = ndimage.label(mask)
    if count == 0:
        return []
    h, w = mask.shape
    west, south, east, north = bbox
    dx = (east - west) / w
    dy = (north - south) / h
    px_ha = pixel_area_ha(bbox, (h, w))
    clusters = []
    slices = ndimage.find_objects(labeled)
    for idx, sl in enumerate(slices, start=1):
        if sl is None:
            continue
        sub = labeled[sl] == idx
        pixels = int(sub.sum())
        if pixels < min_pixels:
            continue
        r0, r1 = sl[0].start, sl[0].stop
        c0, c1 = sl[1].start, sl[1].stop
        c_west = west + c0 * dx
        c_east = west + c1 * dx
        c_north = north - r0 * dy
        c_south = north - r1 * dy
        clusters.append({
            "pixels": pixels,
            "area_ha": round(pixels * px_ha, 2),
            "bbox": [round(c_west, 6), round(c_south, 6), round(c_east, 6), round(c_north, 6)],
            "centroid": [round((c_west + c_east) / 2.0, 6), round((c_south + c_north) / 2.0, 6)],
        })
    clusters.sort(key=lambda c: c["pixels"], reverse=True)
    return clusters[:limit]


def align_target_to_baseline(
    base_arrays: dict[str, np.ndarray],
    target_arrays: dict[str, np.ndarray],
) -> tuple[dict[str, np.ndarray], dict[str, Any]]:
    """Co-register target bands to baseline NIR texture to reduce geolocation jitter false positives."""
    try:
        reg = measure_registration(
            base_arrays["nir"],
            target_arrays["nir"],
            base_arrays["valid"],
            target_arrays["valid"],
            max_shift=3,
        )
    except ValueError:
        reg = {"accepted": False, "reason": "Grid too small for registration"}

    if not reg.get("accepted") or (reg.get("row_shift", 0) == 0 and reg.get("column_shift", 0) == 0):
        return target_arrays, {
            "aligned": bool(reg.get("accepted")),
            "row_shift": int(reg.get("row_shift", 0)),
            "column_shift": int(reg.get("column_shift", 0)),
            "correlation": round(float(reg.get("correlation", 1.0 if reg.get("accepted") else 0.0)), 4),
        }

    rs, cs = int(reg["row_shift"]), int(reg["column_shift"])
    aligned = {
        band: shift_grid(target_arrays[band], rs, cs, fill=0.0)
        for band in ("red", "green", "blue", "nir", "swir")
    }
    aligned["scl"] = shift_grid(target_arrays["scl"], rs, cs, fill=0)
    aligned["valid"] = shift_grid(target_arrays["valid"], rs, cs, fill=False)
    return aligned, {
        "aligned": True,
        "row_shift": rs,
        "column_shift": cs,
        "correlation": round(float(reg["correlation"]), 4),
    }


def detect_multiclass_changes(
    base_arrays: dict[str, np.ndarray],
    base_prod: dict[str, np.ndarray],
    target_arrays: dict[str, np.ndarray],
    target_prod: dict[str, np.ndarray],
    polygon_mask: np.ndarray,
    bbox: list[float],
    *,
    seasonal_ndvi_offset: float = 0.0,
) -> tuple[dict[str, np.ndarray], dict[str, Any]]:
    """Compute 7 change-detection masks, confidence scores, and metrics between baseline and target."""
    aligned_target, reg_info = align_target_to_baseline(base_arrays, target_arrays)
    aligned_prod = target_prod if (reg_info["row_shift"] == 0 and reg_info["column_shift"] == 0) else compute_spectral_products(aligned_target)

    valid = base_arrays["valid"] & aligned_target["valid"] & polygon_mask
    # Illumination normalization on albedo (match median brightness of stable pixels)
    if int(valid.sum()) >= 16:
        base_med = float(np.median(base_prod["albedo"][valid]))
        tgt_med = float(np.median(aligned_prod["albedo"][valid]))
        albedo_offset = float(np.clip(tgt_med - base_med, -0.05, 0.05))
    else:
        albedo_offset = 0.0

    d_ndvi = (aligned_prod["ndvi"] - base_prod["ndvi"]) - seasonal_ndvi_offset
    d_ndbi = aligned_prod["ndbi"] - base_prod["ndbi"]
    d_ndwi = aligned_prod["ndwi"] - base_prod["ndwi"]
    d_bsi = aligned_prod["bsi"] - base_prod["bsi"]
    d_albedo = (aligned_prod["albedo"] - base_prod["albedo"]) - albedo_offset

    masks = {
        "urban_expansion": valid & (d_ndbi >= 0.10) & (d_ndvi <= -0.06) & (aligned_prod["ndbi"] >= -0.08),
        "new_construction": valid & ((d_bsi >= 0.10) | (d_ndbi >= 0.14)) & (d_albedo >= 0.020) & (aligned_prod["ndvi"] < 0.28),
        "vegetation_loss": valid & (d_ndvi <= -0.16) & (base_prod["ndvi"] >= 0.20),
        "land_use_change": (
            valid
            & (base_prod["land_cover"] != aligned_prod["land_cover"])
            & (base_prod["land_cover"] > 0)
            & (aligned_prod["land_cover"] > 0)
            & ((np.abs(d_ndvi) >= 0.12) | (np.abs(d_ndbi) >= 0.12) | (np.abs(d_ndwi) >= 0.12))
        ),
        "water_body_change": (
            valid
            & (np.abs(d_ndwi) >= 0.14)
            & (
                (base_prod["ndwi"] >= 0.02)
                | (aligned_prod["ndwi"] >= 0.02)
                | (base_prod["mndwi"] >= 0.05)
                | (aligned_prod["mndwi"] >= 0.05)
            )
        ),
        "infrastructure_development": (
            valid
            & (d_ndbi >= 0.09)
            & (d_albedo >= 0.015)
            & (aligned_prod["ndwi"] < 0.0)
            & (aligned_prod["ndvi"] < 0.30)
        ),
        "feature_disappearance": (
            valid
            & (base_prod["ndbi"] >= 0.02)
            & (d_ndbi <= -0.12)
            & (d_albedo <= -0.015)
        ),
    }

    aoi_count = max(1, int(polygon_mask.sum()))
    valid_count = int(valid.sum())
    clear_ratio = valid_count / aoi_count
    reg_factor = max(0.55, float(reg_info["correlation"])) if reg_info["aligned"] else 0.70
    px_ha = pixel_area_ha(bbox, valid.shape)
    metrics: dict[str, Any] = {}
    for name, mask in masks.items():
        count = int(mask.sum())
        pct = round((count / valid_count) * 100.0, 2) if valid_count > 0 else 0.0
        area_ha = round(count * px_ha, 2)
        mean_d_ndvi = float(d_ndvi[mask].mean()) if count > 0 else 0.0
        mean_d_ndbi = float(d_ndbi[mask].mean()) if count > 0 else 0.0
        mean_d_ndwi = float(d_ndwi[mask].mean()) if count > 0 else 0.0
        signal_mag = min(1.0, (abs(mean_d_ndvi) + abs(mean_d_ndbi) + abs(mean_d_ndwi)) / 0.45)
        confidence = round(min(0.99, max(0.10, 0.45 * clear_ratio + 0.30 * reg_factor + 0.25 * signal_mag)), 3) if count > 0 else 0.0
        metrics[name] = {
            "label": CHANGE_CLASSES[name]["label"],
            "color": CHANGE_CLASSES[name]["hex"],
            "description": CHANGE_CLASSES[name]["description"],
            "pixels": count,
            "area_ha": area_ha,
            "pct_of_aoi": pct,
            "confidence_score": confidence,
            "registration": reg_info,
            "mean_d_ndvi": round(mean_d_ndvi, 4),
            "mean_d_ndbi": round(mean_d_ndbi, 4),
            "mean_d_ndwi": round(mean_d_ndwi, 4),
            "clusters": _extract_clusters(mask, bbox) if count >= 4 else [],
        }

    return masks, metrics


def _colormap_ramp(values: np.ndarray, stops: list[tuple[float, tuple[int, int, int]]]) -> np.ndarray:
    """Linearly interpolate a scalar array [-1, 1] across RGB color stops."""
    h, w = values.shape
    rgb = np.zeros((h, w, 3), dtype=np.uint8)
    clipped = np.clip(values, stops[0][0], stops[-1][0])
    for (v0, c0), (v1, c1) in zip(stops[:-1], stops[1:]):
        sel = (clipped >= v0) & (clipped <= v1)
        t = (clipped[sel] - v0) / max(v1 - v0, 1e-6)
        for ch in range(3):
            rgb[sel, ch] = np.clip(c0[ch] + t * (c1[ch] - c0[ch]), 0, 255).astype(np.uint8)
    return rgb


def render_layer_png(
    layer_name: str,
    target_arrays: dict[str, np.ndarray],
    target_prod: dict[str, np.ndarray],
    *,
    polygon_mask: np.ndarray,
    change_masks: dict[str, np.ndarray] | None = None,
) -> bytes:
    """Render an RGBA PNG overlay for a spectral layer or change-detection mask."""
    h, w = polygon_mask.shape
    rgba = np.zeros((h, w, 4), dtype=np.uint8)
    valid = target_arrays["valid"] & polygon_mask

    if layer_name in CHANGE_CLASSES:
        if change_masks is None or layer_name not in change_masks:
            raise ValueError(f"Change mask {layer_name!r} unavailable")
        mask = change_masks[layer_name]
        rgba[mask] = CHANGE_CLASSES[layer_name]["color"]
    elif layer_name == "true_color":
        rgb = np.stack([target_arrays["red"], target_arrays["green"], target_arrays["blue"]], axis=-1)
        rgb = (np.clip(rgb / 0.32, 0.0, 1.0) ** 0.78 * 255.0).astype(np.uint8)
        rgba[polygon_mask, :3] = rgb[polygon_mask]
        rgba[polygon_mask, 3] = 245
        rgba[polygon_mask & ~valid] = [30, 41, 59, 150]
    elif layer_name == "false_color":
        rgb = np.stack([target_arrays["nir"], target_arrays["red"], target_arrays["green"]], axis=-1)
        rgb = (np.clip(rgb / 0.55, 0.0, 1.0) ** 0.80 * 255.0).astype(np.uint8)
        rgba[polygon_mask, :3] = rgb[polygon_mask]
        rgba[polygon_mask, 3] = 245
        rgba[polygon_mask & ~valid] = [30, 41, 59, 150]
    elif layer_name == "ndvi":
        rgb = _colormap_ramp(
            target_prod["ndvi"],
            [(-0.4, (30, 58, 138)), (0.0, (120, 53, 15)), (0.2, (234, 179, 8)), (0.5, (34, 197, 94)), (0.85, (6, 95, 70))],
        )
        rgba[valid, :3] = rgb[valid]
        rgba[valid, 3] = 220
    elif layer_name == "ndwi":
        rgb = _colormap_ramp(
            target_prod["ndwi"],
            [(-0.5, (120, 53, 15)), (0.0, (51, 65, 85)), (0.15, (56, 189, 248)), (0.5, (2, 132, 199))],
        )
        rgba[valid, :3] = rgb[valid]
        rgba[valid, 3] = 220
    elif layer_name == "ndbi":
        rgb = _colormap_ramp(
            target_prod["ndbi"],
            [(-0.5, (6, 95, 70)), (-0.1, (51, 65, 85)), (0.1, (245, 158, 11)), (0.4, (225, 29, 72))],
        )
        rgba[valid, :3] = rgb[valid]
        rgba[valid, 3] = 220
    else:
        raise ValueError(f"Unsupported layer {layer_name!r}")

    scale = 384 / max(h, w)
    img = Image.fromarray(rgba, mode="RGBA").resize(
        (max(1, round(w * scale)), max(1, round(h * scale))),
        Image.Resampling.NEAREST,
    )
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class GeoIntelligenceService:
    """In-memory session store + disk-cached COG analyzer for interactive AOI workflows."""

    def __init__(self, cache_dir: Path | None = None, *, transport=None, band_reader=None):
        self.cache_dir = cache_dir
        self.transport = transport
        self.band_reader = band_reader
        self._analyses: dict[str, dict[str, Any]] = {}

    def discover(self, geometry: dict[str, Any], start: str, end: str, max_cloud: float = 25.0, max_scenes: int = 12) -> dict[str, Any]:
        return discover_aoi_scenes(
            geometry,
            start,
            end,
            max_cloud=max_cloud,
            max_scenes=max_scenes,
            transport=self.transport,
        )

    def analyze(
        self,
        geometry: dict[str, Any],
        scenes: list[dict[str, Any]],
        *,
        baseline_scene_id: str | None = None,
        grid_shape: tuple[int, int] = DEFAULT_GRID_SHAPE,
    ) -> dict[str, Any]:
        if len(scenes) < 2:
            raise ValueError("Select at least 2 satellite observations to perform temporal change detection")
        bbox = polygon_to_bbox(geometry)
        polygon_mask = rasterize_polygon_mask(geometry, bbox, grid_shape)
        aoi_pixels = int(polygon_mask.sum())
        if aoi_pixels < 16:
            raise ValueError("AOI polygon is too small for raster analysis; draw a larger area")

        ordered = sorted(scenes, key=lambda s: s["acquired_at"])
        loaded: dict[str, dict[str, np.ndarray]] = {}
        products: dict[str, dict[str, np.ndarray]] = {}
        with ThreadPoolExecutor(max_workers=min(4, len(ordered))) as pool:
            futs = {
                s["scene_id"]: pool.submit(
                    load_scene_arrays,
                    s,
                    bbox,
                    polygon_mask,
                    shape=grid_shape,
                    cache_dir=self.cache_dir,
                    band_reader=self.band_reader,
                )
                for s in ordered
            }
            for s in ordered:
                sid = s["scene_id"]
                arrs = futs[sid].result()
                loaded[sid] = arrs
                products[sid] = compute_spectral_products(arrs)

        # Pick baseline: explicit if valid, else first scene with >= 40% usable pixels
        if baseline_scene_id and baseline_scene_id in loaded:
            base_id = baseline_scene_id
        else:
            base_id = next(
                (
                    s["scene_id"]
                    for s in ordered
                    if (loaded[s["scene_id"]]["valid"].sum() / aoi_pixels) >= 0.40
                ),
                ordered[0]["scene_id"],
            )

        base_arr = loaded[base_id]
        base_prod = products[base_id]

        observations = []
        first_appeared: dict[str, str] = {}
        persistence_counts: dict[str, int] = {k: 0 for k in CHANGE_CLASSES}

        for s in ordered:
            sid = s["scene_id"]
            arr = loaded[sid]
            prod = products[sid]
            valid = arr["valid"]
            valid_count = int(valid.sum())
            usable_pct = round((valid_count / aoi_pixels) * 100.0, 2)
            mean_ndvi = round(float(prod["ndvi"][valid].mean()), 4) if valid_count > 0 else None
            mean_ndbi = round(float(prod["ndbi"][valid].mean()), 4) if valid_count > 0 else None
            mean_ndwi = round(float(prod["ndwi"][valid].mean()), 4) if valid_count > 0 else None
            mean_bsi = round(float(prod["bsi"][valid].mean()), 4) if valid_count > 0 else None

            # Seasonal vegetation normalization: measure median NDVI shift on persistently vegetated pixels
            both_veg = base_arr["valid"] & valid & (base_prod["ndvi"] >= 0.25) & (prod["ndvi"] >= 0.25)
            seasonal_offset = 0.0
            if int(both_veg.sum()) >= 32 and sid != base_id:
                seasonal_offset = float(np.clip(np.median(prod["ndvi"][both_veg] - base_prod["ndvi"][both_veg]), -0.10, 0.10))

            _, change_metrics = detect_multiclass_changes(
                base_arr,
                base_prod,
                arr,
                prod,
                polygon_mask,
                bbox,
                seasonal_ndvi_offset=seasonal_offset,
            )

            for cls_name, m in change_metrics.items():
                if sid != base_id and m["pixels"] >= 4:
                    if cls_name not in first_appeared:
                        first_appeared[cls_name] = s["date"]
                    persistence_counts[cls_name] += 1
                m["first_appeared_at"] = first_appeared.get(cls_name)
                m["seasonal_ndvi_offset"] = round(seasonal_offset, 4)

            total_changed_ha = round(sum(m["area_ha"] for m in change_metrics.values()), 2)
            ranked = sorted(
                [
                    {
                        "change_class": cls_name,
                        "label": m["label"],
                        "color": m["color"],
                        "area_ha": m["area_ha"],
                        "pct_of_aoi": m["pct_of_aoi"],
                        "pixels": m["pixels"],
                        "confidence_score": m["confidence_score"],
                        "first_appeared_at": m["first_appeared_at"],
                        "mean_d_ndvi": m["mean_d_ndvi"],
                        "mean_d_ndbi": m["mean_d_ndbi"],
                        "mean_d_ndwi": m["mean_d_ndwi"],
                        "clusters": m["clusters"],
                    }
                    for cls_name, m in change_metrics.items()
                    if m["pixels"] > 0
                ],
                key=lambda x: x["confidence_score"] * max(0.1, x["area_ha"]),
                reverse=True,
            )

            observations.append({
                **{k: v for k, v in s.items() if k != "assets"},
                "usable_fraction": round(valid_count / aoi_pixels, 4),
                "usable_pct": usable_pct,
                "valid_pixels": valid_count,
                "aoi_pixels": aoi_pixels,
                "spectral": {
                    "ndvi": mean_ndvi,
                    "ndbi": mean_ndbi,
                    "ndwi": mean_ndwi,
                    "bsi": mean_bsi,
                },
                "changes": change_metrics,
                "ranked_changes": ranked,
                "total_changed_ha": total_changed_ha,
            })

        analysis_id = str(uuid4())
        self._analyses[analysis_id] = {
            "analysis_id": analysis_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "geometry": geometry,
            "bbox": bbox,
            "aoi_area_ha": compute_aoi_area_ha(geometry, bbox),
            "polygon_mask": polygon_mask,
            "baseline_scene_id": base_id,
            "scenes": ordered,
            "loaded": loaded,
            "products": products,
            "observations": observations,
        }

        return {
            "analysis_id": analysis_id,
            "bbox": bbox,
            "aoi_area_ha": compute_aoi_area_ha(geometry, bbox),
            "baseline_scene_id": base_id,
            "change_classes": {
                k: {"label": v["label"], "hex": v["hex"], "description": v["description"]}
                for k, v in CHANGE_CLASSES.items()
            },
            "observations": observations,
            "provider": "Element 84 Earth Search STAC v1",
            "collection": "sentinel-2-l2a",
        }

    def get_analysis(self, analysis_id: str) -> dict[str, Any]:
        record = self._analyses.get(analysis_id)
        if not record:
            raise NotFound(f"Geo analysis {analysis_id} not found")
        return record

    def render_layer(self, analysis_id: str, scene_id: str, layer_name: str, baseline_scene_id: str | None = None) -> bytes:
        record = self.get_analysis(analysis_id)
        if scene_id not in record["loaded"]:
            raise NotFound(f"Scene {scene_id} not in analysis {analysis_id}")
        base_id = baseline_scene_id if baseline_scene_id in record["loaded"] else record["baseline_scene_id"]
        target_arr = record["loaded"][scene_id]
        target_prod = record["products"][scene_id]
        change_masks = None
        if layer_name in CHANGE_CLASSES:
            change_masks, _ = detect_multiclass_changes(
                record["loaded"][base_id],
                record["products"][base_id],
                target_arr,
                target_prod,
                record["polygon_mask"],
                record["bbox"],
            )
        return render_layer_png(
            layer_name,
            target_arr,
            target_prod,
            polygon_mask=record["polygon_mask"],
            change_masks=change_masks,
        )

    def compare_pair(self, analysis_id: str, baseline_scene_id: str, target_scene_id: str) -> dict[str, Any]:
        record = self.get_analysis(analysis_id)
        if baseline_scene_id not in record["loaded"] or target_scene_id not in record["loaded"]:
            raise NotFound("Requested scene_id not found in analysis")
        _, metrics = detect_multiclass_changes(
            record["loaded"][baseline_scene_id],
            record["products"][baseline_scene_id],
            record["loaded"][target_scene_id],
            record["products"][target_scene_id],
            record["polygon_mask"],
            record["bbox"],
        )
        return {
            "analysis_id": analysis_id,
            "baseline_scene_id": baseline_scene_id,
            "target_scene_id": target_scene_id,
            "changes": metrics,
        }

    def export_geojson(self, analysis_id: str, scene_id: str | None = None) -> dict[str, Any]:
        record = self.get_analysis(analysis_id)
        target_obs = (
            next((o for o in record["observations"] if o["scene_id"] == scene_id), None)
            if scene_id
            else record["observations"][-1]
        )
        if not target_obs:
            raise NotFound("Target observation not found")
        features: list[dict[str, Any]] = [
            {
                "type": "Feature",
                "id": f"aoi-{analysis_id}",
                "geometry": record["geometry"],
                "properties": {
                    "feature_type": "area_of_interest",
                    "aoi_area_ha": record["aoi_area_ha"],
                    "baseline_scene_id": record["baseline_scene_id"],
                    "target_scene_id": target_obs["scene_id"],
                    "acquired_at": target_obs["acquired_at"],
                    "provider": target_obs.get("provider"),
                    "collection": target_obs.get("collection"),
                },
            }
        ]
        for cls_name, info in target_obs["changes"].items():
            for idx, cluster in enumerate(info.get("clusters", [])):
                w, s, e, n = cluster["bbox"]
                features.append({
                    "type": "Feature",
                    "id": f"{cls_name}-{idx}",
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]],
                    },
                    "properties": {
                        "feature_type": "change_hotspot",
                        "change_class": cls_name,
                        "label": info["label"],
                        "area_ha": cluster["area_ha"],
                        "pixels": cluster["pixels"],
                        "acquired_at": target_obs["acquired_at"],
                    },
                })
        return {"type": "FeatureCollection", "features": features}
