from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from ...services.catalog.catalog_contracts import (CatalogObservation, CatalogSearchInput, CatalogSearchResult,
                                                 EditInvestigationInput, InvestigationHistory, InvestigationList,
                                                 SavedInvestigation, SaveInvestigationInput)
from ...services.catalog.catalog_contracts import EvidencePreview, RefreshEvidenceInput, RefreshAnalysisInput, RefreshAnalysisReceipt
from ..dependencies import get_store
from ...services.catalog.analysis_runs import AnalysisRequest, AnalysisReview
from ...domain.errors import BackendUnavailable
from ..policy import requires, Role


router = APIRouter(prefix="/api/analyst", tags=["Persistent catalog investigations"])


def services(request: Request, store=Depends(get_store)):
    remote = request.app.state.catalog_workspaces
    if remote is not None:
        return remote.get(request.state.tenant)
    return store.analyst_catalog


def analysis_services(catalog=Depends(services)):
    if catalog.analysis is None:
        raise BackendUnavailable("Snapshot analysis backend unavailable")
    return catalog


@router.get("/catalog/workspace")
@requires(Role.VIEWER)
def workspace(request: Request, catalog=Depends(services)):
    return {**catalog.metadata(), "role": request.state.role, "actor": request.state.actor or "Local analyst"}


@router.post("/catalog/search", response_model=CatalogSearchResult)
@requires(Role.VIEWER)
def search(payload: CatalogSearchInput, catalog=Depends(services)):
    return catalog.search(payload)


@router.get("/catalog/scenes/{scene_id}", response_model=CatalogObservation)
@requires(Role.VIEWER)
def scene(scene_id: str, catalog=Depends(services)):
    return catalog.scene(scene_id)


@router.get("/catalog/scenes/{scene_id}/preview")
@requires(Role.VIEWER)
def preview(scene_id: str, catalog=Depends(services)):
    return Response(catalog.preview(scene_id), media_type="image/png")


@router.post("/investigations", response_model=SavedInvestigation, status_code=201)
@requires(Role.ANALYST)
def save(payload: SaveInvestigationInput, request: Request, catalog=Depends(services)):
    return catalog.save(payload, request.state.actor or "Local analyst")


@router.get("/investigations", response_model=InvestigationList)
@requires(Role.VIEWER)
def investigations(offset: int = Query(default=0, ge=0, le=1000), limit: int = Query(default=20, ge=1, le=100), catalog=Depends(services)):
    return catalog.list(offset, limit)


@router.get("/investigations/{investigation_id}", response_model=SavedInvestigation)
@requires(Role.VIEWER)
def investigation(investigation_id: str, revision: int | None = Query(default=None, ge=1), catalog=Depends(services)):
    return catalog.get(investigation_id, revision)


@router.patch("/investigations/{investigation_id}", response_model=SavedInvestigation)
@requires(Role.ANALYST)
def edit(investigation_id: str, payload: EditInvestigationInput, request: Request, catalog=Depends(services)):
    return catalog.edit(investigation_id, payload, request.state.actor or "Local analyst")


@router.get("/investigations/{investigation_id}/history", response_model=InvestigationHistory)
@requires(Role.VIEWER)
def history(investigation_id: str, catalog=Depends(services)):
    return catalog.history(investigation_id)


@router.get("/investigations/{investigation_id}/evidence-preview", response_model=EvidencePreview)
@requires(Role.VIEWER)
def evidence_preview(investigation_id: str, catalog=Depends(services)):
    return catalog.preview_refresh(investigation_id)


@router.post("/investigations/{investigation_id}/evidence-refresh", response_model=SavedInvestigation)
@requires(Role.ANALYST)
def evidence_refresh(investigation_id: str, payload: RefreshEvidenceInput, request: Request, catalog=Depends(services)):
    return catalog.refresh(investigation_id, payload, request.state.actor or "Local analyst")


@router.post("/investigations/{investigation_id}/evidence-refresh-analysis", response_model=RefreshAnalysisReceipt, status_code=202)
@requires(Role.ANALYST)
def refresh_and_analyze(investigation_id: str, payload: RefreshAnalysisInput, request: Request, catalog=Depends(analysis_services)):
    return catalog.refresh_and_analyze(investigation_id, payload, request.state.actor or "Local analyst")


@router.get("/investigations/{investigation_id}/refresh-analysis-requests/{request_id}", response_model=RefreshAnalysisReceipt)
@requires(Role.VIEWER)
def refresh_receipt(investigation_id: str, request_id: UUID, catalog=Depends(analysis_services)):
    return catalog.refresh_receipt(investigation_id, request_id)


@router.get("/investigations/{investigation_id}/export")
@requires(Role.VIEWER)
def export(investigation_id: str, revision: int | None = Query(default=None, ge=1), catalog=Depends(services)):
    return catalog.export(investigation_id, revision)


@router.post("/investigations/{investigation_id}/analysis-runs", status_code=202)
@requires(Role.ANALYST)
def request_analysis(investigation_id: str, payload: AnalysisRequest, request: Request, catalog=Depends(analysis_services)):
    try:
        return catalog.analysis.request(investigation_id, payload, request.state.actor or "Local analyst")
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.get("/investigations/{investigation_id}/analysis-runs")
@requires(Role.VIEWER)
def analysis_runs(investigation_id: str, offset: int = Query(default=0, ge=0, le=1000),
                  limit: int = Query(default=20, ge=1, le=100), catalog=Depends(analysis_services)):
    return catalog.analysis.repository.list(investigation_id, offset=offset, limit=limit)


@router.get("/analysis-runs/{run_id}")
@requires(Role.VIEWER)
def analysis_run(run_id: str, catalog=Depends(analysis_services)):
    return catalog.analysis.repository.get(run_id)


@router.get("/analysis-runs/{run_id}/history")
@requires(Role.VIEWER)
def analysis_history(run_id: str, catalog=Depends(analysis_services)):
    return catalog.analysis.repository.history(run_id)


@router.get("/analysis-runs/{run_id}/export")
@requires(Role.VIEWER)
def analysis_export(run_id: str, review_revision: int | None = Query(default=None, ge=0), catalog=Depends(analysis_services)):
    return catalog.analysis.repository.export(run_id, review_revision)


@router.get("/analysis-runs/{run_id}/artifacts/{index}")
@requires(Role.VIEWER)
def analysis_artifact(run_id: str, index: int, kind: Literal["built_up_signal", "vegetation_loss", "valid_mask"] = "built_up_signal", catalog=Depends(analysis_services)):
    try:
        return Response(catalog.analysis.preview(run_id, index, kind), media_type="image/png")
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.post("/analysis-runs/{run_id}/reviews", status_code=201)
@requires(Role.ANALYST)
def analysis_review(run_id: str, payload: AnalysisReview, request: Request, catalog=Depends(analysis_services)):
    return catalog.analysis.repository.review(run_id, payload, request.state.actor or "Local analyst")


@router.post("/analysis-runs/{run_id}/cancel")
@requires(Role.ANALYST)
def cancel_analysis(run_id: str, request: Request, catalog=Depends(analysis_services)):
    catalog.analysis.repository.cancel(run_id, request.state.actor or "Local analyst")
    return catalog.analysis.repository.get(run_id)


@router.post("/analysis-runs/{run_id}/retry")
@requires(Role.ADMIN)
def retry_analysis(run_id: str, request: Request, catalog=Depends(analysis_services)):
    catalog.analysis.repository.retry(run_id, request.state.actor or "Local operator")
    return catalog.analysis.repository.get(run_id)


@router.get("/catalog/processing")
@requires(Role.VIEWER)
def processing(catalog=Depends(analysis_services)):
    result = {"analysis_runs": catalog.analysis.repository.stats(), "scientific_validation": "unavailable"}
    if catalog.storage_mode == "postgis-s3-prepared-grid":
        from ...production.outbox import CatalogOutbox
        result["outbox"] = CatalogOutbox(catalog.repository).status()
    else:
        result["outbox"] = {"state": "not_applicable", "notice": "Local series are computed from authoritative records on request."}
    return result


@router.get("/catalog/sites/{site_id}/series")
@requires(Role.VIEWER)
def series(site_id: str, catalog=Depends(services)):
    if catalog.storage_mode == "postgis-s3-prepared-grid":
        from ...production.outbox import CatalogOutbox
        return CatalogOutbox(catalog.repository).series(site_id)
    from ...domain.series import observation_series
    repository = catalog.repository
    with repository.database.connect() as connection:
        scenes = repository.catalog.scenes(connection, site_id)
    return {"data_mode": "catalog", "projection": "on_request", "items": observation_series(scenes)}
