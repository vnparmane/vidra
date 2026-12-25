"""Optional Copernicus Data Space Ecosystem (CDSE) STAC adapter (active only when OAuth2 creds are set)."""
from __future__ import annotations

import json
import os
from typing import Any

import httpx

from ..domain.errors import ProviderUnavailable


class CDSEProvider:
    endpoint = "https://catalogue.dataspace.copernicus.eu/stac/search"
    metadata_limit = 4 * 1024 * 1024
    supported_collections = ("SENTINEL-2", "SENTINEL-1", "sentinel-2-l2a", "sentinel-1-grd")

    def __init__(self, transport=None):
        self.transport = transport
        self.client_id = os.environ.get("CDSE_CLIENT_ID")
        self.client_secret = os.environ.get("CDSE_CLIENT_SECRET")

    def is_configured(self) -> bool:
        return bool(self.client_id and self.client_secret)

    def discover(
        self,
        bbox: list[float],
        start: str,
        end: str,
        *,
        collections: tuple[str, ...] = ("SENTINEL-2",),
        max_cloud: float = 25.0,
        limit: int = 20,
    ) -> dict[str, Any]:
        if not self.is_configured() and self.transport is None:
            raise ProviderUnavailable("CDSE adapter inactive: set CDSE_CLIENT_ID and CDSE_CLIENT_SECRET in environment")
        payload = {
            "collections": list(collections),
            "bbox": bbox,
            "datetime": f"{start}/{end}",
            "limit": min(max(1, limit), 50),
        }
        try:
            with httpx.Client(timeout=20, follow_redirects=False, transport=self.transport) as client:
                with client.stream("POST", self.endpoint, json=payload) as response:
                    response.raise_for_status()
                    data = bytearray()
                    for chunk in response.iter_bytes():
                        if len(data) + len(chunk) > self.metadata_limit:
                            raise ValueError("CDSE metadata exceeds configured response limit")
                        data.extend(chunk)
            catalog = json.loads(data)
            if not isinstance(catalog, dict) or not isinstance(catalog.get("features"), list):
                raise ValueError("Invalid CDSE STAC feature collection")
            items = []
            for feat in catalog["features"][:limit]:
                props = feat.get("properties") or {}
                col = feat.get("collection", collections[0])
                cloud = props.get("eo:cloud_cover")
                if "1" not in col and cloud is not None and float(cloud) > max_cloud:
                    continue
                items.append({
                    "scene_id": feat["id"],
                    "acquired_at": props.get("datetime"),
                    "bbox": feat.get("bbox") or bbox,
                    "cloud_cover": cloud,
                    "collection": col,
                    "modality": "sar" if "1" in col else "optical",
                    "provider": "Copernicus Data Space Ecosystem",
                    "assets": list((feat.get("assets") or {}).keys()),
                })
            return {"items": items, "provider": "Copernicus Data Space Ecosystem", "metadata_only": True}
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
            raise ProviderUnavailable("CDSE STAC catalog unavailable") from error
