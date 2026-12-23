from uuid import uuid4

from ..common import now
from .errors import Conflict


def new_investigation(payload, actor, scenes):
    timestamp = now()
    return {"investigation_id": str(uuid4()), "request_id": str(payload.request_id), "revision": 1,
            "title": payload.title, "notes": payload.notes, "created_at": timestamp, "updated_at": timestamp,
            "created_by": actor, "updated_by": actor, "scenes": scenes,
            "search_context": payload.search_context.model_dump(mode="json") if payload.search_context else None}


def revise_investigation(document, payload, actor):
    if payload.expected_revision != document["revision"]:
        raise Conflict("Investigation changed. Reload before editing.")
    if document["revision"] >= 100:
        raise Conflict("Release limit: 100 investigation revisions")
    return {**document, "title": payload.title, "notes": payload.notes, "revision": document["revision"] + 1,
            "updated_at": now(), "updated_by": actor, "evidence_update": None}