from copy import deepcopy
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
import platform

import numpy as np

from ...common import file_digest, fingerprint
from ...domain.detection import baseline_for, change_masks
from ...domain.pipeline import analyze
from ...domain.policy import POLICY, VERSION
from ...domain.series import group_identity
from ...domain.spectral import summarize


REPO_ROOT = Path(__file__).resolve().parents[3]

PROCESSOR_FILES = ("earthwatch/services/analyst/processing.py", "earthwatch/domain/pipeline.py",
                   "earthwatch/domain/detection.py", "earthwatch/domain/policy.py", "earthwatch/domain/series.py",
                   "earthwatch/domain/spectral.py", "earthwatch/domain/geometry.py", "earthwatch/storage/analysis_artifacts.py",
                   "earthwatch/common.py", "earthwatch/storage/local.py")


@lru_cache(maxsize=1)
def _cached_processor_manifest():
    return {"processor": VERSION, "policy": deepcopy(POLICY), "model_id": None, "confidence_calibrated": False,
            "runtime": {"python": platform.python_version(), "numpy": np.__version__},
            "input_contract": "checksum-pinned-optical-prepared-grid-v1", "independent_validation": "unavailable",
            "code_digest": fingerprint({path: file_digest(REPO_ROOT / path) for path in PROCESSOR_FILES})}


def processor_manifest():
    return deepcopy(_cached_processor_manifest())


def process_snapshot(snapshot, storage, artifacts, heartbeat):
    groups = {}
    for original in snapshot["scenes"]:
        heartbeat()
        scene = deepcopy(original)
        scene["arrays"] = storage.read(scene["storage_uri"], scene["storage_checksum"])
        if list(scene["arrays"]["red"].shape) != scene["shape"]:
            raise ValueError("Stored grid does not match pinned metadata")
        scene["summary"] = summarize(scene["arrays"])
        scene["acquired_at"] = datetime.fromisoformat(scene["acquired_at"]).astimezone(timezone.utc).isoformat(timespec="microseconds")
        identity = fingerprint(group_identity(scene))
        groups.setdefault(identity, []).append(scene)
    results, artifact_refs = [], []
    for group_id, scenes in sorted(groups.items()):
        scenes.sort(key=lambda scene: (datetime.fromisoformat(scene["acquired_at"]), scene["scene_id"]))
        days = [scene["acquired_at"][:10] for scene in scenes]
        if len(days) != len(set(days)):
            raise ValueError("Analysis requires independent acquisition days within each compatible series")
        site = {"site_id": group_id, "name": scenes[0]["site_id"], "bbox": scenes[0]["bbox"]}
        candidates, events = analyze(site, scenes)
        baseline, baseline_scenes = baseline_for(scenes)
        eligible_pairs = 0
        censored_pairs = 0
        pair_quality = []
        if baseline is not None:
            for scene in scenes:
                if scene["acquired_at"] <= baseline_scenes[-1]["acquired_at"]:
                    continue
                heartbeat()
                masks, valid = change_masks(scene["arrays"], baseline)
                eligible = float(valid.mean()) >= POLICY["minimum_usable_fraction"]
                eligible_pairs += int(eligible)
                censored_pairs += int(not eligible)
                asset = artifacts.put({**masks, "valid_mask": valid.astype(bool)})
                artifact_refs.append({**asset, "scene_id": scene["scene_id"], "series_id": group_id,
                                      "bbox": scene["bbox"], "shape": scene["shape"], "kind": "spectral-change-masks"})
                pair_quality.append({"scene_id": scene["scene_id"], "joint_usable_fraction": float(valid.mean()), "eligible": eligible})
        outcome = "UNCERTAIN"
        if any(event["machine_status"] == "confirmed" for event in events):
            outcome = "CHANGE_SUPPORTED"
        elif not candidates and eligible_pairs > 0 and censored_pairs == 0:
            outcome = "NO_CHANGE_DETECTED"
        for event in events:
            event["original_site_id"] = scenes[0]["site_id"]
            event["machine_rule_status"] = event.pop("status")
            event["operational_status"] = "unreviewed_hypothesis"
            first_supported = next((item["timestamp"] for item in event["evidence"] if item["outcome"] == "supports"), None)
            event["temporal_bounds"] = {"first_supported": first_supported, "occurrence_lower_bound": None,
                                        "occurrence_upper_bound": first_supported,
                                        "note": "A spectral reference baseline does not prove the last unchanged date; no exact occurrence date is inferred."}
        results.append({"series_id": group_id, "site_id": scenes[0]["site_id"], "outcome": outcome,
                        "synthetic": scenes[0]["synthetic"], "scene_ids": [scene["scene_id"] for scene in scenes],
                        "baseline_scene_ids": [scene["scene_id"] for scene in baseline_scenes],
                        "eligible_pair_count": eligible_pairs, "censored_pair_count": censored_pairs,
                        "pair_quality": pair_quality, "candidates": candidates, "event_hypotheses": events})
    outcomes = [result["outcome"] for result in results]
    outcome = "CHANGE_SUPPORTED" if "CHANGE_SUPPORTED" in outcomes else (
        "NO_CHANGE_DETECTED" if outcomes and all(value == "NO_CHANGE_DETECTED" for value in outcomes) else "UNCERTAIN")
    return {"outcome": outcome, "series": results, "artifacts": artifact_refs,
            "confidence": None, "confidence_calibrated": False, "operational_event_publication": False,
            "scope": "Prepared-grid built-up and vegetation-loss spectral signals only; source registration is assumed, not independently measured.",
            "notice": "NO_CHANGE_DETECTED applies only to supported signals and usable evidence. Human judgment and independent scientific validation remain necessary."}