# ADR 0001: modular application and explicit catalog modes

- Date: 2026-09-15
- Status: Accepted; retrospective baseline record
- Scope: application composition and analyst experience

## Context

The full-product design has several logical planes, but the repository currently
provides a modular local application and a fixture analyst shell. Splitting every
plane into a service would add deployment costs before integration is proven.
Treating fixture event contracts as the catalog would require inventing events
for observations that have no change conclusion.

## Decision

Keep one modular FastAPI application with explicit domain/services/repository
boundaries and separate worker processes. Keep `/analyst` fixture event workflows
separate from `/catalog` observation/saved-investigation workflows. Extend existing
contracts additively instead of disguising one data mode as another.

Keep SQLite/prepared-grid storage as the default working local adapter. Select
remote catalog storage explicitly at application composition, never as an implicit
fallback or by accepting provider URLs/tenants from a browser payload. Share
investigation revision rules and raster decoding/rendering between adapters.

## Alternatives

- Replace the local application immediately: rejected because operational data,
  service provisioning and event migration are not ready.
- Turn every plane into a microservice: deferred until isolation or measured
  throughput justifies it.
- Adapt catalog observations into synthetic change events: rejected because
  discovery evidence is not a change conclusion.

## Consequences and evidence

Local and remote catalog modes have the same observation/investigation API shape;
the workspace reports its active storage mode. Machine events and reviews retain
their separate existing contracts. Selecting remote catalog storage does **not**
move legacy event, queue, ingestion, identity or recovery routes to PostGIS.

Code: `earthwatch/api/app.py`, `earthwatch/api/routes/analyst_catalog.py`,
`earthwatch/domain/investigations.py`, `earthwatch/storage/grid_codec.py`.
Tests: `tests/test_modularity.py`, `tests/test_analyst_catalog.py`,
`tests/test_catalog_production.py`.

## Remaining gates

Full event/unit-of-work migration, Next.js/MapLibre and graphical browser
acceptance remain open. See `FULL_PRODUCT_IMPLEMENTATION_PLAN.md` at the repo root.