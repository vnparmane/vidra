import time
from typing import Literal

import numpy as np
from pydantic import Field

from ...domain.errors import Conflict, NotFound
from ...domain.models import StrictModel
from ...common import fingerprint
from ..imagery import render_rgb
# Provenance-pinned module; see services/analyst/__init__.py for why it stays put.
from ..analyst.processing import process_snapshot, processor_manifest


class AnalysisRequest(StrictModel):
    investigation_revision: int = Field(ge=1)


class AnalysisReview(StrictModel):
    result_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    expected_review_revision: int = Field(ge=0, le=100)
    decision: Literal["confirm", "reject", "uncertain"]
    note: str = Field(min_length=1, max_length=2000)


class AnalysisRunService:
    def __init__(self, repository, storage, artifacts):
        self.repository = repository
        self.storage = storage
        self.artifacts = artifacts

    def request(self, investigation_id, payload, actor):
        run_id = self.repository.request(investigation_id, payload.investigation_revision, actor, processor_manifest())
        return self.repository.get(run_id)

    def once(self):
        claim = self.repository.claim()
        if claim is None:
            return {"state": "idle"}
        started = time.monotonic()

        def heartbeat():
            if time.monotonic() - started > 300:
                raise TimeoutError("Analysis exceeded bounded worker budget")
            self.repository.renew(claim)

        try:
            if claim["manifest"] != processor_manifest():
                raise ValueError("Processor manifest changed; request a new versioned run")
            result = process_snapshot(claim["input_snapshot"], self.storage, self.artifacts, heartbeat)
            heartbeat()
            self.repository.complete(claim, result, {"elapsed_seconds": time.monotonic() - started,
                                                     "input_observations": len(claim["input_snapshot"]["scenes"]),
                                                     "artifact_references": len(result["artifacts"])})
            return {"run_id": claim["run_id"], "state": "complete", "elapsed_seconds": time.monotonic() - started}
        except Conflict:
            return {"run_id": claim["run_id"], "state": "lease_lost"}
        except Exception as error:
            try:
                self.repository.fail(claim, error)
            except Conflict:
                return {"run_id": claim["run_id"], "state": "lease_lost"}
            return {"run_id": claim["run_id"], "state": self.repository.get(claim["run_id"])["state"], "error_type": type(error).__name__}

    def preview(self, run_id, index, kind):
        run = self.repository.get(run_id)
        if run["state"] != "complete" or index < 0 or index >= len(run["result"]["artifacts"]):
            raise NotFound("Completed analysis artifact not found")
        if kind not in {"built_up_signal", "vegetation_loss", "valid_mask"}:
            raise ValueError("Unsupported analysis mask")
        masks = self.artifacts.read(run["result"]["artifacts"][index])
        color = np.zeros((*masks[kind].shape, 3), dtype=np.uint8)
        color[masks[kind]] = [240, 160, 40]
        return render_rgb(color, masks["valid_mask"])

    def reproduce(self, run_id):
        run = self.repository.get(run_id)
        if run["state"] != "complete" or run["manifest"] != processor_manifest():
            raise Conflict("Reproduction requires a completed run and the exact processor/runtime manifest")
        started = time.monotonic()

        def budget():
            if time.monotonic() - started > 300:
                raise TimeoutError("Reproduction exceeded work budget")

        for artifact in run["result"]["artifacts"]:
            budget()
            self.artifacts.read(artifact)
        result = process_snapshot(run["input_snapshot"], self.storage, self.artifacts, budget)
        digest = fingerprint(result)
        return {"format": "earthwatch-reproduction-v1", "run_id": run_id, "manifest": run["manifest"],
                "expected_digest": run["result_digest"], "observed_digest": digest, "matches": digest == run["result_digest"],
                "elapsed_seconds": time.monotonic() - started, "artifact_references": len(result["artifacts"]),
                "scientific_accuracy_measured": False, "notice": "Same-runtime deterministic replay, not independent scientific evaluation. Run and review records are unchanged."}