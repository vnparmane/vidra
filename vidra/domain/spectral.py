import numpy as np


def normalized_difference(positive: np.ndarray, negative: np.ndarray) -> np.ndarray:
    """Canonical normalized difference index (pos - neg) / (pos + neg) with zero-division guard."""
    pos = np.asarray(positive, dtype=np.float32)
    neg = np.asarray(negative, dtype=np.float32)
    denominator = pos + neg
    return np.divide(pos - neg, denominator, out=np.zeros_like(denominator, dtype=np.float32), where=np.abs(denominator) > 1e-6)


def indices(arrays):
    valid = arrays["valid_mask"].astype(bool).copy()
    for positive, negative in [("nir", "red"), ("swir", "nir"), ("green", "nir")]:
        valid &= arrays[positive] + arrays[negative] > 1e-8
    return {
        "ndvi": normalized_difference(arrays["nir"], arrays["red"]),
        "ndbi": normalized_difference(arrays["swir"], arrays["nir"]),
        "ndwi": normalized_difference(arrays["green"], arrays["nir"]),
        "valid": valid,
    }


def summarize(arrays):
    values = indices(arrays)
    valid = values["valid"]
    return {"usable_fraction": float(valid.mean()),
            **{key: float(values[key][valid].mean()) if valid.any() else None
               for key in ("ndvi", "ndbi", "ndwi")}}
