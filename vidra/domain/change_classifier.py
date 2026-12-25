"""Multi-Temporal Change Classifier: Optical + Sentinel-1 SAR fusion, confidence breakdown, and earliest-date estimator."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
from scipy import ndimage

from .quality import (
    mask_landsat_qa_pixel,
    mask_sentinel2_scl,
    radiometric_normalize,
    reproject_to_canonical_grid,
    seasonal_confounder_guard,
    suppress_registration_artifacts,
)
from .spectral import normalized_difference


def sar_to_db(linear_intensity: np.ndarray) -> np.ndarray:
    return (10.0 * np.log10(np.clip(np.asarray(linear_intensity, dtype=np.float32), 1e-5, None))).astype(np.float32)


def lee_speckle_filter(img_db: np.ndarray, size: int = 3) -> np.ndarray:
    """Fast local Lee/median speckle filter for Sentinel-1 GRD dB imagery."""
    return ndimage.median_filter(np.asarray(img_db, dtype=np.float32), size=size)


def sar_change_signals(
    base_vv: np.ndarray,
    target_vv: np.ndarray,
    *,
    base_orbit: str = "descending",
    target_orbit: str = "descending",
) -> dict[str, Any]:
    """Compute ΔVV_dB enforcing same-orbit-direction baseline to avoid viewing-geometry false alarms."""
    if base_orbit != target_orbit:
        return {"compatible": False, "reason": "Orbit direction mismatch (ascending vs descending)"}
    b_db = lee_speckle_filter(sar_to_db(base_vv))
    t_db = lee_speckle_filter(sar_to_db(target_vv))
    d_vv = t_db - b_db
    return {
        "compatible": True,
        "d_vv_db": d_vv,
        "double_bounce_mask": d_vv > 2.5,
        "standing_water_mask": d_vv < -3.0,
        "mean_d_vv_db": round(float(np.mean(d_vv)), 3),
    }


def classify_change_stack(
    base_arrays: dict[str, np.ndarray],
    target_arrays: dict[str, np.ndarray],
    valid_mask: np.ndarray,
    *,
    embedding_drift: float = 0.0,
    sar_signals: dict[str, Any] | None = None,
    persistence_count: int = 1,
    total_post_dates: int = 1,
) -> dict[str, Any]:
    """Classify optical + SAR changes into construction, clearance, water_extent_variation, road_development."""
    b_ndvi = normalized_difference(base_arrays["nir"], base_arrays["red"])
    t_ndvi = normalized_difference(target_arrays["nir"], target_arrays["red"])
    b_ndbi = normalized_difference(base_arrays["swir"], base_arrays["nir"])
    t_ndbi = normalized_difference(target_arrays["swir"], target_arrays["nir"])
    b_ndwi = normalized_difference(base_arrays["green"], base_arrays["nir"])
    t_ndwi = normalized_difference(target_arrays["green"], target_arrays["nir"])

    d_ndvi = t_ndvi - b_ndvi
    d_ndbi = t_ndbi - b_ndbi
    d_ndwi = t_ndwi - b_ndwi

    sar_ok = bool(sar_signals and sar_signals.get("compatible"))
    sar_double_bounce = sar_signals["double_bounce_mask"] if sar_ok else np.zeros_like(valid_mask)
    sar_water = sar_signals["standing_water_mask"] if sar_ok else np.zeros_like(valid_mask)

    raw_construction = valid_mask & (d_ndbi >= 0.10) & (d_ndvi <= -0.05)
    raw_clearance = valid_mask & (b_ndvi >= 0.35) & (d_ndvi <= -0.18) & ~raw_construction
    raw_water = valid_mask & ((np.abs(d_ndwi) >= 0.15) | sar_water)

    # Road development: elongated, low-compactness built/cleared corridor
    road_candidates = suppress_registration_artifacts(valid_mask & (d_ndbi >= 0.08) & (t_ndvi < 0.28), min_pixels=4)
    road_mask = np.zeros_like(valid_mask)
    labeled, count = ndimage.label(road_candidates)
    for idx in range(1, count + 1):
        comp = labeled == idx
        rows, cols = np.where(comp)
        h = max(1, int(rows.max() - rows.min() + 1))
        w = max(1, int(cols.max() - cols.min() + 1))
        aspect = max(h, w) / min(h, w)
        if aspect >= 2.2:
            road_mask |= comp

    masks = {
        "construction": suppress_registration_artifacts(raw_construction | (valid_mask & sar_double_bounce), min_pixels=4),
        "clearance": suppress_registration_artifacts(raw_clearance, min_pixels=4),
        "water_extent_variation": suppress_registration_artifacts(raw_water, min_pixels=4),
        "road_development": road_mask,
    }

    usable_frac = float(valid_mask.mean())
    persistence_factor = min(1.0, persistence_count / max(1, total_post_dates))
    sar_bonus = 0.12 if sar_ok else 0.0

    results: list[dict[str, Any]] = []
    for cat, mask in masks.items():
        px = int(mask.sum())
        if px == 0:
            continue
        if cat == "water_extent_variation":
            mean_delta = float(d_ndwi[mask].mean())
            transition = "expansion" if mean_delta > 0 else "contraction"
        elif cat == "clearance":
            mean_delta = float(abs(d_ndvi[mask].mean()))
            transition = "disappearance"
        else:
            mean_delta = float(d_ndbi[mask].mean())
            transition = "appearance"

        signal_margin = min(1.0, (abs(mean_delta) + embedding_drift) / 0.35)
        conf_components = {
            "valid_pixel_quality": round(usable_frac, 3),
            "multi_date_persistence": round(persistence_factor, 3),
            "signal_margin": round(signal_margin, 3),
            "sar_agreement_bonus": round(sar_bonus, 3),
        }
        confidence = round(
            min(0.99, max(0.05, 0.35 * usable_frac + 0.30 * persistence_factor + 0.23 * signal_margin + sar_bonus)),
            3,
        )
        results.append({
            "category": cat,
            "transition": transition,
            "pixels": px,
            "confidence": confidence,
            "confidence_components": conf_components,
        })

    results.sort(key=lambda r: r["confidence"] * r["pixels"], reverse=True)
    return {"detections": results, "masks": masks}


def estimate_earliest_observation(chronological_observations: list[dict[str, Any]]) -> dict[str, Any]:
    """Scan usable observations backward to emit last_clean_unchanged_date, earliest_supported_date, obscured_gap_count."""
    usable = [o for o in chronological_observations if o.get("usable_fraction", 0.0) >= 0.20]
    if not usable:
        return {"last_clean_unchanged_date": None, "earliest_supported_date": None, "obscured_gap_count": len(chronological_observations)}

    earliest_idx = next((i for i, o in enumerate(usable) if o.get("detected")), None)
    if earliest_idx is None:
        return {"last_clean_unchanged_date": usable[-1]["date"], "earliest_supported_date": None, "obscured_gap_count": 0}

    earliest_date = usable[earliest_idx]["date"]
    last_unchanged = usable[earliest_idx - 1]["date"] if earliest_idx > 0 else None
    obscured_gaps = sum(
        1
        for o in chronological_observations
        if o.get("usable_fraction", 0.0) < 0.20
        and (last_unchanged is None or o["date"] > last_unchanged)
        and o["date"] < earliest_date
    )
    return {
        "last_clean_unchanged_date": last_unchanged,
        "earliest_supported_date": earliest_date,
        "obscured_gap_count": obscured_gaps,
    }


def _load_scene_with_quality(meta: dict[str, Any], bbox: list[float], shape: tuple[int, int]) -> tuple[dict[str, np.ndarray], np.ndarray]:
    bands = meta.get("band_map") or {}
    scales = meta.get("band_scales") or {}
    sensor = meta.get("sensor", "sentinel-2-c1-l2a")
    arrays: dict[str, np.ndarray] = {}
    valid = np.ones(shape, dtype=bool)

    for b in ("red", "green", "nir", "swir16"):
        key = "swir" if b == "swir16" else b
        raw = reproject_to_canonical_grid(bands[b], bbox, shape, resampling_name="bilinear")
        valid &= np.isfinite(raw)
        sc = scales.get(b, {"scale": 0.0001, "offset": 0.0})
        arrays[key] = np.clip(np.nan_to_num(raw, nan=0.0) * sc["scale"] + sc["offset"], 0.0, 1.0).astype(np.float32)

    if sensor in {"sentinel-2-c1-l2a", "sentinel-2-l2a"} and bands.get("scl") and Path(bands["scl"]).is_file():
        scl = reproject_to_canonical_grid(bands["scl"], bbox, shape, resampling_name="nearest")
        valid &= mask_sentinel2_scl(scl, dilate_pixels=1)
    elif sensor == "landsat-c2-l2" and bands.get("qa_pixel") and Path(bands["qa_pixel"]).is_file():
        qa = reproject_to_canonical_grid(bands["qa_pixel"], bbox, shape, resampling_name="nearest")
        valid &= mask_landsat_qa_pixel(qa, dilate_pixels=1)

    return arrays, valid


def analyze_scene_pair(
    base_meta: dict[str, Any],
    target_meta: dict[str, Any],
    bbox: list[float],
    *,
    shape: tuple[int, int] = (128, 128),
    embedding_drift: float = 0.0,
    sar_signals: dict[str, Any] | None = None,
    historical_dates: list[datetime] | None = None,
    historical_ndvis: list[float] | None = None,
    persistence_count: int = 1,
    total_post_dates: int = 1,
    min_usable_fraction: float = 0.20,
) -> dict[str, Any]:
    """Shared production change-analysis entrypoint: quality mask -> radiometric norm -> classify -> seasonal guard."""
    base_arr, base_valid = _load_scene_with_quality(base_meta, bbox, shape)
    tgt_arr, tgt_valid = _load_scene_with_quality(target_meta, bbox, shape)
    valid = base_valid & tgt_valid
    usable_frac = float(valid.mean())

    if usable_frac < min_usable_fraction:
        return {
            "status": "UNCERTAIN",
            "usable_fraction": round(usable_frac, 4),
            "detections": [],
            "reason": f"Usable clear overlap {usable_frac:.1%} < {min_usable_fraction:.0%} threshold (cloud/shadow obscured)",
        }

    norm_tgt = {
        band: radiometric_normalize(base_arr[band], tgt_arr[band], valid)
        for band in ("red", "green", "nir", "swir")
    }
    res = classify_change_stack(
        base_arr,
        norm_tgt,
        valid,
        embedding_drift=embedding_drift,
        sar_signals=sar_signals,
        persistence_count=persistence_count,
        total_post_dates=total_post_dates,
    )

    # Compute structural NDBI/SAR drift across valid pixels to guard against pure phenological oscillation
    b_ndvi = normalized_difference(base_arr["nir"], base_arr["red"])
    t_ndvi = normalized_difference(norm_tgt["nir"], norm_tgt["red"])
    b_ndbi = normalized_difference(base_arr["swir"], base_arr["nir"])
    t_ndbi = normalized_difference(norm_tgt["swir"], norm_tgt["nir"])
    mean_struct_drift = float(np.mean(np.abs(t_ndbi[valid] - b_ndbi[valid])))
    if sar_signals and sar_signals.get("compatible") and sar_signals["double_bounce_mask"].any():
        mean_struct_drift = max(mean_struct_drift, 0.12)

    base_dt = datetime.fromisoformat(base_meta["acquired_at"].replace("Z", "+00:00"))
    tgt_dt = datetime.fromisoformat(target_meta["acquired_at"].replace("Z", "+00:00"))
    h_dates = historical_dates or [base_dt]
    h_ndvis = historical_ndvis or [float(np.mean(b_ndvi[valid]))]
    guard = seasonal_confounder_guard(
        h_dates,
        h_ndvis,
        tgt_dt,
        float(np.mean(t_ndvi[valid])),
        structural_drift=mean_struct_drift,
    )

    if guard["suppressed"]:
        return {
            "status": "SEASONAL_VARIATION",
            "usable_fraction": round(usable_frac, 4),
            "detections": [],
            "seasonal_guard": guard,
        }

    return {
        "status": "CHANGE_DETECTED" if res["detections"] else "NO_CHANGE_DETECTED",
        "usable_fraction": round(usable_frac, 4),
        "detections": res["detections"],
        "seasonal_guard": guard,
    }
