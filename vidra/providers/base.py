from typing import Protocol

from ..domain.models import DiscoveryInput


class CatalogProvider(Protocol):
    def discover(self, query: DiscoveryInput) -> dict: ...