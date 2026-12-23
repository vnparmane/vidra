from datetime import datetime
import io

import numpy as np
from PIL import Image

from ..domain.detection import baseline_for, change_masks
from ..domain.spectral import indices
from ..domain.policy import POLICY


def render_rgb(color, valid):
    color[~valid] = [28, 35, 43]
    height, width = color.shape[:2]
    factor = 512 / max(height, width)
    image = Image.fromarray(color).resize((max(1, round(width * factor)), max(1, round(height * factor))), Image.Resampling.NEAREST)
    stream = io.BytesIO()
    image.save(stream, format="PNG")
    return stream.getvalue()


def false_color(arrays):
    color = np.stack([arrays["nir"], arrays["red"], arrays["green"]], axis=-1)
    return (np.clip(color / 0.65, 0, 1) ** 0.8 * 255).astype(np.uint8)


class ImageryService:
    def __init__(self, database, catalog):
        self.database = database
        self.catalog = catalog

    def preview(self, scene_id, product="false_color", kind="built_up_signal"):
        with self.database.connect() as connection:
            scene = self.catalog.scene(scene_id, connection)
            scenes = self.catalog.scenes(connection, scene["site_id"]) if product == "change" else [scene]
            required = [scene]
            if product == "change":
                required += [item for item in scenes if item["summary"]["usable_fraction"] >= POLICY["minimum_usable_fraction"]][:2]
            loaded = {}
            for item in required:
                if item["scene_id"] not in loaded:
                    loaded[item["scene_id"]] = self.catalog.storage.read(item["storage_uri"], item.get("storage_checksum"))
            for item in scenes:
                if item["scene_id"] in loaded:
                    item["arrays"] = loaded[item["scene_id"]]
        arrays = loaded[scene_id]
        valid = indices(arrays)["valid"]
        color = false_color(arrays)
        if product == "change":
            baseline, baseline_scenes = baseline_for(scenes)
            if baseline is not None and datetime.fromisoformat(scene["acquired_at"]) > datetime.fromisoformat(baseline_scenes[-1]["acquired_at"]):
                masks, valid = change_masks(arrays, baseline)
                color = (color.astype(float) * 0.35).astype(np.uint8)
                color[masks[kind]] = [84, 242, 180]
        return render_rgb(color, valid)