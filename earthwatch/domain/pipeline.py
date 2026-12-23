import hashlib
import json
from datetime import datetime
from uuid import NAMESPACE_URL, uuid5

import numpy as np

from .policy import POLICY, VERSION
from .detection import baseline_for, change_masks
from .geometry import mask_bbox, polygon


def analyze(site, scenes):
    scenes = sorted(scenes, key=lambda scene: datetime.fromisoformat(scene["acquired_at"]))
    baseline, baseline_scenes = baseline_for(scenes)
    if baseline is None:
        return [], []
    baseline_end = datetime.fromisoformat(baseline_scenes[-1]["acquired_at"])
    later = [scene for scene in scenes if datetime.fromisoformat(scene["acquired_at"]) > baseline_end]
    candidates, events = [], []
    for kind in ("built_up_signal", "vegetation_loss"):
        reference = None
        evidence = []
        first_bbox = None
        for scene in later:
            masks, valid = change_masks(scene["arrays"], baseline)
            mask = masks[kind]
            eligible = valid.mean() >= POLICY["minimum_usable_fraction"]
            detected = eligible and int(mask.sum()) >= max(POLICY["minimum_changed_pixels"],
                                                          int(np.ceil(valid.sum() * POLICY["minimum_changed_fraction"])))
            if detected:
                bbox = [float(value) for value in mask_bbox(mask, site["bbox"])]
                candidates.append({"candidate_id": f"{scene['scene_id']}:{kind}", "scene_id": scene["scene_id"],
                                   "event_type": kind, "timestamp": scene["acquired_at"], "bbox": bbox,
                                   "changed_pixels": int(mask.sum()), "changed_fraction": float(mask.sum() / valid.sum()),
                                   "algorithm": VERSION, "model_probability": None})
            if reference is None and detected:
                reference = mask.copy()
                first_bbox = bbox
            if reference is None:
                continue
            reference_coverage = float((valid & reference).sum() / reference.sum())
            overlap = float((mask & reference).sum() / reference.sum())
            outcome = "unknown"
            if eligible and reference_coverage >= POLICY["minimum_usable_fraction"]:
                outcome = "supports" if detected and overlap >= POLICY["minimum_spatial_overlap"] else "contradicts"
            evidence.append({"scene_id": scene["scene_id"], "timestamp": scene["acquired_at"],
                             "outcome": outcome, "usable_fraction": float(valid.mean()),
                             "reference_coverage": reference_coverage, "spatial_overlap": overlap,
                             "changed_pixels": int(mask.sum()), "ndvi": scene["summary"]["ndvi"],
                             "ndbi": scene["summary"]["ndbi"]})
        if reference is None:
            continue
        supports = [item for item in evidence if item["outcome"] == "supports"]
        evaluated = [item for item in evidence if item["outcome"] != "unknown"]
        confirmation_dates = {item["timestamp"][:10] for item in supports}
        persistence = len(supports) / len(evaluated) if evaluated else 0
        duration = (datetime.fromisoformat(supports[-1]["timestamp"]) - datetime.fromisoformat(supports[0]["timestamp"])).days if supports else 0
        status = "review"
        if evaluated and evaluated[-1]["outcome"] == "contradicts":
            status = "contradicted"
        elif (len(confirmation_dates) >= POLICY["minimum_confirming_dates"] and
              duration >= POLICY["minimum_duration_days"] and persistence >= POLICY["minimum_persistence"]):
            status = "confirmed"
        revision_data = {"scenes": [(scene["scene_id"], scene["digest"]) for scene in scenes], "policy": POLICY}
        revision = hashlib.sha256(json.dumps(revision_data, sort_keys=True).encode()).hexdigest()
        events.append({"event_id": str(uuid5(NAMESPACE_URL, f"earthwatch:{site['site_id']}:{kind}")),
                       "site_id": site["site_id"], "site_name": site["name"], "event_type": kind,
                       "bbox": first_bbox, "geometry": polygon(first_bbox),
                       "geometry_precision": "bounding envelope of first detected raster mask",
                       "first_detected": evidence[0]["timestamp"],
                       "last_confirmed": supports[-1]["timestamp"] if supports else None,
                       "last_observed": evidence[-1]["timestamp"],
                       "confirming_dates": len(confirmation_dates), "duration_days": duration,
                       "persistence": persistence, "confidence": None, "machine_status": status,
                       "status": status, "classification": "unvalidated_candidate",
                       "validation_notice": "Heuristic spectral threshold candidate; precision/recall not calibrated on independent labelled sites.",
                       "synthetic": scenes[0]["synthetic"],
                       "baseline_scene_ids": [scene["scene_id"] for scene in baseline_scenes],
                       "evidence": evidence, "revision": revision, "policy": POLICY,
                       "review": None, "review_stale": False})
    return candidates, events