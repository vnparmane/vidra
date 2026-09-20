from urllib.parse import quote

from ...domain.errors import BackendUnavailable
# The processor manifest module is provenance-pinned by path, so it is imported
# across packages rather than moved next to its consumers.
from ..analyst.processing import processor_manifest
from .catalog_contracts import (CatalogAsset, CatalogObservation, CatalogRepositoryPort, CatalogSearchResult,
                                EvidenceCandidate, EvidencePreview, InvestigationHistory, InvestigationList, InvestigationSummary,
                                RefreshAnalysisReceipt, SavedInvestigation)


class CatalogAnalystService:
    def __init__(self, repository: CatalogRepositoryPort, imagery, *, storage_mode="local-prepared-grid", analysis=None):
        self.repository = repository
        self.imagery = imagery
        self.analysis = analysis
        if storage_mode not in {"local-prepared-grid", "postgis-s3-prepared-grid"}:
            raise ValueError("Unsupported catalog storage mode")
        self.storage_mode = storage_mode

    def metadata(self):
        return {"data_mode": "catalog", "storage": self.storage_mode, "persistent": True,
                "capabilities": {"metadata_search": "experimental", "saved_investigations": "experimental",
                                 "evidence_refresh": "experimental",
                                 "atomic_refresh_analysis": "experimental" if self.analysis and self.analysis.repository.catalog is self.repository else "unavailable",
                                 "raster_preview": "experimental", "semantic_search": "unavailable",
                                 "snapshot_analysis": "experimental" if self.analysis else "unavailable",
                                 "production_analysis_runs": "unavailable", "production_storage": "experimental" if self.storage_mode == "postgis-s3-prepared-grid" else "unavailable"},
                "notice": "Stored observations, not shell fixtures. Synthetic labels are supplied at ingestion; source authenticity is not independently verified."}

    def _observation(self, scene):
        checksum = scene.get("storage_checksum")
        return CatalogObservation(observation_id=scene["scene_id"], scene_id=scene["scene_id"], site_id=scene["site_id"],
                                  acquisition_time=scene["acquired_at"], sensor=scene["sensor"], source=scene["source"],
                                  synthetic=scene["synthetic"], bbox=scene["bbox"], crs=scene["crs"], shape=scene["shape"],
                                  bands=scene["bands"], processing_level=scene["processing_level"], input_digest=scene["digest"],
                                  usable_fraction=scene["summary"]["usable_fraction"],
                                  asset=CatalogAsset(asset_id=scene["digest"] + ":prepared-grid", storage_uri=scene["storage_uri"],
                                                     checksum=checksum, checksum_status="recorded_not_verified" if checksum else "legacy_missing",
                                                     preview_path="/api/analyst/catalog/scenes/" + quote(scene["scene_id"], safe="") + "/preview"))

    def _saved(self, document):
        return SavedInvestigation(**{key: value for key, value in document.items() if key != "scenes"},
                                  observations=[self._observation(scene) for scene in document["scenes"]])

    def search(self, payload):
        scenes, total = self.repository.search(payload)
        return CatalogSearchResult(items=[self._observation(scene) for scene in scenes], total=total,
                                   offset=payload.offset, limit=payload.limit, interpreted_filters=payload)

    def scene(self, scene_id):
        return self._observation(self.repository.scene(scene_id))

    def preview(self, scene_id):
        self.repository.scene(scene_id)
        return self.imagery.preview(scene_id, "false_color")

    def save(self, payload, actor):
        return self._saved(self.repository.save(payload, actor))

    def get(self, investigation_id, revision=None):
        return self._saved(self.repository.get(investigation_id, revision))

    def list(self, offset, limit):
        documents, total = self.repository.list(offset, limit)
        items = [InvestigationSummary(investigation_id=document["investigation_id"], revision=document["revision"],
                                      title=document["title"], updated_at=document["updated_at"], created_by=document["created_by"],
                                      observation_count=len(document["scenes"])) for document in documents]
        return InvestigationList(items=items, total=total, offset=offset, limit=limit)

    def edit(self, investigation_id, payload, actor):
        return self._saved(self.repository.edit(investigation_id, payload, actor))

    def history(self, investigation_id):
        return InvestigationHistory(versions=[self._saved(document) for document in self.repository.history(investigation_id)])

    def preview_refresh(self, investigation_id):
        preview = self.repository.preview_refresh(investigation_id)
        return EvidencePreview(**{key: value for key, value in preview.items() if key != "candidates"},
                               candidates=[EvidenceCandidate(observation=self._observation(item["scene"]), reason=item["reason"])
                                           for item in preview["candidates"]])

    def refresh(self, investigation_id, payload, actor):
        return self._saved(self.repository.refresh(investigation_id, payload, actor))

    def _analysis_repository(self):
        if self.analysis is None or self.analysis.repository.catalog is not self.repository:
            raise BackendUnavailable("Atomic workflow requires analysis and catalog to share a repository transaction")
        return self.analysis.repository

    def _refresh_receipt(self, receipt):
        investigation_id = quote(receipt["investigation"]["investigation_id"], safe="")
        return RefreshAnalysisReceipt(**{key: value for key, value in receipt.items() if key != "investigation"},
                                      investigation=self._saved(receipt["investigation"]),
                                      run_path="/api/analyst/analysis-runs/" + quote(receipt["run_id"], safe=""),
                                      receipt_path=f"/api/analyst/investigations/{investigation_id}/refresh-analysis-requests/{receipt['request_id']}")

    def refresh_and_analyze(self, investigation_id, payload, actor):
        receipt = self._analysis_repository().refresh_and_request(investigation_id, payload, actor, processor_manifest)
        return self._refresh_receipt(receipt)

    def refresh_receipt(self, investigation_id, request_id):
        return self._refresh_receipt(self._analysis_repository().refresh_receipt(investigation_id, request_id))

    def export(self, investigation_id, revision=None):
        return {"format": "earthwatch-catalog-investigation-v1", "data_mode": "catalog",
                "investigation": self.get(investigation_id, revision),
                "notice": "Metadata snapshot and recorded asset references only; no imagery bytes, verified source authenticity or change conclusion."}