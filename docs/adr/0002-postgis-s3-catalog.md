# ADR 0002: tenant-scoped PostGIS/S3 prepared-grid catalog

- Date: 2026-09-15
- Status: Accepted engineering decision; live-service acceptance open
- Builds on: ADR 0001

## Context

The previous slice persists saved investigations locally. The production adapter
package already provides PostGIS and S3 clients, but neither served the analyst
catalog. GIS/driver packages and actual service endpoints are not available in
this workspace. Missing COG preprocessing must not be represented as working.

## Decision

Add an opt-in `postgis-s3` catalog backend. PostGIS owns published prepared-grid
observations, asset metadata, investigation snapshots, revisions, membership
references and publication outbox records. S3 owns checksum-addressed grid bytes.
No raster bytes enter PostgreSQL. Continue to identify the representation as
`prepared-grid-npz`, with the existing four-band, 4–128 pixels per dimension and
4 MiB limits.

Preserve the original STAC scene/tile tables. Prepared observations use separate
`ew_catalog_*` tables because inventing mission/collection identities to import
legacy grids would produce false provenance. Future full-resolution observations
need a deliberate canonical identity/asset migration, not a silent reinterpretation.

The selected remote backend requires the existing authenticated tenant runtime.
Every request binds its repository and S3 prefix to that authenticated tenant.
All new tables use tenant-composite keys and forced row-level policies; membership
and asset foreign keys prevent deleting referenced evidence through ordinary SQL.
Use a non-owner, non-superuser, non-BYPASSRLS application role, separate from DDL.

Use short repeatable-read/read-only transactions for consistent count/page and
snapshot reads. Serialize this bounded adapter's writes with a tenant scope row
locked inside an explicitly read-committed transaction; quota, replay checks,
revision comparison, archive and outbox writes share that transaction. Connections
with autocommit enabled are rejected. All catalog writers must use this protocol.

## Alternatives

- Store imagery in PostgreSQL: rejected; it mixes raster bytes with catalog truth.
- Keep remote investigations over a silently local observation search: rejected;
  that makes storage authority and failure behavior ambiguous.
- Migrate all source ingestion/events now: deferred; it expands beyond a testable
  catalog slice and requires real GIS/runtime acceptance.
- Use per-investigation locks only: deferred; tenant-level locking also protects
  create/replay/quota races. It limits write throughput and needs measurement.

## Consequences and evidence

Remote failures return errors; they never return local or fixture results. The
local product, including existing saved investigations, remains intact. This is
**not** a cutover or a transfer of existing investigation/review histories.
Local backup/health commands do not cover remote state. Remote RLS, performance,
S3 permissions, restore and operator grants need separate acceptance.

Code: `earthwatch/production/catalog_schema.sql.txt`, `analyst_catalog.py`,
`catalog_runtime.py`; API composition: `earthwatch/api/app.py`.
Evidence: scripted SQL/S3 protocol checks in `tests/test_catalog_production.py`;
real-service gate in `tests/test_catalog_production_external.py`. Scripted checks
do not execute PostgreSQL SQL or prove RLS/concurrency behavior.

## References and remaining gates

PostgreSQL documentation explains snapshot isolation, row locking and the RLS
privilege exceptions that motivate the runtime/role constraints:

- https://www.postgresql.org/docs/current/transaction-iso.html
- https://www.postgresql.org/docs/current/explicit-locking.html
- https://www.postgresql.org/docs/current/ddl-rowsecurity.html
- https://www.psycopg.org/psycopg3/docs/basic/transactions.html

Provision actual PostGIS/S3 and restricted credentials; execute the external gate
and recovery/security tests before operational use. COGs, polygons beyond validated
non-antimeridian bounding boxes, multi-sensor analysis and full event migration
remain future work.