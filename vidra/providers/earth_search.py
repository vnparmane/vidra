"""Element 84 Earth Search v1 STAC provider (Primary Optical: sentinel-2-c1-l2a)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx

from ..domain.errors import ProviderUnavailable


def clip_remote_cog_to_file(href: str, bbox: list[float], dest: Path) -> None:
    """Download only the AOI-clipped window of a remote COG via HTTP range reads."""
    import rasterio
    from rasterio.warp import transform_bounds
    from rasterio.windows import Window

    with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", GDAL_CACHEMAX=64, CPL_VSIL_CURL_USE_HEAD="NO"):
        with rasterio.open(href) as src:
            src_bounds = transform_bounds("EPSG:4326", src.crs, *bbox, densify_pts=21)
            win = src.window(*src_bounds).round_offsets().round_lengths()
            win = win.intersection(Window(0, 0, src.width, src.height))
            if win.width <= 0 or win.height <= 0:
                raise ValueError(f"Remote COG does not intersect bbox {bbox}")
            data = src.read(window=win)
            profile = src.profile.copy()
            profile.update(
                driver="GTiff",
                height=int(win.height),
                width=int(win.width),
                transform=src.window_transform(win),
                tiled=True,
                compress="deflate",
            )
            with rasterio.open(dest, "w", **profile) as dst:
                dst.write(data)

SUPPORTED_COLLECTIONS = ("sentinel-2-c1-l2a", "sentinel-2-l2a", "sentinel-1-grd", "landsat-c2-l2")

COLLECTION_ASSET_MAP: dict[str, dict[str, str]] = {
    "sentinel-2-c1-l2a": {"blue": "blue", "green": "green", "red": "red", "nir": "nir", "swir16": "swir16", "scl": "scl"},
    "sentinel-2-l2a": {"blue": "blue", "green": "green", "red": "red", "nir": "nir", "swir16": "swir16", "scl": "scl"},
    "sentinel-1-grd": {"vv": "vv", "vh": "vh"},
    "landsat-c2-l2": {"blue": "blue", "green": "green", "red": "red", "nir": "nir08", "swir16": "swir16", "qa_pixel": "qa_pixel"},
}


class EarthSearchProvider:
    endpoint = "https://earth-search.aws.element84.com/v1/search"
    metadata_limit = 4 * 1024 * 1024

    def __init__(self, transport=None):
        self.transport = transport

    def discover(self, query):
        collections = getattr(query, "collections", None) or ["sentinel-2-c1-l2a"]
        search = {
            "collections": list(collections),
            "bbox": query.bbox,
            "datetime": f"{query.start.isoformat()}/{query.end.isoformat()}",
            "limit": 20,
        }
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
                collection = item.get("collection", "sentinel-2-c1-l2a")
                cloud = properties.get("eo:cloud_cover")
                if collection != "sentinel-1-grd":
                    if cloud is None or type(cloud) not in {int, float} or not 0 <= cloud <= query.max_cloud:
                        continue
                results.append({
                    "scene_id": item["id"],
                    "acquired_at": properties.get("datetime"),
                    "bbox": item.get("bbox"),
                    "cloud_cover": cloud,
                    "collection": collection,
                    "modality": "sar" if collection == "sentinel-1-grd" else "optical",
                    "orbit_state": properties.get("sat:orbit_state"),
                    "assets": list(item.get("assets", {}).keys()),
                })
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as error:
            raise ProviderUnavailable("Satellite catalog unavailable; local data remains usable") from error
        return {
            "items": results,
            "metadata_only": True,
            "provider": "Element 84 Earth Search",
            "note": "Default collection sentinel-2-c1-l2a (Collection 1 harmonized L2A).",
        }

    def stage_scenes(
        self,
        bbox: list[float],
        start: str,
        end: str,
        staging_dir: Path,
        *,
        collections: tuple[str, ...] = ("sentinel-2-c1-l2a",),
        max_cloud: float = 25.0,
        limit_per_collection: int = 5,
        download_assets: bool = True,
    ) -> list[dict[str, Any]]:
        """Stage scenes into data/imagery/<sensor>/<scene_id>/ with local COGs + canonical metadata.json."""
        staging_dir = Path(staging_dir)
        staging_dir.mkdir(parents=True, exist_ok=True)
        staged: list[dict[str, Any]] = []

        with httpx.Client(timeout=30, follow_redirects=True, transport=self.transport) as client:
            for col in collections:
                if col not in SUPPORTED_COLLECTIONS:
                    raise ValueError(f"Unsupported Earth Search collection {col!r}")
                payload: dict[str, Any] = {
                    "collections": [col],
                    "bbox": bbox,
                    "datetime": f"{start}/{end}",
                    "limit": 50,
                    "sortby": [{"field": "properties.datetime", "direction": "asc"}],
                }
                if col != "sentinel-1-grd":
                    payload["query"] = {"eo:cloud_cover": {"lte": float(max_cloud)}}
                resp = client.post(self.endpoint, json=payload)
                resp.raise_for_status()
                raw_features = resp.json().get("features", [])
                # Deduplicate by UTC date and evenly sample across the time range
                by_day: dict[str, dict[str, Any]] = {}
                for feat in raw_features:
                    dt = (feat.get("properties") or {}).get("datetime", "")[:10]
                    if dt and dt not in by_day:
                        by_day[dt] = feat
                ordered_feats = list(by_day.values())
                if len(ordered_feats) > limit_per_collection:
                    import numpy as np
                    idxs = np.linspace(0, len(ordered_feats) - 1, limit_per_collection, dtype=int)
                    features = [ordered_feats[int(i)] for i in dict.fromkeys(idxs)]
                else:
                    features = ordered_feats[:limit_per_collection]
                asset_map = COLLECTION_ASSET_MAP[col]

                for item in features:
                    sid = item["id"]
                    props = item.get("properties") or {}
                    scene_dir = staging_dir / col / sid
                    scene_dir.mkdir(parents=True, exist_ok=True)

                    local_bands: dict[str, str] = {}
                    band_scales: dict[str, dict[str, float]] = {}
                    item_assets = item.get("assets", {})
                    for logical_band, stac_key in asset_map.items():
                        asset_obj = item_assets.get(stac_key) or {}
                        href = asset_obj.get("href")
                        if not href:
                            continue
                        rb = (asset_obj.get("raster:bands") or [{}])[0]
                        band_scales[logical_band] = {
                            "scale": float(rb.get("scale", 0.0001)),
                            "offset": float(rb.get("offset", -0.1 if col == "sentinel-2-c1-l2a" and logical_band != "scl" else 0.0)),
                        }
                        if download_assets:
                            dest = scene_dir / f"{logical_band}.tif"
                            if not dest.exists():
                                clip_remote_cog_to_file(href, bbox, dest)
                            local_bands[logical_band] = str(dest)

                    metadata = {
                        "scene_id": sid,
                        "sensor": col,
                        "modality": "sar" if col == "sentinel-1-grd" else "optical",
                        "acquired_at": props.get("datetime"),
                        "bbox": item.get("bbox") or bbox,
                        "cloud_cover": props.get("eo:cloud_cover"),
                        "orbit_state": props.get("sat:orbit_state"),
                        "processing_level": "L2A",
                        "license": props.get("license", "proprietary-or-open"),
                        "source_url": self.endpoint,
                        "band_map": local_bands,
                        "band_scales": band_scales,
                        "synthetic": False,
                    }
                    meta_path = scene_dir / "metadata.json"
                    meta_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
                    (scene_dir / f"{sid}.stac.json").write_text(json.dumps(item, indent=2), encoding="utf-8")

                    staged.append({
                        "scene_id": sid,
                        "sensor": col,
                        "metadata_path": str(meta_path),
                        "local_bands": local_bands,
                    })
        return staged
