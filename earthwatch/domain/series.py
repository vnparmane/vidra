from datetime import datetime

from ..common import fingerprint
from .policy import POLICY


def group_identity(scene):
    return {key: scene[key] for key in ("site_id", "sensor", "crs", "bbox", "shape", "synthetic", "processing_level")} | {
        "bands": sorted(scene["bands"])}


def observation_series(scenes):
    groups = {}
    for scene in scenes:
        identity = group_identity(scene)
        group_id = fingerprint(identity)
        group = groups.setdefault(group_id, {"series_id": group_id, **identity, "scenes": []})
        group["scenes"].append(scene)
    results = []
    for group in groups.values():
        ordered = sorted(group.pop("scenes"), key=lambda scene: (datetime.fromisoformat(scene["acquired_at"]), scene["scene_id"]))
        usable = [scene for scene in ordered if scene["summary"]["usable_fraction"] >= POLICY["minimum_usable_fraction"]]
        members = [{"scene_id": scene["scene_id"], "acquired_at": scene["acquired_at"], "input_digest": scene["digest"],
                    "usable_fraction": scene["summary"]["usable_fraction"]} for scene in ordered]
        results.append({**group, "observations": members, "observation_count": len(members),
                        "baseline_scene_ids": [scene["scene_id"] for scene in usable[:2]],
                        "revision": fingerprint({"members": members, "policy": POLICY}),
                        "quality_source": "catalog_metadata", "policy": dict(POLICY)})
    return sorted(results, key=lambda group: group["series_id"])