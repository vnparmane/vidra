"""Confounder & Quality Layer: S2 SCL, Landsat QA_PIXEL, canonical reprojection, radiometric norm, and seasonal guard."""
from __future__ import annotations

from datetime import datetime
from typing import Any

import numpy as np
from scipy import ndimage


def mask_sentinel2_scl(scl: np.ndarray, *, dilate_pixels: int = 1) -> np.ndarray:
    """Return boolean valid mask excluding S2 SCL 0,1,3,8,9,10,11 with morphological dilation around clouds/shadows."""
    arr = np.asarray(scl)
    invalid = np.isin(arr, [0, 1, 3, 8, 9, 10, 11])
    if dilate_pixels > 0 and invalid.any():
        struct = np.ones((2 * dilate_pixels + 1, 2 * dilate_pixels + 1), dtype=bool)
        invalid = ndimage.binary_dilation(invalid, structure=struct)
    return ~invalid


def mask_landsat_qa_pixel(qa_pixel: np.ndarray, *, dilate_pixels: int = 1) -> np.ndarray:
    """Decode Landsat C2 QA_PIXEL bit flags (0=fill, 1=dilated cloud, 2=cirrus, 3=cloud, 4=shadow, 5=snow)."""
    qa = np.asarray(qa_pixel, dtype=np.uint16)
    bad_bits = (1 << 0) | (1 << 1) | (1 << 2) | (1 << 3) | (1 << 4) | (1 << 5)
    invalid = (qa & bad_bits) != 0
    if dilate_pixels > 0 and invalid.any():
        struct = np.ones((2 * dilate_pixels + 1, 2 * dilate_pixels + 1), dtype=bool)
        invalid = ndimage.binary_dilation(invalid, structure=struct)
    return ~invalid


def reproject_to_canonical_grid(
    src_path: str,
    dst_bounds: list[float],
    dst_shape: tuple[int, int],
    *,
    dst_crs: str = "EPSG:4326",
    resampling_name: str = "bilinear",
    windowed: bool = False,
) -> np.ndarray:
    """Resample a local or remote COG onto a canonical target grid via rasterio.warp.reproject."""
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.transform import from_bounds
    from rasterio.warp import reproject, transform_bounds
    from rasterio.windows import Window

    resampling = getattr(Resampling, resampling_name)
    dst_transform = from_bounds(*dst_bounds, width=dst_shape[1], height=dst_shape[0])
    with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", GDAL_CACHEMAX=64):
        with rasterio.open(src_path) as src:
            if windowed:
                src_bounds = transform_bounds(dst_crs, src.crs, *dst_bounds, densify_pts=21)
                win = src.window(*src_bounds).round_offsets().round_lengths()
                win = win.intersection(Window(0, 0, src.width, src.height))
                if win.width <= 0 or win.height <= 0:
                    raise ValueError(f"Scene asset does not cover AOI bbox {dst_bounds}")
                if win.width * win.height > 4096 * 4096:
                    raise ValueError("AOI window exceeds maximum pixel budget")
                data = src.read(1, window=win)
                src_transform = src.window_transform(win)
            else:
                data = src.read(1)
                src_transform = src.transform

            if resampling_name == "bilinear":
                source = data.astype(np.float32)
                if src.nodata is not None:
                    source = np.where(source == src.nodata, np.nan, source)
                dst = np.full(dst_shape, np.nan, dtype=np.float32)
                src_nodata, dst_nodata = np.nan, np.nan
            else:
                source = data
                dst = np.zeros(dst_shape, dtype=data.dtype)
                src_nodata, dst_nodata = src.nodata, src.nodata

            reproject(
                source=source,
                destination=dst,
                src_transform=src_transform,
                src_crs=src.crs,
                src_nodata=src_nodata,
                dst_transform=dst_transform,
                dst_crs=dst_crs,
                dst_nodata=dst_nodata,
                resampling=resampling,
            )
    return dst


def radiometric_normalize(base_band: np.ndarray, target_band: np.ndarray, valid_mask: np.ndarray) -> np.ndarray:
    """Pseudo-invariant robust median/IQR matching across valid pixels to cancel illumination drift."""
    base = np.asarray(base_band, dtype=np.float32)
    tgt = np.asarray(target_band, dtype=np.float32)
    valid = np.asarray(valid_mask, dtype=bool)
    if int(valid.sum()) < 16:
        return tgt
    b_vals = base[valid]
    t_vals = tgt[valid]
    b_med, t_med = float(np.median(b_vals)), float(np.median(t_vals))
    b_iqr = float(np.percentile(b_vals, 75) - np.percentile(b_vals, 25))
    t_iqr = float(np.percentile(t_vals, 75) - np.percentile(t_vals, 25))
    gain = float(np.clip(b_iqr / max(t_iqr, 1e-4), 0.75, 1.35))
    normalized = (tgt - t_med) * gain + b_med
    return np.clip(normalized, 0.0, 1.0).astype(np.float32)


def suppress_registration_artifacts(mask: np.ndarray, *, min_pixels: int = 4) -> np.ndarray:
    """Apply morphological opening and minimum connected-component area filter (>=4 px / 400 m^2 at 10 m)."""
    bool_mask = np.asarray(mask, dtype=bool)
    if not bool_mask.any():
        return bool_mask
    opened = ndimage.binary_opening(bool_mask, structure=np.ones((2, 2), dtype=bool))
    labeled, count = ndimage.label(opened)
    if count == 0:
        return np.zeros_like(bool_mask)
    sizes = np.bincount(labeled.ravel())
    keep = sizes >= min_pixels
    keep[0] = False
    return keep[labeled]


def seasonal_confounder_guard(
    dates: list[datetime],
    ndvi_values: list[float],
    target_date: datetime,
    target_ndvi: float,
    *,
    structural_drift: float = 0.0,
    doy_window: int = 45,
) -> dict[str, Any]:
    """Flag strong seasonal NDVI oscillation without structural change as SEASONAL_VARIATION."""
    target_doy = target_date.timetuple().tm_yday
    same_season = []
    for dt, val in zip(dates, ndvi_values):
        doy = dt.timetuple().tm_yday
        diff = min(abs(doy - target_doy), 365 - abs(doy - target_doy))
        if diff <= doy_window:
            same_season.append(val)

    baseline_ndvi = float(np.median(same_season)) if same_season else float(np.median(ndvi_values))
    delta = target_ndvi - baseline_ndvi
    is_seasonal_only = abs(delta) >= 0.05 and structural_drift < 0.08
    return {
        "baseline_ndvi": round(baseline_ndvi, 4),
        "seasonal_delta": round(delta, 4),
        "structural_drift": round(structural_drift, 4),
        "status": "SEASONAL_VARIATION" if is_seasonal_only else "PHYSICAL_CANDIDATE",
        "suppressed": is_seasonal_only,
    }
