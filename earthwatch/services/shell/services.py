import re
import threading

from ...domain.errors import NotFound
from ..timeline import temporal_selection
from .contracts import Investigation, Provenance, SearchHit, SearchResult, Timeline
from .fixtures import VERSIONS
from .repository import MockInvestigationRepository


class SearchService:
    def __init__(self, repository):
        self.repository = repository

    def search(self, query):
        records = self.repository.records()
        terms = set(re.findall(r"[\w-]+", query.query.lower()))
        ignored = {"show", "find", "me", "new", "areas", "with", "change", "changes", "loss", "similar"}
        known = {tag for record in records for tag in record["event"].tags}
        unknown = terms - ignored - known
        if unknown or (query.query and not terms & known):
            raise ValueError("Mock search supports construction, vegetation, water or roads. Use explicit area/date/sensor filters; other constraints are not silently ignored.")
        if query.area_id and query.area_id not in {record["event"].area_id for record in records}:
            raise ValueError("Unknown fixture area")
        sensors = {item.scene.sensor for record in records for item in record["observations"]}
        if query.sensor and query.sensor not in sensors:
            raise ValueError("Unknown fixture sensor")
        reference = None
        if query.reference_tile_id:
            reference = next((record for record in records if any(item.scene.tile_id == query.reference_tile_id for item in record["observations"])), None)
            if reference is None:
                raise NotFound("Reference tile not found in this workspace")
        matches = []
        for record in records:
            event = record["event"]
            if terms & known and not terms.intersection(event.tags):
                continue
            if query.category and event.category != query.category:
                continue
            if query.area_id and event.area_id != query.area_id:
                continue
            if query.review_status == "pending" and event.review_status not in {"unreviewed", "needs_review", "stale"}:
                continue
            if query.review_status and query.review_status != "pending" and event.review_status != query.review_status:
                continue
            if query.bbox:
                west, south, east, north = query.bbox
                if event.bbox[2] < west or event.bbox[0] > east or event.bbox[3] < south or event.bbox[1] > north:
                    continue
            scenes = [item.scene.scene_id for item in record["observations"]
                      if (not query.start or item.scene.acquisition_time >= query.start)
                      and (not query.end or item.scene.acquisition_time < query.end)
                      and (not query.sensor or item.scene.sensor == query.sensor)]
            if not scenes or (reference and event.event_id == reference["event"].event_id):
                continue
            matches.append((record, scenes))
        matches.sort(key=lambda pair: (-(len(set(pair[0]["event"].tags) & set(reference["event"].tags)) if reference else 0), pair[0]["event"].event_id))
        hits = [SearchHit(rank=index + 1, event=record["event"], matching_scene_ids=scenes,
                          preview_path=next(item.scene.preview_path for item in record["observations"] if item.scene.scene_id == scenes[-1]),
                          explanation="Illustrative reference-image ordering; no embedding model ran" if reference else "Fixture tag match with explicit metadata filters")
                for index, (record, scenes) in enumerate(matches)]
        return SearchResult(data_mode="mock", items=hits[query.offset:query.offset + query.limit], total=len(hits), offset=query.offset, limit=query.limit,
                            interpreted_filters=query.model_dump(mode="json", exclude_none=True), ranking_method="fixture-reference-order" if reference else "fixture-tag-order",
                            warning="Synthetic fixtures only. Ranks are not semantic model scores; no real archive is searched.")


class TemporalService:
    def __init__(self, repository):
        self.repository = repository

    def timeline(self, event_id, operation="all", timestamp=None, end=None):
        record = self.repository.get(event_id)
        observations = record["observations"]
        candidates = [{"acquired_at": item.scene.acquisition_time.isoformat(), "observation": item} for item in observations]
        selected = temporal_selection(candidates, operation, timestamp, end)
        usable = [item for item in observations if item.support != "unknown"]
        return Timeline(data_mode="mock", event_id=event_id, observations=[item["observation"] for item in selected],
                        baseline_scene_ids=[item.scene.scene_id for item in observations if item.support == "baseline"],
                        default_pair=[usable[0].scene.scene_id, usable[-1].scene.scene_id], earliest_supported=record["event"].first_supported,
                        note="Dates and support are fixtures. Unknown/cloud-obscured observations do not establish change.")


class InvestigationService:
    def __init__(self, repository, temporal):
        self.repository, self.temporal = repository, temporal

    def detail(self, event_id):
        record = self.repository.get(event_id)
        observations = record["observations"]
        usable = [item for item in observations if item.support != "unknown"]
        review = record["reviews"][-1] if record["reviews"] else None
        return Investigation(data_mode="mock", event=record["event"], observations=observations,
                             baseline_scene_ids=[item.scene.scene_id for item in observations if item.support == "baseline"],
                             default_pair=[usable[0].scene.scene_id, usable[-1].scene.scene_id], analysis_id=f"analysis-{event_id}-{record['event'].evidence_revision[:12]}",
                             change_preview_path=usable[-1].scene.preview_path + "?product=change", versions=VERSIONS, review=review,
                             review_stale=bool(review and review.evidence_revision != record["event"].evidence_revision),
                             can_simulate_arrival=not record["arrival"], processing_note="Synthetic evidence fixture; no ML/change processor executed")

    def scene(self, scene_id):
        for record in self.repository.records():
            for item in record["observations"]:
                if item.scene.scene_id == scene_id:
                    return item.scene
        raise NotFound("Analyst fixture scene not found")


class ProvenanceService:
    def __init__(self, investigations):
        self.investigations = investigations

    def lineage(self, event_id):
        detail = self.investigations.detail(event_id)
        nodes, edges = [], []
        for item in detail.observations:
            scene_id = item.scene.scene_id
            raster_id, product_id = f"raster-{scene_id}", f"product-{scene_id}"
            nodes.extend([
                {"node_id": raster_id, "kind": "raster", "label": "Generated raster", "attributes": {"uri": f"fixture://{scene_id}", "synthetic": True}},
                {"node_id": product_id, "kind": "source_product", "label": "Synthetic source product", "attributes": {"dataset_version": VERSIONS.dataset}},
                {"node_id": scene_id, "kind": "scene", "label": scene_id, "attributes": item.scene.model_dump(mode="json")},
                {"node_id": item.observation_id, "kind": "observation", "label": item.support, "attributes": {"note": item.note}},
            ])
            edges.extend([{"source": product_id, "target": raster_id, "relation": "references"},
                          {"source": scene_id, "target": product_id, "relation": "derived_from"},
                          {"source": item.observation_id, "target": scene_id, "relation": "derived_from"},
                          {"source": detail.analysis_id, "target": item.observation_id, "relation": "uses"}])
        nodes.extend([{"node_id": detail.analysis_id, "kind": "analysis", "label": "Illustrative change evidence", "attributes": VERSIONS.model_dump()},
                      {"node_id": f"candidate-{event_id}", "kind": "candidate", "label": detail.event.category, "attributes": {"confidence": None}},
                      {"node_id": event_id, "kind": "event", "label": detail.event.title, "attributes": {"revision": detail.event.evidence_revision}}])
        edges.extend([{"source": f"candidate-{event_id}", "target": detail.analysis_id, "relation": "derived_from"},
                      {"source": event_id, "target": f"candidate-{event_id}", "relation": "derived_from"}])
        return Provenance(data_mode="mock", event_id=event_id, revision=detail.event.evidence_revision, nodes=nodes, edges=edges,
                          versions=VERSIONS, complete_for_fixture=True)


class MockAnalystBackend:
    def __init__(self):
        self.repository = MockInvestigationRepository()
        self.search_service = SearchService(self.repository)
        self.temporal_service = TemporalService(self.repository)
        self.investigation_service = InvestigationService(self.repository, self.temporal_service)
        self.provenance_service = ProvenanceService(self.investigation_service)

    def metadata(self):
        records = self.repository.records()
        return {"data_mode": "mock", "contract_version": "analyst-v1", "dataset_version": VERSIONS.dataset,
                "areas": [{"area_id": record["event"].area_id, "name": record["event"].area_name, "bbox": record["event"].bbox} for record in records],
                "sensors": sorted({item.scene.sensor for record in records for item in record["observations"]}),
                "event_count": len(records), "scene_count": sum(len(record["observations"]) for record in records),
                "persistence": "memory-only; resets on server restart", "live_services_used": False,
                "warning": "All locations, imagery, ranks and event conclusions are synthetic examples, not satellite findings."}

    def search(self, query):
        return self.search_service.search(query)

    def investigation(self, event_id):
        return self.investigation_service.detail(event_id)

    def timeline(self, event_id, operation="all", timestamp=None, end=None):
        return self.temporal_service.timeline(event_id, operation, timestamp, end)

    def scene(self, scene_id):
        return self.investigation_service.scene(scene_id)

    def provenance(self, event_id):
        return self.provenance_service.lineage(event_id)

    def review(self, event_id, payload, actor):
        self.repository.review(event_id, payload, actor)
        return self.investigation(event_id)

    def history(self, event_id):
        return self.repository.history(event_id)

    def simulate_arrival(self, event_id):
        return self.repository.simulate_arrival(event_id)

    def export(self, event_id):
        with self.repository.lock:
            detail = self.investigation(event_id)
            return {"format": "earthwatch-analyst-evidence-v1", "data_mode": detail.data_mode,
                    "investigation": detail, "provenance": self.provenance(event_id),
                    "notice": "Synthetic fixture export; not a real-world geospatial finding"}

    def preview(self, scene_id, product):
        from .imagery import render_fixture
        self.scene(scene_id)
        for record in self.repository.records():
            for index, item in enumerate(record["observations"]):
                if item.scene.scene_id == scene_id:
                    return render_fixture(record["event"].area_id, record["event"].category, index, bool(item.scene.quality_flags), product)
        raise NotFound("Fixture image unavailable")


class AnalystWorkspaces:
    def __init__(self, builder=MockAnalystBackend):
        self.builder = builder
        self.lock = threading.Lock()
        self.scopes = {}

    def get(self, scope):
        with self.lock:
            if scope not in self.scopes:
                if len(self.scopes) >= 32:
                    raise ValueError("Analyst workspace capacity reached")
                self.scopes[scope] = self.builder()
            return self.scopes[scope]