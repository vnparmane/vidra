import numpy as np


def indices(arrays):
    def ratio(positive, negative):
        denominator = arrays[positive] + arrays[negative]
        return np.divide(arrays[positive] - arrays[negative], denominator,
                         out=np.zeros_like(denominator, dtype=float), where=denominator > 1e-8)

    valid = arrays["valid_mask"].astype(bool).copy()
    for positive, negative in [("nir", "red"), ("swir", "nir"), ("green", "nir")]:
        valid &= arrays[positive] + arrays[negative] > 1e-8
    return {"ndvi": ratio("nir", "red"), "ndbi": ratio("swir", "nir"),
            "ndwi": ratio("green", "nir"), "valid": valid}


def summarize(arrays):
    values = indices(arrays)
    valid = values["valid"]
    return {"usable_fraction": float(valid.mean()),
            **{key: float(values[key][valid].mean()) if valid.any() else None
               for key in ("ndvi", "ndbi", "ndwi")}}