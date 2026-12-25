"""Similarity Discovery: spatial patch embedding store, clustering, and search."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
from scipy.cluster.vq import kmeans2

from .semantic_geo import compute_patch_embedding


class SimilarityService:
    """Indexes 4x4 spatial patches per analyzed AOI and discovers visual/spectral clusters."""

    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS geo_patches (
                    patch_id TEXT PRIMARY KEY,
                    analysis_id TEXT NOT NULL,
                    scene_id TEXT NOT NULL,
                    acquired_at TEXT NOT NULL,
                    bbox_json TEXT NOT NULL,
                    centroid_json TEXT NOT NULL,
                    water_fraction REAL NOT NULL,
                    veg_fraction REAL NOT NULL,
                    built_fraction REAL NOT NULL,
                    change_tags_json TEXT NOT NULL,
                    embedding_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )

    def index_analysis_patches(self, analysis_record: dict[str, Any], grid_splits: int = 4) -> list[dict[str, Any]]:
        """Partition the latest observation of an analysis into 4x4 spatial patches and store embeddings."""
        obs_list = analysis_record["observations"]
        if not obs_list:
            return []
        latest = obs_list[-1]
        sid = latest["scene_id"]
        arrays = analysis_record["loaded"][sid]
        prod = analysis_record["products"][sid]
        bbox = analysis_record["bbox"]
        h, w = arrays["valid"].shape
        west, south, east, north = bbox
        step_r = max(8, h // grid_splits)
        step_c = max(8, w // grid_splits)
        dx = (east - west) / w
        dy = (north - south) / h

        patches: list[dict[str, Any]] = []
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            for r_idx in range(grid_splits):
                for c_idx in range(grid_splits):
                    r0, r1 = r_idx * step_r, min(h, (r_idx + 1) * step_r)
                    c0, c1 = c_idx * step_c, min(w, (c_idx + 1) * step_c)
                    sub_arr = {k: v[r0:r1, c0:c1] for k, v in arrays.items()}
                    if float(sub_arr["valid"].mean()) < 0.25:
                        continue
                    sub_prod = {k: v[r0:r1, c0:c1] for k, v in prod.items()}
                    emb = compute_patch_embedding(sub_arr, sub_prod)
                    p_west = round(west + c0 * dx, 6)
                    p_east = round(west + c1 * dx, 6)
                    p_north = round(north - r0 * dy, 6)
                    p_south = round(north - r1 * dy, 6)
                    p_bbox = [p_west, p_south, p_east, p_north]
                    centroid = [round((p_west + p_east) / 2.0, 6), round((p_south + p_north) / 2.0, 6)]
                    valid = sub_arr["valid"]
                    water_frac = round(float((sub_prod["ndwi"][valid] >= 0.05).mean()), 4)
                    veg_frac = round(float((sub_prod["ndvi"][valid] >= 0.30).mean()), 4)
                    built_frac = round(float((sub_prod["ndbi"][valid] >= 0.0).mean()), 4)
                    tags = [
                        rc["change_class"]
                        for rc in latest.get("ranked_changes", [])
                        if rc["area_ha"] > 0
                    ]
                    patch_id = f"{analysis_record['analysis_id'][:8]}:{r_idx}x{c_idx}"
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO geo_patches
                        (patch_id, analysis_id, scene_id, acquired_at, bbox_json, centroid_json,
                         water_fraction, veg_fraction, built_fraction, change_tags_json, embedding_json, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            patch_id,
                            analysis_record["analysis_id"],
                            sid,
                            latest["acquired_at"],
                            json.dumps(p_bbox),
                            json.dumps(centroid),
                            water_frac,
                            veg_frac,
                            built_frac,
                            json.dumps(tags),
                            json.dumps(emb.tolist()),
                            now_iso,
                        ),
                    )
                    patches.append({
                        "patch_id": patch_id,
                        "bbox": p_bbox,
                        "centroid": centroid,
                        "water_fraction": water_frac,
                        "veg_fraction": veg_frac,
                        "built_fraction": built_frac,
                        "change_tags": tags,
                    })
        return patches

    def _load_all_patches(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM geo_patches ORDER BY created_at DESC LIMIT 500").fetchall()
        out = []
        for r in rows:
            out.append({
                "patch_id": r["patch_id"],
                "analysis_id": r["analysis_id"],
                "scene_id": r["scene_id"],
                "acquired_at": r["acquired_at"],
                "bbox": json.loads(r["bbox_json"]),
                "centroid": json.loads(r["centroid_json"]),
                "water_fraction": r["water_fraction"],
                "veg_fraction": r["veg_fraction"],
                "built_fraction": r["built_fraction"],
                "change_tags": json.loads(r["change_tags_json"]),
                "embedding": np.array(json.loads(r["embedding_json"]), dtype=np.float32),
            })
        return out

    def discover_clusters(self, k: int | None = None) -> dict[str, Any]:
        patches = self._load_all_patches()
        if len(patches) < 4:
            return {"clusters": [], "total_patches": len(patches), "note": "Analyze an AOI first to populate spatial embeddings."}
        matrix = np.stack([p["embedding"] for p in patches], axis=0)
        n_clusters = k or min(5, max(2, len(patches) // 4))
        n_clusters = min(n_clusters, len(patches))
        _, labels = kmeans2(matrix, n_clusters, minit="points", iter=20)

        clusters = []
        palette = ["#38bdf8", "#f97316", "#34d399", "#a855f7", "#eab308", "#ec4899"]
        for cid in range(n_clusters):
            members = [p for p, lbl in zip(patches, labels) if int(lbl) == cid]
            if not members:
                continue
            avg_water = float(np.mean([m["water_fraction"] for m in members]))
            avg_veg = float(np.mean([m["veg_fraction"] for m in members]))
            avg_built = float(np.mean([m["built_fraction"] for m in members]))
            if avg_water >= 0.25:
                profile = "Riparian / Water-Adjacent Zone"
            elif avg_built >= 0.35:
                profile = "Dense Built-Up / Urban Core"
            elif avg_veg >= 0.45:
                profile = "Vegetated / Canopy Zone"
            else:
                profile = "Mixed Peri-Urban / Transition Zone"

            clusters.append({
                "cluster_id": cid,
                "label": f"Cluster {cid + 1}: {profile}",
                "color": palette[cid % len(palette)],
                "count": len(members),
                "avg_water_fraction": round(avg_water, 3),
                "avg_veg_fraction": round(avg_veg, 3),
                "avg_built_fraction": round(avg_built, 3),
                "patches": [
                    {k2: v2 for k2, v2 in m.items() if k2 != "embedding"}
                    for m in members[:12]
                ],
            })
        return {"clusters": clusters, "total_patches": len(patches)}

    def search_similar(
        self,
        *,
        query_embedding: np.ndarray | None = None,
        patch_id: str | None = None,
        intents: list[str] | None = None,
        near_water: bool = False,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        patches = self._load_all_patches()
        if not patches:
            return []
        if patch_id and query_embedding is None:
            ref = next((p for p in patches if p["patch_id"] == patch_id), None)
            if ref is None:
                raise ValueError(f"Patch {patch_id} not found")
            query_embedding = ref["embedding"]

        scored = []
        for p in patches:
            if patch_id and p["patch_id"] == patch_id:
                continue
            sim = float(np.dot(query_embedding, p["embedding"])) if query_embedding is not None else 0.5
            bonus = 0.0
            if near_water and p["water_fraction"] >= 0.04:
                bonus += 0.20
            if intents:
                overlap = len(set(intents) & set(p["change_tags"]))
                bonus += 0.12 * overlap
            final_score = round(min(0.99, max(0.0, sim + bonus)), 4)
            scored.append({
                "patch_id": p["patch_id"],
                "analysis_id": p["analysis_id"],
                "scene_id": p["scene_id"],
                "acquired_at": p["acquired_at"],
                "bbox": p["bbox"],
                "centroid": p["centroid"],
                "similarity": final_score,
                "water_fraction": p["water_fraction"],
                "veg_fraction": p["veg_fraction"],
                "built_fraction": p["built_fraction"],
                "change_tags": p["change_tags"],
            })
        scored.sort(key=lambda x: x["similarity"], reverse=True)
        return scored[:limit]
