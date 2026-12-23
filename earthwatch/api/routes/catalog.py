from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from ...domain.models import SceneInput, SiteInput
from ...services.timeline import temporal_selection
from ..dependencies import get_store
from ..policy import requires, Role


router = APIRouter(prefix="/api", tags=["Catalog and ingestion"])


@router.get("/sites")
@requires(Role.VIEWER)
def sites(offset: int = Query(default=0, ge=0), limit: int = Query(default=200, ge=1, le=1000), store=Depends(get_store)):
    return store.sites(offset=offset, limit=limit)


@router.post("/sites", status_code=201)
@requires(Role.ADMIN)
def create_site(payload: SiteInput, store=Depends(get_store)):
    return store.create_site(payload)


@router.get("/sites/{site_id}/scenes")
@requires(Role.VIEWER)
def scenes(site_id: str, offset: int = Query(default=0, ge=0), limit: int = Query(default=200, ge=1, le=1000), store=Depends(get_store)):
    return store.scenes(site_id, offset=offset, limit=limit)


@router.get("/sites/{site_id}/observations")
@requires(Role.VIEWER)
def observations(site_id: str, offset: int = Query(default=0, ge=0), limit: int = Query(default=200, ge=1, le=1000), store=Depends(get_store)):
    return store.catalog.observations(site_id, offset=offset, limit=limit)


@router.get("/sites/{site_id}/candidates")
@requires(Role.VIEWER)
def candidates(site_id: str, offset: int = Query(default=0, ge=0), limit: int = Query(default=200, ge=1, le=1000), store=Depends(get_store)):
    return store.event_repository.candidates(site_id, offset=offset, limit=limit)


@router.get("/sites/{site_id}/timeline")
@requires(Role.VIEWER)
def timeline(site_id: str, operation: Literal["all", "first", "latest", "before", "after", "between", "nearest", "pair"] = "all",
             timestamp: datetime | None = None, end: datetime | None = None, store=Depends(get_store)):
    try:
        results = temporal_selection(store.scenes(site_id), operation, timestamp, end)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    return {"operation": operation, "scenes": results}


@router.post("/sites/{site_id}/reanalyze")
@requires(Role.ADMIN)
def reanalyze(site_id: str, store=Depends(get_store)):
    return store.ingestion.reanalyze(site_id)


@router.post("/scenes", status_code=201)
@requires(Role.ADMIN)
def ingest(payload: SceneInput, response: Response, store=Depends(get_store)):
    result = store.ingest(payload)
    if result["duplicate"]:
        response.status_code = 200
    return result


@router.post("/scenes/queue", status_code=202)
@requires(Role.ADMIN)
def enqueue(payload: SceneInput, store=Depends(get_store)):
    try:
        return store.queue.enqueue(payload)
    except ValueError as error:
        message = str(error)
        raise HTTPException(413 if "4 MiB" in message else 422, message) from error


@router.get("/scenes/{scene_id}")
@requires(Role.VIEWER)
def scene(scene_id: str, store=Depends(get_store)):
    return store.catalog.scene(scene_id)


@router.get("/scenes/{scene_id}/preview")
@requires(Role.VIEWER)
def preview(scene_id: str, product: Literal["false_color", "change"] = "false_color",
            kind: Literal["built_up_signal", "vegetation_loss"] = "built_up_signal", store=Depends(get_store)):
    return Response(store.preview(scene_id, product, kind), media_type="image/png")
