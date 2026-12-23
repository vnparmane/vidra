import sqlite3
import threading
from uuid import uuid4

import httpx
from datetime import datetime

import numpy as np
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field

from ...domain.models import DiscoveryInput, StrictModel
from ...domain.spectral import indices
from ...production.contracts import InvestigationPlan
from ...production.learning import ModelRegistry, TrainingInput, predict, train_model
from ...production.retrieval import QueryPlanner
from ...production.verification import change_objects, seasonal_anomaly
from ..dependencies import get_store
from ..policy import requires, Role


router = APIRouter(prefix="/api/research", tags=["Experimental analysis"])
_training_slots_lock = threading.Lock()
_training_slots: dict[str, threading.BoundedSemaphore] = {}


def _training_slot(tenant: str) -> threading.BoundedSemaphore:
    with _training_slots_lock:
        if tenant not in _training_slots:
            _training_slots[tenant] = threading.BoundedSemaphore(1)
        return _training_slots[tenant]


class PairInput(StrictModel):
    before_scene: str = Field(min_length=1, max_length=100)
    after_scene: str = Field(min_length=1, max_length=100)
    threshold: float = Field(default=.5, gt=0, lt=1)


class SeasonalInput(StrictModel):
    dates: list[datetime] = Field(min_length=12, max_length=1000)
    values: list[float] = Field(min_length=12, max_length=1000)
    target_date: datetime
    target_value: float


class QuestionInput(StrictModel):
    question: str = Field(min_length=1, max_length=2000)


class ApprovedPlan(StrictModel):
    filters: InvestigationPlan
    approved: bool = False


@router.post("/models/train")
@requires(Role.ADMIN)
def train(payload: TrainingInput, request: Request, store=Depends(get_store)):
    tenant = getattr(request.state, "tenant", None) or "local"
    slot = _training_slot(tenant)
    if not slot.acquire(blocking=False):
        raise HTTPException(429, "Training capacity occupied; retry later")
    operation_id = uuid4().hex
    budget = None
    reserved = False
    try:
        from ...production.operations import ResourceBudget
        budget = ResourceBudget(store.root / "control", daily_units=20_000_000)
        budget.reserve(tenant, operation_id, (len(payload.train) + len(payload.calibration)) * payload.iterations)
        reserved = True
        model = train_model(payload)
        ModelRegistry(store.root).save(model)
        return model
    except ValueError as error:
        if reserved and budget is not None:
            with sqlite3.connect(budget.path, timeout=30) as connection:
                connection.execute("DELETE FROM reservations WHERE tenant=? AND operation_id=?", (tenant, operation_id))
        raise HTTPException(422, str(error)) from error
    finally:
        slot.release()


@router.get("/models/{model_id}")
@requires(Role.VIEWER)
def model(model_id: str, store=Depends(get_store)):
    try:
        return ModelRegistry(store.root).load(model_id)
    except FileNotFoundError as error:
        raise HTTPException(404, "Model not found") from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.post("/models/{model_id}/compare")
@requires(Role.ANALYST)
def compare(model_id: str, payload: PairInput, store=Depends(get_store)):
    artifact = model(model_id, store)
    before = store.catalog.scene(payload.before_scene)
    after = store.catalog.scene(payload.after_scene)
    if before["site_id"] != after["site_id"] or datetime.fromisoformat(before["acquired_at"]) >= datetime.fromisoformat(after["acquired_at"]):
        raise HTTPException(422, "Choose chronological observations on the same analysis grid")
    if not artifact["synthetic"] and (before["synthetic"] or after["synthetic"]):
        raise HTTPException(422, "Do not evaluate a real-label artifact on synthetic observations")
    if artifact["synthetic"] and not (before["synthetic"] and after["synthetic"]):
        raise HTTPException(422, "Synthetic-trained models cannot analyze real observations")
    source = [indices(store.storage.read(scene["storage_uri"], scene.get("storage_checksum"))) for scene in (before, after)]
    valid = source[0]["valid"] & source[1]["valid"]
    values = np.stack([source[0][name] for name in ("ndvi", "ndbi", "ndwi")] +
                      [source[1][name] - source[0][name] for name in ("ndvi", "ndbi", "ndwi")], axis=-1)
    probabilities = predict(artifact, values.reshape(-1, 6)).reshape(valid.shape)
    objects = change_objects((probabilities >= payload.threshold) & valid, valid)
    return {"model_id": model_id, "before_scene": before["scene_id"], "after_scene": after["scene_id"],
            "probabilities": np.where(valid, probabilities, 0).tolist(), "valid_mask": valid.tolist(),
            "objects": [{key: value for key, value in item.items() if key != "mask"} for item in objects],
            "threshold": payload.threshold, "synthetic": artifact["synthetic"], "event_updates": False,
            "note": "Experimental candidate probabilities; calibration and object thresholds require independent validation."}


@router.post("/seasonal")
@requires(Role.ANALYST)
def seasonal(payload: SeasonalInput):
    try:
        return seasonal_anomaly(payload.dates, payload.values, payload.target_date, payload.target_value)
    except (ValueError, TypeError) as error:
        raise HTTPException(422, str(error)) from error


@router.post("/query-plan")
@requires(Role.ANALYST)
def plan(payload: QuestionInput, request: Request):
    planner = getattr(request.app.state, "query_planner", None) or QueryPlanner()
    try:
        return planner.preview(payload.question)
    except httpx.HTTPError as error:
        raise HTTPException(502, "Configured query translation service unavailable") from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.post("/query-plan/execute")
@requires(Role.ANALYST)
def execute(payload: ApprovedPlan, request: Request, store=Depends(get_store)):
    planner = getattr(request.app.state, "query_planner", None) or QueryPlanner()
    try:
        return planner.execute(store, payload.filters, approved=payload.approved)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


class SemanticInput(DiscoveryInput):
    question: str = Field(min_length=1, max_length=2000)
    limit: int = Field(default=20, ge=1, le=100)


@router.post("/semantic")
@requires(Role.ANALYST)
def semantic_search(payload: SemanticInput, request: Request):
    service = request.app.state.semantic
    if service is None:
        raise HTTPException(503, "Configure PostGIS, compatible image/text embeddings and the vector index first")
    try:
        return service.search(getattr(request.state, "tenant", "local"), payload.question, payload.bbox, payload.start,
                              payload.end, max_cloud=payload.max_cloud, limit=payload.limit)
    except httpx.HTTPError as error:
        raise HTTPException(502, "Configured semantic retrieval service unavailable") from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
