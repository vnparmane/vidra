from datetime import datetime, timezone

import numpy as np
from scipy.ndimage import label
from scipy.optimize import linear_sum_assignment


EPOCH = datetime(2000, 1, 1, tzinfo=timezone.utc)


def seasonal_design(dates):
    if any(date.tzinfo is None for date in dates):
        raise ValueError("Seasonal dates require timezones")
    years = np.array([(date - EPOCH).total_seconds() / (365.2425 * 86400) for date in dates])
    return np.column_stack([np.ones(len(years)), np.sin(2 * np.pi * years), np.cos(2 * np.pi * years)])


def seasonal_anomaly(dates, values, target_date, target_value):
    values = np.asarray(values, dtype=float)
    if values.shape != (len(dates),) or len(dates) < 12 or not np.isfinite(values).all() or not np.isfinite(target_value):
        raise ValueError("At least 12 finite historical observations required")
    if len(set(dates)) != len(dates) or max(dates) >= target_date or (max(dates) - min(dates)).days < 365:
        raise ValueError("Use distinct historical dates covering a year, strictly before the target")
    design = seasonal_design(dates)
    if np.linalg.matrix_rank(design) != 3 or np.linalg.cond(design) > 100:
        raise ValueError("Seasonal sampling is ill-conditioned")
    coefficients = np.linalg.lstsq(design, values, rcond=None)[0]
    residuals = values - design @ coefficients
    deviation = float(np.sqrt(np.sum(residuals ** 2) / (len(values) - 3)))
    expected = float((seasonal_design([target_date]) @ coefficients)[0])
    return {"expected": expected, "difference": float(target_value - expected), "residual_std": deviation,
            "standardized_anomaly": float((target_value - expected) / deviation) if deviation > 1e-8 else None,
            "method": "annual harmonic least squares", "calibrated_probability": None}


def change_objects(mask, valid, *, minimum_pixels=3):
    mask, valid = np.asarray(mask), np.asarray(valid)
    if mask.dtype.kind != "b" or valid.dtype.kind != "b" or mask.ndim != 2 or mask.shape != valid.shape or mask.size > 1024 * 1024:
        raise ValueError("Bounded matching boolean change and quality masks required")
    if minimum_pixels < 1:
        raise ValueError("Minimum object size must be positive")
    labeled, count = label(mask & valid)
    objects = []
    for index in range(1, count + 1):
        pixels = labeled == index
        if pixels.sum() < minimum_pixels:
            continue
        rows, columns = np.where(pixels)
        objects.append({"object_id": len(objects) + 1, "pixels": int(pixels.sum()),
                        "pixel_bbox": [int(columns.min()), int(rows.min()), int(columns.max() + 1), int(rows.max() + 1)],
                        "mask": pixels})
        if len(objects) > 1000:
            raise ValueError("Too many objects; subdivide the area")
    return objects


def associate(previous, current, *, minimum_iou=.3):
    if not 0 < minimum_iou <= 1 or len(previous) > 1000 or len(current) > 1000:
        raise ValueError("Invalid association budget or threshold")
    if not previous or not current:
        return {"matches": [], "unmatched_previous": list(range(len(previous))), "unmatched_current": list(range(len(current)))}
    scores = np.zeros((len(previous), len(current)))
    for old_index, old in enumerate(previous):
        for new_index, new in enumerate(current):
            old_mask, new_mask = np.asarray(old["mask"], dtype=bool), np.asarray(new["mask"], dtype=bool)
            if old_mask.shape != new_mask.shape:
                raise ValueError("Association requires a co-registered grid")
            union = np.sum(old_mask | new_mask)
            scores[old_index, new_index] = np.sum(old_mask & new_mask) / union if union else 0
    eligible = scores >= minimum_iou
    rows, columns = linear_sum_assignment(-(eligible * (min(scores.shape) + 1) + scores * eligible))
    matches = [{"previous": int(old), "current": int(new), "iou": float(scores[old, new])}
               for old, new in zip(rows, columns) if eligible[old, new]]
    return {"matches": matches,
            "unmatched_previous": sorted(set(range(len(previous))) - {match["previous"] for match in matches}),
            "unmatched_current": sorted(set(range(len(current))) - {match["current"] for match in matches})}


def reviewer_agreement(first, second):
    first, second = np.asarray(first), np.asarray(second)
    if first.ndim != 1 or first.shape != second.shape or not len(first) or not np.isin(first, [0, 1]).all() or not np.isin(second, [0, 1]).all():
        raise ValueError("Matching binary independent reviews required")
    observed = float(np.mean(first == second))
    expected = float(np.mean(first) * np.mean(second) + (1 - np.mean(first)) * (1 - np.mean(second)))
    return {"agreement": observed, "cohen_kappa": (observed - expected) / (1 - expected) if expected < 1 else None, "count": len(first)}


def detection_delay(truth, detected):
    if set(detected) - set(truth) or not truth:
        raise ValueError("Detection dates must reference labeled event identifiers")
    dates = list(truth.values()) + list(detected.values())
    if any(date.tzinfo is None for date in dates):
        raise ValueError("Event dates require timezones")
    delays = [(detected[event] - timestamp).total_seconds() / 86400 for event, timestamp in truth.items() if event in detected]
    return {"labeled_events": len(truth), "matched_events": len(delays), "missed_events": len(truth) - len(delays),
            "median_signed_delay_days": float(np.median(delays)) if delays else None,
            "mean_absolute_error_days": float(np.mean(np.abs(delays))) if delays else None}