from copy import deepcopy

from ...common import fingerprint
from .contracts import Event, Observation, Scene, Versions


VERSIONS = Versions(dataset="analyst-fixtures-v1", processing="synthetic-renderer-v1", model=None, policy="illustrative-support-v1")
DATES = ["2024-02-10", "2024-07-19", "2025-02-12", "2025-08-21", "2026-02-08", "2026-05-30"]
AREAS = [
    {"area_id": "riverbend", "name": "Riverbend · Pune study grid", "category": "construction", "title": "A new built-surface pattern",
     "bbox": [73.80, 18.55, 73.84, 18.58], "machine": "supported", "tags": ["construction", "urban", "built-up"],
     "uncertainty": ["Built surfaces can resemble bare soil", "No calibrated construction classifier is running"]},
    {"area_id": "foothills", "name": "Foothills · Pune study grid", "category": "vegetation", "title": "Canopy loss or seasonal variation?",
     "bbox": [73.72, 18.62, 73.77, 18.65], "machine": "uncertain", "tags": ["vegetation", "forest", "canopy", "clearance"],
     "uncertainty": ["Seasonal variation is unresolved", "One acquisition is cloud-obscured"]},
    {"area_id": "reservoir", "name": "Reservoir · Pune study grid", "category": "water", "title": "A shifting water margin",
     "bbox": [73.89, 18.48, 73.94, 18.51], "machine": "contradicted", "tags": ["water", "reservoir", "flood", "shoreline"],
     "uncertainty": ["The latest clear observation contradicts persistence", "Water extent is not flood attribution"]},
    {"area_id": "corridor", "name": "Eastern corridor · Pune study grid", "category": "road", "title": "An emerging linear corridor",
     "bbox": [73.98, 18.60, 74.02, 18.63], "machine": "supported", "tags": ["road", "roads", "linear", "corridor"],
     "uncertainty": ["Road classification is an illustrative label", "Registration accuracy has not been measured"]},
]


def geometry(bbox):
    west, south, east, north = bbox
    return {"type": "Polygon", "coordinates": [[[west, south], [east, south], [east, north], [west, north], [west, south]]]}


def observation(area, index, date=None):
    day = date or DATES[index]
    cloudy = index == 3 and area["category"] in {"vegetation", "water"}
    support = "baseline" if index < 2 else "unknown" if cloudy else "contradicts" if area["category"] == "water" and index == 5 else "supports"
    scene_id = f"mock-{area['area_id']}-{day}"
    scene = Scene(scene_id=scene_id, tile_id=f"tile-{scene_id}", acquisition_time=day + "T10:30:00Z",
                  sensor="Sentinel-2 example" if area["category"] != "road" else "Landsat example",
                  footprint=geometry(area["bbox"]), bbox=area["bbox"], resolution_m=10 if area["category"] != "road" else 30,
                  usable_fraction=.36 if cloudy else .94, quality_flags=["cloud-obscured"] if cloudy else [],
                  preview_path=f"/api/analyst/scenes/{scene_id}/preview")
    notes = {"baseline": "Illustrative historical baseline", "supports": "Synthetic change remains visible",
             "unknown": "Cloud-obscured evidence cannot confirm or contradict", "contradicts": "The synthetic water margin returns toward baseline"}
    return Observation(observation_id=f"observation-{scene_id}", scene=scene, support=support, note=notes[support])


def revision(event_id, observations):
    return fingerprint({"event_id": event_id, "observations": [item.model_dump(mode="json") for item in observations],
                        "versions": VERSIONS.model_dump()})


def build_records():
    records = {}
    for area in AREAS:
        observations = [observation(area, index) for index in range(len(DATES))]
        event_id = f"demo-{area['area_id']}"
        supported = [item.scene.acquisition_time for item in observations if item.support == "supports"]
        event = Event(event_id=event_id, title=area["title"], area_id=area["area_id"], area_name=area["name"], category=area["category"],
                      bbox=area["bbox"], geometry=geometry(area["bbox"]), machine_status=area["machine"], review_status="unreviewed",
                      first_supported=min(supported), latest_observation=observations[-1].scene.acquisition_time,
                      supporting_observations=len(supported), observation_count=len(observations), uncertainty=area["uncertainty"],
                      evidence_revision=revision(event_id, observations), reference_tile_id=observations[-1].scene.tile_id, tags=area["tags"])
        records[event_id] = {"event": event, "observations": observations, "area": deepcopy(area), "reviews": [], "history": [], "arrival": False}
    return records