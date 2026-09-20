# ADR 0004: durable, fenced outbox projections

- Date: 2026-09-15
- Status: Accepted; implemented with portable tests; live-service acceptance open
- Builds on: ADRs 0002–0003
- Supersedes: the deferred-consumer portion of ADR 0003 only

## Context

Verified publication already commits observation/investigation metadata and an
outbox record together. A downstream projection needs durable progress, retries
and lease ownership. Advancing a timestamp or sequence watermark alone can miss a
transaction that allocated an earlier identifier but committed later.

## Decision

Use a tenant/consumer/record delivery ledger. Each bounded dispatch pass inserts
previously unseen subscribed records by membership, not a high-water timestamp.
`temporal-v1` handles observation publication and investigation revision events.
The ledger supports queued, running, retry, complete and failed states, three
attempts, DB-clock leases, randomized ownership tokens and bounded retry backoff.
Operators can explicitly retry a failed delivery. Error records contain types,
not exception strings that could contain credentials or endpoints.

Compute projections from current authoritative records. Observation arrival
rebuilds compatible metadata series for the affected site; investigation delivery
projects its current revision, not the potentially old revision in the message.
Thus out-of-order delivery cannot regress the current projection. Saved
investigation membership remains pinned; no arrival silently edits it or starts
an analysis run. This is site-local metadata recomputation, not patch-level
incremental scientific analysis or a vector-index consumer.

Projection writes and the acknowledgment share one database transaction. Verify
the ownership token and live DB-clock lease both before processing and in the
final acknowledgment predicate. If final acknowledgment fails, roll back all
projection effects. Tenant scope-row locking deliberately serializes metadata
writes within a tenant; raster/model computation is not performed under this lock.

Expose consumer counts and undispatched records. Keep source outbox records and
failed deliveries; do not implement destructive pruning or claim exactly-once
execution. The consumer version is part of projection identity, allowing a future
new version to independently replay retained records.

## Alternatives

- Timestamp/sequence-only cursor: rejected because allocation and commit order can differ.
- In-memory acknowledgments: rejected because restart loses delivery state.
- Acknowledging separately from projection writes: rejected because partial failure leaves inconsistent progress.
- Automatically replacing saved selections: rejected because it changes pinned evidence.

## Consequences and evidence

Code: `earthwatch/production/outbox.py`, `workflow_schema.sql.txt`,
`earthwatch/domain/series.py`, catalog processing/series API routes and production
CLI `outbox-once`, `outbox-status`, `outbox-retry`.

`tests/test_catalog_outbox.py` checks parameterized SQL contracts, current-state
projection, acknowledgment fencing/rollback invocation and error redaction using
scripted clients. It does not execute PostgreSQL locking or SQL. The integrated
live-service test now checks dispatch/restart state and forced tenant RLS when
the approved services and restricted database roles are supplied.

Remaining gates: real concurrent worker/lease-expiry tests, deployment migration
and grants, throughput/backlog limits, sustained projection latency, tombstones,
retention, cross-store reconciliation and vector-index consumers. Current
observations are immutable and have no deletion endpoint; projection deletion
semantics must be designed before adding one.