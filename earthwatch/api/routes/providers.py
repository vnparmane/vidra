from fastapi import APIRouter, Depends

from ...domain.models import DiscoveryInput
from ..dependencies import get_provider


router = APIRouter(prefix="/api", tags=["Provider adapters"])


@router.post("/discover")
def discover(payload: DiscoveryInput, provider=Depends(get_provider)):
    return provider.discover(payload)