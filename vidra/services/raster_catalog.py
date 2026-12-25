"""Authoritative local COG raster scene & 256x256 tile catalog (SQLite schema 6)."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4


ALLOWED_SENSORS = ("sentinel-2-l2a", "sentinel-1-grd", "landsat-c2-l2", "bhuvan", "generic-geotiff")


def deterministic_tile_id(scene_id: str, grid_col: int, grid_row: int, tile_size: int = 256) -> str:
    raw = f"{scene_id}:{grid_col}:{grid_row}:{tile_size}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class RasterCatalogService:
    """Stores authoritative GeoTIFF/COG scene metadata, 256x256 tiles, and tile_batch_ready outbox events."""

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
                CREATE TABLE IF NOT EXISTS ew_raster_scenes (
                    scene_id TEXT NOT NULL,
                    tenant_id TEXT NOT NULL DEFAULT 'local',
                    site_id TEXT NOT NULL,
                    sensor TEXT NOT NULL,
                    modality TEXT NOT NULL,
                    acquired_at TEXT NOT NULL,
                    crs TEXT NOT NULL,
                    footprint_json TEXT NOT NULL,
                    bbox_json TEXT NOT NULL,
                    cog_uri TEXT NOT NULL,
                    band_map_json TEXT NOT NULL,
                    quality_mask_uri TEXT,
                    cloud_fraction REAL,
                    usable_fraction REAL NOT NULL,
                    processing_level TEXT NOT NULL,
                    source_url TEXT NOT NULL,
                    license TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    synthetic INTEGER NOT NULL DEFAULT 0,
                    ingested_at TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, scene_id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ew_scene_tiles (
                    tile_id TEXT NOT NULL,
                    scene_id TEXT NOT NULL,
                    tenant_id TEXT NOT NULL DEFAULT 'local',
                    sensor TEXT NOT NULL,
                    modality TEXT NOT NULL,
                    acquired_at TEXT NOT NULL,
                    footprint_json TEXT NOT NULL,
                    bbox_json TEXT NOT NULL,
                    pixel_window_json TEXT NOT NULL,
                    usable_fraction REAL NOT NULL,
                    embedding_model TEXT,
                    embedding_version TEXT,
                    qdrant_point_id TEXT,
                    indexed_at TEXT,
                    synthetic INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (tenant_id, tile_id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ew_tile_outbox (
                    record_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL DEFAULT 'local',
                    scene_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'queued',
                    created_at TEXT NOT NULL
                )
                """
            )

    def put_scene_with_tiles(
        self,
        scene_doc: dict[str, Any],
        tiles: list[dict[str, Any]],
        *,
        tenant_id: str = "local",
    ) -> dict[str, Any]:
        """Atomically persist scene, 256x256 tiles, and tile_batch_ready outbox event."""
        now_iso = datetime.now(timezone.utc).isoformat()
        record_id = str(uuid4())
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO ew_raster_scenes (
                    scene_id, tenant_id, site_id, sensor, modality, acquired_at, crs,
                    footprint_json, bbox_json, cog_uri, band_map_json, quality_mask_uri,
                    cloud_fraction, usable_fraction, processing_level, source_url,
                    license, sha256, synthetic, ingested_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    scene_doc["scene_id"],
                    tenant_id,
                    scene_doc["site_id"],
                    scene_doc["sensor"],
                    scene_doc["modality"],
                    scene_doc["acquired_at"],
                    scene_doc["crs"],
                    json.dumps(scene_doc["footprint"]),
                    json.dumps(scene_doc["bbox"]),
                    scene_doc["cog_uri"],
                    json.dumps(scene_doc["band_map"]),
                    scene_doc.get("quality_mask_uri"),
                    scene_doc.get("cloud_fraction"),
                    float(scene_doc["usable_fraction"]),
                    scene_doc["processing_level"],
                    scene_doc["source_url"],
                    scene_doc["license"],
                    scene_doc["sha256"],
                    1 if scene_doc.get("synthetic") else 0,
                    now_iso,
                ),
            )
            for t in tiles:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO ew_scene_tiles (
                        tile_id, scene_id, tenant_id, sensor, modality, acquired_at,
                        footprint_json, bbox_json, pixel_window_json, usable_fraction,
                        synthetic
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        t["tile_id"],
                        scene_doc["scene_id"],
                        tenant_id,
                        scene_doc["sensor"],
                        scene_doc["modality"],
                        scene_doc["acquired_at"],
                        json.dumps(t["footprint"]),
                        json.dumps(t["bbox"]),
                        json.dumps(t["pixel_window"]),
                        float(t["usable_fraction"]),
                        1 if scene_doc.get("synthetic") else 0,
                    ),
                )
            conn.execute(
                """
                INSERT INTO ew_tile_outbox (record_id, tenant_id, scene_id, event_type, payload_json, state, created_at)
                VALUES (?, ?, ?, 'tile_batch_ready', ?, 'queued', ?)
                """,
                (
                    record_id,
                    tenant_id,
                    scene_doc["scene_id"],
                    json.dumps({"scene_id": scene_doc["scene_id"], "tile_ids": [t["tile_id"] for t in tiles]}),
                    now_iso,
                ),
            )
        return {"scene_id": scene_doc["scene_id"], "tile_count": len(tiles), "outbox_record_id": record_id}

    def list_scenes(self, *, tenant_id: str = "local", include_synthetic: bool = False) -> list[dict[str, Any]]:
        sql = "SELECT * FROM ew_raster_scenes WHERE tenant_id = ?"
        params: list[Any] = [tenant_id]
        if not include_synthetic:
            sql += " AND synthetic = 0"
        sql += " ORDER BY acquired_at DESC"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [
            {
                **dict(r),
                "footprint": json.loads(r["footprint_json"]),
                "bbox": json.loads(r["bbox_json"]),
                "band_map": json.loads(r["band_map_json"]),
                "synthetic": bool(r["synthetic"]),
            }
            for r in rows
        ]

    def get_tile(self, tile_id: str, *, tenant_id: str = "local", include_synthetic: bool = False) -> dict[str, Any] | None:
        sql = """
            SELECT t.*, s.cog_uri, s.band_map_json, s.cloud_fraction, s.source_url, s.license
            FROM ew_scene_tiles t
            JOIN ew_raster_scenes s ON t.tenant_id = s.tenant_id AND t.scene_id = s.scene_id
            WHERE t.tenant_id = ? AND t.tile_id = ?
        """
        if not include_synthetic:
            sql += " AND t.synthetic = 0 AND s.synthetic = 0"
        with self._connect() as conn:
            r = conn.execute(sql, (tenant_id, tile_id)).fetchone()
        if r is None:
            return None
        return {
            **dict(r),
            "footprint": json.loads(r["footprint_json"]),
            "bbox": json.loads(r["bbox_json"]),
            "pixel_window": json.loads(r["pixel_window_json"]),
            "band_map": json.loads(r["band_map_json"]),
            "synthetic": bool(r["synthetic"]),
        }

    def list_tiles(self, *, tenant_id: str = "local", scene_id: str | None = None, include_synthetic: bool = False) -> list[dict[str, Any]]:
        sql = """
            SELECT t.*, s.cog_uri, s.band_map_json, s.cloud_fraction, s.source_url, s.license
            FROM ew_scene_tiles t
            JOIN ew_raster_scenes s ON t.tenant_id = s.tenant_id AND t.scene_id = s.scene_id
            WHERE t.tenant_id = ?
        """
        params: list[Any] = [tenant_id]
        if not include_synthetic:
            sql += " AND t.synthetic = 0 AND s.synthetic = 0"
        if scene_id:
            sql += " AND t.scene_id = ?"
            params.append(scene_id)
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [
            {
                **dict(r),
                "footprint": json.loads(r["footprint_json"]),
                "bbox": json.loads(r["bbox_json"]),
                "pixel_window": json.loads(r["pixel_window_json"]),
                "band_map": json.loads(r["band_map_json"]),
                "synthetic": bool(r["synthetic"]),
            }
            for r in rows
        ]

    def claim_pending_outbox(self, *, tenant_id: str = "local") -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM ew_tile_outbox WHERE tenant_id = ? AND state = 'queued' ORDER BY created_at",
                (tenant_id,),
            ).fetchall()
        return [
            {"record_id": r["record_id"], "scene_id": r["scene_id"], "payload": json.loads(r["payload_json"])}
            for r in rows
        ]

    def mark_tiles_indexed(self, record_id: str, tile_ids: list[str], model_name: str, model_version: str, *, tenant_id: str = "local") -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            for tid in tile_ids:
                conn.execute(
                    """
                    UPDATE ew_scene_tiles
                    SET embedding_model = ?, embedding_version = ?, qdrant_point_id = ?, indexed_at = ?
                    WHERE tenant_id = ? AND tile_id = ?
                    """,
                    (model_name, model_version, tid, now_iso, tenant_id, tid),
                )
            conn.execute("UPDATE ew_tile_outbox SET state = 'complete' WHERE record_id = ?", (record_id,))
