import hashlib
from functools import lru_cache
from io import BytesIO

import numpy as np
from PIL import Image, ImageDraw


@lru_cache(maxsize=64)
def render_fixture(area, category, frame, cloudy, product):
    if product not in {"natural", "change"}:
        raise ValueError("Unsupported fixture imagery product")
    width, height = 600, 420
    seed = int(hashlib.sha256(area.encode()).hexdigest()[:8], 16)
    random = np.random.default_rng(seed)
    noise = random.normal(0, 7, (height, width, 1))
    color = np.array([65, 82, 58] if category != "water" else [75, 87, 68])
    image = Image.fromarray(np.clip(np.broadcast_to(color, (height, width, 3)) + noise, 0, 255).astype(np.uint8))
    draw = ImageDraw.Draw(image)
    for row in range(5):
        for column in range(7):
            west, north = column * 92 - 25, row * 88 - 10
            shade = (52 + (row * 19 + column * 7) % 48, 66 + (row * 11 + column * 17) % 45, 44 + (row * 8 + column * 9) % 40)
            draw.polygon([(west, north), (west + 81, north + 5), (west + 72, north + 79), (west - 5, north + 72)], fill=shade, outline=(93, 105, 73))
    draw.line([(0, 340), (120, 306), (245, 260), (380, 213), (600, 172)], fill=(115, 119, 109), width=12)
    draw.line([(0, 338), (120, 304), (245, 258), (380, 211), (600, 170)], fill=(159, 160, 145), width=3)
    draw.polygon([(342, 0), (360, 60), (334, 129), (351, 207), (325, 280), (359, 420), (403, 420), (370, 278), (397, 210), (378, 132), (400, 61), (384, 0)], fill=(40, 81, 93))
    for index in range(18):
        west = 55 + index % 6 * 32
        north = 46 + index // 6 * 25
        draw.rectangle([west, north, west + 23, north + 15], fill=(157, 159, 150), outline=(40, 43, 36))
    changed = frame >= 2
    polygons = []
    if category == "construction" and changed:
        for index in range(7 + min(frame, 6)):
            west = 62 + index % 5 * 44
            north = 156 + index // 5 * 31
            polygon = [(west, north), (west + 34, north), (west + 34, north + 22), (west, north + 22)]
            draw.polygon(polygon, fill=(175, 170, 150), outline=(45, 47, 42))
            polygons.append(polygon)
    elif category == "vegetation":
        polygon = [(65, 145), (251, 135), (271, 225), (187, 280), (78, 241)]
        draw.polygon(polygon, fill=(136, 119, 76) if changed else (33, 64, 41))
        if changed:
            polygons.append(polygon)
    elif category == "water":
        extent = 31 if changed and frame != 5 else 0
        polygon = [(75 - extent, 140), (239 + extent, 143), (279 + extent, 212), (221, 295 + extent), (71 - extent, 261)]
        draw.polygon(polygon, fill=(42, 87, 104))
        if changed and frame != 5:
            polygons.append(polygon)
    elif category == "road" and changed:
        polygon = [(23, 192), (253, 139), (263, 159), (28, 217)]
        draw.polygon(polygon, fill=(163, 160, 137))
        polygons.append(polygon)
    if product == "change":
        overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
        highlight = ImageDraw.Draw(overlay)
        for polygon in polygons:
            highlight.polygon(polygon, fill=(246, 171, 72, 95), outline=(255, 197, 107, 255), width=3)
        image = Image.alpha_composite(image.convert("RGBA"), overlay).convert("RGB")
    if cloudy:
        overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
        cloud = ImageDraw.Draw(overlay)
        for index in range(8):
            cloud.ellipse([100 + index * 28, 25 + index * 19, 390 + index * 20, 240 + index * 13], fill=(228, 233, 230, 95))
        image = Image.alpha_composite(image.convert("RGBA"), overlay).convert("RGB")
    draw = ImageDraw.Draw(image)
    draw.rectangle([0, height - 29, width, height], fill=(13, 24, 26))
    draw.text((14, height - 21), "SYNTHETIC FIXTURE / NOT SATELLITE IMAGERY", fill=(247, 205, 125))
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()