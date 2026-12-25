"""Qdrant Vector Store for vidra_tiles_optical_clip & vidra_tiles_sar (PS 26227)."""
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, uuid5

import numpy as np


OPTICAL_COLLECTION = "vidra_tiles_optical_clip"
SAR_COLLECTION = "vidra_tiles_sar"


class TileVectorStore:
    """Qdrant-backed vector store (VIDRA_QDRANT_URL or persistent local disk path) with synthetic=false guard."""

    def __init__(self, data_dir: Path, *, qdrant_url: str | None = None, optical_dim: int = 512, sar_dim: int = 32):
        from qdrant_client import QdrantClient  # type: ignore

        self.data_dir = Path(data_dir)
        # If caller passed a file path (e.g. geo_intelligence.db), use its parent directory for qdrant disk store
        base_dir = self.data_dir.parent if self.data_dir.suffix else self.data_dir
        self.qdrant_path = base_dir / "qdrant"
        self.qdrant_url = qdrant_url or os.environ.get("VIDRA_QDRANT_URL") or os.environ.get("QDRANT_URL")
        self.optical_dim = optical_dim
        self.sar_dim = sar_dim

        if self.qdrant_url:
            self.client = QdrantClient(url=self.qdrant_url, timeout=15)
        else:
            self.qdrant_path.mkdir(parents=True, exist_ok=True)
            self.client = QdrantClient(path=str(self.qdrant_path))

    @staticmethod
    def collection_for(modality: str) -> str:
        return SAR_COLLECTION if modality == "sar" else OPTICAL_COLLECTION

    @staticmethod
    def _point_uuid(tile_id: str) -> str:
        return str(uuid5(NAMESPACE_URL, f"vidra-tile:{tile_id}"))

    def ensure_collection(self, collection: str, size: int) -> None:
        from qdrant_client.models import Distance, PayloadSchemaType, VectorParams  # type: ignore

        existing = [c.name for c in self.client.get_collections().collections]
        if collection not in existing:
            self.client.create_collection(
                collection_name=collection,
                vectors_config=VectorParams(size=size, distance=Distance.COSINE),
            )
            for field, schema in [
                ("tenant_id", PayloadSchemaType.KEYWORD),
                ("sensor", PayloadSchemaType.KEYWORD),
                ("acquired_at_ts", PayloadSchemaType.FLOAT),
                ("synthetic", PayloadSchemaType.BOOL),
                ("centroid", PayloadSchemaType.GEO),
            ]:
                self.client.create_payload_index(collection_name=collection, field_name=field, field_schema=schema)

    def upsert_tiles(self, tiles: list[dict[str, Any]], vectors: list[np.ndarray], *, tenant_id: str = "local") -> int:
        from qdrant_client.models import PointStruct  # type: ignore

        if len(tiles) != len(vectors) or not tiles:
            return 0

        grouped: dict[str, list[PointStruct]] = {}
        dims_by_col: dict[str, int] = {}

        for tile, vec in zip(tiles, vectors):
            col = self.collection_for(tile["modality"])
            norm_vec = (vec / max(1e-8, float(np.linalg.norm(vec)))).astype(np.float32)
            dims_by_col[col] = len(norm_vec)
            w, s, e, n = tile["bbox"]
            c_lon = round((w + e) / 2.0, 6)
            c_lat = round((s + n) / 2.0, 6)
            ts = datetime.fromisoformat(tile["acquired_at"].replace("Z", "+00:00")).timestamp()

            grouped.setdefault(col, []).append(
                PointStruct(
                    id=self._point_uuid(tile["tile_id"]),
                    vector=norm_vec.tolist(),
                    payload={
                        "tenant_id": tenant_id,
                        "tile_id": tile["tile_id"],
                        "scene_id": tile["scene_id"],
                        "sensor": tile["sensor"],
                        "modality": tile["modality"],
                        "acquired_at": tile["acquired_at"],
                        "acquired_at_ts": ts,
                        "bbox": tile["bbox"],
                        "centroid": {"lon": c_lon, "lat": c_lat},
                        "centroid_lon": c_lon,
                        "centroid_lat": c_lat,
                        "usable_fraction": float(tile["usable_fraction"]),
                        "cloud_fraction": tile.get("cloud_fraction"),
                        "synthetic": bool(tile.get("synthetic", False)),
                    },
                )
            )

        for col, points in grouped.items():
            self.ensure_collection(col, dims_by_col[col])
            self.client.upsert(collection_name=col, points=points)
        return len(tiles)

    def _build_filter(
        self,
        *,
        tenant_id: str = "local",
        sensor: str | None = None,
        bbox: list[float] | None = None,
        start_ts: float | None = None,
        end_ts: float | None = None,
        min_usable_fraction: float = 0.20,
        include_synthetic: bool = False,
    ):
        from qdrant_client.models import FieldCondition, Filter, GeoBoundingBox, GeoPoint, MatchValue, Range  # type: ignore

        must: list[Any] = [
            FieldCondition(key="tenant_id", match=MatchValue(value=tenant_id)),
            FieldCondition(key="usable_fraction", range=Range(gte=min_usable_fraction)),
        ]
        if not include_synthetic:
            must.append(FieldCondition(key="synthetic", match=MatchValue(value=False)))
        if sensor:
            must.append(FieldCondition(key="sensor", match=MatchValue(value=sensor)))
        if start_ts is not None or end_ts is not None:
            must.append(FieldCondition(key="acquired_at_ts", range=Range(gte=start_ts, lte=end_ts)))
        if bbox and len(bbox) == 4:
            w, s, e, n = bbox
            must.append(
                FieldCondition(
                    key="centroid",
                    geo_bounding_box=GeoBoundingBox(
                        top_left=GeoPoint(lon=w, lat=n),
                        bottom_right=GeoPoint(lon=e, lat=s),
                    ),
                )
            )
        return Filter(must=must)

    def get_tile_vector(self, tile_id: str, *, tenant_id: str = "local", include_synthetic: bool = False) -> tuple[dict[str, Any], np.ndarray] | None:
        pid = self._point_uuid(tile_id)
        existing = {c.name for c in self.client.get_collections().collections}
        for col in (OPTICAL_COLLECTION, SAR_COLLECTION):
            if col not in existing:
                continue
            pts = self.client.retrieve(collection_name=col, ids=[pid], with_payload=True, with_vectors=True)
            if pts:
                pt = pts[0]
                payload = dict(pt.payload or {})
                if payload.get("tenant_id") != tenant_id:
                    continue
                if not include_synthetic and payload.get("synthetic"):
                    continue
                return payload, np.array(pt.vector, dtype=np.float32)
        return None

    def fetch_vectors(
        self,
        *,
        tenant_id: str = "local",
        modality: str | None = "optical",
        sensor: str | None = None,
        bbox: list[float] | None = None,
        start_ts: float | None = None,
        end_ts: float | None = None,
        min_usable_fraction: float = 0.20,
        include_synthetic: bool = False,
        limit: int = 1000,
    ) -> list[tuple[dict[str, Any], np.ndarray]]:
        col = self.collection_for(modality or "optical")
        existing = {c.name for c in self.client.get_collections().collections}
        if col not in existing:
            return []
        q_filter = self._build_filter(
            tenant_id=tenant_id,
            sensor=sensor,
            bbox=bbox,
            start_ts=start_ts,
            end_ts=end_ts,
            min_usable_fraction=min_usable_fraction,
            include_synthetic=include_synthetic,
        )
        points, _ = self.client.scroll(
            collection_name=col,
            scroll_filter=q_filter,
            limit=limit,
            with_payload=True,
            with_vectors=True,
        )
        return [(dict(p.payload or {}), np.array(p.vector, dtype=np.float32)) for p in points]

    def search(
        self,
        query_vector: np.ndarray,
        *,
        tenant_id: str = "local",
        modality: str | None = "optical",
        sensor: str | None = None,
        bbox: list[float] | None = None,
        start_ts: float | None = None,
        end_ts: float | None = None,
        min_usable_fraction: float = 0.20,
        limit: int = 20,
        include_synthetic: bool = False,
    ) -> list[dict[str, Any]]:
        col = self.collection_for(modality or "optical")
        existing = {c.name for c in self.client.get_collections().collections}
        if col not in existing:
            return []
        q = query_vector / max(1e-8, float(np.linalg.norm(query_vector)))
        q_filter = self._build_filter(
            tenant_id=tenant_id,
            sensor=sensor,
            bbox=bbox,
            start_ts=start_ts,
            end_ts=end_ts,
            min_usable_fraction=min_usable_fraction,
            include_synthetic=include_synthetic,
        )
        res = self.client.query_points(
            collection_name=col,
            query=q.tolist(),
            query_filter=q_filter,
            limit=limit,
            with_payload=True,
        )
        return [
            {**dict(pt.payload or {}), "similarity": round(float(pt.score), 4)}
            for pt in res.points
        ]
