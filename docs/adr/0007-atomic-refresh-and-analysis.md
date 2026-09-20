# ADR 0007: atomic evidence refresh and durable analysis submission

- Date: 2026-09-17
- Status: Accepted; experimental implementation; live-service acceptance open
- Builds on: ADRs 0005–0006
- Resolves: the deferred transaction contract for an explicitly requested combined refresh/submission; automatic monitoring remains deferred

## Context

The analyst can already accept new observations and separately queue analysis.
Those actions intentionally preserve old evidence, but two independent HTTP
writes can leave an accepted revision without a queued run. A lost response can
also leave the client unsure whether retrying will duplicate work. The next slice
needs an explicit combined command, not silent automatic reanalysis on arrival.

## Decision

Add a separate analyst-authorized `evidence-refresh-analysis` command carrying
ADR 0006's expected revision, preview digest, selected scene IDs and rationale,
plus a client-generated request UUID. Leave the existing refresh-only and
analysis-only commands unchanged.

Use one metadata write transaction for authoritative preview validation, new
membership/current/archived investigation revision, queued analysis run, linked
run history and durable request receipt. PostGIS also includes the investigation
outbox write in this transaction. The run pins the exact newly archived snapshot
and processor manifest. No imagery read, model inference, derived-artifact write
or worker execution occurs during this transaction.

Expose a narrow `refresh_in_transaction` repository operation and reuse the
analysis repository's existing transaction and run-submission implementation.
The application verifies that both services share the same repository instance;
a mismatched local/remote/tenant composition fails closed. It does not coordinate
separate databases or imply an S3/PostGIS distributed transaction.

SQLite migration 5 and an additive forced-RLS PostGIS table persist request
receipts. Each receipt has a tenant-scoped request key, canonical request digest,
authenticated actor, timestamp, archived investigation revision and run ID, with
foreign keys to the revision and run. Selected IDs are canonicalized as an
unordered set. Bind the digest to the investigation, actor and validated request
content; do not bind it to whichever processor happens to be installed on retry.

Check for a committed matching receipt before validating a fresh preview or
resolving the processor manifest. An identical retry returns the original
receipt, even after worker completion, later source edits or processor changes.
Reusing a request key with different content or actor returns 409. A failed
transaction leaves no receipt and no partial revision/job/history. Concurrent
duplicates serialize through SQLite's write transaction or the existing PostGIS
tenant scope lock. Bound receipts to 1000 per tenant alongside existing run limits.

Receipt responses contain immutable evidence and run references, not a promised
current run state. A separate authenticated GET recovers the receipt by
investigation/request ID. Consult the run resource for queued/running/failed/
completed state. Replaying a receipt neither retries a failed job nor upgrades
its pinned processor. No destructive receipt pruning is introduced: expiry would
change the idempotency guarantee and requires a future retention decision.

## Alternatives

- Refresh, then submit via a second write: retained as two explicit existing actions, but rejected for the new combined command because partial success is ambiguous.
- Queue via an in-memory callback after commit: rejected because a process crash can lose submission.
- Revalidate a completed request against today's preview or model: rejected because a valid retry would fail or bind different evidence.
- Execute analysis inside the transaction: rejected because it holds metadata locks across slow processing and bypasses durable worker semantics.
- Introduce an implicit monitoring subscription: deferred; this command requires an explicit analyst selection and does not change arrival behavior.

## Consequences and evidence

The `/catalog` UI offers **Append and queue analysis** separately from append-only.
It retains a request UUID for unchanged retries after a network failure and shows
the receipt/run identity after confirmation. Private retry state is cleared when
changing investigation or credentials. Browser reload clears in-memory retry
state; callers must retain the displayed request ID to use the recovery endpoint,
or inspect saved revisions and runs. No bearer credentials are persisted.

Code: `earthwatch/repositories/analysis_runs.py`, local/PostGIS analyst repository
transaction helpers, SQLite/PostGIS workflow schemas, catalog service/contracts,
API/security and catalog browser module. `tests/test_atomic_refresh.py` covers
actual local rollback, concurrency, replay, quota rejection, migration and
backup/recovery; its scripted PostgreSQL case checks statement/rollback contracts,
not executed locking or RLS. Existing tenant/role and frontend tests are extended.

The live-service gate now includes the receipt table and concurrent combined
requests, but remains open without approved drivers/services. Scientific accuracy,
browser accessibility, production load/security/recovery and full native-raster
workflows remain unaccepted. See `ATOMIC_REFRESH_INCREMENT.md` and
`VERIFICATION.md`; this ADR does not close a full-product phase.