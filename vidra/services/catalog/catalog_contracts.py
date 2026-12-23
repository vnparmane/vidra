from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal, Protocol
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from ...domain.models import SiteInput, StrictModel


class CatalogSearchInput(StrictModel):
    site_id: str | None = Field(default=None, min_length=1, max_length=100)
    sensor: str | None = Field(default=None, min_length=1, max_length=80)
    bbox: list[float] | None = Field(default=None, min_length=4, max_length=4)
    start: datetime | None = None
    end: datetime | None = None
    synthetic: bool | None = False
    offset: int = Field(default=0, ge=0, le=20000)
    limit: int = Field(default=20, ge=1, le=100)

    @model_validator(mode="after")
    def validate_filters(self):
        if self.bbox is not None:
            SiteInput.validate_bbox(self.bbox)
        for name in ("start", "end"):
            value = getattr(self, name)
            if value is not None:
                if value.tzinfo is None:
                    raise ValueError("Acquisition filters require explicit timezones")
                setattr(self, name, value.astimezone(timezone.utc))
        if self.start and self.end and self.start >= self.end:
            raise ValueError("end must be after start; end is exclusive")
        return self


class CatalogAsset(StrictModel):
    asset_id: str
    storage_uri: str
    checksum: str | None
    checksum_status: Literal["recorded_not_verified", "legacy_missing"]
    representation: Literal["prepared-grid-npz"] = "prepared-grid-npz"
    preview_path: str
    preview_product: Literal["false_color"] = "false_color"


class CatalogObservation(StrictModel):
    observation_id: str
    scene_id: str
    site_id: str
    acquisition_time: datetime
    sensor: str
    source: str
    synthetic: bool
    bbox: list[float]
    crs: str
    shape: list[int]
    bands: list[str]
    processing_level: str
    input_digest: str
    usable_fraction: float
    asset: CatalogAsset
    analysis_run_id: None = None


class CatalogSearchResult(StrictModel):
    data_mode: Literal["catalog"] = "catalog"
    items: list[CatalogObservation]
    total: int
    offset: int
    limit: int
    interpreted_filters: CatalogSearchInput
    ranking_method: Literal["acquisition_desc_scene_id_asc"] = "acquisition_desc_scene_id_asc"


class SaveInvestigationInput(StrictModel):
    request_id: UUID
    title: str = Field(min_length=1, max_length=160)
    notes: str = Field(default="", max_length=4000)
    scene_ids: list[str] = Field(min_length=1, max_length=200)
    search_context: CatalogSearchInput | None = None

    @field_validator("scene_ids")
    @classmethod
    def validate_selection(cls, values):
        if len(values) != len(set(values)) or any(not 1 <= len(value) <= 100 for value in values):
            raise ValueError("Select unique, bounded scene identifiers")
        return values


class EditInvestigationInput(StrictModel):
    expected_revision: int = Field(ge=1, strict=True)
    title: str = Field(min_length=1, max_length=160)
    notes: str = Field(default="", max_length=4000)


class RefreshEvidenceInput(StrictModel):
    expected_revision: int = Field(ge=1, strict=True)
    preview_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    scene_ids: list[str] = Field(min_length=1, max_length=200)
    note: str = Field(min_length=1, max_length=2000)

    @field_validator("scene_ids")
    @classmethod
    def validate_selection(cls, values):
        return SaveInvestigationInput.validate_selection(values)

    @field_validator("note")
    @classmethod
    def validate_note(cls, value):
        if not value.strip():
            raise ValueError("An evidence refresh rationale is required")
        return value.strip()


class BaselineChange(StrictModel):
    series_id: str
    before: list[str]
    after: list[str]


class RefreshAnalysisInput(RefreshEvidenceInput):
    request_id: UUID


class EvidenceUpdate(StrictModel):
    kind: Literal["append_observations"]
    policy: Literal["compatible-pinned-series-v1"]
    previous_revision: int
    preview_digest: str
    added_scene_ids: list[str]
    note: str
    baseline_changes: list[BaselineChange]


class EvidenceCandidate(StrictModel):
    observation: CatalogObservation
    reason: Literal["later_acquisition", "backfill_or_gap"]


class EvidencePreview(StrictModel):
    investigation_id: str
    revision: int
    policy: Literal["compatible-pinned-series-v1"]
    preview_digest: str
    candidates: list[EvidenceCandidate]
    available_slots: int
    excluded: dict[str, int]
    notice: str


class SavedInvestigation(StrictModel):
    data_mode: Literal["catalog"] = "catalog"
    investigation_id: str
    request_id: UUID
    revision: int
    title: str
    notes: str
    created_at: datetime
    updated_at: datetime
    created_by: str
    updated_by: str
    observations: list[CatalogObservation]
    search_context: CatalogSearchInput | None
    analysis_run_id: None = None
    evidence_status: Literal["observations_only"] = "observations_only"
    evidence_update: EvidenceUpdate | None = None


class RefreshAnalysisReceipt(StrictModel):
    request_id: UUID
    created_by: str
    created_at: datetime
    investigation: SavedInvestigation
    run_id: str
    run_path: str
    receipt_path: str


class InvestigationSummary(StrictModel):
    investigation_id: str
    revision: int
    title: str
    updated_at: datetime
    created_by: str
    observation_count: int


class InvestigationList(StrictModel):
    data_mode: Literal["catalog"] = "catalog"
    items: list[InvestigationSummary]
    total: int
    offset: int
    limit: int


class InvestigationHistory(StrictModel):
    data_mode: Literal["catalog"] = "catalog"
    versions: list[SavedInvestigation]


class CatalogRepositoryPort(Protocol):
    def search(self, query: CatalogSearchInput) -> tuple[list[dict], int]: ...
    def scene(self, scene_id: str) -> dict: ...
    def save(self, payload: SaveInvestigationInput, actor: str) -> dict: ...
    def get(self, investigation_id: str, revision: int | None = None) -> dict: ...
    def list(self, offset: int, limit: int) -> tuple[list[dict], int]: ...
    def edit(self, investigation_id: str, payload: EditInvestigationInput, actor: str) -> dict: ...
    def history(self, investigation_id: str) -> list[dict]: ...
    def preview_refresh(self, investigation_id: str) -> dict: ...
    def refresh(self, investigation_id: str, payload: RefreshEvidenceInput, actor: str) -> dict: ...
    def refresh_in_transaction(self, connection, investigation_id: str, payload: RefreshEvidenceInput, actor: str) -> dict: ...