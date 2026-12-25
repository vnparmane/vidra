import argparse
import json
import os

from ..common import MAX_UPLOAD_BYTES, data_path, relative_path
from .operations import preflight


def main():
    parser = argparse.ArgumentParser(description="Vidra optional production-component tools")
    parser.add_argument("--data", default="data-production")
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("preflight")
    check.add_argument("--strict", action="store_true")
    provision = commands.add_parser("provision")
    provision.add_argument("--tenant", required=True)
    provision.add_argument("--name", required=True)
    provision.add_argument("--ttl-days", type=int, default=30)
    serve = commands.add_parser("serve")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--no-watch", action="store_true")
    serve.add_argument("--catalog-backend", choices=("local", "postgis-s3"), default="local")
    publish = commands.add_parser("publish-catalog")
    publish.add_argument("--tenant", required=True)
    publish.add_argument("--scene-id", required=True)
    for action in ("disable", "enable"):
        command = commands.add_parser(action)
        command.add_argument("--tenant", required=True)
    train = commands.add_parser("train")
    train.add_argument("--input", required=True)
    cog = commands.add_parser("ingest-cog")
    cog.add_argument("--config", required=True)
    geotiff = commands.add_parser("ingest-geotiff")
    geotiff.add_argument("--path", required=True)
    geotiff.add_argument("--sensor", default="generic-geotiff")
    geotiff.add_argument("--site-id", required=True)
    geotiff.add_argument("--sidecar")
    stage = commands.add_parser("stage-stac")
    stage.add_argument("--bbox", required=True, help="west,south,east,north")
    stage.add_argument("--start", required=True)
    stage.add_argument("--end", required=True)
    stage.add_argument("--collections", default="sentinel-2-c1-l2a,sentinel-1-grd,landsat-c2-l2")
    stage.add_argument("--out", default="staging")
    stage.add_argument("--metadata-only", action="store_true")
    corpus = commands.add_parser("stage-corpus")
    corpus.add_argument("--out", default="data/eval/imagery")
    corpus.add_argument("--metadata-only", action="store_true")
    corpus.add_argument("--limit", type=int, default=2)
    webhook = commands.add_parser("deliver-once")
    webhook.add_argument("--tenant", required=True)
    webhook.add_argument("--endpoint", required=True)
    backfill = commands.add_parser("backfill")
    backfill.add_argument("--config", required=True)
    backfill.add_argument("--tenant", required=True)
    backfill.add_argument("--max-pages", type=int, default=10)
    backfill.add_argument("--until")
    worker = commands.add_parser("worker-once")
    worker.add_argument("--tenant", required=True)
    commands.add_parser("migrate-postgis")
    for action in ("analysis-once", "analysis-reproduce"):
        analysis = commands.add_parser(action)
        analysis.add_argument("--backend", choices=("local", "postgis-s3"), default="local")
        analysis.add_argument("--tenant")
        if action == "analysis-reproduce":
            analysis.add_argument("--run-id", required=True)
    for action in ("outbox-once", "outbox-status", "outbox-retry"):
        command = commands.add_parser(action)
        command.add_argument("--tenant", required=True)
        if action == "outbox-retry":
            command.add_argument("--record-id", required=True)
    arguments = parser.parse_args()
    try:
        root = data_path(arguments.data)
        if arguments.command == "preflight":
            result = preflight()
            print(json.dumps(result, indent=2))
            if arguments.strict and not result["optional_drivers_ready"]:
                parser.exit(2)
            return
        if arguments.command == "ingest-geotiff":
            from ..services.raster_catalog import RasterCatalogService
            from .ingest import ingest_local_geotiff
            rcat = RasterCatalogService(root / "geo_intelligence.db")
            p = relative_path(arguments.path)
            files = sorted(p.glob("*.tif")) if p.is_dir() else [p]
            result = [
                ingest_local_geotiff(rcat, f, site_id=arguments.site_id, sensor=arguments.sensor, sidecar_path=arguments.sidecar)
                for f in files
            ]
            print(json.dumps(result, indent=2))
            return
        if arguments.command == "stage-corpus":
            from pathlib import Path
            from ..providers.earth_search import EarthSearchProvider
            from ..providers.planetary_computer import PlanetaryComputerProvider

            out_dir = Path(arguments.out)
            es = EarthSearchProvider()
            pc = PlanetaryComputerProvider()
            corpus_spec = [
                ("jewar_construction", [77.56, 28.09, 77.66, 28.18], 4, 2, 1, 20.0),
                ("kaveri_water", [76.50, 12.38, 76.60, 12.48], 3, 2, 0, 20.0),
                ("punjab_seasonal_control", [75.78, 30.86, 75.86, 30.94], 3, 0, 0, 20.0),
                ("konkan_cloudy_control", [73.30, 17.50, 73.38, 17.58], 2, 0, 0, 95.0),
                ("jaipur_stable_terrain", [75.78, 26.88, 75.86, 26.96], 2, 0, 0, 15.0),
            ]
            staged_all = {}
            for name, bbox, s2_n, s1_n, ls_n, max_cld in corpus_spec:
                aoi_dir = out_dir / name
                s2 = es.stage_scenes(
                    bbox, "2022-01-01T00:00:00Z", "2026-06-01T00:00:00Z", aoi_dir,
                    collections=("sentinel-2-c1-l2a",), max_cloud=max_cld, limit_per_collection=s2_n,
                    download_assets=not arguments.metadata_only,
                )
                s1 = []
                if s1_n > 0:
                    s1 = pc.stage_scenes(
                        bbox, "2023-01-01T00:00:00Z", "2026-06-01T00:00:00Z", aoi_dir,
                        collections=("sentinel-1-rtc",), limit_per_collection=s1_n,
                        download_assets=not arguments.metadata_only,
                    )
                ls = []
                if ls_n > 0:
                    ls = pc.stage_scenes(
                        bbox, "2022-01-01T00:00:00Z", "2025-12-31T00:00:00Z", aoi_dir,
                        collections=("landsat-c2-l2",), max_cloud=20.0, limit_per_collection=ls_n,
                        download_assets=not arguments.metadata_only,
                    )
                staged_all[name] = {"sentinel-2-c1-l2a": len(s2), "sentinel-1-rtc": len(s1), "landsat-c2-l2": len(ls)}
            print(json.dumps(staged_all, indent=2))
            return
        if arguments.command == "stage-stac":
            from ..providers.earth_search import EarthSearchProvider
            bbox = [float(v) for v in arguments.bbox.split(",")]
            cols = tuple(c.strip() for c in arguments.collections.split(",") if c.strip())
            result = EarthSearchProvider().stage_scenes(
                bbox,
                arguments.start,
                arguments.end,
                root / arguments.out,
                collections=cols,
                download_assets=not arguments.metadata_only,
            )
            print(json.dumps(result, indent=2))
            return
        if arguments.command in {"analysis-once", "analysis-reproduce"}:
            if arguments.backend == "local":
                from ..composition import Store
                if arguments.tenant or not (root / "catalog.sqlite3").is_file():
                    raise ValueError("Local analysis requires --data pointing to an existing tenant catalog, without --tenant")
                service = Store(root).analysis_runs
            else:
                from .catalog_runtime import PostgisCatalogWorkspaces
                from .postgis import PostgisCatalog
                if not arguments.tenant:
                    raise ValueError("Remote analysis requires --tenant")
                provider = PostgisCatalogWorkspaces(PostgisCatalog(os.environ.get("VIDRA_POSTGRES_DSN")),
                                                    os.environ.get("VIDRA_S3_BUCKET", ""))
                service = provider.get(arguments.tenant).analysis
            result = service.once() if arguments.command == "analysis-once" else service.reproduce(arguments.run_id)
        elif arguments.command.startswith("outbox-"):
            from .analyst_catalog import PostgisAnalystRepository
            from .outbox import CatalogOutbox
            from .postgis import PostgisCatalog
            outbox = CatalogOutbox(PostgisAnalystRepository(PostgisCatalog(os.environ.get("VIDRA_POSTGRES_DSN")), arguments.tenant))
            result = outbox.once() if arguments.command == "outbox-once" else (
                outbox.retry(arguments.record_id) if arguments.command == "outbox-retry" else outbox.status())
        elif arguments.command in {"provision", "enable", "disable"}:
            from .tenancy import IdentityRegistry
            registry = IdentityRegistry(root / "control")
            if arguments.command == "provision":
                result = registry.provision(arguments.tenant, arguments.name, ttl_days=arguments.ttl_days)
            else:
                registry.set_enabled(arguments.tenant, arguments.command == "enable")
                result = {"tenant": arguments.tenant, "enabled": arguments.command == "enable"}
        elif arguments.command in {"backfill", "worker-once", "migrate-postgis"}:
            from .postgis import PostgisCatalog, PostgresTaskQueue
            catalog = PostgisCatalog(os.environ.get("VIDRA_POSTGRES_DSN"))
            if arguments.command == "migrate-postgis":
                catalog.migrate()
                result = {"schema_applied": True, "operational_acceptance": False}
            elif arguments.command == "worker-once":
                from .operations import DistributedWorker
                handlers = {"catalog-scene": lambda document: catalog.put_scene(arguments.tenant, document),
                            "catalog-tile": lambda document: catalog.put_tile(arguments.tenant, document)}
                result = DistributedWorker(PostgresTaskQueue(catalog), arguments.tenant, handlers).once()
            else:
                from datetime import datetime
                from .stac import StacBackfill
                from .pipeline import normalize_stac
                from .contracts import identifier
                identifier(arguments.tenant)
                path = relative_path(arguments.config)
                if path.stat().st_size > 1024 * 1024:
                    raise ValueError("Backfill configuration exceeds budget")
                config = json.loads(path.read_text(encoding="utf-8"))
                backfill = StacBackfill(root / "subscriptions" / arguments.tenant, config["endpoint"], allowed_collections=(config["collection"],))
                backfill.create(config["subscription_id"], config["query"], config["collection"])
                queue = PostgresTaskQueue(catalog)
                def consume(item):
                    record = normalize_stac(item, config["metadata_defaults"])
                    queue.enqueue(arguments.tenant, {"kind": "catalog-scene", "document": record.model_dump(mode="json")})
                result = backfill.run(config["subscription_id"], consume, max_pages=arguments.max_pages,
                                      until=datetime.fromisoformat(arguments.until) if arguments.until else None)
        elif arguments.command == "publish-catalog":
            from ..composition import Store
            from .analyst_catalog import PostgisAnalystRepository
            from .catalog_runtime import publish_prepared_scene
            from .object_store import S3ObjectStore
            from .postgis import PostgisCatalog
            if not (root / "catalog.sqlite3").is_file():
                raise ValueError("--data must identify an existing source catalog")
            repository = PostgisAnalystRepository(PostgisCatalog(os.environ.get("VIDRA_POSTGRES_DSN")), arguments.tenant)
            objects = S3ObjectStore(os.environ.get("VIDRA_S3_BUCKET", ""), arguments.tenant, max_bytes=MAX_UPLOAD_BYTES)
            result = publish_prepared_scene(Store(root), arguments.scene_id, repository, objects)
        elif arguments.command == "serve":
            import uvicorn
            from ..api.app import create_app
            from .tenancy import TenantManager
            if not 1 <= arguments.port <= 65535:
                raise ValueError("Invalid port")
            manager = TenantManager(root, watch=not arguments.no_watch)
            catalog_workspaces = None
            if arguments.catalog_backend == "postgis-s3":
                from .catalog_runtime import PostgisCatalogWorkspaces
                from .postgis import PostgisCatalog
                catalog_workspaces = PostgisCatalogWorkspaces(PostgisCatalog(os.environ.get("VIDRA_POSTGRES_DSN")),
                                                             os.environ.get("VIDRA_S3_BUCKET", ""))
            semantic = None
            qdrant_url = os.environ.get("VIDRA_QDRANT_URL", "").strip()
            embed_url = os.environ.get("VIDRA_EMBEDDING_URL", "").strip()
            if qdrant_url and embed_url and (catalog_workspaces is not None or os.environ.get("VIDRA_POSTGRES_DSN")):
                from .postgis import PostgisCatalog
                from .retrieval import EmbeddingSpace, JsonService, QdrantIndex, RemoteEmbedder, SemanticSearch
                space = EmbeddingSpace(
                    os.environ.get("VIDRA_EMBEDDING_MODEL", "clip-vit-b32"),
                    os.environ.get("VIDRA_EMBEDDING_REVISION", "v1"),
                    int(os.environ.get("VIDRA_EMBEDDING_DIM", "512")),
                    os.environ.get("VIDRA_EMBEDDING_PREPROCESSING", "center-crop-224"),
                )
                embedder = RemoteEmbedder(
                    JsonService(embed_url, token=os.environ.get("VIDRA_EMBEDDING_API_KEY") or None),
                    space,
                )
                index = QdrantIndex(
                    JsonService(qdrant_url, token=os.environ.get("VIDRA_QDRANT_API_KEY") or None),
                    os.environ.get("VIDRA_QDRANT_COLLECTION", "tiles"),
                    space,
                )
                catalog = catalog_workspaces.catalog if catalog_workspaces is not None else PostgisCatalog(os.environ.get("VIDRA_POSTGRES_DSN"))
                semantic = SemanticSearch(catalog, embedder, index)
            application = create_app(data_dir=str(root / "system"), watch=False, tenancy=manager,
                                     catalog_workspaces=catalog_workspaces, semantic=semantic)
            uvicorn.run(
                application,
                host=os.environ.get("VIDRA_HOST", "127.0.0.1"),
                port=arguments.port,
                proxy_headers=True,
                forwarded_allow_ips=os.environ.get("VIDRA_FORWARDED_ALLOW_IPS", "127.0.0.1"),
            )
            return
        elif arguments.command == "train":
            from .learning import ModelRegistry, train_model
            path = relative_path(arguments.input)
            if path.stat().st_size > 4 * 1024 * 1024:
                raise ValueError("Training input exceeds budget")
            result = train_model(json.loads(path.read_text(encoding="utf-8")))
            ModelRegistry(root).save(result)
        elif arguments.command == "ingest-cog":
            from .gis import CogPreprocessor
            from .pipeline import ingest_cog
            from ..composition import Store
            path = relative_path(arguments.config)
            if path.stat().st_size > 1024 * 1024:
                raise ValueError("Preprocessing configuration exceeds budget")
            config = json.loads(path.read_text(encoding="utf-8"))
            result = ingest_cog(Store(root), config, preprocessor=CogPreprocessor())
        else:
            from ..composition import Store
            from .contracts import identifier
            from .delivery import WebhookOutbox
            tenant = identifier(arguments.tenant)
            tenant_root = root / "tenants" / tenant
            if not tenant_root.is_dir():
                raise ValueError("Tenant catalog does not exist")
            store = Store(tenant_root)
            outbox = WebhookOutbox(tenant_root, tenant, arguments.endpoint, os.environ.get("VIDRA_WEBHOOK_SECRET", ""))
            outbox.sync(store)
            result = outbox.deliver_one()
        print(json.dumps(result, indent=2))
        if arguments.command == "analysis-reproduce" and not result["matches"]:
            parser.exit(2)
    except (ValueError, RuntimeError, OSError, KeyError) as error:
        parser.exit(1, f"Error: {error}\n")


if __name__ == "__main__":
    main()