import numpy as np

from .models import SceneInput, SiteInput


DATES = ["2025-01-10", "2025-03-10", "2025-06-10", "2025-08-10", "2025-11-10", "2026-02-10"]


def scene_payload(site, sequence, mode="persistent", size=48):
    random = np.random.default_rng(27)
    texture = random.uniform(-0.025, 0.025, (size, size))
    bands = {"red": 0.12 + texture, "green": 0.21 + texture,
             "nir": 0.56 + texture, "swir": 0.19 + texture}
    changed = sequence >= 2 and (mode != "temporary" or sequence == 2)
    if changed:
        region = (slice(size // 4, 3 * size // 4), slice(size // 3, 3 * size // 4))
        bands["red"][region] = 0.29 + texture[region]
        bands["nir"][region] = 0.27 + texture[region]
        bands["swir"][region] = (0.39 if mode != "vegetation" else 0.07) + texture[region]
    mask = np.ones((size, size), dtype=bool)
    if sequence == 3 and mode == "vegetation":
        mask[:size // 2, :] = False
    return {"scene_id": f"{site['site_id']}-{sequence}", "site_id": site["site_id"],
            "sensor": "synthetic-multispectral", "acquired_at": DATES[sequence] + "T10:00:00Z",
            "source": "Earthwatch deterministic synthetic fixture; not satellite imagery",
            "synthetic": True, "bbox": site["bbox"],
            "bands": {name: np.round(values, 5).tolist() for name, values in bands.items()},
            "valid_mask": mask.tolist()}


def seed_demo(store):
    definitions = [
        ("demo-west", "Western growth corridor · synthetic", [72.43, 23.01, 72.48, 23.06], "persistent"),
        ("demo-edge", "Vegetation study area · synthetic", [72.53, 23.10, 72.58, 23.15], "vegetation"),
        ("demo-season", "Seasonal recovery area · synthetic", [72.61, 22.98, 72.66, 23.03], "temporary"),
    ]
    added = 0
    for site_id, name, bbox, mode in definitions:
        site = store.create_site(SiteInput(name=name, bbox=bbox), site_id=site_id)
        for sequence in range(len(DATES)):
            result = store.ingest(SceneInput.model_validate(scene_payload(site, sequence, mode)))
            added += not result["duplicate"]
    return {"added_scenes": added, "synthetic": True}