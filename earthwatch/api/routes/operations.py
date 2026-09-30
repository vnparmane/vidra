from fastapi import APIRouter, Depends, Request, Response

from ...demo import seed_demo
from ...domain.policy import POLICY
from ...services.evaluation import EvaluationInput, evaluate
from ..dependencies import get_store
from ..policy import requires, Role


router = APIRouter(prefix="/api", tags=["Operations"])


@router.get("/capabilities")
@requires(Role.VIEWER)
def capabilities(request: Request):
    return {"release": "0.3.0", "auth_required": bool(request.app.state.settings.principals) or request.app.state.tenancy is not None,
            "implemented": ["prepared-grid-ingestion", "durable-queue", "temporal-verification", "event-history",
                            "evidence-graph", "review", "in-app-alerts", "binary-label-evaluation", "backup-restore",
                            "named-token-roles", "metadata-only-discovery", "temporal-queries", "integrity-reconciliation",
                            "persistent-catalog-investigations"],
            "not_implemented": ["raw-satellite-ingestion", "postgis", "trained-ml", "vector-search", "multi-sensor-harmonization", "multi-tenant-deployment"],
            "experimental_components": ["numpy-learned-pair-analysis", "holdout-calibration", "seasonal-reference", "approved-query-plans", "tenant-access-key-runtime", "persistent-catalog-investigations"],
            "production_acceptance": False, "confidence_calibrated": False}


@router.get("/health")
@requires(Role.VIEWER)
def health(request: Request, store=Depends(get_store)):
    worker = getattr(request.state, "worker", request.app.state.worker).status()
    return {"status": "degraded" if worker["last_error"] else "ok", "mode": "local research release", "watcher_enabled": store.settings.watch,
            "worker": worker, "counts": store.database.counts(),
            "queue": store.queue_repository.counts(), "policy": POLICY,
            "actor": request.state.actor, "role": request.state.role}


@router.get("/activity")
@requires(Role.VIEWER)
def activity(store=Depends(get_store)):
    return store.activity()


@router.post("/alerts/{alert_id}/acknowledge")
@requires(Role.ANALYST)
def acknowledge(alert_id: int, request: Request, store=Depends(get_store)):
    return store.event_repository.acknowledge(alert_id, request.state.actor or "local-user")


@router.get("/queue")
@requires(Role.VIEWER)
def queue(store=Depends(get_store)):
    return {"tasks": store.queue_repository.list(), "counts": store.queue_repository.counts()}


@router.get("/queue/{task_id}")
@requires(Role.VIEWER)
def task(task_id: str, store=Depends(get_store)):
    return store.queue_repository.get(task_id)


@router.post("/queue/{task_id}/retry")
@requires(Role.ADMIN)
def retry(task_id: str, store=Depends(get_store)):
    return store.queue_repository.retry(task_id)


@router.post("/inbox/process")
@requires(Role.ADMIN)
def process(store=Depends(get_store)):
    return store.process_inbox()


@router.get("/integrity")
@requires(Role.VIEWER)
def integrity(store=Depends(get_store)):
    return store.maintenance.reconcile()


@router.post("/evaluate")
@requires(Role.ANALYST)
def evaluation(payload: EvaluationInput):
    return evaluate(payload)


@router.post("/demo")
@requires(Role.ADMIN)
def demo(store=Depends(get_store)):
    return seed_demo(store)

@router.get("/metrics")
@requires(Role.VIEWER)
def metric_report(request: Request, store=Depends(get_store)):
    from ...production.operations import metrics
    worker = getattr(request.state, "worker", request.app.state.worker)
    return Response(metrics(store, worker), media_type="text/plain; version=0.0.4")


@router.get("/retention")
@requires(Role.VIEWER)
def retention(store=Depends(get_store)):
    from ...production.operations import retention_plan
    return retention_plan(store)
