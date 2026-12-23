import json
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from ...domain.models import ReviewInput, SiteInput
from ...services.knowledge import evidence_graph
from ...services.search import parse_query
from ..dependencies import get_store
from ..policy import requires, Role


router = APIRouter(prefix="/api/events", tags=["Event investigation"])


@router.get("")
@requires(Role.VIEWER)
def events(q: str = Query(default="", max_length=300), site_id: str | None = None,
           event_type: Literal["built_up_signal", "vegetation_loss"] | None = None,
           status: Literal["confirmed", "review", "contradicted", "reviewed", "rejected", "withdrawn"] | None = None,
           since: datetime | None = None, bbox: str | None = None,
           offset: int = Query(default=0, ge=0), limit: int = Query(default=200, ge=1, le=1000),
           store=Depends(get_store)):
    try:
        filters = parse_query(q)
        for key, value in [("event_type", event_type), ("status", status)]:
            if value and key in filters and filters[key] != value:
                raise ValueError(f"Query and dropdown disagree on {key}")
            if value:
                filters[key] = value
        if since:
            if since.tzinfo is None:
                raise ValueError("since must include timezone")
            explicit = since.astimezone(timezone.utc).isoformat()
            filters["since"] = max(explicit, filters.get("since", explicit))
        if bbox:
            filters["bbox"] = SiteInput(name="search", bbox=[float(value) for value in bbox.split(",")]).bbox
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    if site_id:
        store.site(site_id)
        filters["site_id"] = site_id
    return {"events": store.events(**filters, offset=offset, limit=limit), "interpreted_filters": filters,
            "search_mode": "deterministic supported grammar; no LLM or vector search"}


@router.get("/{event_id}")
@requires(Role.VIEWER)
def event(event_id: str, store=Depends(get_store)):
    return store.event(event_id)


@router.get("/{event_id}/export")
@requires(Role.VIEWER)
def export(event_id: str, store=Depends(get_store)):
    event = store.event(event_id)
    feature = {"type": "Feature", "id": event_id, "geometry": event.pop("geometry"), "properties": event}
    return Response(json.dumps(feature, indent=2), media_type="application/geo+json",
                    headers={"Content-Disposition": f'attachment; filename="event-{event_id}.geojson"'})


@router.get("/{event_id}/history")
@requires(Role.VIEWER)
def history(event_id: str, store=Depends(get_store)):
    return store.event_repository.history(event_id)


@router.get("/{event_id}/history/{version_id}")
@requires(Role.VIEWER)
def version(event_id: str, version_id: int, store=Depends(get_store)):
    return store.event_repository.version(event_id, version_id)


@router.get("/{event_id}/graph")
@requires(Role.VIEWER)
def graph(event_id: str, store=Depends(get_store)):
    return evidence_graph(store.event(event_id))


@router.post("/{event_id}/reviews")
@requires(Role.ANALYST)
def review(event_id: str, payload: ReviewInput, request: Request, store=Depends(get_store)):
    if request.state.actor:
        payload = payload.model_copy(update={"reviewer": request.state.actor})
    elif not request.app.state.settings.allow_insecure_local_dev:
        raise HTTPException(401, "Authenticated reviewer identity is required")
    return store.review(event_id, payload)
