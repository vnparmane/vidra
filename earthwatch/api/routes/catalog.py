from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response

from ...domain.models import SceneInput, SiteInput
from ...services.timeline import temporal_selection
from ..dependencies import get_store


router = APIRouter(prefix="/api", tags=["Catalog and ingestion"])


@router.get("/sites")
def sites(store=Depends(get_store)):
    return store.sites()


@router.post("/sites", status_code=201)
def create_site(payload: SiteInput, store=Depends(get_store)):
    return store.create_site(payload)


@router.get("/sites/{site_id}/scenes")
def scenes(site_id: str, store=Depends(get_store)):
    return store.scenes(site_id)


@router.get("/sites/{site_id}/observations")
def observations(site_id: str, store=Depends(get_store)):
    return store.catalog.observations(site_id)


@router.get("/sites/{site_id}/candidates")
def candidates(site_id: str, store=Depends(get_store)):
    return store.event_repository.candidates(site_id)


@router.get("/sites/{site_id}/timeline")
def timeline(site_id: str, operation: Literal["all", "first", "latest", "before", "after", "between", "nearest", "pair"] = "all",
             timestamp: datetime | None = None, end: datetime | None = None, store=Depends(get_store)):
    try:
        results = temporal_selection(store.scenes(site_id), operation, timestamp, end)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    return {"operation": operation, "scenes": results}


@router.post("/sites/{site_id}/reanalyze")
def reanalyze(site_id: str, store=Depends(get_store)):
    return store.ingestion.reanalyze(site_id)


@router.post("/scenes", status_code=201)
def ingest(payload: SceneInput, response: Response, store=Depends(get_store)):
    result = store.ingest(payload)
    if result["duplicate"]:
        response.status_code = 200
    return result


@router.post("/scenes/queue", status_code=202)
def enqueue(payload: SceneInput, store=Depends(get_store)):
    return store.queue.enqueue(payload)


@router.get("/scenes/{scene_id}")
def scene(scene_id: str, store=Depends(get_store)):
    return store.catalog.scene(scene_id)


@router.get("/scenes/{scene_id}/preview")
def preview(scene_id: str, product: Literal["false_color", "change"] = "false_color",
            kind: Literal["built_up_signal", "vegetation_loss"] = "built_up_signal", store=Depends(get_store)):
    return Response(store.preview(scene_id, product, kind), media_type="image/png")