# ADR 0003: verified object publication and transactional outbox

- Date: 2026-09-15
- Status: Accepted; downstream-consumer deferral superseded by ADR 0004
- Builds on: ADRs 0001–0002

## Context

PostgreSQL and object storage do not share the application's database transaction.
A crash or retry must not publish a catalog reference before its object is
available, duplicate a saved investigation, or overwrite an existing conclusion.
The first bridge publishes explicitly selected existing prepared-grid observations;
it is not a raw satellite ingestion pipeline.

## Decision

The operator publisher reads bounded source bytes, validates the recorded checksum
and grid, uploads to the authenticated tenant's checksum-addressed S3 key, and
reads the object back for verification. Only then does it publish immutable asset
and observation metadata plus a durable outbox record in one PostgreSQL transaction.
The source record remains unchanged and its original digest/storage reference are
retained as lineage. Legacy inputs without a recorded checksum are rejected.

Replaying the same observation is idempotent; conflicting immutable metadata fails.
Repeated save request IDs must bind the same normalized payload and actor. Saved
investigation edits compare the expected revision before changing anything, then
archive the snapshot and outbox record atomically. These rules are shared with
the local adapter where applicable. No exactly-once delivery claim is made.

Do not delete uploaded objects on database failure: the object could be reused by
a successful retry or another observation. Such unreferenced objects require a
future inventory/reconciliation and retention policy. Do not implement destructive
garbage collection merely to make the first bridge appear complete.

## Alternatives

- Publish metadata before uploading: rejected; it exposes incomplete evidence.
- Upload within a long database transaction: rejected; it holds locks across
  network work without making S3 transactional.
- Delete objects whenever a catalog write fails: rejected; it risks deleting
  shared/committed evidence.
- Claim exactly-once distributed execution: rejected; deterministic identities and
  idempotent effects are the implemented guarantees.

## Consequences and evidence

Update, 2026-09-15: ADR 0004 adds a durable `temporal-v1` delivery ledger and fenced
metadata projections. The following paragraph records the original boundary;
it is no longer the current consumer implementation status. Vector updates and
automatic temporal reanalysis remain deferred.

The outbox currently records `observation_published` and `investigation_revision`.
There is **no dispatcher, consumer cursor, vector update, automatic temporal
reanalysis or delivery acknowledgment** for this outbox yet. Retain its records;
the next downstream increment must add durable consumer/checkpoint semantics.

Only a single observation is published per CLI command. Bulk backfill/checkpoints,
old investigation import, full COG conversion, distributed worker fencing and
measured ingest-to-search/event latency remain separate work.

Code: `earthwatch/production/catalog_runtime.py`, `analyst_catalog.py`,
`catalog_schema.sql.txt`; shared rules: `earthwatch/domain/investigations.py`.
Tests: `tests/test_catalog_production.py` injects publication/outbox failures and
checks scope/replay contracts. `tests/test_catalog_production_external.py` exercises
actual replay, concurrent saves/edits, foreign-tenant reads, reopened exports and
outbox counts when provisioned; it is skipped without real services.

The S3 adapter uses immutable keys and checksum verification, not explicit S3
VersionId snapshots. Bucket-level policy, versioning and restore acceptance are
operator gates; no global PostgreSQL/S3 recovery guarantee is established here.