from fastapi import APIRouter, Depends

from ...domain.models import DiscoveryInput
from ..dependencies import get_provider
from ..policy import requires, Role


router = APIRouter(prefix="/api", tags=["Provider adapters"])


@router.post("/discover")
@requires(Role.VIEWER)
def discover(payload: DiscoveryInput, provider=Depends(get_provider)):
    return provider.discover(payload)
