from dataclasses import dataclass

import numpy as np

from ..common import relative_path
from ..domain.models import SceneInput, SiteInput


BANDS = ("red", "green", "nir", "swir")


def decode_quality(values, scheme, saturation=None):
    quality = np.asarray(values)
    if quality.ndim != 2 or quality.dtype.kind not in "ui":
        raise ValueError("QA must be a two-dimensional integer grid")
    if scheme == "sentinel-2-scl":
        valid = np.isin(quality, [4, 5, 6])
    elif scheme == "landsat-c2-qa-pixel":
        valid = (quality & 63) == 0
        if saturation is None:
            raise ValueError("Landsat QA requires the QA_RADSAT grid")
        saturation = np.asarray(saturation)
        if saturation.shape != quality.shape or saturation.dtype.kind not in "ui":
            raise ValueError("Saturation QA must match the pixel grid")
        valid &= saturation == 0
    else:
        raise ValueError("Unsupported sensor QA scheme")
    return valid


def scale_reflectance(values, valid, *, scale, offset):
    values = np.asarray(values, dtype=float)
    valid = np.asarray(valid, dtype=bool)
    if values.shape != valid.shape or not np.isfinite([scale, offset]).all() or scale <= 0:
        raise ValueError("Invalid reflectance scale or mask")
    reflectance = values * scale + offset
    valid = valid & np.isfinite(reflectance) & (reflectance >= 0) & (reflectance <= 1)
    return np.where(valid, reflectance, 0).astype(np.float32), valid


def shift_grid(array, row_shift, column_shift, *, fill=0):
    array = np.asarray(array)
    if array.ndim != 2 or type(row_shift) is not int or type(column_shift) is not int or abs(row_shift) >= array.shape[0] or abs(column_shift) >= array.shape[1]:
        raise ValueError("Invalid integer grid translation")
    shifted = np.full_like(array, fill)
    height, width = array.shape
    target_rows = slice(max(0, row_shift), min(height, height + row_shift))
    target_columns = slice(max(0, column_shift), min(width, width + column_shift))
    source_rows = slice(max(0, -row_shift), min(height, height - row_shift))
    source_columns = slice(max(0, -column_shift), min(width, width - column_shift))
    shifted[target_rows, target_columns] = array[source_rows, source_columns]
    return shifted


def measure_registration(reference, moving, reference_valid, moving_valid, *, max_shift=3):
    reference, moving = np.asarray(reference, dtype=float), np.asarray(moving, dtype=float)
    reference_valid, moving_valid = np.asarray(reference_valid, dtype=bool).copy(), np.asarray(moving_valid, dtype=bool).copy()
    if reference.ndim != 2 or any(array.shape != reference.shape for array in (moving, reference_valid, moving_valid)):
        raise ValueError("Registration grids must match")
    if not 0 <= max_shift <= 10 or min(reference.shape) <= 2 * max_shift:
        raise ValueError("Invalid registration search extent")
    reference_valid &= np.isfinite(reference)
    moving_valid &= np.isfinite(moving)
    scores = []
    minimum = max(16, int(reference.size * .5))
    for row_shift in range(-max_shift, max_shift + 1):
        for column_shift in range(-max_shift, max_shift + 1):
            shifted = shift_grid(moving, row_shift, column_shift)
            valid = reference_valid & shift_grid(moving_valid, row_shift, column_shift, fill=False)
            if valid.sum() < minimum:
                continue
            fixed = reference[valid] - reference[valid].mean()
            mobile = shifted[valid] - shifted[valid].mean()
            norm = np.linalg.norm(fixed) * np.linalg.norm(mobile)
            if norm <= 1e-10:
                continue
            correlation = float(np.dot(fixed, mobile) / norm)
            scores.append((correlation, row_shift, column_shift, float(np.sqrt(np.mean((fixed - mobile) ** 2)))))
    if not scores:
        return {"accepted": False, "reason": "Insufficient textured overlap"}
    scores.sort(reverse=True)
    best = scores[0]
    margin = best[0] - scores[1][0] if len(scores) > 1 else 0
    return {"accepted": best[0] >= .8 and margin >= .05, "row_shift": best[1], "column_shift": best[2],
            "displacement_pixels": float(np.hypot(best[1], best[2])), "correlation": best[0],
            "correlation_margin": margin, "residual_rmse": best[3],
            "note": "Integer translation estimate, not a surveyed geolocation accuracy measurement"}


@dataclass(frozen=True)
class RasterBand:
    path: str
    scale: float
    offset: float


class CogPreprocessor:
    def prepare(self, metadata, sources, qa_path, qa_scheme, *, shape=(64, 64), saturation_path=None, reference=None):
        try:
            import rasterio
            from rasterio.enums import Resampling
            from rasterio.transform import from_bounds
            from rasterio.vrt import WarpedVRT
        except ImportError as error:
            raise RuntimeError("COG preprocessing requires optional Rasterio/GDAL; no imagery was processed") from error
        if set(sources) != set(BANDS) or len(shape) != 2 or not all(type(size) is int and 4 <= size <= 128 for size in shape):
            raise ValueError("Supply four bands and an explicit bounded analysis grid")
        bbox = SiteInput.validate_bbox(metadata["bbox"])
        transform = from_bounds(*bbox, width=shape[1], height=shape[0])
        provenance = []

        def read(path, categorical=False):
            path = relative_path(path)
            with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", GDAL_CACHEMAX=64):
                with rasterio.open(path, driver="GTiff") as dataset:
                    if dataset.crs is None or dataset.count != 1:
                        raise ValueError("Expected a georeferenced single-band GeoTIFF")
                    provenance.append({"path": str(path), "source_crs": str(dataset.crs),
                                       "source_resolution": list(dataset.res), "source_transform": list(dataset.transform)})
                    with WarpedVRT(dataset, crs="EPSG:4326", transform=transform, width=shape[1], height=shape[0],
                                   resampling=Resampling.nearest,
                                   dtype="float32", nodata=float("nan")) as warped:
                        array = warped.read(1, masked=True)
                        return array.filled(np.nan), ~np.ma.getmaskarray(array)

        quality, quality_valid = read(qa_path, True)
        quality_valid &= np.isfinite(quality)
        saturation = None
        if saturation_path is not None:
            saturation, saturation_valid = read(saturation_path, True)
            quality_valid &= saturation_valid & np.isfinite(saturation)
            saturation = np.nan_to_num(saturation, nan=65535).astype(np.uint32)
        valid = quality_valid & decode_quality(np.nan_to_num(quality, nan=0).astype(np.uint32), qa_scheme, saturation)
        arrays = {}
        for name, source in sources.items():
            values, band_valid = read(source.path)
            arrays[name], band_valid = scale_reflectance(values, band_valid, scale=source.scale, offset=source.offset)
            valid &= band_valid
        registration = None
        if reference is not None:
            registration = measure_registration(reference["nir"], arrays["nir"], reference["valid_mask"], valid)
            if not registration["accepted"]:
                raise ValueError("Registration ambiguous; imagery must be reviewed")
            arrays = {name: shift_grid(array, registration["row_shift"], registration["column_shift"]) for name, array in arrays.items()}
            valid = shift_grid(valid, registration["row_shift"], registration["column_shift"], fill=False)
        payload = SceneInput.model_validate({**metadata, "crs": "EPSG:4326", "processing_level": "surface-reflectance",
                                            "bands": {name: values.tolist() for name, values in arrays.items()}, "valid_mask": valid.tolist()})
        return payload, {"sources": provenance, "qa_scheme": qa_scheme, "registration": registration,
                         "target_transform": list(transform), "target_crs": "EPSG:4326",
                         "target_pixel_size_degrees": [transform.a, abs(transform.e)],
                         "scaling": {name: {"scale": source.scale, "offset": source.offset} for name, source in sources.items()},
                         "resampling": "nearest reflectance and QA; no interpolation across masked pixels", "usable_fraction": float(valid.mean())}


def harmonize(arrays, coefficients, *, source_sensor, target_sensor, version):
    if not version or not source_sensor or not target_sensor or source_sensor == target_sensor or set(coefficients) != set(BANDS):
        raise ValueError("A versioned cross-sensor calibration is required")
    valid = np.asarray(arrays["valid_mask"], dtype=bool).copy()
    output = {}
    for name in BANDS:
        gain, offset = coefficients[name]
        output[name], band_valid = scale_reflectance(arrays[name], valid, scale=gain, offset=offset)
        valid &= band_valid
    output["valid_mask"] = valid
    return output, {"source_sensor": source_sensor, "target_sensor": target_sensor, "version": version,
                    "coefficients": coefficients, "empirical_validation_required": True}