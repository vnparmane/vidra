# Architecture Document — Earthwatch (vidra)

**Version:** 0.3.0  
**Date:** 2026-09-22  
**Status:** Complete reference of all modules, call chains, data flows, and dependencies.

---

## Table of Contents

1. [Project Overview](#1-project-overview)
2. [Tech Stack](#2-tech-stack)
3. [Directory Structure](#3-directory-structure)
4. [Architecture Principles](#4-architecture-principles)
5. [High-Level Architecture](#5-high-level-architecture)
6. [Layered Architecture](#6-layered-architecture)
7. [Composition Root & Dependency Wiring](#7-composition-root--dependency-wiring)
8. [Application Entry Points](#8-application-entry-points)
9. [API Layer — Routes, Security, Errors](#9-api-layer--routes-security-errors)
10. [API Route Inventory](#10-api-route-inventory)
11. [Domain Layer](#11-domain-layer)
12. [Service Layer](#12-service-layer)
13. [Repository Layer](#13-repository-layer)
14. [Storage Layer](#14-storage-layer)
15. [Production Components](#15-production-components)
16. [Shell (Test/Fixture) Services](#16-shell-testfixture-services)
17. [Data Flows — Complete Call Chains](#17-data-flows--complete-call-chains)
18. [Frontend Architecture](#18-frontend-architecture)
19. [Data Model Summary](#19-data-model-summary)
20. [Deployment Topology](#20-deployment-topology)
21. [Testing Strategy](#21-testing-strategy)
22. [Developer Onboarding](#22-developer-onboarding)
23. [Key Design Decisions (ADR Summary)](#23-key-design-decisions-adr-summary)

---

## 1. Project Overview

**Earthwatch** (project name: `vidra`) is a modular, evidence-first Earth-observation investigation platform. It ingests preprocessed multispectral grids, tracks change evidence through time, inspects revisioned events, records reviewer decisions, and follows durable ingestion jobs and event alerts.

The project consists of two main sub-projects:

| Sub-project | Role | Technology |
|---|---|---|
| `earthwatch/` | Backend API + local-first data | Python 3.12, FastAPI, SQLite, NumPy, SQLAlchemy |
| `earthwatch-web/` | Frontend dashboard | Next.js 16, React 19, TypeScript, Tailwind CSS v4 |

Optional production components (PostGIS, S3/MinIO, Qdrant, learning models) live under `earthwatch/production/` and are opt-in.

### Key Constraints

- **Local-first:** All core workflows run with SQLite + local raster storage. No external services required.
- **Rule-based detection:** Uses the deterministic `spectral-persistence-v1` policy (NDVI/NDBI/NDWI indices). No learned models in the local version.
- **Domain isolation:** Domain layer cannot import HTTP clients, repositories, or storage modules (enforced by tests).
- **Role-based access:** Every API route is guarded by `@requires(Role)` — fail-closed authorization.
- **Pydantic strictness:** All domain models use `StrictModel` (extra="forbid", no NaN/Inf, trimmed strings).

---

## 2. Tech Stack

### Backend (`earthwatch/`)

| Category | Technology | Purpose |
|---|---|---|
| Framework | FastAPI 0.141 | ASGI web framework, OpenAPI auto-generation |
| Server | Uvicorn 0.53 | ASGI server (single worker, localhost only) |
| Database | SQLite via SQLAlchemy 2.0 | Metadata store (schema v5) |
| ORM | SQLAlchemy 2.0 raw SQL | Repository implementations |
| Numerics | NumPy 2.5, SciPy 1.18 | Raster array processing |
| Geospatial | Shapely 2.0, GeoAlchemy2 0.15 | Geometry (optional PostGIS) |
| Image I/O | Pillow 12.3, Rasterio 1.4 | Image processing, GeoTIFF (optional) |
| Cloud Storage | Boto3 1.35 | S3/MinIO client (optional) |
| HTTP Client | httpx 0.28 | Provider API calls |
| Validation | Pydantic (StrictModel) | Input/output schemas |
| CLI | argparse | `python -m earthwatch` entry point |

### Frontend (`earthwatch-web/`)

| Category | Technology | Purpose |
|---|---|---|
| Framework | Next.js 16.3.5 | App Router, SSR |
| UI Library | React 19.2 | Component model |
| Language | TypeScript 5 | Type safety |
| Styling | Tailwind CSS 4 | Utility-first CSS |
| CSS Framework | Geist + JetBrains Mono + Material Symbols | Typography and icons |
| Auth | Client-side Bearer token (sessionStorage) | Stateless API auth |

---

## 3. Directory Structure

```
vidra/
├── main.py                          # App entry: exports create_app (side-effect-free)
├── pyproject.toml                   # Python dependencies
├── pytest.ini                       # Test configuration
├── README.md                        # Project overview and usage
├── .gitignore
├── data/                            # Runtime data (gitignored): SQLite, rasters, inbox
├── .test-data/                      # Test fixture directory
├── examples/                        # Example data and scripts
├── deploy/                          # Deployment configs (Docker Compose, S3 lifecycle)
├── docs/
│   ├── adr/                         # Architecture Decision Records (0001–0007)
│   └── ARCHITECTURE.md              # This document
├── earthwatch/                      # Backend application
│   ├── __main__.py                  # CLI: python -m earthwatch
│   ├── main.py                      # Factory: create_app()
│   ├── config.py                    # Settings, Principal (named principals/tokens)
│   ├── common.py                    # Utilities: fingerprint, relative_path, file_digest
│   ├── composition.py               # Composition root: ApplicationServices/Store
│   ├── demo.py                      # Synthetic demo data generator (3 sites × 6 sequences)
│   ├── providers/                   # Catalog provider contract + Earth Search adapter
│   │   ├── base.py                  # CatalogProvider (Protocol)
│   │   ├── earth_search.py          # EarthSearchProvider (metadata-only STAC adapter)
│   │   └── __init__.py
│   ├── api/                         # HTTP layer
│   │   ├── app.py                   # FastAPI factory + lifespan + router registration
│   │   ├── dependencies.py          # FastAPI deps: get_store, get_provider
│   │   ├── errors.py                # Exception handlers
│   │   ├── policy.py                # Role enum, @requires decorator
│   │   ├── security.py              # CORS, TrustedHost, auth middleware
│   │   └── routes/                  # 9 route modules
│   │       ├── access.py            # Tenant key management (admin)
│   │       ├── analyst.py           # Synthetic analyst shell (viewer)
│   │       ├── analyst_catalog.py   # Persistent catalog investigations (viewer)
│   │       ├── catalog.py           # Sites, scenes, observations, candidates, timeline (viewer)
│   │       ├── events.py            # Event search/filter/history (viewer)
│   │       ├── observations.py      # Direct PostGIS+S3 read (viewer)
│   │       ├── operations.py        # Capabilities, health (viewer)
│   │       ├── providers.py         # Discovery via provider (viewer)
│   │       └── research.py          # Experimental ML/training (admin)
│   ├── services/                    # Business logic orchestration
│   │   ├── analysis.py              # SpectralPersistenceEngine
│   │   ├── events.py                # EventService (review, reconcile, activity)
│   │   ├── imagery.py               # ImageryService (false color, preview)
│   │   ├── ingestion.py             # IngestionService (main ingest + reanalyze)
│   │   ├── knowledge.py             # Evidence graph builder
│   │   ├── queue.py                 # QueueService (enqueue, stage, process)
│   │   ├── search.py                # Query parser
│   │   ├── timeline.py              # Temporal selection
│   │   ├── worker.py                # IngestionWorker (background thread)
│   │   ├── evaluation.py            # Binary label evaluation metrics
│   │   ├── analyst/                 # Analyst processing (provenance-pinned)
│   │   │   ├── processing.py        # processor_manifest(), process_snapshot()
│   │   │   └── __init__.py
│   │   ├── catalog/                 # Catalog service contracts and analysis runs
│   │   │   ├── catalog.py           # CatalogAnalystService
│   │   │   ├── analysis_runs.py     # AnalysisRunService
│   │   │   ├── catalog_contracts.py # All Pydantic contracts (search, investigations, refresh)
│   │   │   └── __init__.py
│   │   └── shell/                   # Synthetic shell services (offline demo)
│   │       ├── services.py          # SearchService
│   │       ├── repository.py        # MockInvestigationRepository
│   │       ├── fixtures.py          # Fixture data (4 areas)
│   │       ├── contracts.py         # Shell Pydantic contracts
│   │       └── imagery.py           # render_fixture
│   ├── storage/                     # Raster storage & maintenance
│   │   ├── local.py                 # LocalRasterStorage (NPZ zip files)
│   │   ├── grid_codec.py            # Grid decode validation
│   │   ├── analysis_artifacts.py    # AnalysisArtifacts, decode_masks
│   │   └── maintenance.py           # MaintenanceService (reconcile, backup, restore)
│   ├── production/                  # Optional production components
│   │   ├── contracts.py             # Production Pydantic contracts
│   │   ├── database.py              # Production database setup
│   │   ├── ingest.py                # STAC→MinIO→PostGIS pipeline
│   │   ├── catalog_runtime.py       # Runtime catalog service
│   │   ├── analyst_catalog.py       # PostgisAnalystRepository
│   │   ├── datasets.py              # Dataset management
│   │   ├── delivery.py              # WebhookOutbox
│   │   ├── gis.py                   # GIS operations
│   │   ├── learning.py              # Logistic regression training
│   │   ├── object_store.py          # S3ObjectStore
│   │   ├── operations.py            # ResourceBudget, DistributedWorker
│   │   ├── outbox.py                # CatalogOutbox
│   │   ├── pipeline.py              # Production pipeline
│   │   ├── postgis.py               # PostgisCatalog, SCHEMA_FILES
│   │   ├── retrieval.py             # JsonService, QueryPlanner
│   │   ├── stac.py                  # StacBackfill
│   │   ├── tenancy.py               # IdentityRegistry, TenantManager
│   │   ├── verification.py          # Seasonal anomaly detection
│   │   ├── __main__.py              # Production CLI (20+ subcommands)
│   │   └── schemas/*.sql            # 3 production schema files
│   ├── web/                         # Static asset serving
│   │   ├── assets.py                # Asset router + MIME type mapping
│   │   ├── assets/                  # Dashboard JS/CSS (8 files, .txt suffix)
│   │   ├── analyst/                 # Analyst shell assets (6 files)
│   │   └── catalog/                 # Catalog page assets (3 files)
│   └── models.py / analysis.py / store.py  # Compatibility re-exports
└── earthwatch-web/                  # Frontend application
    ├── package.json                 # Next.js 16, React 19, Tailwind 4
    ├── tsconfig.json
    ├── next.config.ts
    ├── tailwind.config.ts / postcss.config.mjs
    ├── eslint.config.mjs
    ├── public/                      # Static public assets
    └── src/
        ├── app/                     # Next.js App Router pages
        │   ├── page.tsx             # / → redirect to /search
        │   ├── layout.tsx           # Root layout: AuthProvider, Header, Sidebar
        │   ├── search/              # Global search page
        │   ├── catalog/             # Persistent catalog page
        │   ├── investigation/[id]/  # Investigation detail page
        │   ├── review/              # Review page
        │   ├── jobs/                # Queue/operations page
        │   ├── lineage/             # Lineage/flow page
        │   └── globals.css
        ├── components/
        │   ├── layout/Header.tsx, Sidebar.tsx
        │   ├── map/                 # Map components (stubs)
        │   ├── ui/                  # UI primitives (stubs)
        │   └── viewer/              # SwipeSlider, DualPane (imagery viewer)
        ├── lib/
        │   ├── api.ts               # fetchEarthWatch() — API client
        │   ├── AuthContext.tsx      # Bearer token auth context (sessionStorage)
        │   ├── hooks.ts             # useEarthWatchData, useProtectedImage
        │   └── utils.ts             # Utilities
        └── types/
            ├── auth.ts              # Auth types
            ├── catalog.ts           # Catalog API types
            └── investigation.ts     # Investigation types
```

---

## 4. Architecture Principles

### 4.1 Domain Isolation
The `earthwatch/domain/` package is the **innermost layer**. It has zero dependencies on external frameworks, databases, HTTP clients, or storage. It contains only:
- Pydantic schemas (`StrictModel`)
- Spectral index calculations
- Geometric operations
- Detection algorithms
- Policy definitions
- Error types

**Enforced by:** `tests/test_modularity.py` — checks that no domain module imports from `http`, `sqlalchemy`, `repositories`, `storage`, `services`, or `api` packages.

### 4.2 Explicit Dependency Injection
All services receive their collaborators through constructors. Nothing is created implicitly. The composition root (`composition.py`) is the **only** place that constructs and wires the full object graph.

### 4.3 Fail-Closed Authorization
Every API route handler is decorated with `@requires(Role)`. If a route handler lacks this decorator, the authorization middleware assigns `Role.DENY`, blocking access entirely. This ensures no endpoint is accidentally exposed.

### 4.4 Local-First with Opt-In Production
All core functionality works with SQLite + local file storage. Production features (PostGIS, S3, Qdrant, learning models) are in `earthwatch/production/` and require explicit opt-in via configuration.

### 4.5 Immutability and Revision Pinning
- Scene documents are immutable once ingested (content-addressed by digest).
- Investigations and reviews are pinned to specific analysis snapshots.
- History preserves all prior revisions; old snapshots remain retrievable.

### 4.6 Durable Queue
Ingestion jobs go through a durable queue with lease-based processing, retry with backoff, expired lease recovery, and manual retry capability. At-least-once delivery is guaranteed.

---

## 5. High-Level Architecture

```
┌─────────────────────────────────────────────────────────────────┐
│                     Client (Browser / API)                       │
└───────────────────────────┬─────────────────────────────────────┘
                            │ HTTP (REST/JSON)
┌───────────────────────────▼─────────────────────────────────────┐
│                    FastAPI Application Layer                     │
│  ┌──────────┐ ┌──────────┐ ┌──────────┐ ┌────────────────────┐  │
│  │  /api/   │ │  /api/   │ │  /api/   │ │  /api/             │  │
│  │ catalog  │ │ events   │ │ analyst  │ │ research/access    │  │
│  │  routes  │ │  routes  │ │  routes  │ │  routes            │  │
│  └────┬─────┘ └────┬─────┘ └────┬─────┘ └────────┬───────────┘  │
│       │             │            │                │              │
│  ┌────▼─────────────▼────────────▼────────────────▼───────────┐  │
│  │              API Middleware Layer                          │  │
│  │  Security (CORS, TrustedHost, Auth) → Policy (@requires)  │  │
│  │  Error Handlers → Dependencies (get_store, get_provider)   │  │
│  └────────────────────────┬──────────────────────────────────┘  │
└───────────────────────────┼─────────────────────────────────────┘
                            │ Constructor injection
┌───────────────────────────▼─────────────────────────────────────┐
│              ApplicationServices (Composition Root)              │
│                                                                 │
│  ┌─────────────┐  ┌──────────────┐  ┌────────────────────────┐  │
│  │  Services    │  │  Repositories│  │  Storage               │  │
│  │             │  │              │  │                        │  │
│  │ Ingestion   │  │ Catalog      │  │ LocalRasterStorage     │  │
│  │ Event       │  │ Event        │  │  (NPZ zip + SHA-256)   │  │
│  │ Queue       │  │ AnalysisRun  │  │                        │  │
│  │ Imagery     │  │ Queue        │  └────────┬───────────────┘  │
│  │ Analysis    │  │ Database     │           │                  │
│  │ Search      │  │              │    SQLite │                  │
│  │ Worker      │  │              │  (schema v5)│                 │
│  │ Evaluation  │  │              │           │                  │
│  └──────┬──────┘  └──────┬───────┘           │                  │
│         │                │                   │                  │
└─────────┼────────────────┼───────────────────┼──────────────────┘
          │                │                   │
┌─────────▼────────────────▼───────────────────▼──────────────────┐
│                  Domain Layer (Pure Logic)                       │
│  Models → Policy → Spectral → Geometry → Detection → Pipeline  │
│  Series → Investigations → Evidence Refresh → Errors           │
└─────────────────────────────────────────────────────────────────┘
```

---

## 6. Layered Architecture

### Layer Dependency Rules (Innermost → Outermost)

```
Domain (zero deps)
  ↓
Services (depend on domain + repositories + storage)
  ↓
Repositories (depend on domain + storage/DB)
  ↓
Storage (depend on domain only)
  ↓
API (depend on everything above)
```

**Forbidden imports from domain layer:**
- HTTP clients (`httpx`, `requests`, `boto3` — in domain context)
- Database/ORM (`sqlalchemy`, `psycopg`)
- Repository or service modules
- Storage modules

### Layer Details

| Layer | Package | Dependencies | Responsibility |
|---|---|---|---|
| **Domain** | `earthwatch/domain/` | None (stdlib + pydantic) | Schemas, policy, spectral math, geometry, detection, errors |
| **Storage** | `earthwatch/storage/` | Domain | Raster I/O (NPZ), checksums, maintenance (backup/restore/reconcile) |
| **Repositories** | `earthwatch/repositories/` | Domain, Storage, DB | CRUD for catalog, events, queue, analysis runs |
| **Services** | `earthwatch/services/` | Domain, Repositories, Storage | Business logic orchestration: ingest, events, queue, imagery, analysis, search |
| **API** | `earthwatch/api/` | All above | HTTP routing, auth, error handling, serialization |
| **Production** | `earthwatch/production/` | Domain, Repositories, Storage | PostGIS, S3, learning, tenancy, STAC (opt-in) |
| **Shell** | `earthwatch/services/shell/` | Domain | Synthetic data for offline testing/demo |
| **Frontend** | `earthwatch-web/src/` | Next.js, React | UI, API client, auth context |

---

## 7. Composition Root & Dependency Wiring

**File:** `earthwatch/composition.py`

`ApplicationServices` (aliased as `Store`) is the **sole composition root**. It constructs and wires every component. All other modules receive dependencies through constructors or FastAPI dependencies.

### Wiring Order (Constructor Chain)

```python
# 1. Settings
settings = Settings(data_dir=root)

# 2. Database (SQLite)
database = Database(settings.data_dir)

# 3. Storage
storage = LocalRasterStorage(database.root)

# 4. Repositories
catalog = CatalogRepository(database, storage)
event_repository = EventRepository(database, catalog)
queue_repository = QueueRepository(database, settings)
analyst_repository = AnalystCatalogRepository(database, catalog)
analysis_run_repository = AnalysisRunRepository(analyst_repository)

# 5. Domain analyzer (default: SpectralPersistenceEngine)
analyzer = SpectralPersistenceEngine()

# 6. Services (in dependency order)
event_service = EventService(database, event_repository)
ingestion = IngestionService(database, catalog, storage, analyzer, event_service)
imagery = ImageryService(database, catalog)
analysis_runs = AnalysisRunService(analysis_run_repository, storage, AnalysisArtifacts(root))
analyst_catalog = CatalogAnalystService(analyst_repository, imagery, analysis=analysis_runs)
queue = QueueService(queue_repository, ingestion, catalog, settings)
maintenance = MaintenanceService(database, storage)
```

### Key Factories

| Factory | File | Purpose |
|---|---|---|
| `create_app(data_dir, watch, ...)` | `earthwatch/main.py` → `earthwatch/api/app.py` | Creates FastAPI app; accepts injected dependencies for testing |
| `Store(settings, storage, analyzer, ...)` | `earthwatch/composition.py` | Creates ApplicationServices |
| `Settings.from_env(data_dir, watch)` | `earthwatch/config.py` | Reads env vars into validated config |

---

## 8. Application Entry Points

### Primary: `python -m earthwatch`
**File:** `earthwatch/__main__.py`

| Flag | Description |
|---|---|
| (default) | Starts Uvicorn server on `127.0.0.1:8000` |
| `--port N` | Change port (1–65535) |
| `--data DIR` | Data directory (default: `data` or `EARTHWATCH_DATA`) |
| `--demo` | Seed 18 synthetic observations (idempotent) |
| `--no-watch` | Disable background queue worker |
| `--check` | Verify required assets exist (no catalog creation) |
| `--integrity` | Read-only catalog/raster reconciliation |
| `--backup DIR` | Write consistent backup to new directory |
| `--restore DIR` | Restore trusted backup into new data dir |
| `--process-once` | Stage inbox + process one queue batch, then exit |
| `--reanalyze SITE_ID` | Recompute one site and record changed events |

### Alternative: Uvicorn directly
```bash
python -m uvicorn earthwatch.main:create_app --factory
```

### Analyst Shell Mode
```bash
python -m earthwatch --data data-shell --no-watch
# Opens /analyst endpoint
```

### Production Mode
```bash
python -m earthwatch.production preflight
python -m earthwatch.production --data data-production provision --tenant research --name Owner
python -m earthwatch.production --data data-production serve
```

---

## 9. API Layer — Routes, Security, Errors

### 9.1 App Factory (`earthwatch/api/app.py`)

`create_app()` is a FastAPI factory with:
- **Lifespan:** Starts background `IngestionWorker` (or `Tenancy` if provided) on startup; stops on shutdown
- **State:** Stores `store`, `settings`, `worker`, `provider`, `analyst_workspaces`, `catalog_workspaces`, `tenancy`, `query_planner`, `semantic`
- **Security:** `install_security()` — CORS, TrustedHost middleware, auth via `Principal`
- **Errors:** `install_errors()` — Global exception handlers
- **Routers:** All 9 API routers + web asset router
- **OpenAPI:** Auto-injects `NamedToken` Bearer security scheme when principals or tenancy are configured

### 9.2 Security (`earthwatch/api/security.py`)

| Component | Purpose |
|---|---|
| CORS middleware | Cross-origin request handling |
| TrustedHost | Validates Host header |
| Local safety middleware | Blocks external access in local mode |
| Auth middleware | Resolves `Principal` from `Authorization: Bearer <token>` |
| `EARTHWATCH_API_KEYS` env var | JSON list of `{name, role, token}` for named principals |

When no API keys are configured, all routes are unauthenticated (localhost research mode).

### 9.3 Authorization Policy (`earthwatch/api/policy.py`)

```python
class Role(Enum):
    DENY = "deny"
    VIEWER = "viewer"
    ANALYST = "analyst"
    ADMIN = "admin"
```

The `@requires(Role)` decorator:
1. Resolves the caller's role from the `Principal` (derived from bearer token or defaults)
2. Compares against the required role using a hierarchy: `ADMIN > ANALYST > VIEWER > DENY`
3. Returns 403 if insufficient
4. **Undecorated routes automatically get `@requires(Role.DENY)`** (fail-closed)

### 9.4 Error Handling (`earthwatch/api/errors.py`)

Global exception handlers for:
- `FastAPI HTTPException` → standard JSON error
- Domain errors (`Conflict`, `NotFound`, `ProviderUnavailable`, `IntegrityFailure`, `BackendUnavailable`) → appropriate HTTP status codes
- Unhandled exceptions → generic 500

### 9.5 Dependencies (`earthwatch/api/dependencies.py`)

| Dependency | Returns |
|---|---|
| `get_store()` | `ApplicationServices` instance from app state |
| `get_provider()` | Catalog provider (default: `EarthSearchProvider()`) |

---

## 10. API Route Inventory

| Router | File | Role | Endpoints | Description |
|---|---|---|---|---|
| **access** | `api/routes/access.py` | ADMIN | Keys CRUD | Tenant key lifecycle, admin-only |
| **analyst** | `api/routes/analyst.py` | VIEWER | Synthetic shell | Offline analyst preview with synthetic fixtures; never mutates real catalog |
| **analyst_catalog** | `api/routes/analyst_catalog.py` | VIEWER | Investigations CRUD | Persistent catalog investigations saved across restarts |
| **catalog** | `api/routes/catalog.py` | VIEWER | Sites, scenes, observations, candidates, timeline, search, knowledge | Main data browsing and search |
| **events** | `api/routes/events.py` | VIEWER | Event search, filter, list, history | Temporal event browsing and review |
| **observations** | `api/routes/observations.py` | VIEWER | Direct read | Direct PostGIS+S3 read of observations |
| **operations** | `api/routes/operations.py` | VIEWER | Capabilities, health | Health check, system capabilities |
| **providers** | `api/routes/providers.py` | VIEWER | Discover | Discovery via external provider (Earth Search) |
| **research** | `api/routes/research.py` | ADMIN | ML/training, semantic | Experimental model training, query plans, semantic retrieval |
| **web** | `web/assets.py` | Public | `/`, `/static/{name}`, `/analyst`, `/catalog` | Static asset serving (MIME-validated, allowlisted) |

### Route URL Patterns
- `GET /api/capabilities` — Public (no auth required)
- All other `/api/*` routes — Require `NamedToken` when principals configured (auto-injected in OpenAPI)

---

## 11. Domain Layer

All files in `earthwatch/domain/` have **zero external dependencies**.

### File Reference

| File | Key Exports | Description |
|---|---|---|
| `models.py` | `StrictModel`, `SiteInput`, `SceneInput`, `ReviewInput`, `DiscoveryInput` | Pydantic schemas with extra="forbid", no NaN/Inf, auto-trimmed strings |
| `policy.py` | `POLICY`, `VERSION` (`"spectral-persistence-v1"`), threshold constants | Spectral persistence detection thresholds and rules |
| `spectral.py` | `summarize()`, NDVI, NDBI, NDWI calculations | Spectral index computation from band arrays |
| `geometry.py` | `polygon()`, `mask_bbox()` | Geometric operations on raster masks |
| `detection.py` | `baseline_for()`, `change_masks()` | Baseline selection and change detection from spectral data |
| `pipeline.py` | `analyze()` | Full detection pipeline: baseline → change masks → candidates → events |
| `series.py` | `observation_series()` | Groups observations by site/temporal windows |
| `investigations.py` | `new_investigation()`, `revise_investigation()` | Investigation creation and revision management |
| `evidence_refresh.py` | `preview_refresh()`, `apply_refresh()` | Evidence preview and application with validation |
| `errors.py` | `Conflict`, `NotFound`, `ProviderUnavailable`, `IntegrityFailure`, `BackendUnavailable` | Domain-specific exceptions |

### Top-Level Utility & Compatibility Modules

| File | Key Exports | Description |
|---|---|---|
| `common.py` | `MAX_UPLOAD_BYTES` (4 MiB), `now()`, `fingerprint()`, `relative_path()`, `file_digest()` | Shared utilities: upload limit, timestamps, content hashing, path validation |
| `demo.py` | `seed_demo(store)` | Seeds 18 synthetic observations across 3 sites × 6 sequences |
| `config.py` | `Settings` (from env), `Principal` (named principals) | Validated runtime config and identity |
| `analysis.py` | Re-exports domain functions (POLICY, VERSION, indices, summarize, polygon, mask_bbox, baseline_for, change_masks, analyze) | Compatibility re-exports |
| `models.py` | Re-exports schemas + `parse_query()` | Compatibility re-exports for domain models and search |
| `store.py` | Re-exports `ApplicationServices`, `Store`, `MAX_UPLOAD_BYTES` | **Deprecated** alias for `composition.py`; new code should import from `composition` |

### StrictModel Behavior
- `extra = "forbid"` — Unknown fields raise validation errors
- `strict = True` — No implicit type coercion
- NaN/Inf rejected
- Strings auto-stripped of leading/trailing whitespace

---

## 12. Service Layer

### Core Services

| Service | File | Key Methods | Dependencies |
|---|---|---|---|
| **IngestionService** | `services/ingestion.py` | `ingest(payload)`, `reanalyze(site_id)` | DB, Catalog, Storage, Analyzer, EventService |
| **EventService** | `services/events.py` | `review()`, `reconcile()`, `activity()` | DB, EventRepository |
| **QueueService** | `services/queue.py` | `enqueue()`, `stage_inbox()`, `process()` | QueueRepository, IngestionService, Catalog, Settings |
| **ImageryService** | `services/imagery.py` | `preview()`, `false_color()`, `render_rgb()` | DB, Catalog |
| **SpectralPersistenceEngine** | `services/analysis.py` | Analysis execution | Domain analyzer |
| **CatalogAnalystService** | `services/catalog/catalog.py` | Catalog queries and analysis | AnalystCatalogRepository, ImageryService, AnalysisRunService |
| **AnalysisRunService** | `services/catalog/analysis_runs.py` | Run management | AnalysisRunRepository, Storage, AnalysisArtifacts |
| **MaintenanceService** | `storage/maintenance.py` | `reconcile()`, `backup()`, `restore()` | DB, Storage |

### Service Call Chain: Ingestion

`IngestionService.ingest(payload)` executes atomically within DB lock:

```
1. Compute digest (content hash)
2. Check for duplicate scene_id (same digest → return duplicate; different digest → Conflict)
3. Validate site bbox matches scene bbox
4. Check site limits (≤200 scenes, ≤1 scene per UTC day)
5. Validate sensor/grid/synthetic consistency
6. Convert bands to float32 arrays, valid_mask to boolean
7. Compute spectral summary (summarize from domain.spectral)
8. Write arrays to storage (zip-compressed NPZ, SHA-256 checksum)
9. Insert scene metadata + observation into DB
10. Load all site scenes with arrays
11. Run analysis pipeline (analyze → candidates + events)
12. Reconcile events (EventService.reconcile: create/update/withdraw events)
13. Insert completed job record
14. Return result with candidate/event counts
```

### Service Call Chain: Queue Processing

```
1. QueueService.process() queries for available leases
2. Claims lease (transactional, exclusive)
3. Calls IngestionService.ingest(queued_payload)
4. On success: marks queue item processed
5. On transient failure: releases lease (retry with backoff)
6. On permanent failure: marks as failed (manual retry required)
7. Expired leases are recoverable (another worker can claim)
```

### Shell Services (`earthwatch/services/shell/`)

Offline/fixture services for the analyst shell preview:

| File | Key Exports |
|---|---|
| `services.py` | `SearchService` — synthetic search |
| `repository.py` | `MockInvestigationRepository` — in-memory investigations |
| `fixtures.py` | Fixture data for 4 areas |
| `contracts.py` | Event, Scene, Investigation, etc. Pydantic contracts |
| `imagery.py` | `render_fixture()` — synthetic imagery rendering |

### Analyst Processing (`earthwatch/services/analyst/`)

Provenance-pinned analysis for the shell preview. This is the **exact** code path used for shell analysis, with a pinned file list to ensure reproducibility.

| File | Key Exports | Description |
|---|---|---|
| `processing.py` | `processor_manifest()`, `process_snapshot()` | Processor fingerprinting and snapshot analysis with code digest pinning |

**Key design:** `PROCESSOR_FILES` tuple in `processing.py` lists the exact source files that constitute the analysis processor. `processor_manifest()` computes a `code_digest` (SHA-256 of these files) so any result is tied to a specific version of the analysis code. `process_snapshot()` deep-copies scenes, reads arrays from storage, and runs `analyze()` with the pinned policy.

### Catalog Contracts (`earthwatch/services/catalog/catalog_contracts.py`)

All Pydantic contracts used by the persistent catalog API and analyst catalog service. These are the request/response types for `api/routes/analyst_catalog.py`.

| Contract | Description |
|---|---|
| `CatalogSearchInput` | Search query with bbox, datetime, sensor filters (validated) |
| `CatalogAsset` | Asset reference with storage URI, checksum, preview path |
| `CatalogObservation` | Full observation record with asset and spectral data |
| `CatalogSearchResult` | Paginated search results with interpreted filters |
| `SaveInvestigationInput` | Create investigation (validated scene IDs) |
| `EditInvestigationInput` | Edit investigation (revision-pinned) |
| `RefreshEvidenceInput` | Evidence refresh request (with preview digest) |
| `EvidencePreview` | Preview of refresh result (no DB writes) |
| `SavedInvestigation` | Persisted investigation with revision history |
| `RefreshAnalysisReceipt` | Durable receipt for analysis refresh |
| `CatalogRepositoryPort` | Protocol defining catalog repository interface |

### Providers (`earthwatch/providers/`)

Catalog provider contract and the default Earth Search adapter.

| File | Key Exports | Description |
|---|---|---|
| `base.py` | `CatalogProvider` (Protocol) | Interface: `discover(query: DiscoveryInput) -> dict` |
| `earth_search.py` | `EarthSearchProvider` | Metadata-only STAC adapter (Element 84, no imagery downloaded) |

**Key design:** The `CatalogProvider` protocol allows swapping discovery backends. `EarthSearchProvider` calls `https://earth-search.aws.element84.com/v1/search` via `httpx`, filters by cloud cover, and returns **metadata only** (no raster data is ever downloaded). On failure, raises `ProviderUnavailable` — local data remains usable. Injected into `create_app()` via `provider` parameter; default is `EarthSearchProvider()`.

### Analyst Processing (`earthwatch/services/analyst/`)

Provenance-pinned analysis for the shell preview. This is the **exact** code path used for shell analysis, with a pinned file list to ensure reproducibility.

| File | Key Exports | Description |
|---|---|---|
| `processing.py` | `processor_manifest()`, `process_snapshot()` | Processor fingerprinting and snapshot analysis with code digest pinning |

**Key design:** `PROCESSOR_FILES` tuple in `processing.py` lists the exact source files that constitute the analysis processor. `processor_manifest()` computes a `code_digest` (SHA-256 of these files) so any result is tied to a specific version of the analysis code. `process_snapshot()` deep-copies scenes, reads arrays from storage, and runs `analyze()` with the pinned policy.

### Catalog Contracts (`earthwatch/services/catalog/catalog_contracts.py`)

All Pydantic contracts used by the persistent catalog API and analyst catalog service. These are the request/response types for `api/routes/analyst_catalog.py`.

| Contract | Description |
|---|---|
| `CatalogSearchInput` | Search query with bbox, datetime, sensor filters (validated) |
| `CatalogAsset` | Asset reference with storage URI, checksum, preview path |
| `CatalogObservation` | Full observation record with asset and spectral data |
| `CatalogSearchResult` | Paginated search results with interpreted filters |
| `SaveInvestigationInput` | Create investigation (validated scene IDs) |
| `EditInvestigationInput` | Edit investigation (revision-pinned) |
| `RefreshEvidenceInput` | Evidence refresh request (with preview digest) |
| `EvidencePreview` | Preview of refresh result (no DB writes) |
| `SavedInvestigation` | Persisted investigation with revision history |
| `RefreshAnalysisReceipt` | Durable receipt for analysis refresh |
| `CatalogRepositoryPort` | Protocol defining catalog repository interface |

---

## 13. Repository Layer

| Repository | File | DB Schema | Key Methods |
|---|---|---|---|
| **Database** | `repositories/database.py` | SQLite (schema v5, MIGRATIONS list) | `connect()`, `lock`, migration management |
| **CatalogRepository** | `repositories/catalog.py` | sites, scenes, observations, candidates, timeline tables | `create_site()`, `site()`, `sites()`, `list_scenes()`, `insert()` |
| **EventRepository** | `repositories/events.py` | events, event history, activity | `list()`, `detail()`, `reconcile()`, `activity()` |
| **AnalystCatalogRepository** | `repositories/analyst_catalog.py` | investigations, reviews | Investigation CRUD with revision history |
| **AnalysisRunRepository** | `repositories/analysis_runs.py` | analysis runs | Dual local+Postgres support |
| **QueueRepository** | `repositories/queue.py` | jobs with lease tracking | Lease claims, retries, status management |

### Database Schema (SQLite, v5)
**File:** `earthwatch/repositories/database.py` — `MIGRATIONS` list of `(version, DDL)` tuples

Key tables (from schema):
- `sites` — Site registry with bbox, sensor, grid shape
- `scenes` — Immutable scene documents (content-addressed by digest)
- `observations` — Observation records linked to scenes
- `candidates` — Change candidates from analysis
- `events` — Temporal change events with status (proposed/confirmed/withdrawn)
- `event_history` — Immutable event snapshots (revision history)
- `jobs` — Queue/job records
- `queue` — Durable task queue with leases
- `analysis_runs` — Analysis run metadata

---

## 14. Storage Layer

### LocalRasterStorage (`storage/local.py`)

Implements `RasterStorage` protocol. Stores numerical arrays as **zip-compressed `.npz` files**.

**Storage Layout:**
```
data/
├── catalog.sqlite3    # SQLite metadata
├── rasters/           # Content-addressed NPZ files
│   ├── <sha256_1>.npz
│   ├── <sha256_2>.npz
│   └── ...
├── inbox/             # Complete input JSON (for queue)
├── processed/         # Accepted queue inputs
└── failed/            # Rejected inputs
```

### Raster Format Requirements
- **Required bands:** red, green, nir, swir, valid_mask (5 total)
- **Grid size:** 4–128 pixels per dimension
- **Format:** Zip-compressed `.npz` with numpy arrays
- **Naming:** Content-addressed by SHA-256 digest
- **Max upload:** 4 MiB per request (`common.py:MAX_UPLOAD_BYTES`)

### Analysis Artifacts (`storage/analysis_artifacts.py`)
- `AnalysisArtifacts` — Manages analysis output artifacts
- `decode_masks()` — Decode mask arrays for visualization

### Grid Codec (`storage/grid_codec.py`)
- `decode_grid()` — Validates grid decoding

### MaintenanceService (`storage/maintenance.py`)
- `reconcile()` — Read-only catalog/raster integrity check
- `backup()` — Consistent snapshot (catalog + referenced rasters)
- `restore()` — Verified restore (hashes, SQLite integrity, referenced rasters)

---

## 15. Production Components

All files in `earthwatch/production/` are **opt-in** and require explicit configuration.

### Component Map

| Component | File | Purpose |
|---|---|---|
| **PostGIS Catalog** | `production/postgis.py` | Spatial catalog using PostGIS (geometries, spatial queries) |
| **S3 Object Store** | `production/object_store.py` | S3/MinIO-compatible storage for COGs and large assets |
| **STAC Ingestion** | `production/ingest.py` | Full pipeline: STAC metadata → MinIO upload → PostGIS registration |
| **Tenancy** | `production/tenancy.py` | `IdentityRegistry`, `TenantManager` — tenant isolation and key management |
| **Learning** | `production/learning.py` | Logistic regression training for calibrated confidence |
| **Retrieval** | `production/retrieval.py` | `JsonService`, `QueryPlanner` — semantic query planning |
| **Delivery** | `production/delivery.py` | `WebhookOutbox` — signed webhook delivery |
| **Outbox** | `production/outbox.py` | `CatalogOutbox` — durable outbox pattern for publications |
| **Operations** | `production/operations.py` | `ResourceBudget`, `DistributedWorker` — worker orchestration |
| **STAC Backfill** | `production/stac.py` | `StacBackfill` — retroactive STAC metadata ingestion |
| **Analyst (PostGIS)** | `production/analyst_catalog.py` | `PostgisAnalystRepository` — spatial analyst queries |
| **Catalog Runtime** | `production/catalog_runtime.py` | Runtime catalog service for production |
| **Verification** | `production/verification.py` | `seasonal_anomaly()` — seasonal analysis |
| **Datasets** | `production/datasets.py` | Dataset management |
| **GIS** | `production/gis.py` | GIS operations |
| **Production Database** | `production/database.py` | Production database setup |
| **Production CLI** | `production/__main__.py` | CLI with 20+ subcommands: preflight, provision, serve, publish-catalog, train, ingest-cog, backfill, worker-once, migrate-postgis, outbox-*, analysis-*, etc. |

### Production CLI (`earthwatch/production/__main__.py`)

`python -m earthwatch.production` provides 20+ subcommands for operational tasks:

| Command | Description |
|---|---|
| `preflight` | Check production prerequisites |
| `provision` | Create tenant catalog |
| `serve` | Start production server (with tenancy) |
| `publish-catalog` | Publish prepared scene to PostGIS/S3 |
| `train` | Train model (logistic regression) |
| `ingest-cog` | Ingest GeoTIFF into catalog |
| `backfill` | STAC subscription backfill |
| `worker-once` | Process one queue batch |
| `migrate-postgis` | Apply PostGIS schema |
| `outbox-once` | Process outbox once |
| `outbox-status` | Check outbox status |
| `outbox-retry` | Retry outbox record |
| `analysis-once` | Run analysis once |
| `analysis-reproduce` | Reproduce analysis run |
| `deliver-once` | Deliver webhooks |
| `enable/disable` | Toggle tenant access |

All subcommands use lazy imports to avoid loading production dependencies unless explicitly requested.
```bash
python -m earthwatch.production preflight        # Check prerequisites
python -m earthwatch.production provision ...     # Provision tenant catalog
python -m earthwatch.production serve             # Start production server
```

---

## 16. Shell (Test/Fixture) Services

The shell services provide **completely synthetic, isolated** data for the analyst shell preview at `/analyst`. They never touch the real catalog, database, or storage.

### Key Characteristics
- **Read-only to real catalog:** Never reads from or writes to the main database
- **Self-contained:** All data generated in-memory from fixture definitions
- **Reset on restart:** Shell reviews and data do not persist
- **Provenance-pinned:** Processing is pinned to a specific file list (`process_snapshot()`)

### Shell Pipeline
```
Fixture data → SearchService → MockInvestigationRepository → processor_manifest() → process_snapshot() → render_fixture()
```

---

## 17. Data Flows — Complete Call Chains

### 17.1 Ingestion Flow

```
Client POST /api/catalog/...
  │
  ▼
api/routes/catalog.py (validate role → VIEWER)
  │
  ▼
IngestionService.ingest(payload)
  ├── Compute digest
  ├── Duplicate check (DB + digest)
  ├── Validate bbox against site
  ├── Validate scene limits
  ├── Convert bands → float32, mask → boolean
  ├── domain.spectral.summarize(arrays)
  ├── storage.LocalRasterStorage.write(digest, arrays) → (uri, checksum)
  ├── CatalogRepository.insert(metadata, observation)
  ├── Load all scenes (with arrays)
  ├── domain.pipeline.analyze(site, scenes)
  │     ├── domain.detection.baseline_for(scenes)
  │     ├── domain.detection.change_masks(scenes, baseline)
  │     ├── domain.spectral indices (NDVI, NDBI, NDWI)
  │     └── → (candidates, events)
  ├── EventService.reconcile(connection, site, candidates, events, scenes)
  │     ├── Match candidates to existing events
  │     ├── Update/withdraw/create events
  │     └── Append to event_history
  └── Insert job record
  │
  ▼
Return {duplicate, scene, candidate_count, event_count}
```

### 17.2 Queue Processing Flow

```
IngestionWorker (background thread, started in lifespan)
  │
  ▼
QueueService.process()
  ├── QueueRepository.find_available_leases()
  ├── For each lease:
  │   ├── QueueRepository.claim_lease(lease_id) [transactional]
  │   ├── IngestionService.ingest(payload)
  │   │   └── (see 17.1)
  │   ├── QueueRepository.mark_processed(lease_id)
  │   └── On failure: QueueRepository.release_lease(lease_id) [retry]
  ├── Expired lease recovery (re-claim)
  └── Return batch summary
```

### 17.3 Review Flow

```
Client POST /api/events/review
  │
  ▼
EventService.review(event_id, payload)
  ├── Validate event exists (else NotFound)
  ├── Validate role (VIEWER or higher)
  ├── Create event_history snapshot (immutable)
  ├── Update event status (proposed/confirmed/withdrawn)
  └── Return updated event + review record
```

### 17.4 Evidence Refresh Flow

```
domain.evidence_refresh.preview_refresh(site, new_scenes)
  ├── Analyze new scenes against existing baseline
  ├── Generate preview candidates and events (no DB writes)
  └── Return preview result

domain.evidence_refresh.apply_refresh(site, preview)
  ├── Transactional: lock → apply changes → unlock
  ├── Update event_history
  ├── Reconcile events
  └── Return result
```

### 17.5 Analysis Run Flow

```
AnalysisRunService
  ├── AnalysisRunRepository.create_run(spec)
  ├── Run domain.pipeline.analyze()
  ├── AnalysisArtifacts.write() → store results
  ├── AnalysisRunRepository.complete_run(run_id)
  └── Return durable receipt
```

### 17.6 Backup/Restore Flow

```
Backup:
  MaintenanceService.backup(target_dir)
    ├── Consistent catalog snapshot (DB dump)
    ├── Copy all referenced raster files
    ├── Queue payloads included (in catalog)
    └── Excludes: unqueued inbox files, input archives

Restore:
  MaintenanceService.restore(source_dir, target_data_dir)
    ├── Verify SHA-256 hashes of all rasters
    ├── Verify SQLite integrity
    ├── Verify all referenced rasters exist
    └── Publish to new data directory
```

---

## 18. Frontend Architecture

### 18.1 Overview

**Framework:** Next.js 16 (App Router) + React 19 + TypeScript 5 + Tailwind CSS 4

**Architecture:** SPA-style client-side rendering with server-side page rendering. All data fetching goes through the `/api/*` backend endpoints.

### 18.2 Page Routes

| Route | Page | Description |
|---|---|---|
| `/` | `page.tsx` | Redirects to `/search` |
| `/search` | `search/` | Global search interface |
| `/catalog` | `catalog/` | Persistent catalog investigations |
| `/investigation/[id]` | `investigation/[id]/` | Investigation detail |
| `/review` | `review/` | Review page |
| `/jobs` | `jobs/` | Queue/operations monitoring |
| `/lineage` | `lineage/` | Lineage/flow visualization |
| `/analyst` | Served by backend | Analyst shell (separate assets) |
| `/catalog` | Served by backend | Catalog page (separate assets) |

### 18.3 State Management

```
AuthContext (React Context, 'use client')
  ├── token: string | null      — Bearer token in memory
  ├── setToken(token)           — Set + persist to sessionStorage
  ├── clearToken()              — Clear + remove from sessionStorage
  └── isAuthenticated: boolean

useAuth()                        — Access AuthContext

useEarthWatchData<T>(endpoint)   — Generic data fetching hook
  ├── Reads token from AuthContext
  ├── GET /api/{endpoint} with Bearer token
  ├── Returns { data, loading, error }
  └── Re-fetches on endpoint/token change

useProtectedImage(endpoint)      — Image fetching hook
  ├── Fetches binary data with auth
  ├── Returns { imgSrc (blob URL), loading }
  └── Revokes blob URL on unmount
```

### 18.4 API Client

```typescript
// lib/api.ts
fetchEarthWatch(endpoint, token, options)
  ├── Prepends /api prefix if missing
  ├── Sets Authorization: Bearer <token> (if token present)
  ├── Sets Content-Type: application/json
  ├── Fetches endpoint
  ├── Parses error body → throws Error
  └── Returns parsed JSON (or null if empty)
```

### 18.5 Layout

```
Root Layout (layout.tsx)
  ├── AuthProvider (wraps all)
  ├── Header (top navigation)
  ├── Sidebar (side navigation)
  └── <main> (page content, pl-64 pt-14)
```

### 18.5a Component Inventory

#### Implemented Components

| Component | Path | Description |
|---|---|---|
| **Header** | `components/layout/Header.tsx` | Top nav with auth button, health status, EPSG badge |
| **Sidebar** | `components/layout/Sidebar.tsx` | Side navigation |
| **SwipeSlider** | `components/viewer/SwipeSlider.tsx` | Before/after image comparison with drag handle |
| **TriagePanel** | `app/investigation/TriagePanel.tsx` | Review panel with confirm/reject buttons, spectral charts |
| **DualPane** | `components/viewer/DualPane.tsx` | Dual-pane imagery viewer |

#### Stub Components

| Component | Path | Description |
|---|---|---|
| **MapCanvas** | `components/map/MapCanvas.tsx` | Empty (map rendering placeholder) |
| **AOIPolygon** | `components/map/AOIPolygon.tsx` | Empty |
| **MapControls** | `components/map/MapControls.tsx` | Empty |
| **ReticleGrid** | `components/map/ReticleGrid.tsx` | Empty |
| **DeltaChart** | `components/ui/DeltaChart.tsx` | Empty |
| **FilterHUD** | `components/ui/FilterHUD.tsx` | Empty |
| All `components/map/*.tsx` | — | Empty stubs |

#### Type Definitions

| File | Types |
|---|---|
| `types/auth.ts` | `AuthRole`, `AuthPrincipal` |
| `types/catalog.ts` | `SiteRecord`, `QueueHealthResponse`, `ActivityLogItem` |
| `types/investigation.ts` | `EventStatus`, `EventType`, `EarthWatchEvent` |

### 18.6 Key Design Decisions

- **No build step required for backend:** Backend serves vanilla JS assets (`.txt` files with proper MIME types). Frontend runs independently.
- **Session-only auth:** Token stored in `sessionStorage` (not localStorage, not URL). Cleared on tab close.
- **Client-side only:** No server-side API calls from Next.js (all fetching happens in browser via `fetch`).
- **No MapLibre/Leaflet:** Map components are stubs. ES-module client architecture.

### 18.7 Legacy Assets (Served by Backend)

The backend serves **vanilla JavaScript** assets for the dashboard from `earthwatch/web/assets/` and `earthwatch/web/analyst/` directories. These are `.txt` files (stripped of `.txt` suffix on serve) that implement:
- `app.js` — Application shell and routing
- `api.js` — API client functions
- `map.js` — Schematic map rendering
- `investigation.js` — Investigation viewer
- `operations.js` — Operations/queue views
- `ui.js` — UI primitives
- `style.css` — Dashboard styles
- `index.html` — Entry page

**Asset validation:** `web/assets.py::check_assets()` verifies all declared assets exist at startup. Failure prevents app from starting.

---

## 19. Data Model Summary

### SQLite Schema v5 (Key Tables)

| Table | Key Columns | Notes |
|---|---|---|
| `sites` | site_id, bbox, sensor, grid_shape, synthetic | One site per analysis grid |
| `scenes` | scene_id, site_id, acquired_at, digest, storage_uri, storage_checksum | Content-addressed; immutable |
| `observations` | observation_id, scene_id, site_id, timestamp, spectral_features | Derived from scene |
| `candidates` | candidate_id, site_id, geometry, type, evidence | Change candidates |
| `events` | event_id, site_id, status, geometry, first_date, last_date | Temporal events (proposed/confirmed/withdrawn) |
| `event_history` | event_id, revision, status, geometry, dates | Immutable snapshots |
| `jobs` | job_id, created_at, status, document | Queue and processing jobs |
| `queue` | task_id, payload, status, lease_id, lease_expires | Durable task queue |
| `analysis_runs` | run_id, spec, status, receipt | Analysis run metadata |

### NPZ Raster Format
```python
{
    "red": np.ndarray[float32],       # Red band
    "green": np.ndarray[float32],     # Green band
    "nir": np.ndarray[float32],       # Near-infrared band
    "swir": np.ndarray[float32],      # Short-wave infrared band
    "valid_mask": np.ndarray[bool],   # Valid pixel mask
}
```

### Key Data Rules
- Max 100 sites, 200 scenes per site, 1,000 pending queue tasks
- Max 4 MiB per upload request
- One scene per UTC day per site
- Scene bbox must exactly match site bbox (rtol=0, atol=1e-9)
- No mixing sensors, grid shapes, or synthetic/real data within a site
- Scene documents immutable (digest mismatch = conflict)

---

## 20. Deployment Topology

### Local Development (Single Process)

```
┌─────────────────────────────────────┐
│  Single Python Process              │
│  python -m earthwatch               │
│                                     │
│  ├─ FastAPI + Uvicorn (port 8000)  │
│  ├─ IngestionWorker (background)   │
│  ├─ SQLite (catalog.sqlite3)       │
│  ├─ LocalRasterStorage (rasters/)  │
│  └─ Next.js (separate process)     │
└─────────────────────────────────────┘
```

### Production Stack (Optional, via Docker Compose)

```
┌──────────────────────────────────────────────┐
│  Docker Compose                              │
│                                              │
│  ┌──────────┐ ┌─────────┐ ┌───────────────┐ │
│  │ App      │ │ PostGIS │ │ MinIO (S3)   │ │
│  │ (uvicorn)│ │         │ │              │ │
│  └────┬─────┘ └────┬────┘ └──────┬───────┘ │
│       │             │              │         │
│  ┌────▼─────────────▼──────────────▼───────┐ │
│  │  Redis/RabbitMQ (optional queue)       │ │
│  └─────────────────────────────────────────┘ │
└──────────────────────────────────────────────┘
```

**Deploy configs:** `deploy/compose.services.yaml`, `deploy/compose.ingest.yaml`

### Network Requirements
- Backend binds to **127.0.0.1 only** (localhost only by design)
- No public exposure intended
- CORS configured for local frontend access

---

## 21. Testing Strategy

### Test Layout

| File | Coverage |
|---|---|
| `tests/conftest.py` | Fixtures: workspace, client, site |
| `tests/test_modularity.py` | Domain isolation, asset completeness, no side effects |
| `tests/test_access.py` | Role-based access control |
| `tests/test_frontend.py` | Deno runtime checks for JS assets |
| `tests/test_live_integration.py` | Authenticated server, worker, backup/restore CLI |
| Various workflow tests | Ingestion, events, catalog, search, queue, jobs, analysis runs |
| Production tests | PostGIS/S3 integration (if available) |

### Test Categories

1. **Modularity Tests:** Enforce architecture boundaries (domain isolation, asset presence)
2. **Access Tests:** Verify `@requires` decorator behavior (role hierarchy, fail-closed)
3. **Workflow Tests:** End-to-end scenarios (ingest → analyze → review → events)
4. **Catalog Tests:** Catalog repository operations, search, timeline
5. **Production Tests:** Opt-in production components (if configured)
6. **Analysis Run Tests:** Durable analysis submission and receipts
7. **Evidence Refresh Tests:** Preview and apply refresh flows
8. **Atomic Refresh Tests:** Atomic evidence + analysis commit with receipts
9. **Live Integration:** Real server, worker, backup/restore end-to-end

### Test Counts
- **174 pytest cases pass** (as of v0.3.0)
- **2 external acceptance tests skipped**
- **21 Deno JavaScript regressions** (inside pytest cases)
- No browser-based visual acceptance (no browser installed)

### Architecture Guardrails (test_modularity.py)
1. All declared web assets exist (no missing JS/CSS)
2. Domain modules contain no forbidden imports
3. No side effects on module import

### Verification Commands
```bash
python -m pytest                    # Run all tests
python -m compileall -q earthwatch examples tests  # Syntax check
python -m earthwatch --integrity    # Data reconciliation
python -m earthwatch --backup ...   # Backup test
python -m earthwatch --restore ...  # Restore test
```

---

## 22. Developer Onboarding

### Quick Start (Local)
```bash
# 1. Ensure Python 3.12+ is available
python --version

# 2. Install dependencies (if not already)
pip install -e .

# 3. Run with demo data
python -m earthwatch --demo

# 4. Open http://127.0.0.1:8000
# API docs: http://127.0.0.1:8000/docs
```

### Running the Frontend
```bash
cd earthwatch-web
npm install
npm run dev
```

### Setting Up Authentication
```bash
export EARTHWATCH_API_KEYS="$(python -c 'import json,secrets; print(json.dumps([{"name":"Operator","role":"admin","token":secrets.token_urlsafe(32)}]))')"
python -m earthwatch
```

### Key Commands
| Command | Purpose |
|---|---|
| `python -m earthwatch --demo` | Seed 18 synthetic observations |
| `python -m earthwatch --check` | Verify assets |
| `python -m earthwatch --integrity` | Reconcile data |
| `python -m earthwatch --process-once` | Process queue batch |
| `python -m earthwatch --reanalyze SITE_ID` | Reanalyze a site |
| `python -m earthwatch --backup DIR` | Backup data |
| `python -m earthwatch --restore DIR --data NEW_DIR` | Restore data |
| `python -m pytest` | Run all tests |
| `python -m earthwatch.production preflight` | Check production prerequisites |

### Adding a New API Route
1. Create `earthwatch/api/routes/<name>.py` with `router = APIRouter()`
2. Add `@requires(Role.VIEWER)` (or ANALYST/ADMIN) to all handlers
3. Register in `earthwatch/api/app.py`: `for router in (..., routes.<name>.router, ...)`
4. Add tests in `tests/`

### Adding a New Domain Feature
1. Implement in `earthwatch/domain/` (no external imports allowed)
2. Add tests in `tests/`
3. Wire through service layer in `earthwatch/services/`
4. Expose via API route

---

## 23. Key Design Decisions (ADR Summary)

For full details, see `docs/adr/README.md` and individual ADR files.

| ADR | Decision | Status |
|---|---|---|
| 0001 | Preserve modular application with separate fixture/local/remote catalog modes | Accepted |
| 0002 | Opt-in tenant-scoped PostGIS/S3 prepared-grid catalog | Accepted; external acceptance open |
| 0003 | Verify objects before transactional metadata/outbox publication | Accepted; consumer deferral superseded by 0004 |
| 0004 | Durable per-record outbox delivery and fenced projections | Accepted; live acceptance open |
| 0005 | Snapshot-bound analysis, immutable artifacts, revision-pinned review | Accepted; experimental |
| 0006 | Analyst-approved evidence refresh with transactional preview validation | Accepted; experimental |
| 0007 | Atomic evidence refresh and analysis submission with durable receipts | Accepted; experimental |

### Key Architectural Patterns Used

| Pattern | Where | Purpose |
|---|---|---|
| **Composition Root** | `composition.py` | Single wiring point; enables testing with injected deps |
| **Repository** | `repositories/` | Abstract data access; interchangeable storage backends |
| **Strategy** | `storage/` (RasterStorage protocol) | Local vs. cloud storage swap |
| **Observer** | `IngestionWorker` + queue | Background processing of ingestion tasks |
| **Outbox** | `production/outbox.py` | Durable event publication |
| **Lease-based concurrency** | `repositories/queue.py` | Distributed queue processing with recovery |
| **Content addressing** | `storage/local.py` | Immutable, verifiable raster storage |
| **Fail-closed auth** | `api/policy.py` | Security by default; deny unless explicitly allowed |
| **StrictModel** | `domain/models.py` | Explicit, validated data contracts |
