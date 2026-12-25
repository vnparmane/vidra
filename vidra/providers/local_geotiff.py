"""Local GeoTIFF/COG & NRSC/ISRO Bhoonidhi/Bhuvan (Resourcesat LISS-III / AWiFS) ingestor."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def inspect_local_geotiff(
    path: str | Path,
    *,
    sensor: str = "generic-geotiff",
    sidecar_path: str | Path | None = None,
) -> dict[str, Any]:
    """Read CRS, affine transform, WGS84 bounds, band count, SHA-256, and canonical metadata.json sidecar."""
    import rasterio
    from rasterio.warp import transform_bounds

    file_path = Path(path).resolve()
    if not file_path.is_file():
        raise FileNotFoundError(f"GeoTIFF not found: {file_path}")

    hasher = hashlib.sha256()
    with file_path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            hasher.update(chunk)
    sha256 = hasher.hexdigest()

    with rasterio.open(file_path) as src:
        if src.crs is None:
            raise ValueError(f"GeoTIFF {file_path.name} has no CRS")
        wgs84_bounds = [round(float(v), 7) for v in transform_bounds(src.crs, "EPSG:4326", *src.bounds, densify_pts=21)]
        band_count = int(src.count)
        meta = {
            "cog_uri": str(file_path),
            "crs": str(src.crs),
            "width": int(src.width),
            "height": int(src.height),
            "band_count": band_count,
            "transform": list(src.transform)[:6],
            "bounds_wgs84": wgs84_bounds,
            "nodata": src.nodata,
            "sha256": sha256,
        }

    sidecar: dict[str, Any] = {}
    candidates = [
        Path(sidecar_path) if sidecar_path else None,
        file_path.parent / "metadata.json",
        file_path.with_suffix(".json"),
        file_path.with_suffix(".stac.json"),
    ]
    for cand in candidates:
        if cand is not None and cand.is_file():
            sidecar = json.loads(cand.read_text(encoding="utf-8"))
            break

    props = sidecar.get("properties") or sidecar
    acquired_at = props.get("datetime") or props.get("acquired_at") or datetime.now(timezone.utc).isoformat()
    scene_id = sidecar.get("id") or props.get("scene_id") or file_path.stem
    modality = "sar" if sensor in {"sentinel-1-grd", "sentinel-1-rtc"} else "optical"

    # Support 4-band Indian Resourcesat LISS-III / AWiFS (Green, Red, NIR, SWIR - no Blue band)
    band_map = dict(sidecar.get("band_map") or {})
    if not band_map and sensor == "bhuvan" and band_count == 4:
        band_map = {"green": f"{file_path}#1", "red": f"{file_path}#2", "nir": f"{file_path}#3", "swir16": f"{file_path}#4"}

    return {
        **meta,
        "scene_id": scene_id,
        "sensor": sensor,
        "modality": modality,
        "acquired_at": acquired_at,
        "cloud_fraction": (float(props["eo:cloud_cover"]) / 100.0) if props.get("eo:cloud_cover") is not None else None,
        "processing_level": props.get("processing:level") or props.get("processing_level") or "L2A",
        "license": props.get("license") or "NRSC-Bhuvan-Open" if sensor == "bhuvan" else "proprietary-or-open",
        "source_url": props.get("source_url") or str(file_path),
        "band_map": band_map,
        "has_blue_band": band_count != 4 or "blue" in band_map,
        "synthetic": bool(props.get("synthetic", False)),
    }
