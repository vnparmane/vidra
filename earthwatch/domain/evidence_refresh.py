from datetime import datetime, timezone

from ..common import fingerprint, now
from .errors import Conflict
from .series import group_identity, observation_series


POLICY = "compatible-pinned-series-v1"
SCAN_LIMIT = 10000


def acquisition(scene):
    return datetime.fromisoformat(scene["acquired_at"]).astimezone(timezone.utc)


def preview_refresh(document, scenes):
    if len(scenes) > SCAN_LIMIT:
        raise Conflict("Evidence refresh exceeds the 10000-observation scan budget; use a narrower investigation")
    groups = {}
    for scene in document["scenes"]:
        groups.setdefault(fingerprint(group_identity(scene)), []).append(scene)
    pinned = {scene["scene_id"] for scene in document["scenes"]}
    candidates = []
    excluded = {"incompatible": 0, "missing_checksum": 0, "same_day": 0}
    for scene in scenes:
        if scene["scene_id"] in pinned:
            continue
        group = groups.get(fingerprint(group_identity(scene)))
        if group is None:
            excluded["incompatible"] += 1
        elif not scene.get("storage_checksum"):
            excluded["missing_checksum"] += 1
        elif acquisition(scene).date() in {acquisition(item).date() for item in group}:
            excluded["same_day"] += 1
        else:
            candidates.append({"scene": scene, "reason": "later_acquisition" if acquisition(scene) > max(acquisition(item) for item in group)
                               else "backfill_or_gap"})
    candidates.sort(key=lambda item: (acquisition(item["scene"]), item["scene"]["scene_id"]))
    if len(candidates) > 200:
        raise Conflict("Evidence refresh exceeds the 200-candidate budget; create a narrower investigation")
    digest = fingerprint({"policy": POLICY, "investigation_id": document["investigation_id"], "revision": document["revision"],
                          "pinned": document["scenes"], "candidates": candidates})
    return {"investigation_id": document["investigation_id"], "revision": document["revision"], "policy": POLICY,
            "preview_digest": digest, "candidates": candidates, "available_slots": 200 - len(pinned), "excluded": excluded,
            "notice": "Metadata candidates from compatible pinned series, not a replay of saved search filters. Backfills may change the baseline. Quality and bytes are verified only during analysis; no run is automatically queued."}


def apply_refresh(document, scenes, payload, actor):
    if payload.expected_revision != document["revision"]:
        raise Conflict("Investigation changed; reload before accepting new evidence")
    preview = preview_refresh(document, scenes)
    if payload.preview_digest != preview["preview_digest"]:
        raise Conflict("Evidence candidates changed; inspect a fresh preview")
    if document["revision"] >= 100:
        raise Conflict("Release limit: 100 investigation revisions")
    candidates = {item["scene"]["scene_id"]: item["scene"] for item in preview["candidates"]}
    if any(scene_id not in candidates for scene_id in payload.scene_ids):
        raise Conflict("Select only observations from the current evidence preview")
    if len(payload.scene_ids) > preview["available_slots"]:
        raise Conflict("An investigation may contain at most 200 observations")
    added = [candidates[scene_id] for scene_id in payload.scene_ids]
    unique_days = {(fingerprint(group_identity(scene)), acquisition(scene).date()) for scene in added}
    if len(unique_days) != len(added):
        raise Conflict("Select at most one acquisition per UTC day in each compatible series")
    combined = sorted(document["scenes"] + added, key=lambda scene: (acquisition(scene), scene["scene_id"]))
    previous = {group["series_id"]: group["baseline_scene_ids"] for group in observation_series(document["scenes"])}
    changes = [{"series_id": group["series_id"], "before": previous[group["series_id"]], "after": group["baseline_scene_ids"]}
               for group in observation_series(combined) if group["baseline_scene_ids"] != previous[group["series_id"]]]
    return {**document, "scenes": combined, "revision": document["revision"] + 1, "updated_at": now(), "updated_by": actor,
            "evidence_update": {"kind": "append_observations", "policy": POLICY, "previous_revision": document["revision"],
                                "preview_digest": payload.preview_digest, "added_scene_ids": sorted(payload.scene_ids),
                                "note": payload.note, "baseline_changes": changes}}