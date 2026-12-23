import threading
from copy import deepcopy
from datetime import datetime, timezone
from typing import Protocol

from ...domain.errors import Conflict, NotFound
from .contracts import Review, AnalystReviewInput as ReviewInput
from .fixtures import build_records, observation, revision


class InvestigationRepository(Protocol):
    def records(self) -> list[dict]: ...
    def get(self, event_id: str) -> dict: ...
    def review(self, event_id: str, payload: ReviewInput, actor: str) -> dict: ...
    def history(self, event_id: str) -> list[dict]: ...


class MockInvestigationRepository:
    def __init__(self):
        self.lock = threading.RLock()
        self.items = build_records()
        for record in self.items.values():
            self._archive(record, "fixture_loaded")

    def _required(self, event_id):
        if event_id not in self.items:
            raise NotFound("Analyst fixture event not found")
        return self.items[event_id]

    def _archive(self, record, reason):
        record["history"].append({"version": len(record["history"]) + 1, "reason": reason,
                                  "recorded_at": datetime.now(timezone.utc).isoformat(),
                                  "event": record["event"].model_dump(mode="json"),
                                  "review": record["reviews"][-1].model_dump(mode="json") if record["reviews"] else None})

    def records(self):
        with self.lock:
            return deepcopy(list(self.items.values()))

    def get(self, event_id):
        with self.lock:
            return deepcopy(self._required(event_id))

    def review(self, event_id, payload, actor):
        with self.lock:
            record = self._required(event_id)
            event = record["event"]
            if event.evidence_revision != payload.evidence_revision:
                raise Conflict("Evidence changed. Reload the investigation before reviewing.")
            if len(record["reviews"]) >= 100:
                raise Conflict("Demo review limit reached; restart to reset fixture state")
            review = Review(**payload.model_dump(), actor=actor, created_at=datetime.now(timezone.utc))
            record["reviews"].append(review)
            event.review_status = {"accept": "accepted", "reject": "rejected", "needs_review": "needs_review"}[payload.decision]
            self._archive(record, "human_review")
            return deepcopy(record)

    def history(self, event_id):
        with self.lock:
            return deepcopy(self._required(event_id)["history"])

    def simulate_arrival(self, event_id):
        with self.lock:
            record = self._required(event_id)
            event = record["event"]
            if record["arrival"]:
                return {"data_mode": "mock", "duplicate": True, "event_id": event_id, "evidence_revision": event.evidence_revision,
                        "affected_pairs": [], "full_archive_recomputed": False, "processing_executed": False,
                        "note": "Fixture arrival already applied; no processing ran."}
            before = record["observations"][-1]
            incoming = observation(record["area"], 6, "2026-09-01")
            record["observations"].append(incoming)
            event.observation_count += 1
            event.supporting_observations += 1
            event.latest_observation = incoming.scene.acquisition_time
            event.reference_tile_id = incoming.scene.tile_id
            event.evidence_revision = revision(event_id, record["observations"])
            if event.machine_status == "contradicted":
                event.machine_status = "uncertain"
                event.uncertainty = ["A historical clear observation contradicts stable persistence", "One new supporting fixture date does not resolve the contradiction"]
            if record["reviews"]:
                event.review_status = "stale"
            record["arrival"] = True
            self._archive(record, "simulated_acquisition")
            return {"data_mode": "mock", "duplicate": False, "event_id": event_id, "evidence_revision": event.evidence_revision,
                    "new_scene_id": incoming.scene.scene_id, "affected_pairs": [[before.scene.scene_id, incoming.scene.scene_id]],
                    "full_archive_recomputed": False, "processing_executed": False,
                    "note": "Fixture mutation only. No real ingestion, spatial query, embedding or change analysis ran."}