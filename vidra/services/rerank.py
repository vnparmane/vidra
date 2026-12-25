"""Rocchio vector feedback reranking backed by ew_analyst_feedback."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np


class FeedbackRerankService:
    """Stores analyst confirm/reject/uncertain verdicts and applies Rocchio query refinement."""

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
                CREATE TABLE IF NOT EXISTS ew_analyst_feedback (
                    feedback_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL DEFAULT 'local',
                    investigation_id TEXT NOT NULL,
                    tile_id TEXT,
                    change_id TEXT,
                    decision TEXT NOT NULL CHECK(decision IN ('confirm','reject','uncertain')),
                    actor TEXT NOT NULL,
                    query_context_json TEXT NOT NULL,
                    note TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                )
                """
            )

    def record_feedback(
        self,
        *,
        investigation_id: str,
        decision: str,
        actor: str,
        tile_id: str | None = None,
        change_id: str | None = None,
        query_context: dict[str, Any] | None = None,
        note: str = "",
        tenant_id: str = "local",
    ) -> dict[str, Any]:
        if decision not in {"confirm", "reject", "uncertain"}:
            raise ValueError("Decision must be confirm, reject, or uncertain")
        rec = {
            "feedback_id": str(uuid4()),
            "tenant_id": tenant_id,
            "investigation_id": investigation_id,
            "tile_id": tile_id,
            "change_id": change_id,
            "decision": decision,
            "actor": actor,
            "query_context": query_context or {},
            "note": note,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO ew_analyst_feedback (
                    feedback_id, tenant_id, investigation_id, tile_id, change_id,
                    decision, actor, query_context_json, note, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec["feedback_id"],
                    tenant_id,
                    investigation_id,
                    tile_id,
                    change_id,
                    decision,
                    actor,
                    json.dumps(rec["query_context"]),
                    note,
                    rec["created_at"],
                ),
            )
        return rec

    def list_feedback(self, investigation_id: str, *, tenant_id: str = "local") -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM ew_analyst_feedback WHERE tenant_id = ? AND investigation_id = ? ORDER BY created_at DESC",
                (tenant_id, investigation_id),
            ).fetchall()
        return [
            {**dict(r), "query_context": json.loads(r["query_context_json"])}
            for r in rows
        ]

    @staticmethod
    def rocchio_refine(
        query_vec: np.ndarray,
        positive_vecs: list[np.ndarray],
        negative_vecs: list[np.ndarray],
        *,
        alpha: float = 1.0,
        beta: float = 0.75,
        gamma: float = 0.35,
    ) -> np.ndarray:
        """Compute L2-normalized Rocchio refined query vector."""
        q = np.asarray(query_vec, dtype=np.float32)
        refined = alpha * q
        if positive_vecs:
            pos_mean = np.mean(np.stack(positive_vecs, axis=0), axis=0)
            refined = refined + beta * pos_mean
        if negative_vecs:
            neg_mean = np.mean(np.stack(negative_vecs, axis=0), axis=0)
            refined = refined - gamma * neg_mean
        norm = float(np.linalg.norm(refined))
        return (refined / norm).astype(np.float32) if norm > 1e-8 else q

    def rerank_candidates(
        self,
        query_vec: np.ndarray,
        candidates: list[tuple[dict[str, Any], np.ndarray]],
        investigation_id: str,
        vector_store,
        *,
        suppression_threshold: float = 0.92,
        tenant_id: str = "local",
    ) -> list[dict[str, Any]]:
        """Apply Rocchio feedback reranking and soft-suppress candidates matching rejected prototypes."""
        feedback = self.list_feedback(investigation_id, tenant_id=tenant_id)
        pos_vecs: list[np.ndarray] = []
        neg_vecs: list[np.ndarray] = []
        for fb in feedback:
            tid = fb.get("tile_id")
            if not tid:
                continue
            item = vector_store.get_tile_vector(tid, tenant_id=tenant_id)
            if item is None:
                continue
            _, vec = item
            if fb["decision"] == "confirm":
                pos_vecs.append(vec)
            elif fb["decision"] == "reject":
                neg_vecs.append(vec)

        refined_q = self.rocchio_refine(query_vec, pos_vecs, neg_vecs)
        ranked = []
        for meta, vec in candidates:
            v = vec / max(1e-8, float(np.linalg.norm(vec)))
            score = float(np.dot(refined_q, v))
            suppressed = any(float(np.dot(nv / max(1e-8, float(np.linalg.norm(nv))), v)) >= suppression_threshold for nv in neg_vecs)
            ranked.append({
                **meta,
                "similarity": round(score, 4),
                "suppressed_by_feedback": suppressed,
            })
        ranked.sort(key=lambda x: (not x["suppressed_by_feedback"], x["similarity"]), reverse=True)
        return ranked
