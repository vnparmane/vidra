import json
from dataclasses import dataclass
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, uuid5

import httpx
import numpy as np

from ..common import fingerprint
from ..services.search import parse_query
from .contracts import InvestigationPlan, identifier


class JsonService:
    def __init__(self, endpoint, *, token=None, transport=None, allow_local=False):
        address = urlsplit(endpoint)
        local = allow_local and address.scheme == "http" and address.hostname in {"localhost", "127.0.0.1"}
        if (address.scheme != "https" and not local) or not address.hostname or address.username or address.password or address.query or address.fragment:
            raise ValueError("Operator service endpoint must use HTTPS (or explicit loopback HTTP)")
        self.endpoint = endpoint.rstrip("/")
        self.headers = {"api-key": token} if token else {}
        self.transport = transport

    def request(self, method, path, body=None):
        with httpx.Client(transport=self.transport, timeout=30, follow_redirects=False) as client:
            with client.stream(method, self.endpoint + path, json=body, headers=self.headers) as response:
                response.raise_for_status()
                data = bytearray()
                for chunk in response.iter_bytes():
                    data.extend(chunk)
                    if len(data) > 4 * 1024 * 1024:
                        raise ValueError("Service response exceeds budget")
        return json.loads(data)


@dataclass(frozen=True)
class EmbeddingSpace:
    model_id: str
    revision: str
    dimensions: int
    preprocessing: str

    def __post_init__(self):
        if not all(isinstance(value, str) and 0 < len(value) <= 300 for value in (self.model_id, self.revision, self.preprocessing)) or not 2 <= self.dimensions <= 4096:
            raise ValueError("Versioned compatible image/text space is required")

    @property
    def digest(self):
        return fingerprint(self.__dict__)

    def validate(self, vector):
        vector = np.asarray(vector, dtype=float)
        if vector.shape != (self.dimensions,) or not np.isfinite(vector).all() or np.linalg.norm(vector) < 1e-10:
            raise ValueError("Embedding dimension, finiteness or norm invalid")
        return (vector / np.linalg.norm(vector)).tolist()


class RemoteEmbedder:
    def __init__(self, service, space):
        self.service, self.space = service, space

    def embed(self, modality, content):
        if modality not in {"image", "text"}:
            raise ValueError("Only image/text embeddings are supported")
        if len(json.dumps(content, allow_nan=False).encode()) > 2 * 1024 * 1024:
            raise ValueError("Embedding input exceeds budget")
        result = self.service.request("POST", "/embed", {"modality": modality, "content": content, "space": self.space.__dict__})
        if not isinstance(result, dict) or result.get("space_digest") != self.space.digest or result.get("modality") != modality:
            raise ValueError("Embedding service changed model space or modality")
        return self.space.validate(result["vector"])


class QdrantIndex:
    def __init__(self, service, collection, space):
        self.service, self.collection, self.space = service, identifier(collection), space

    @property
    def path(self):
        return f"/collections/{self.collection}"

    def initialize(self):
        try:
            result = self.service.request("GET", self.path)["result"]
            vectors = result["config"]["params"]["vectors"]
            if vectors.get("size") != self.space.dimensions or vectors.get("distance") != "Cosine":
                raise ValueError("Existing collection has incompatible vector configuration")
        except httpx.HTTPStatusError as error:
            if error.response.status_code != 404:
                raise
            self.service.request("PUT", self.path, {"vectors": {"size": self.space.dimensions, "distance": "Cosine"}})
        for field in ("tenant", "space", "tile_id"):
            self.service.request("PUT", self.path + "/index?wait=true", {"field_name": field, "field_schema": "keyword"})

    def upsert(self, tenant, tile_id, vector):
        identifier(tenant)
        identifier(tile_id)
        point_id = str(uuid5(NAMESPACE_URL, f"earthwatch:{tenant}:{self.space.digest}:{tile_id}"))
        return self.service.request("PUT", self.path + "/points?wait=true", {"points": [{"id": point_id,
            "vector": self.space.validate(vector), "payload": {"tenant": tenant, "space": self.space.digest, "tile_id": tile_id}}]})

    def search(self, tenant, vector, allowed_tile_ids, *, limit=20):
        identifier(tenant)
        if not 1 <= limit <= 100 or len(allowed_tile_ids) > 1000:
            raise ValueError("Spatial candidate or retrieval budget exceeded; narrow the AOI/time range")
        allowed = sorted({identifier(tile_id) for tile_id in allowed_tile_ids})
        if not allowed:
            return []
        result = self.service.request("POST", self.path + "/points/query", {
            "query": self.space.validate(vector), "limit": limit, "with_payload": True,
            "filter": {"must": [{"key": "tenant", "match": {"value": tenant}},
                                {"key": "space", "match": {"value": self.space.digest}},
                                {"key": "tile_id", "match": {"any": allowed}}]}})
        if not isinstance(result, dict) or not isinstance(result.get("result"), dict) or not isinstance(result["result"].get("points"), list):
            raise ValueError("Invalid vector query response")
        points = result["result"]["points"]
        if len(points) > limit:
            raise ValueError("Vector service exceeded result limit")
        for point in points:
            if not isinstance(point, dict) or type(point.get("score")) not in {float, int} or not np.isfinite(point["score"]):
                raise ValueError("Invalid vector score")
            payload = point.get("payload", {})
            if not isinstance(payload, dict):
                raise ValueError("Invalid vector evidence payload")
            if payload.get("tenant") != tenant or payload.get("space") != self.space.digest or payload.get("tile_id") not in allowed:
                raise ValueError("Vector service returned out-of-scope evidence")
        return [{"tile_id": point["payload"]["tile_id"], "score": point["score"]} for point in points]


class QueryPlanner:
    def __init__(self, translator=None):
        self.translator = translator

    def preview(self, text):
        if not isinstance(text, str) or not 1 <= len(text) <= 2000:
            raise ValueError("Expected a bounded investigation question")
        if self.translator is None:
            plan = InvestigationPlan.model_validate(parse_query(text))
        else:
            response = self.translator.request("POST", "/translate", {
                "question": text, "schema": InvestigationPlan.model_json_schema(),
                "instruction": "Extract every constraint; list any unsupported constraint. Never output SQL or results."})
            if "unsupported_constraints" not in response:
                raise ValueError("Translator must explicitly report unsupported constraints")
            plan = InvestigationPlan.model_validate(response)
        return {"question": text, "filters": plan.model_dump(mode="json", exclude_none=True),
                "requires_human_approval": True, "results": None}

    def execute(self, store, filters, *, approved=False):
        if approved is not True:
            raise ValueError("Review and approve the structured filters before execution")
        plan = InvestigationPlan.model_validate(filters)
        arguments = plan.model_dump(mode="json", exclude_none=True, exclude={"unsupported_constraints"})
        events = store.events(**arguments)
        return {"events": events, "executed_filters": arguments,
                "explanation": "Results are catalog events matching the approved filters; inspect each event's evidence."}


def retrieval_metrics(ranked_ids, relevant_ids, *, cutoff=10):
    if not 1 <= cutoff <= 1000 or len(set(ranked_ids)) != len(ranked_ids):
        raise ValueError("Positive cutoff and deduplicated ranking required")
    relevant = set(relevant_ids)
    hits = len(set(ranked_ids[:cutoff]) & relevant)
    return {"precision_at_k": hits / cutoff, "recall_at_k": hits / len(relevant) if relevant else None,
            "cutoff": cutoff, "returned": min(cutoff, len(ranked_ids)), "relevant": len(relevant)}


class SemanticSearch:
    def __init__(self, catalog, embedder, index):
        if embedder.space.digest != index.space.digest:
            raise ValueError("Image/text encoder and vector index spaces differ")
        self.catalog, self.embedder, self.index = catalog, embedder, index

    def search(self, tenant, question, bbox, start, end, *, max_cloud=30, limit=20):
        if not isinstance(question, str) or not 1 <= len(question) <= 2000:
            raise ValueError("Expected a bounded semantic question")
        tiles = self.catalog.tiles(tenant, bbox, start, end, max_cloud=max_cloud)
        if not tiles:
            return {"items": [], "space": self.embedder.space.digest, "candidate_count": 0}
        by_id = {tile["tile_id"]: tile for tile in tiles}
        vector = self.embedder.embed("text", question)
        ranked = self.index.search(tenant, vector, list(by_id), limit=limit)
        return {"items": [{"tile": by_id[item["tile_id"]], "similarity": item["score"]} for item in ranked],
                "space": self.embedder.space.digest, "candidate_count": len(tiles),
                "note": "Visual similarity is not a verified change event or calibrated confidence."}