import hashlib
import json
from datetime import datetime, timezone

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, str_strip_whitespace=True)


def validate_wgs84_bbox(value):
    """Shared WGS84 bounding-box rule for every grid-aligned model.

    Declared as a plain function so other modules can register it directly with
    ``field_validator("bbox")(validate_wgs84_bbox)``. Re-registering an already
    decorated validator is unsupported by pydantic and fails during validation
    with a ValidationInfo unpack error, so the rule lives here once.
    """
    west, south, east, north = value
    if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
        raise ValueError("Expected non-antimeridian WGS84 [west,south,east,north]")
    if east - west < 1e-8 or north - south < 1e-8:
        raise ValueError("Bounding grid spans must be at least 1e-8 degrees")
    return value


class SiteInput(StrictModel):
    name: str = Field(min_length=1, max_length=100)
    bbox: list[float] = Field(min_length=4, max_length=4)

    @field_validator("name")
    @classmethod
    def clean_name(cls, value):
        if not value.strip():
            raise ValueError("Name cannot be blank")
        return value.strip()

    @field_validator("bbox")
    @classmethod
    def validate_bbox(cls, value):
        return validate_wgs84_bbox(value)


class SceneInput(StrictModel):
    scene_id: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_.-]+$")
    site_id: str = Field(min_length=1, max_length=100)
    sensor: str = Field(min_length=1, max_length=80)
    acquired_at: datetime
    source: str = Field(min_length=1, max_length=300)
    synthetic: bool = False
    crs: str = "EPSG:4326"
    processing_level: str = "surface-reflectance"
    bbox: list[float] = Field(min_length=4, max_length=4)
    bands: dict[str, list[list[float]]]
    valid_mask: list[list[bool]]

    @field_validator("acquired_at")
    @classmethod
    def validate_time(cls, value):
        if value.tzinfo is None:
            raise ValueError("Acquisition time must include timezone")
        value = value.astimezone(timezone.utc)
        if value > datetime.now(timezone.utc):
            raise ValueError("Future acquisitions are not observations")
        return value

    @model_validator(mode="after")
    def validate_grid(self):
        SiteInput.validate_bbox(self.bbox)
        if self.crs != "EPSG:4326" or self.processing_level != "surface-reflectance":
            raise ValueError("Supply analysis-ready EPSG:4326 surface reflectance")
        if set(self.bands) != {"red", "green", "nir", "swir"}:
            raise ValueError("Exactly red, green, nir, and swir bands are required")
        shape = None
        for band in self.bands.values():
            try:
                array = np.asarray(band, dtype=float)
            except ValueError as error:
                raise ValueError("Band arrays must be rectangular") from error
            if array.ndim != 2 or not all(4 <= size <= 128 for size in array.shape):
                raise ValueError("Grid dimensions must each be between 4 and 128")
            if shape is not None and array.shape != shape:
                raise ValueError("All bands must share a grid")
            if not np.isfinite(array).all() or np.any((array < 0) | (array > 1)):
                raise ValueError("Reflectance must be finite and scaled to [0,1]")
            shape = array.shape
        if np.asarray(self.valid_mask).shape != shape:
            raise ValueError("valid_mask must match the band grid")
        return self

    def digest(self):
        payload = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode()).hexdigest()


class ReviewInput(StrictModel):
    decision: str = Field(pattern="^(accept|reject|needs_review)$")
    reviewer: str = Field(min_length=1, max_length=80)
    note: str = Field(min_length=3, max_length=2000)
    revision: str = Field(min_length=64, max_length=64)


class DiscoveryInput(SiteInput):
    start: datetime
    end: datetime
    max_cloud: float = Field(default=30, ge=0, le=100)

    @model_validator(mode="after")
    def ordered_dates(self):
        if self.start.tzinfo is None or self.end.tzinfo is None:
            raise ValueError("Discovery dates require timezones")
        if self.end <= self.start:
            raise ValueError("end must be later than start")
        return self