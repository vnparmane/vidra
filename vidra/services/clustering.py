"""Unsupervised AOI site discovery, HDBSCAN/density clustering, and zero-shot EO labeling."""
from __future__ import annotations

from typing import Any

import numpy as np
from scipy.cluster.vq import kmeans2

EO_CONCEPT_VOCABULARY = [
    "riverbank construction",
    "vehicle staging",
    "water body",
    "cleared land",
    "road network",
    "dense urban buildings",
    "agricultural cropland",
    "forest canopy",
]


def _convex_hull_polygon(bboxes: list[list[float]]) -> dict[str, Any] | None:
    if not bboxes:
        return None
    west = min(b[0] for b in bboxes)
    south = min(b[1] for b in bboxes)
    east = max(b[2] for b in bboxes)
    north = max(b[3] for b in bboxes)
    return {
        "type": "Polygon",
        "coordinates": [[[west, south], [east, south], [east, north], [west, north], [west, south]]],
    }


def cluster_tile_embeddings(
    tiles: list[dict[str, Any]],
    embeddings: list[np.ndarray],
    embedder,
    *,
    min_cluster_size: int = 3,
) -> dict[str, Any]:
    """Cluster tile embeddings with HDBSCAN (or K-Means fallback) and assign zero-shot EO labels."""
    if len(tiles) < 2:
        return {"clusters": [], "total_tiles": len(tiles), "method": "insufficient_tiles"}

    matrix = np.stack([e / max(1e-8, float(np.linalg.norm(e))) for e in embeddings], axis=0)
    method = "hdbscan"
    try:
        import hdbscan  # type: ignore
        clusterer = hdbscan.HDBSCAN(min_cluster_size=max(2, min_cluster_size), metric="euclidean")
        labels = clusterer.fit_predict(matrix)
    except ImportError:
        method = "kmeans_cosine_fallback"
        k = min(5, max(2, len(tiles) // max(2, min_cluster_size)))
        k = min(k, len(tiles))
        _, labels = kmeans2(matrix, k, minit="points", iter=20)

    concept_vecs = {label: embedder.encode_text(label, domain_ensemble=False) for label in EO_CONCEPT_VOCABULARY}
    palette = ["#38bdf8", "#f97316", "#34d399", "#a855f7", "#eab308", "#ec4899"]

    clusters = []
    for cid in sorted({int(lbl) for lbl in labels if int(lbl) >= 0}):
        idxs = [i for i, lbl in enumerate(labels) if int(lbl) == cid]
        if not idxs:
            continue
        sub_vecs = matrix[idxs]
        centroid_vec = sub_vecs.mean(axis=0)
        centroid_vec = centroid_vec / max(1e-8, float(np.linalg.norm(centroid_vec)))

        # Representative medoid tile (closest to cluster centroid)
        sims = sub_vecs @ centroid_vec
        medoid_local = int(np.argmax(sims))
        medoid_tile = tiles[idxs[medoid_local]]

        # Zero-shot EO concept labels
        label_scores = sorted(
            [(name, round(float(np.dot(centroid_vec, cvec)), 4)) for name, cvec in concept_vecs.items()],
            key=lambda x: x[1],
            reverse=True,
        )
        member_tiles = [tiles[i] for i in idxs]
        clusters.append({
            "cluster_id": cid,
            "color": palette[cid % len(palette)],
            "size": len(idxs),
            "top_labels": [{"label": n, "score": s} for n, s in label_scores[:3]],
            "medoid_tile_id": medoid_tile["tile_id"],
            "hull": _convex_hull_polygon([t["bbox"] for t in member_tiles]),
            "tile_ids": [t["tile_id"] for t in member_tiles],
            "tiles": [
                {
                    "tile_id": t["tile_id"],
                    "scene_id": t["scene_id"],
                    "sensor": t["sensor"],
                    "acquired_at": t["acquired_at"],
                    "bbox": t["bbox"],
                    "usable_fraction": t["usable_fraction"],
                }
                for t in member_tiles[:20]
            ],
        })

    return {"clusters": clusters, "total_tiles": len(tiles), "method": method}


def expand_from_seed(
    seed_tile_id: str,
    tiles: list[dict[str, Any]],
    embeddings: list[np.ndarray],
    *,
    min_similarity: float = 0.70,
    limit: int = 12,
) -> list[dict[str, Any]]:
    """Find nearest cross-AOI neighbors above a cosine similarity threshold from 1 seed tile."""
    seed_idx = next((i for i, t in enumerate(tiles) if t["tile_id"] == seed_tile_id), None)
    if seed_idx is None:
        raise ValueError(f"Seed tile {seed_tile_id} not found")
    seed_vec = embeddings[seed_idx]
    seed_vec = seed_vec / max(1e-8, float(np.linalg.norm(seed_vec)))

    neighbors = []
    for i, (tile, vec) in enumerate(zip(tiles, embeddings)):
        if i == seed_idx:
            continue
        v = vec / max(1e-8, float(np.linalg.norm(vec)))
        sim = float(np.dot(seed_vec, v))
        if sim >= min_similarity:
            neighbors.append({
                "tile_id": tile["tile_id"],
                "scene_id": tile["scene_id"],
                "sensor": tile["sensor"],
                "acquired_at": tile["acquired_at"],
                "bbox": tile["bbox"],
                "similarity": round(sim, 4),
            })
    neighbors.sort(key=lambda x: x["similarity"], reverse=True)
    return neighbors[:limit]
