import json

import httpx

from ..domain.errors import ProviderUnavailable


class EarthSearchProvider:
    endpoint = "https://earth-search.aws.element84.com/v1/search"
    metadata_limit = 4 * 1024 * 1024

    def __init__(self, transport=None):
        self.transport = transport

    def discover(self, query):
        search = {"collections": ["sentinel-2-l2a"], "bbox": query.bbox,
                  "datetime": f"{query.start.isoformat()}/{query.end.isoformat()}", "limit": 20}
        try:
            with httpx.Client(timeout=20, follow_redirects=False, transport=self.transport) as client:
                with client.stream("POST", self.endpoint, json=search) as response:
                    response.raise_for_status()
                    data = bytearray()
                    for chunk in response.iter_bytes():
                        if len(data) + len(chunk) > self.metadata_limit:
                            raise ValueError("Provider metadata exceeds the configured response limit")
                        data.extend(chunk)
            catalog = json.loads(data)
            if not isinstance(catalog, dict) or not isinstance(catalog.get("features"), list):
                raise ValueError("Invalid STAC feature collection")
            results = []
            for item in catalog["features"][:20]:
                properties = item["properties"]
                cloud = properties.get("eo:cloud_cover")
                if cloud is None or type(cloud) not in {int, float} or not 0 <= cloud <= query.max_cloud:
                    continue
                results.append({"scene_id": item["id"], "acquired_at": properties.get("datetime"),
                                "bbox": item.get("bbox"), "cloud_cover": cloud,
                                "collection": item.get("collection"), "assets": list(item.get("assets", {}).keys())})
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as error:
            raise ProviderUnavailable("Satellite catalog unavailable; local data remains usable") from error
        return {"items": results, "metadata_only": True, "provider": "Element 84 Earth Search",
                "note": "Cloud filter applied to first 20 provider results only; not exhaustive. No imagery downloaded or analyzed."}