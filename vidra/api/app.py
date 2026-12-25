import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI

from ..config import Settings
from ..providers.earth_search import EarthSearchProvider
from ..services.worker import IngestionWorker
from ..composition import Store
from ..services.shell.services import AnalystWorkspaces
from ..web.assets import check_assets, router as web_router
from .errors import install_errors
from .routes import access, analyst, analyst_catalog, catalog, events, geo, operations, providers, research
from .security import install_security


def create_app(data_dir=None, watch=True, *, settings=None, provider=None, storage=None, analyzer=None, tenancy=None, query_planner=None, semantic=None, analyst_workspaces=None, analyst_repository_factory=None, catalog_workspaces=None):
    if catalog_workspaces is not None and tenancy is None:
        raise ValueError("Remote catalog selection requires tenant authentication")
    check_assets()
    settings = settings or Settings.from_env(data_dir=data_dir, watch=watch)
    if tenancy is None and not settings.principals and not settings.allow_insecure_local_dev:
        raise ValueError(
            "Authentication is required: configure VIDRA_API_KEYS (or tenancy), "
            "or set VIDRA_ALLOW_INSECURE_DEV=1 on a loopback bind address for local development"
        )
    store = Store(settings=settings, storage=storage, analyzer=analyzer, analyst_repository_factory=analyst_repository_factory)
    worker = IngestionWorker(store.queue, settings, analysis_runs=store.analysis_runs)

    @asynccontextmanager
    async def lifespan(application):
        try:
            if tenancy is not None:
                await asyncio.to_thread(tenancy.start)
            else:
                worker.start()
            yield
        finally:
            if tenancy is not None:
                await asyncio.to_thread(tenancy.close)
            await asyncio.to_thread(worker.stop)

    docs_enabled = settings.expose_docs if settings.expose_docs is not None else (settings.allow_insecure_local_dev or settings.enable_demo_routes)
    application = FastAPI(title="Vidra", version="0.3.0", lifespan=lifespan,
                          docs_url="/docs" if docs_enabled else None,
                          redoc_url="/redoc" if docs_enabled else None,
                          openapi_url="/openapi.json" if docs_enabled else None,
                          description="Modular research platform. Rule confirmation is not calibrated confidence.")
    application.state.analyst_workspaces = analyst_workspaces if analyst_workspaces is not None else AnalystWorkspaces()
    application.state.catalog_workspaces = catalog_workspaces
    application.state.tenancy = tenancy
    application.state.query_planner = query_planner
    application.state.semantic = semantic
    application.state.store = store
    application.state.settings = settings
    application.state.worker = worker
    application.state.provider = provider or EarthSearchProvider()
    install_security(application, settings)
    install_errors(application)
    routers = [analyst_catalog.router, catalog.router, events.router, geo.router, operations.router, providers.router, research.router, access.router, web_router]
    if settings.enable_demo_routes:
        routers.insert(0, analyst.router)
    for router in routers:
        application.include_router(router)
    if settings.principals or tenancy is not None:
        original_openapi = application.openapi

        def authenticated_openapi():
            schema = original_openapi()
            schema.setdefault("components", {}).setdefault("securitySchemes", {})["NamedToken"] = {
                "type": "http", "scheme": "bearer", "description": "Named viewer, analyst, or admin token"}
            for path, methods in schema["paths"].items():
                if path.startswith("/api/") and path != "/api/capabilities":
                    for method, operation in methods.items():
                        if method in {"get", "post", "put", "patch", "delete"}:
                            operation["security"] = [{"NamedToken": []}]
            return schema

        application.openapi = authenticated_openapi
    return application