"""Geospatial intelligence, AI semantic search, similarity discovery, and review routes."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from ...services.geo_intelligence import GeoIntelligenceService
from ...services.geo_reviews import GeoReviewService
from ...services.semantic_geo import embed_uploaded_image, parse_geo_query
from ...services.similarity import SimilarityService
from ..policy import Role, requires


router = APIRouter(prefix="/api/geo", tags=["Geospatial Intelligence"])


class GeoDiscoverInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    geometry: dict[str, Any]
    start: str
    end: str
    max_cloud: float = Field(default=25.0, ge=0.0, le=100.0)
    max_scenes: int = Field(default=10, ge=2, le=20)


class GeoAnalyzeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    geometry: dict[str, Any]
    scenes: list[dict[str, Any]] = Field(min_length=2, max_length=20)
    baseline_scene_id: str | None = None


class GeoSearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=500)
    geometry: dict[str, Any] | None = None
    max_cloud: float = Field(default=25.0, ge=0.0, le=100.0)


class SimilarityFindInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    patch_id: str
    limit: int = Field(default=8, ge=1, le=24)


class GeoReviewInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    change_class: str = Field(min_length=1, max_length=64)
    decision: str = Field(pattern=r"^(confirmed|rejected|needs_review)$")
    note: str = Field(default="", max_length=500)
    reviewer: str = Field(default="Analyst", max_length=100)
    confidence_score: float | None = Field(default=None, ge=0.0, le=1.0)


def _get_geo_service(request: Request) -> GeoIntelligenceService:
    svc = getattr(request.app.state, "geo_service", None)
    if svc is None:
        cache_dir = Path(request.app.state.settings.data_dir) / "geo_cache"
        svc = GeoIntelligenceService(cache_dir=cache_dir)
        request.app.state.geo_service = svc
    return svc


def _get_similarity_service(request: Request) -> SimilarityService:
    svc = getattr(request.app.state, "similarity_service", None)
    if svc is None:
        db_path = Path(request.app.state.settings.data_dir) / "geo_intelligence.db"
        svc = SimilarityService(db_path=db_path)
        request.app.state.similarity_service = svc
    return svc


def _get_review_service(request: Request) -> GeoReviewService:
    svc = getattr(request.app.state, "geo_review_service", None)
    if svc is None:
        db_path = Path(request.app.state.settings.data_dir) / "geo_intelligence.db"
        svc = GeoReviewService(db_path=db_path)
        request.app.state.geo_review_service = svc
    return svc


@router.post("/discover")
@requires(Role.VIEWER)
def geo_discover(payload: GeoDiscoverInput, request: Request):
    svc = _get_geo_service(request)
    try:
        return svc.discover(
            payload.geometry,
            payload.start,
            payload.end,
            max_cloud=payload.max_cloud,
            max_scenes=payload.max_scenes,
        )
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.post("/analyze")
@requires(Role.VIEWER)
def geo_analyze(payload: GeoAnalyzeInput, request: Request):
    svc = _get_geo_service(request)
    sim_svc = _get_similarity_service(request)
    rev_svc = _get_review_service(request)
    try:
        result = svc.analyze(
            payload.geometry,
            payload.scenes,
            baseline_scene_id=payload.baseline_scene_id,
        )
        record = svc.get_analysis(result["analysis_id"])
        patches = sim_svc.index_analysis_patches(record)
        actor = getattr(request.state, "actor", None) or "Local analyst"
        rev_svc.record_history(
            result["analysis_id"],
            "analysis_completed",
            f"Analyzed {len(result['observations'])} Sentinel-2 scenes across {result['aoi_area_ha']} ha AOI; indexed {len(patches)} spatial patches.",
            actor,
            {"scene_count": len(result["observations"]), "patch_count": len(patches)},
        )
        result["indexed_patches"] = len(patches)
        return result
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.post("/search")
@requires(Role.VIEWER)
def geo_semantic_search(payload: GeoSearchInput, request: Request):
    svc = _get_geo_service(request)
    sim_svc = _get_similarity_service(request)
    try:
        parsed = parse_geo_query(payload.query)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error

    near_water = "near_water" in parsed["spatial_context"]
    patch_matches = sim_svc.search_similar(
        intents=parsed["intents"],
        near_water=near_water,
        limit=12,
    )

    stac_discovery = None
    if payload.geometry is not None:
        try:
            stac_discovery = svc.discover(
                payload.geometry,
                parsed["start_date"],
                parsed["end_date"],
                max_cloud=payload.max_cloud,
                max_scenes=8,
            )
        except Exception as exc:
            stac_discovery = {"error": str(exc), "scenes": []}

    return {
        "parsed_query": parsed,
        "patch_matches": patch_matches,
        "stac_discovery": stac_discovery,
    }


@router.post("/search/by-image")
@requires(Role.VIEWER)
async def geo_search_by_image(request: Request):
    sim_svc = _get_similarity_service(request)
    raw = await request.body()
    if not raw:
        raise HTTPException(422, "Reference image body is empty")
    if len(raw) > 4 * 1024 * 1024:
        raise HTTPException(413, "Reference image must be <= 4 MiB")
    try:
        emb = embed_uploaded_image(raw)
    except Exception as error:
        raise HTTPException(422, f"Invalid image file: {error}") from error
    matches = sim_svc.search_similar(query_embedding=emb, limit=10)
    return {"matches": matches}


@router.post("/similarity/discover")
@requires(Role.VIEWER)
def geo_similarity_discover(request: Request, k: int | None = Query(default=None, ge=2, le=8)):
    sim_svc = _get_similarity_service(request)
    return sim_svc.discover_clusters(k=k)


@router.post("/similarity/find")
@requires(Role.VIEWER)
def geo_similarity_find(payload: SimilarityFindInput, request: Request):
    sim_svc = _get_similarity_service(request)
    try:
        return {"patch_id": payload.patch_id, "matches": sim_svc.search_similar(patch_id=payload.patch_id, limit=payload.limit)}
    except ValueError as error:
        raise HTTPException(404, str(error)) from error


@router.get("/analyses/{analysis_id}/compare")
@requires(Role.VIEWER)
def geo_compare(
    analysis_id: str,
    baseline_scene_id: str = Query(...),
    target_scene_id: str = Query(...),
    request: Request = None,
):
    svc = _get_geo_service(request)
    try:
        return svc.compare_pair(analysis_id, baseline_scene_id, target_scene_id)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.get("/analyses/{analysis_id}/layers/{layer_name}")
@requires(Role.VIEWER)
def geo_layer(
    analysis_id: str,
    layer_name: str,
    scene_id: str = Query(...),
    baseline_scene_id: str | None = Query(default=None),
    request: Request = None,
):
    svc = _get_geo_service(request)
    try:
        png = svc.render_layer(analysis_id, scene_id, layer_name, baseline_scene_id=baseline_scene_id)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    return Response(png, media_type="image/png", headers={"Cache-Control": "private, max-age=300"})


@router.get("/analyses/{analysis_id}/reviews")
@requires(Role.VIEWER)
def geo_get_reviews(analysis_id: str, request: Request):
    rev_svc = _get_review_service(request)
    return {"reviews": rev_svc.get_reviews(analysis_id), "history": rev_svc.get_history(analysis_id)}


@router.post("/analyses/{analysis_id}/reviews", status_code=201)
@requires(Role.ANALYST)
def geo_submit_review(analysis_id: str, payload: GeoReviewInput, request: Request):
    svc = _get_geo_service(request)
    svc.get_analysis(analysis_id)
    rev_svc = _get_review_service(request)
    actor = getattr(request.state, "actor", None) or payload.reviewer or "Analyst"
    try:
        return rev_svc.submit_review(
            analysis_id,
            change_class=payload.change_class,
            decision=payload.decision,
            note=payload.note,
            reviewer=actor,
            confidence_score=payload.confidence_score,
        )
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.get("/analyses/{analysis_id}/report")
@requires(Role.VIEWER)
def geo_report(analysis_id: str, scene_id: str | None = Query(default=None), request: Request = None):
    svc = _get_geo_service(request)
    rev_svc = _get_review_service(request)
    record = svc.get_analysis(analysis_id)
    md = rev_svc.generate_markdown_report(record, scene_id=scene_id)
    return Response(
        md,
        media_type="text/markdown",
        headers={"Content-Disposition": f'attachment; filename="vidra-report-{analysis_id[:8]}.md"'},
    )


@router.get("/analyses/{analysis_id}/export")
@requires(Role.VIEWER)
def geo_export(
    analysis_id: str,
    scene_id: str | None = Query(default=None),
    request: Request = None,
):
    svc = _get_geo_service(request)
    fc = svc.export_geojson(analysis_id, scene_id=scene_id)
    return Response(
        json.dumps(fc, indent=2),
        media_type="application/geo+json",
        headers={"Content-Disposition": f'attachment; filename="vidra-aoi-{analysis_id[:8]}.geojson"'},
    )


# --- Phase 1-4: Multi-sensor Local COG Ingest, Multimodal Search, HDBSCAN Clustering, Rocchio Rerank & Provenance Export ---

class LocalIngestInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1, max_length=500)
    site_id: str = Field(min_length=1, max_length=100)
    sensor: str = Field(default="generic-geotiff")
    sidecar_path: str | None = None
    band_map: dict[str, str] | None = None
    quality_mask_uri: str | None = None
    tile_size: int = Field(default=256, ge=32, le=1024)


class TextSearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=500)
    bbox: list[float] | None = None
    sensor: str | None = None
    modality: str | None = "optical"
    start_date: str | None = None
    end_date: str | None = None
    min_usable_fraction: float = Field(default=0.20, ge=0.0, le=1.0)
    limit: int = Field(default=20, ge=1, le=100)


class SimilarTileInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tile_id: str = Field(min_length=1, max_length=128)
    bbox: list[float] | None = None
    sensor: str | None = None
    min_usable_fraction: float = Field(default=0.20, ge=0.0, le=1.0)
    limit: int = Field(default=20, ge=1, le=100)


class DiscoverClustersInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    bbox: list[float] | None = None
    modality: str | None = "optical"
    min_cluster_size: int = Field(default=3, ge=2, le=20)


class ExpandSeedInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    seed_tile_id: str = Field(min_length=1, max_length=128)
    min_similarity: float = Field(default=0.70, ge=0.0, le=1.0)
    limit: int = Field(default=12, ge=1, le=50)


class FeedbackInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    investigation_id: str = Field(min_length=1, max_length=100)
    decision: str = Field(pattern=r"^(confirm|reject|uncertain)$")
    tile_id: str | None = None
    change_id: str | None = None
    query_context: dict[str, Any] | None = None
    note: str = Field(default="", max_length=500)


class RerankInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    investigation_id: str = Field(min_length=1, max_length=100)
    query: str = Field(min_length=1, max_length=500)
    bbox: list[float] | None = None
    modality: str | None = "optical"


class PairChangeAnalyzeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_metadata_path: str = Field(min_length=1, max_length=500)
    target_metadata_path: str = Field(min_length=1, max_length=500)
    bbox: list[float] = Field(min_length=4, max_length=4)


def _get_raster_catalog(request: Request):
    from ...services.raster_catalog import RasterCatalogService
    svc = getattr(request.app.state, "raster_catalog", None)
    if svc is None:
        svc = RasterCatalogService(request.app.state.settings.data_dir / "geo_intelligence.db")
        request.app.state.raster_catalog = svc
    return svc


def _get_vector_store(request: Request):
    from ...services.vector_store import TileVectorStore
    svc = getattr(request.app.state, "tile_vector_store", None)
    if svc is None:
        svc = TileVectorStore(request.app.state.settings.data_dir / "geo_intelligence.db")
        request.app.state.tile_vector_store = svc
    return svc


def _get_embedder(request: Request):
    from ...services.embedding_service import EmbeddingService
    svc = getattr(request.app.state, "embedding_service", None)
    if svc is None:
        svc = EmbeddingService()
        request.app.state.embedding_service = svc
    return svc


def _get_reranker(request: Request):
    from ...services.rerank import FeedbackRerankService
    svc = getattr(request.app.state, "rerank_service", None)
    if svc is None:
        svc = FeedbackRerankService(request.app.state.settings.data_dir / "geo_intelligence.db")
        request.app.state.rerank_service = svc
    return svc


@router.post("/ingest", status_code=201)
@requires(Role.ANALYST)
def geo_ingest_local(payload: LocalIngestInput, request: Request):
    from ...production.ingest import ingest_local_geotiff
    from ...production.outbox import VectorOutboxConsumer

    rcat = _get_raster_catalog(request)
    vstore = _get_vector_store(request)
    embedder = _get_embedder(request)
    tenant = getattr(request.state, "tenant", None) or "local"
    try:
        ingest_res = ingest_local_geotiff(
            rcat,
            payload.path,
            site_id=payload.site_id,
            sensor=payload.sensor,
            sidecar_path=payload.sidecar_path,
            band_map=payload.band_map,
            quality_mask_uri=payload.quality_mask_uri,
            tile_size=payload.tile_size,
            tenant_id=tenant,
        )
        outbox_res = VectorOutboxConsumer(rcat, vstore, embedder, tenant_id=tenant).process_pending()
        return {**ingest_res, "vector_indexing": outbox_res}
    except (FileNotFoundError, ValueError) as error:
        raise HTTPException(422, str(error)) from error


@router.post("/search/text")
@requires(Role.VIEWER)
def geo_search_text(payload: TextSearchInput, request: Request):
    from datetime import datetime
    embedder = _get_embedder(request)
    vstore = _get_vector_store(request)
    tenant = getattr(request.state, "tenant", None) or "local"
    parsed = parse_geo_query(payload.query)
    q_vec = embedder.encode_text(payload.query, domain_ensemble=True)

    start_ts = datetime.fromisoformat((payload.start_date or parsed["start_date"]).replace("Z", "+00:00")).timestamp()
    end_ts = datetime.fromisoformat((payload.end_date or parsed["end_date"]).replace("Z", "+00:00")).timestamp()
    hits = vstore.search(
        q_vec,
        tenant_id=tenant,
        modality=payload.modality,
        sensor=payload.sensor,
        bbox=payload.bbox,
        start_ts=start_ts,
        end_ts=end_ts,
        min_usable_fraction=payload.min_usable_fraction,
        limit=payload.limit,
        include_synthetic=False,
    )
    return {"parsed_query": parsed, "backend": embedder.backend, "hits": hits}


@router.post("/search/similar")
@requires(Role.VIEWER)
def geo_search_similar_tile(payload: SimilarTileInput, request: Request):
    vstore = _get_vector_store(request)
    tenant = getattr(request.state, "tenant", None) or "local"
    item = vstore.get_tile_vector(payload.tile_id, tenant_id=tenant, include_synthetic=False)
    if item is None:
        raise HTTPException(404, f"Tile {payload.tile_id} not found")
    meta, vec = item
    hits = vstore.search(
        vec,
        tenant_id=tenant,
        modality=meta["modality"],
        sensor=payload.sensor,
        bbox=payload.bbox,
        min_usable_fraction=payload.min_usable_fraction,
        limit=payload.limit,
        include_synthetic=False,
    )
    return {"seed_tile_id": payload.tile_id, "hits": [h for h in hits if h["tile_id"] != payload.tile_id]}


@router.post("/discover/clusters")
@requires(Role.VIEWER)
def geo_discover_tile_clusters(payload: DiscoverClustersInput, request: Request):
    from ...services.clustering import cluster_tile_embeddings
    vstore = _get_vector_store(request)
    embedder = _get_embedder(request)
    tenant = getattr(request.state, "tenant", None) or "local"
    items = vstore.fetch_vectors(tenant_id=tenant, modality=payload.modality, bbox=payload.bbox, include_synthetic=False)
    tiles = [m for m, _ in items]
    vecs = [v for _, v in items]
    return cluster_tile_embeddings(tiles, vecs, embedder, min_cluster_size=payload.min_cluster_size)


@router.post("/discover/expand")
@requires(Role.VIEWER)
def geo_discover_expand(payload: ExpandSeedInput, request: Request):
    from ...services.clustering import expand_from_seed
    vstore = _get_vector_store(request)
    tenant = getattr(request.state, "tenant", None) or "local"
    seed = vstore.get_tile_vector(payload.seed_tile_id, tenant_id=tenant, include_synthetic=False)
    if seed is None:
        raise HTTPException(404, f"Seed tile {payload.seed_tile_id} not found")
    seed_meta, _ = seed
    items = vstore.fetch_vectors(tenant_id=tenant, modality=seed_meta["modality"], include_synthetic=False)
    tiles = [m for m, _ in items]
    vecs = [v for _, v in items]
    neighbors = expand_from_seed(payload.seed_tile_id, tiles, vecs, min_similarity=payload.min_similarity, limit=payload.limit)
    return {"seed_tile_id": payload.seed_tile_id, "neighbors": neighbors}


@router.post("/feedback", status_code=201)
@requires(Role.ANALYST)
def geo_submit_feedback(payload: FeedbackInput, request: Request):
    reranker = _get_reranker(request)
    tenant = getattr(request.state, "tenant", None) or "local"
    actor = getattr(request.state, "actor", None) or "Analyst"
    return reranker.record_feedback(
        investigation_id=payload.investigation_id,
        decision=payload.decision,
        actor=actor,
        tile_id=payload.tile_id,
        change_id=payload.change_id,
        query_context=payload.query_context,
        note=payload.note,
        tenant_id=tenant,
    )


@router.post("/search/rerank")
@requires(Role.VIEWER)
def geo_rerank_search(payload: RerankInput, request: Request):
    embedder = _get_embedder(request)
    vstore = _get_vector_store(request)
    reranker = _get_reranker(request)
    tenant = getattr(request.state, "tenant", None) or "local"
    q_vec = embedder.encode_text(payload.query, domain_ensemble=True)
    candidates = vstore.fetch_vectors(tenant_id=tenant, modality=payload.modality, bbox=payload.bbox, include_synthetic=False)
    ranked = reranker.rerank_candidates(q_vec, candidates, payload.investigation_id, vstore, tenant_id=tenant)
    return {"investigation_id": payload.investigation_id, "hits": ranked[:20]}


@router.post("/change/analyze")
@requires(Role.VIEWER)
def geo_change_analyze_pair(payload: PairChangeAnalyzeInput):
    from pathlib import Path
    from ...domain.change_classifier import analyze_scene_pair

    base_path = Path(payload.base_metadata_path)
    tgt_path = Path(payload.target_metadata_path)
    if not base_path.is_file() or not tgt_path.is_file():
        raise HTTPException(404, "Scene metadata.json sidecar not found")
    base_meta = json.loads(base_path.read_text(encoding="utf-8"))
    tgt_meta = json.loads(tgt_path.read_text(encoding="utf-8"))
    return analyze_scene_pair(base_meta, tgt_meta, payload.bbox)


@router.get("/export")
@requires(Role.VIEWER)
def geo_provenance_export(
    analysis_id: str = Query(...),
    format: str = Query(default="geojson", pattern=r"^(geojson|csv|json)$"),
    scene_id: str | None = Query(default=None),
    request: Request = None,
):
    import csv
    import io

    svc = _get_geo_service(request)
    rev_svc = _get_review_service(request)
    embedder = _get_embedder(request)
    record = svc.get_analysis(analysis_id)
    reviews = rev_svc.get_reviews(analysis_id)
    target = next((o for o in record["observations"] if o["scene_id"] == scene_id), None) if scene_id else record["observations"][-1]
    base = next((o for o in record["observations"] if o["scene_id"] == record["baseline_scene_id"]), record["observations"][0])

    manifest = {
        "embedding_model": embedder.model_name,
        "embedding_backend": embedder.backend,
        "quality_thresholds": {"min_usable_fraction": 0.20, "min_cluster_pixels": 4},
        "provider": target.get("provider"),
        "collection": target.get("collection"),
    }

    if format == "geojson":
        fc = svc.export_geojson(analysis_id, scene_id=target["scene_id"])
        fc["metadata"] = {
            "analysis_id": analysis_id,
            "baseline_scene_id": base["scene_id"],
            "target_scene_id": target["scene_id"],
            "processing_manifest": manifest,
            "analyst_review_history": reviews,
        }
        return Response(
            json.dumps(fc, indent=2),
            media_type="application/geo+json",
            headers={"Content-Disposition": f'attachment; filename="vidra-provenance-{analysis_id[:8]}.geojson"'},
        )

    rows = [
        {
            "analysis_id": analysis_id,
            "change_type": rc["change_class"],
            "area_ha": rc["area_ha"],
            "confidence": rc["confidence_score"],
            "earliest_supported_date": rc.get("first_appeared_at") or target["date"],
            "last_clean_unchanged_date": base["date"],
            "target_scene_id": target["scene_id"],
            "baseline_scene_id": base["scene_id"],
            "sensors": target.get("collection", "sentinel-2-l2a"),
        }
        for rc in target.get("ranked_changes", [])
    ]
    if format == "csv":
        buf = io.StringIO()
        fieldnames = list(rows[0].keys()) if rows else ["analysis_id", "change_type", "area_ha", "confidence"]
        writer = csv.DictWriter(buf, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
        return Response(
            buf.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="vidra-provenance-{analysis_id[:8]}.csv"'},
        )

    return {
        "analysis_id": analysis_id,
        "processing_manifest": manifest,
        "analyst_review_history": reviews,
        "detections": rows,
    }
