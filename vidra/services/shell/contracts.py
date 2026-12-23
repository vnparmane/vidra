from datetime import datetime, timezone
from typing import Literal, Protocol

from pydantic import Field, model_validator

from ...domain.models import SiteInput, StrictModel


Category = Literal["construction", "vegetation", "water", "road"]


class Versions(StrictModel):
    dataset: str
    processing: str
    model: str | None = None
    policy: str


class Scene(StrictModel):
    scene_id: str
    tile_id: str
    acquisition_time: datetime
    sensor: str
    footprint: dict
    bbox: list[float]
    crs: str = "EPSG:4326"
    resolution_m: float
    usable_fraction: float
    quality_flags: list[str]
    synthetic: bool = True
    preview_path: str


class Review(StrictModel):
    decision: Literal["accept", "reject", "needs_review"]
    note: str
    actor: str
    evidence_revision: str
    created_at: datetime


class Event(StrictModel):
    event_id: str
    title: str
    area_id: str
    area_name: str
    category: Category
    bbox: list[float]
    geometry: dict
    machine_status: Literal["supported", "uncertain", "contradicted"]
    review_status: Literal["unreviewed", "accepted", "rejected", "needs_review", "stale"]
    first_supported: datetime | None
    latest_observation: datetime
    supporting_observations: int
    observation_count: int
    confidence: float | None = None
    uncertainty: list[str]
    evidence_revision: str
    synthetic: bool = True
    reference_tile_id: str
    tags: list[str]


class SearchInput(StrictModel):
    query: str = Field(default="", max_length=300)
    category: Category | None = None
    area_id: str | None = Field(default=None, max_length=100)
    sensor: str | None = Field(default=None, max_length=100)
    review_status: Literal["unreviewed", "accepted", "rejected", "needs_review", "stale", "pending"] | None = None
    start: datetime | None = None
    end: datetime | None = None
    bbox: list[float] | None = Field(default=None, min_length=4, max_length=4)
    reference_tile_id: str | None = Field(default=None, max_length=100)
    offset: int = Field(default=0, ge=0, le=10000)
    limit: int = Field(default=20, ge=1, le=100)

    @model_validator(mode="after")
    def validate_filters(self):
        for name in ("start", "end"):
            value = getattr(self, name)
            if value is not None:
                if value.tzinfo is None:
                    raise ValueError("Date filters require explicit timezones")
                setattr(self, name, value.astimezone(timezone.utc))
        if self.start and self.end and self.start >= self.end:
            raise ValueError("end must be after start; the end bound is exclusive")
        if self.bbox is not None:
            SiteInput.validate_bbox(self.bbox)
        if self.reference_tile_id and self.query:
            raise ValueError("Choose text search or reference-image search, not both")
        return self


class SearchHit(StrictModel):
    rank: int
    event: Event
    matching_scene_ids: list[str]
    preview_path: str
    similarity: float | None = None
    explanation: str


class SearchResult(StrictModel):
    data_mode: Literal["mock", "live"]
    items: list[SearchHit]
    total: int
    offset: int
    limit: int
    interpreted_filters: dict
    ranking_method: str
    warning: str | None = None


class Observation(StrictModel):
    observation_id: str
    scene: Scene
    support: Literal["baseline", "supports", "contradicts", "unknown"]
    note: str


class Timeline(StrictModel):
    data_mode: Literal["mock", "live"]
    event_id: str
    observations: list[Observation]
    baseline_scene_ids: list[str]
    default_pair: list[str]
    earliest_supported: datetime | None
    note: str


class Investigation(StrictModel):
    data_mode: Literal["mock", "live"]
    event: Event
    observations: list[Observation]
    baseline_scene_ids: list[str]
    default_pair: list[str]
    analysis_id: str
    change_preview_path: str
    versions: Versions
    review: Review | None = None
    review_stale: bool
    can_simulate_arrival: bool
    processing_note: str


class AnalystReviewInput(StrictModel):
    decision: Literal["accept", "reject", "needs_review"]
    note: str = Field(min_length=3, max_length=2000)
    evidence_revision: str = Field(pattern=r"^[a-f0-9]{64}$")


class ProvenanceNode(StrictModel):
    node_id: str
    kind: str
    label: str
    attributes: dict


class Provenance(StrictModel):
    data_mode: Literal["mock", "live"]
    event_id: str
    revision: str
    nodes: list[ProvenanceNode]
    edges: list[dict[str, str]]
    versions: Versions
    complete_for_fixture: bool


class AnalystBackend(Protocol):
    def metadata(self) -> dict: ...
    def search(self, query: SearchInput) -> SearchResult: ...
    def investigation(self, event_id: str) -> Investigation: ...
    def timeline(self, event_id: str, operation: str, timestamp=None, end=None) -> Timeline: ...
    def scene(self, scene_id: str) -> Scene: ...
    def provenance(self, event_id: str) -> Provenance: ...
    def review(self, event_id: str, payload: AnalystReviewInput, actor: str) -> Investigation: ...
    def history(self, event_id: str) -> list[dict]: ...
    def simulate_arrival(self, event_id: str) -> dict: ...
    def preview(self, scene_id: str, product: str) -> bytes: ...
    def export(self, event_id: str) -> dict: ...