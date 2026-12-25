"""Microsoft Planetary Computer STAC provider (landsat-c2-l2, sentinel-1-rtc, sentinel-2-l2a fallback)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx

from .earth_search import clip_remote_cog_to_file


LANDSAT_ASSET_MAP = {
    "blue": ("blue", "SR_B2", "SR_B1"),
    "green": ("green", "SR_B3", "SR_B2"),
    "red": ("red", "SR_B4", "SR_B3"),
    "nir": ("nir08", "SR_B5", "SR_B4"),
    "swir16": ("swir16", "SR_B6", "SR_B5"),
    "qa_pixel": ("qa_pixel", "QA_PIXEL"),
}

S1_RTC_ASSET_MAP = {
    "vv": ("vv",),
    "vh": ("vh",),
}

S2_FALLBACK_ASSET_MAP = {
    "blue": ("B02", "blue"),
    "green": ("B03", "green"),
    "red": ("B04", "red"),
    "nir": ("B08", "nir"),
    "swir16": ("B11", "swir16"),
    "scl": ("SCL", "scl"),
}


def _resolve_asset(assets: dict[str, Any], candidates: tuple[str, ...]) -> tuple[str | None, dict[str, Any]]:
    for key in candidates:
        if key in assets and isinstance(assets[key], dict) and assets[key].get("href"):
            return assets[key]["href"], assets[key]
    return None, {}


class PlanetaryComputerProvider:
    endpoint = "https://planetarycomputer.microsoft.com/api/stac/v1"

    def stage_scenes(
        self,
        bbox: list[float],
        start: str,
        end: str,
        staging_dir: Path,
        *,
        collections: tuple[str, ...] = ("landsat-c2-l2", "sentinel-1-rtc"),
        max_cloud: float = 25.0,
        limit_per_collection: int = 4,
        download_assets: bool = True,
    ) -> list[dict[str, Any]]:
        """Stage Planetary Computer COGs + canonical metadata.json into data/imagery/<sensor>/<scene_id>/."""
        import planetary_computer  # type: ignore
        import pystac_client  # type: ignore

        catalog = pystac_client.Client.open(self.endpoint, modifier=planetary_computer.sign_inplace)
        staging_dir = Path(staging_dir)
        staging_dir.mkdir(parents=True, exist_ok=True)
        staged: list[dict[str, Any]] = []

        with httpx.Client(timeout=45, follow_redirects=True) as client:
            for col in collections:
                query_filter: dict[str, Any] = {}
                if col != "sentinel-1-rtc":
                    query_filter["eo:cloud_cover"] = {"lte": float(max_cloud)}
                search = catalog.search(
                    collections=[col],
                    bbox=bbox,
                    datetime=f"{start}/{end}",
                    query=query_filter or None,
                    max_items=limit_per_collection * 4,
                )
                raw_items = list(search.items())
                if col == "sentinel-1-rtc" and raw_items:
                    target_orbit = raw_items[0].properties.get("sat:orbit_state")
                    items = [it for it in raw_items if it.properties.get("sat:orbit_state") == target_orbit][:limit_per_collection]
                else:
                    items = raw_items[:limit_per_collection]

                if col == "landsat-c2-l2":
                    amap = LANDSAT_ASSET_MAP
                elif col == "sentinel-1-rtc":
                    amap = S1_RTC_ASSET_MAP
                else:
                    amap = S2_FALLBACK_ASSET_MAP

                for item in items:
                    item_dict = item.to_dict()
                    sid = item.id
                    props = item_dict.get("properties") or {}
                    scene_dir = staging_dir / col / sid
                    scene_dir.mkdir(parents=True, exist_ok=True)

                    local_bands: dict[str, str] = {}
                    band_scales: dict[str, dict[str, float]] = {}
                    item_assets = item_dict.get("assets") or {}

                    for logical_band, keys in amap.items():
                        href, asset_obj = _resolve_asset(item_assets, keys)
                        if not href:
                            continue
                        rb = (asset_obj.get("raster:bands") or [{}])[0]
                        if col == "landsat-c2-l2" and logical_band != "qa_pixel":
                            default_scale, default_offset = 0.0000275, -0.2
                        elif col == "sentinel-1-rtc":
                            default_scale, default_offset = 1.0, 0.0
                        else:
                            default_scale, default_offset = 0.0001, 0.0
                        band_scales[logical_band] = {
                            "scale": float(rb.get("scale", default_scale)),
                            "offset": float(rb.get("offset", default_offset)),
                        }
                        if download_assets:
                            dest = scene_dir / f"{logical_band}.tif"
                            if not dest.exists():
                                clip_remote_cog_to_file(href, bbox, dest)
                            local_bands[logical_band] = str(dest)

                    metadata = {
                        "scene_id": sid,
                        "sensor": col,
                        "modality": "sar" if col == "sentinel-1-rtc" else "optical",
                        "acquired_at": props.get("datetime"),
                        "bbox": item_dict.get("bbox") or bbox,
                        "cloud_cover": props.get("eo:cloud_cover"),
                        "orbit_state": props.get("sat:orbit_state"),
                        "sar_db_formula": "10 * log10(sigma0)" if col == "sentinel-1-rtc" else None,
                        "processing_level": "RTC" if col == "sentinel-1-rtc" else "L2",
                        "license": props.get("license", "CC-BY-4.0"),
                        "source_url": self.endpoint,
                        "band_map": local_bands,
                        "band_scales": band_scales,
                        "synthetic": False,
                    }
                    meta_path = scene_dir / "metadata.json"
                    meta_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
                    staged.append({
                        "scene_id": sid,
                        "sensor": col,
                        "metadata_path": str(meta_path),
                        "local_bands": local_bands,
                    })
        return staged
