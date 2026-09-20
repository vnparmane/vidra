import json

from ..common import fingerprint, now
from ..domain.errors import Conflict
from ..domain.policy import POLICY


REVIEW_STATUS = {"accept": "reviewed", "reject": "rejected", "needs_review": "review"}


class EventService:
    def __init__(self, database, repository):
        self.database = database
        self.repository = repository

    def reconcile(self, connection, site, candidates, events, scenes):
        old = self.repository.site_events(connection, site["site_id"])
        self.repository.replace_candidates(connection, site["site_id"], candidates)
        new_ids = {event["event_id"] for event in events}
        for event in events:
            review = self.repository.latest_review(connection, event["event_id"])
            if review:
                event["review"] = review
                event["review_stale"] = review["revision"] != event["revision"]
                if not event["review_stale"]:
                    event["status"] = REVIEW_STATUS[review["decision"]]
            previous = old.get(event["event_id"], {}).get("status")
            self.repository.write(connection, event, "evidence_update")
            if previous != event["status"]:
                self.repository.alert(connection, event, previous, "evidence_update")
        for event_id in set(old) - new_ids:
            event = old[event_id]
            previous = event["status"]
            event["status"] = event["machine_status"] = "withdrawn"
            event["review_stale"] = event["review"] is not None
            event["revision"] = fingerprint({"scenes": [(scene["scene_id"], scene["digest"]) for scene in scenes],
                                              "policy": POLICY, "withdrawn": True})
            self.repository.write(connection, event, "baseline_recomputed_no_candidate")
            if previous != "withdrawn":
                self.repository.alert(connection, event, previous, "baseline_recomputed_no_candidate")

    def review(self, event_id, payload):
        with self.database.lock, self.database.connect(write=True) as connection:
            event = self.repository.get(connection, event_id)
            if event["revision"] != payload.revision or event["status"] == "withdrawn":
                raise Conflict("Evidence changed or event withdrawn; reload before reviewing")
            review = {**payload.model_dump(), "created_at": now()}
            connection.execute("INSERT INTO reviews(event_id,document) VALUES (?,?)", (event_id, json.dumps(review)))
            previous = event["status"]
            event["review"], event["review_stale"] = review, False
            event["status"] = REVIEW_STATUS[payload.decision]
            self.repository.write(connection, event, "human_review")
            if previous != event["status"]:
                self.repository.alert(connection, event, previous, "human_review")
            return event