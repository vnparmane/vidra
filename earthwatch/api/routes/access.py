from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field

from ...domain.models import StrictModel
from ..policy import requires, Role


router = APIRouter(prefix="/api/access", tags=["Tenant access keys"])


class KeyInput(StrictModel):
    name: str = Field(min_length=1, max_length=80)
    role: Literal["viewer", "analyst", "admin"]
    ttl_days: int = Field(default=30, ge=1, le=365)


def context(request):
    tenancy = getattr(request.app.state, "tenancy", None)
    if tenancy is None or not getattr(request.state, "tenant", None):
        raise HTTPException(409, "Start the tenant runtime to manage tenant access keys")
    return tenancy.identities, request.state.tenant


@router.get("/keys")
@requires(Role.ADMIN)
def keys(request: Request):
    registry, tenant = context(request)
    return registry.list_keys(tenant)


@router.post("/keys")
@requires(Role.ADMIN)
def issue(payload: KeyInput, request: Request):
    registry, tenant = context(request)
    try:
        return registry.issue(tenant, payload.name, payload.role, actor=request.state.actor, ttl_days=payload.ttl_days)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.post("/keys/{key_id}/revoke")
@requires(Role.ADMIN)
def revoke(key_id: str, request: Request):
    registry, tenant = context(request)
    try:
        return registry.revoke(tenant, key_id, actor=request.state.actor)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
