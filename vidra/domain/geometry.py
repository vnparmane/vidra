import numpy as np


def polygon(bbox):
    west, south, east, north = bbox
    return {"type": "Polygon", "coordinates": [[[west, south], [east, south],
            [east, north], [west, north], [west, south]]]}


def mask_bbox(mask, bbox):
    rows, columns = np.where(mask)
    west, south, east, north = bbox
    height, width = mask.shape
    return [west + columns.min() / width * (east - west),
            north - (rows.max() + 1) / height * (north - south),
            west + (columns.max() + 1) / width * (east - west),
            north - rows.min() / height * (north - south)]