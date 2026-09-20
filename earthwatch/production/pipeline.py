import json
import os
from uuid import uuid4

from ..common import fingerprint, relative_path
from .gis import RasterBand


def ingest_cog(store, config, *, preprocessor):
    if set(config) - {"metadata", "bands", "qa_path", "qa_scheme", "shape", "saturation_path"}:
        raise ValueError("Unknown preprocessing configuration field")
    sources = {name: RasterBand(**source) for name, source in config["bands"].items()}
    site = store.site(config["metadata"]["site_id"])
    if config["metadata"]["bbox"] != site["bbox"]:
        raise ValueError("Preprocessing target must match the registered site")
    payload, provenance = preprocessor.prepare(config["metadata"], sources, config["qa_path"], config["qa_scheme"],
                                              shape=tuple(config.get("shape", [64, 64])), saturation_path=config.get("saturation_path"))
    directory = relative_path(store.root / "preprocessing")
    directory.mkdir(parents=True, exist_ok=True)
    document = {"scene_digest": payload.digest(), "configuration_digest": fingerprint(config), "preprocessing": provenance}
    path = relative_path(directory / f"{payload.digest()}.json")
    temporary = path.with_suffix(f".{uuid4().hex}.tmp")
    try:
        if path.exists() and json.loads(path.read_text(encoding="utf-8")) != document:
            raise ValueError("Preprocessing provenance conflicts with the existing scene")
        with temporary.open("w", encoding="utf-8") as stream:
            json.dump(document, stream, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
        result = store.ingest(payload)
    finally:
        temporary.unlink(missing_ok=True)
    return {**result, "preprocessing": provenance, "provenance_uri": str(path.relative_to(store.root))}


def normalize_stac(item, defaults):
    from .contracts import SceneRecord
    properties = item["properties"]
    epsg = properties.get("proj:epsg")
    crs = properties.get("proj:code") or (f"EPSG:{epsg}" if epsg else defaults.get("crs"))
    return SceneRecord.model_validate({
        "scene_id": item["id"], "collection": item["collection"], "acquired_at": properties["datetime"],
        "bbox": item["bbox"], "sensor": properties.get("platform") or defaults.get("sensor"),
        "crs": crs, "resolution": properties.get("gsd") or defaults.get("resolution"),
        "processing_level": defaults["processing_level"], "cloud_cover": properties.get("eo:cloud_cover"),
        "assets": {name: {"href": asset["href"], "media_type": asset.get("type", "application/octet-stream"), "roles": asset.get("roles", [])}
                   for name, asset in item["assets"].items()},
        "provenance": {"stac_version": item.get("stac_version"), "metadata_defaults": defaults,
                       "provider_geometry": item.get("geometry"), "imagery_processed": False}})