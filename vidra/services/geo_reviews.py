"""Persistent analyst Confirm/Reject reviews, processing history, and report generation."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4


class GeoReviewService:
    """SQLite-backed review decisions and audit history for geospatial analyses."""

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
                CREATE TABLE IF NOT EXISTS geo_reviews (
                    review_id TEXT PRIMARY KEY,
                    analysis_id TEXT NOT NULL,
                    change_class TEXT NOT NULL,
                    decision TEXT NOT NULL,
                    note TEXT NOT NULL,
                    reviewer TEXT NOT NULL,
                    confidence_score REAL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS geo_history (
                    entry_id TEXT PRIMARY KEY,
                    analysis_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    metadata_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )

    def record_history(self, analysis_id: str, event_type: str, summary: str, actor: str, metadata: dict[str, Any] | None = None) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO geo_history (entry_id, analysis_id, event_type, summary, actor, metadata_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid4()),
                    analysis_id,
                    event_type,
                    summary,
                    actor,
                    json.dumps(metadata or {}),
                    datetime.now(timezone.utc).isoformat(),
                ),
            )

    def submit_review(
        self,
        analysis_id: str,
        *,
        change_class: str,
        decision: str,
        note: str,
        reviewer: str,
        confidence_score: float | None = None,
    ) -> dict[str, Any]:
        if decision not in {"confirmed", "rejected", "needs_review"}:
            raise ValueError("Decision must be confirmed, rejected, or needs_review")
        review = {
            "review_id": str(uuid4()),
            "analysis_id": analysis_id,
            "change_class": change_class,
            "decision": decision,
            "note": note.strip() or f"Marked {decision}",
            "reviewer": reviewer,
            "confidence_score": confidence_score,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO geo_reviews
                (review_id, analysis_id, change_class, decision, note, reviewer, confidence_score, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    review["review_id"],
                    analysis_id,
                    change_class,
                    decision,
                    review["note"],
                    reviewer,
                    confidence_score,
                    review["created_at"],
                ),
            )
        self.record_history(
            analysis_id,
            "analyst_review",
            f"{reviewer} marked {change_class} as {decision}",
            reviewer,
            {"change_class": change_class, "decision": decision},
        )
        return review

    def get_reviews(self, analysis_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM geo_reviews WHERE analysis_id = ? ORDER BY created_at DESC",
                (analysis_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_history(self, analysis_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM geo_history WHERE analysis_id = ? ORDER BY created_at DESC",
                (analysis_id,),
            ).fetchall()
        return [
            {
                "entry_id": r["entry_id"],
                "analysis_id": r["analysis_id"],
                "event_type": r["event_type"],
                "summary": r["summary"],
                "actor": r["actor"],
                "metadata": json.loads(r["metadata_json"]),
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    def generate_markdown_report(self, analysis_record: dict[str, Any], scene_id: str | None = None) -> str:
        obs_list = analysis_record["observations"]
        target = next((o for o in obs_list if o["scene_id"] == scene_id), None) if scene_id else obs_list[-1]
        base = next((o for o in obs_list if o["scene_id"] == analysis_record["baseline_scene_id"]), obs_list[0])
        reviews = self.get_reviews(analysis_record["analysis_id"])
        history = self.get_history(analysis_record["analysis_id"])

        lines = [
            f"# Vidra Geospatial Intelligence Report",
            f"- **Analysis ID:** `{analysis_record['analysis_id']}`",
            f"- **Data Source:** {target.get('provider', 'Element 84 Earth Search STAC v1')} (`{target.get('collection', 'sentinel-2-l2a')}`)",
            f"- **AOI Bounding Box (EPSG:4326):** `{analysis_record['bbox']}`",
            f"- **AOI Area:** {analysis_record['aoi_area_ha']} ha",
            f"- **Baseline Observation (T0):** `{base['scene_id']}` ({base['date']})",
            f"- **Target Observation (T1):** `{target['scene_id']}` ({target['date']}), Cloud Cover: {target['cloud_cover']}%, Clear AOI: {target['usable_pct']}%",
            "",
            "## Ranked Change Detections",
            "| Change Class | Area (ha) | % AOI | Confidence | First Appeared | ΔNDVI | ΔNDBI |",
            "| :--- | ---: | ---: | ---: | :--- | ---: | ---: |",
        ]
        for rc in target.get("ranked_changes", []):
            lines.append(
                f"| {rc['label']} | {rc['area_ha']:.2f} | {rc['pct_of_aoi']:.2f}% | "
                f"{int(round(rc['confidence_score'] * 100))}% | {rc.get('first_appeared_at') or target['date']} | "
                f"{rc['mean_d_ndvi']:+.3f} | {rc['mean_d_ndbi']:+.3f} |"
            )

        lines.extend(["", "## Analyst Reviews"])
        if not reviews:
            lines.append("_No analyst reviews recorded yet._")
        else:
            for rev in reviews:
                lines.append(f"- **{rev['change_class']}** → `{rev['decision'].upper()}` by {rev['reviewer']} ({rev['created_at']}): {rev['note']}")

        lines.extend(["", "## Processing & Audit History"])
        for h in history:
            lines.append(f"- `{h['created_at']}` [{h['event_type']}] {h['summary']}")

        return "\n".join(lines)
