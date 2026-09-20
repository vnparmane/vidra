import re
from datetime import datetime, timezone
from typing import Literal

from pydantic import Field, field_validator, model_validator

from ..domain.models import SiteInput, StrictModel, validate_wgs84_bbox


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}", value):
        raise ValueError("Expected a bounded alphanumeric identifier")
    return value


class Asset(StrictModel):
    href: str = Field(min_length=1, max_length=2048)
    media_type: str = Field(min_length=1, max_length=200)
    roles: list[str] = Field(default_factory=list, max_length=20)
    checksum: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class SceneRecord(StrictModel):
    scene_id: str
    collection: str
    acquired_at: datetime
    sensor: str = Field(min_length=1, max_length=100)
    bbox: list[float] = Field(min_length=4, max_length=4)
    crs: str = Field(min_length=1, max_length=100)
    resolution: float = Field(gt=0, le=100000)
    cloud_cover: float | None = Field(default=None, ge=0, le=100)
    processing_level: str = Field(min_length=1, max_length=100)
    assets: dict[str, Asset] = Field(min_length=1, max_length=100)
    provenance: dict = Field(default_factory=dict)

    _identifiers = field_validator("scene_id", "collection")(identifier)
    _bbox = field_validator("bbox")(validate_wgs84_bbox)

    @field_validator("acquired_at")
    @classmethod
    def timezone_required(cls, value):
        if value.tzinfo is None:
            raise ValueError("Acquisition time needs a timezone")
        return value


class TileRecord(StrictModel):
    tile_id: str
    scene_id: str
    collection: str
    bbox: list[float] = Field(min_length=4, max_length=4)
    crs: str = Field(min_length=1, max_length=100)
    resolution: float = Field(gt=0, le=100000)
    storage_uri: str = Field(min_length=1, max_length=2048)
    checksum: str = Field(pattern=r"^[a-f0-9]{64}$")

    _identifiers = field_validator("tile_id", "scene_id", "collection")(identifier)
    _bbox = field_validator("bbox")(validate_wgs84_bbox)


class InvestigationPlan(StrictModel):
    event_type: Literal["built_up_signal", "vegetation_loss"] | None = None
    status: Literal["confirmed", "review", "contradicted", "reviewed", "rejected", "withdrawn"] | None = None
    site_id: str | None = None
    since: datetime | None = None
    bbox: list[float] | None = None
    unsupported_constraints: list[str] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def safe_plan(self):
        if self.unsupported_constraints:
            raise ValueError("Unsupported constraints must be resolved before execution")
        if self.site_id is not None:
            identifier(self.site_id)
        if self.bbox is not None:
            SiteInput.validate_bbox(self.bbox)
        if self.since is not None:
            if self.since.tzinfo is None:
                raise ValueError("since requires timezone")
            self.since = self.since.astimezone(timezone.utc)
        return self