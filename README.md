# Vidra

**Modular, evidence-first Earth-observation investigation — local product + optional production components 0.3.0.**

Ingest prepared multispectral grids, track change evidence through time, inspect
revisioned events, record reviewer decisions, and follow durable ingestion jobs
and event alerts. This is a working local research product, **not a completed
enterprise satellite platform**. See `docs/COMPLETION_MATRIX.md` for the exact scope.

## Run

The stored `/catalog` workspace now supports experimental snapshot analysis,
checksum-verified masks, revision-pinned review/export and durable worker state.
See `docs/WORKFLOW_INCREMENT.md` for worker commands and recovery procedures,
`docs/adr/README.md` for architecture decisions, and `docs/ACCEPTANCE_GATES.md`
for the remaining full-product gates. No mock conclusions fill missing services.
New arrivals/backfills can be explicitly previewed and appended as a new pinned
revision; see `docs/EVIDENCE_REFRESH_INCREMENT.md` and ADR 0006.
The separate **Append and queue analysis** action commits evidence and a durable
run together, with retry-safe receipts; see `docs/ATOMIC_REFRESH_INCREMENT.md`
and ADR 0007. Local persistence is now SQLite schema 5.

From the repository root, using the already installed Python packages:

```bash
python -m vidra --check
python -m vidra --demo
```

Open `http://127.0.0.1:8000`. Interactive API documentation is at
`http://127.0.0.1:8000/docs`. `--demo` is optional and idempotently loads 18
explicitly synthetic observations. Omit it to start with an empty catalog.

No virtual environment, package installation, Node build, API key, or external
service is required for local workflows. Stop with Ctrl+C; restart preserves data.
Options include `--port 8080`, `--data another-relative-directory`, and `--no-watch`.
For direct Uvicorn use: `python -m uvicorn vidra.main:create_app --factory`.
Run **one process/worker**, bound to localhost; importing the application module
no longer creates directories or a database.

## Analyst shell preview

A separate EO-native investigation shell is available at `/analyst`: filtered
results, an offline schematic map, timeline, before/after swipe, change overlay,
review/history and source lineage. It uses typed `/api/analyst` contracts and
isolated synthetic fixtures; it never seeds or mutates the real catalog. Reviews
in this preview reset on restart. See `docs/ANALYST_SHELL.md` for workflows and APIs.

```bash
python -m vidra --data data-shell --no-watch
```

Open `http://127.0.0.1:8000/analyst`. All assets run offline. This is an ES-module
client, not Next.js/MapLibre: those dependencies are unavailable and installing
packages is prohibited here. Production service integration and graphical browser
acceptance remain open; existing `/` workflows are preserved.

## Persistent catalog investigations

Open `/catalog` to search the active stored catalog, inspect checksum-checked
false-color rasters and save observation-only investigations across restarts.
This is separate from the synthetic shell: it never loads shell fixtures or
invents change findings. Saved metadata has revision history, role/tenant guards,
replay-safe creation and exports. Synthetic records are excluded by default.
This increment uses SQLite/local prepared grids, not PostGIS/COG or semantic
retrieval. See `docs/CATALOG_INCREMENT.md` for usage, schema migration and limits.

## Production-component increment

The catalog now has an explicit `postgis-s3` backend and a `publish-catalog`
operator command for existing prepared grids. This does not migrate legacy event
workflows or turn NPZ assets into COGs. See `docs/POSTGIS_CATALOG_INCREMENT.md` for
provisioning, grants, scope and recovery limitations; architecture decisions are
maintained in `docs/adr/README.md`.

The seven production releases are **not marked complete**. Release 0.3 adds
executable STAC/PostGIS/S3/COG components, learned spectral analysis and calibration,
semantic service integration, tenant access keys, signed webhook delivery, worker
and resource controls. The portable features run here; external adapters need
operator-provisioned drivers/services. No dependencies or models were downloaded.
Full-resolution event/storage integration and operational acceptance remain open.
See `docs/PRODUCTION_STATUS.md` for the precise per-release delivery matrix.

```bash
python -m vidra.production preflight
python -m vidra.production --data data-production provision --tenant research --name Owner
python -m vidra.production --data data-production serve
```

The provision command prints a new secret once. Enter it in the dashboard access
dialog; it selects a physically isolated tenant catalog. API documentation exposes
`/api/research` model training/pair comparison, seasonal analysis, approved query
plans and optional semantic retrieval, plus admin-only `/api/access` key lifecycle.
Default investigations still use the existing deterministic, uncalibrated events.

## What is implemented

- **Data ingestion:** strict prepared-grid validation, immutable scene identifiers,
  acquisition metadata, numerical arrays outside SQLite, checksums, observations,
  candidate records, and chronological analysis.
- **Durable processing:** API enqueue or watched inbox, replay deduplication,
  transactional lease claims, retries/backoff, recovery of expired leases, worker
  status, terminal failures, and manual retry.
- **Verification:** masked NDVI/NDBI change, two-date baseline, spatially consistent
  temporal support, abstention for obscured evidence, and contradiction/withdrawal.
- **Investigation:** coordinate overview, filters, before/after false-color imagery,
  change masks, spectral chart, evidence timeline, review, and GeoJSON export.
- **History:** complete immutable event snapshots on changed evidence or review;
  old snapshots remain retrievable after later confirmation or withdrawal.
- **Search and knowledge:** strict supported natural-language grammar, structured
  filters, temporal queries, and an evidence-derived observation/event graph.
- **Operations:** in-app transition alerts, acknowledgments, queue/job views,
  integrity checks, consistent backup, and verified restore.
- **Access roles:** optional named viewer/analyst/admin bearer tokens, route-level
  enforcement, authenticated image/download requests, and reviewer attribution.
- **Evaluation:** confusion counts and binary precision/recall/F1/IoU/false-positive
  rate from supplied labels, with abstention coverage and undefined metrics.
- **Discovery:** Element 84 Earth Search v1 (`sentinel-2-c1-l2a`), Microsoft Planetary Computer (`landsat-c2-l2`, `sentinel-1-rtc`), optional CDSE fallback, and local GeoTIFF/Bhuvan staging (`python -m vidra.production stage-corpus`).
- **Semantic Retrieval & Clustering:** RemoteCLIP (`chendelong/RemoteCLIP` ViT-B-32/ViT-L-14) optical embeddings + dedicated 32-dim SAR backscatter/texture embeddings stored in Qdrant (`vidra_tiles_optical_clip`, `vidra_tiles_sar`) with HDBSCAN/K-Means clustering and Rocchio feedback reranking.

## Modular layout

```text
vidra/
  config.py              Validated runtime configuration and named principals
  domain/                Schemas, spectral indices, geometry, detection, policy
  repositories/          Catalog, event history, durable queue, SQLite migrations
  production/            Optional data/GIS/learning/retrieval/tenant/operations modules
  storage/               Numerical raster adapter, checksums, backup/reconciliation
  services/              Ingestion, events, queue, worker, imagery, search, evaluation
  providers/             Catalog provider contract and bounded Earth Search adapter
  api/                   Composition, dependencies, middleware, feature routers
  web/                   Asset validation and modular browser presentation
  store.py               Small composition/compatibility facade
  analysis.py            Compatibility exports for domain functions
  models.py              Compatibility exports for schemas/search
  main.py                Side-effect-free application factory export
```

Domain modules do not depend on HTTP clients or repositories; tests enforce that
boundary. Services receive their dependencies explicitly. `create_app` accepts
injected provider, storage, and analysis implementations for integration/testing.
The shipped implementations are local raster storage, SQLite, deterministic
analysis, and metadata-only Earth Search; other backends are **not** implemented.

Dashboard sources are in `vidra/web/assets/*.txt`, including `app.js.txt`,
`api.js.txt`, `map.js.txt`, `investigation.js.txt`, and `operations.js.txt`. The server
serves their real MIME types through a fixed allowlist. The previous workspace
snapshot omitted the original static directory; transport-friendly text assets
and a required-asset check prevent a silent repeat. There is no generated build
artifact that must survive separately from the sources.

## Data and science boundaries

Input is a preprocessed, north-up EPSG:4326 surface-reflectance grid with red,
green, NIR, SWIR, and a valid-pixel mask. Each dimension is 4–128 pixels. The
service **does not** infer cloud masks, decode raw satellite products, reproject,
co-register, harmonize sensors, or ingest arbitrary GeoTIFFs. Preparation remains
an upstream requirement. See `docs/DATA_CONTRACT.md`.

`confirmed` means experimental persistence rules met—not independently verified
physical change. Confidence/model probability remain `null`. Spectral built-up
response is not proof of construction; bare soil, seasonality, and registration
error can confound it. Thresholds require evaluation on independent labels.

The earliest two usable observations form the baseline. Confirmation requires at
least three supporting UTC dates spanning 60 days, sufficient spatial overlap and
usable coverage, and supporting/evaluated fraction ≥75%. Unknown observations do
not prove recovery or continued change. Inspect the last supporting date, not
just the status badge; no automatic confirmation-expiry policy is implemented.

Events aggregate one type per site. Geometry is a bounding envelope of the first
change mask, not a precisely segmented polygon. One physical transition can
produce both vegetation-loss and built-up-signal hypotheses. There is no learned
model, semantic embedding search, seasonal model, calibrated confidence, or
multi-object association. Human acceptance is separate from machine status.

## Access settings

With no API keys configured, the product is an unauthenticated localhost research
workspace. For named role enforcement, set `VIDRA_API_KEYS` to a JSON list
of objects containing `name`, `role`, and a randomly generated `token` of at least
32 characters. Roles are `viewer`, `analyst`, or `admin`.

Generate a configuration without hard-coded sample secrets:

```bash
export VIDRA_API_KEYS="$(python -c 'import json,secrets; print(json.dumps([{"name":"Operator","role":"admin","token":secrets.token_urlsafe(32)}]))')"
python -m vidra
```

Retrieve your generated token from the environment using your local secret
handling workflow; enter it in **Access settings**. The UI holds it only in page
memory, not a URL or persistent browser storage. API requests use
`Authorization: Bearer <your-token>`. Do not commit tokens or paste them into logs.
See `docs/OPERATIONS.md` for role rules and limitations.

This is a shared catalog with named roles, **not tenant isolation, SSO, user
provisioning, MFA, or public-service security**. The CLI still binds only to
localhost. Do not expose it through a public proxy.

## Continuous ingestion

Use the upload control (durable enqueue is the default) or atomically publish a
complete JSON file to `data/inbox/`. Write `.partial`, then rename on the same
filesystem; never stream into an inbox `.json` file.

```text
data/
  catalog.sqlite3     Versioned metadata, observations, events/history, queue
  rasters/            Content-addressed numerical arrays, SHA-256 checksums
  inbox/              Complete input JSON files waiting for staging
  processed/          Inputs accepted into the durable queue (not proof of success)
  failed/             Invalid inputs rejected before queueing
```

Once accepted, tasks survive process restarts. Transient failures retry with
backoff; permanent validation/identity conflicts fail immediately. Expired worker
leases can replay work; scene ingestion is idempotent. Failed tasks require an
explicit retry in Activity or the API. This is at-least-once delivery, not a
claim of cross-resource exactly-once execution. Limits are 100 sites, 200 scenes
per site, 1,000 pending queue tasks, and 4 MiB per request.

## Verification and recovery

```bash
python -m pytest
python -m compileall -q vidra examples tests
python -m vidra --integrity
python -m vidra --backup backups/research-snapshot
python -m vidra --restore backups/research-snapshot --data recovered-data
```

Backups include a consistent catalog snapshot and all referenced raster arrays;
pending queue payloads are inside the catalog. Unqueued inbox files and input
archives are excluded. Backup destinations must be new and outside active data.
Restore verifies hashes, SQLite integrity, and referenced rasters before publishing
a new data directory. Use only trusted backups; checksums are not signatures.
These existing backups do not capture the added identity, model, provenance or
webhook/control stores. Stop and back up those separately; see `deploy/README.md`.

**174 pytest cases pass; 2 external acceptance tests are skipped** at this release checkpoint. Tests cover legacy
migration, modular contracts, chronology, snapshot consistency, replay, lease
recovery, review history, role checks, backup/restore, masks, export, and provider
errors. They are software checks, **not remote-sensing accuracy results**.

The installed Deno runtime executes 21 JavaScript regressions inside two of
those pytest cases, including access changes, UI role/busy states, and immediate
sign-out clearing. No browser is installed: DOM-fixture tests and module checks
are not visual/browser acceptance. `tests/test_live_integration.py` also exercises
the actual authenticated server, automatic worker, and backup/restore CLI.
See `docs/VERIFICATION.md` for exact results and remaining gates.

## Documentation

- `docs/PRODUCTION_STATUS.md`: new components, commands, integration gaps and external gates.
- `deploy/README.md`: optional services, secrets, delivery and recovery boundaries.
- `IMPLEMENTATION_PLAN.md`: delivered work and production acceptance gates.
- `docs/ARCHITECTURE.md`: module contracts and consistency model.
- `docs/COMPLETION_MATRIX.md`: implemented, partial, and externally blocked scope.
- `docs/DATA_CONTRACT.md`: real/prepared input and example generation.
- `docs/OPERATIONS.md`: API catalog, queue, roles, migration, backup/recovery.
- `docs/EVALUATION.md`: supplied-label metric contract and scientific caveats.
- `docs/VERIFICATION.md`: executed checks and remaining validation gates.

No existing LaTeX content was edited or restored.