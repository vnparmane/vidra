from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from ...services.shell.contracts import Investigation, Provenance, AnalystReviewInput as ReviewInput, Scene, SearchInput, SearchResult, Timeline


router = APIRouter(prefix="/api/analyst", tags=["Analyst shell · fixture-backed contracts"])


def backend(request: Request):
    scope = getattr(request.state, "tenant", "local")
    return request.app.state.analyst_workspaces.get(scope)


@router.get("/workspace")
def workspace(request: Request, services=Depends(backend)):
    return {**services.metadata(), "role": request.state.role, "actor": request.state.actor or "Local analyst"}


@router.post("/search", response_model=SearchResult)
def search(payload: SearchInput, services=Depends(backend)):
    try:
        return services.search(payload)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.get("/events/{event_id}", response_model=Investigation)
def investigation(event_id: str, services=Depends(backend)):
    return services.investigation(event_id)


@router.get("/events/{event_id}/timeline", response_model=Timeline)
def timeline(event_id: str, operation: Literal["all", "before", "after", "between", "nearest", "first", "latest", "pair"] = "all",
             timestamp: datetime | None = None, end: datetime | None = None, services=Depends(backend)):
    try:
        return services.timeline(event_id, operation, timestamp, end)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.get("/scenes/{scene_id}", response_model=Scene)
def scene(scene_id: str, services=Depends(backend)):
    return services.scene(scene_id)


@router.get("/scenes/{scene_id}/preview")
def preview(scene_id: str, product: Literal["natural", "change"] = "natural", services=Depends(backend)):
    return Response(services.preview(scene_id, product), media_type="image/png")


@router.get("/events/{event_id}/provenance", response_model=Provenance)
def provenance(event_id: str, services=Depends(backend)):
    return services.provenance(event_id)


@router.get("/events/{event_id}/history")
def history(event_id: str, services=Depends(backend)):
    return {"data_mode": services.metadata()["data_mode"], "versions": services.history(event_id)}


@router.post("/events/{event_id}/reviews", response_model=Investigation)
def review(event_id: str, payload: ReviewInput, request: Request, services=Depends(backend)):
    return services.review(event_id, payload, request.state.actor or "Local analyst")


@router.post("/events/{event_id}/simulate-arrival")
def simulate(event_id: str, services=Depends(backend)):
    return services.simulate_arrival(event_id)


@router.get("/events/{event_id}/export")
def export(event_id: str, services=Depends(backend)):
    return services.export(event_id)