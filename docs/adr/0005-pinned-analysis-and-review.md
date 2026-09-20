# ADR 0005: snapshot-bound analysis runs and review

- Date: 2026-09-15
- Status: Accepted; experimental prepared-grid implementation; scientific and production acceptance open
- Builds on: ADRs 0001–0004

## Context

The stored catalog can preserve and reopen evidence, but an investigation is not
an analysis result. The fixture shell's conclusions must never fill this gap.
Processing must survive retry/restart, preserve input identity, and distinguish
machine spectral hypotheses from human decisions and operational events.

## Decision

Introduce separate persistent analysis-run, history and review repositories.
SQLite migration 4 provides the local implementation; tenant-scoped PostGIS tables
use the same repository behavior through the existing transaction adapter.
Requests pin an archived investigation revision, complete observation snapshots,
input raster checksums and a processor manifest. The manifest records policy,
source-code digests, input contract and Python/NumPy runtime versions. The run ID
is a digest of this specification; repeated identical requests return the same
run. A processor/runtime change requires a new run, never reinterpretation of an
old queued specification.

Run computation outside metadata transactions. Lease-based claims, heartbeats,
three attempts, bounded retries and a five-minute cooperative work budget govern
execution. Cancellation fences the existing worker. Publication checks live
ownership again in its final conditional update; expired/replaced workers cannot
commit results. Metadata history records requests, claims, completion, failures,
manual retries, cancellation and review. Timings belong to execution history,
not the reproducible scientific-result digest.

Group only matching site/sensor/grid/CRS/band/processing-level/synthetic metadata.
Normalize timestamps to UTC; reject duplicate acquisition days per compatible
series. Recompute quality from verified input arrays rather than trusting catalog
summaries. Use the existing versioned optical spectral persistence algorithm,
not an invented learned model. Expose `CHANGE_SUPPORTED`, `NO_CHANGE_DETECTED`
and `UNCERTAIN`; processing failure is a job state, not no-change evidence.
Do not infer an exact occurrence date or last unchanged acquisition from an
averaged baseline. Do not claim independently measured registration or calibrated
probability. These runs do not publish to the operational event repository.

Write bounded boolean-mask archives under immutable checksum identities, verify
them, then commit result references. Local artifacts live in
`analysis_artifacts/`; remote artifacts use the existing tenant/checksum S3 blob
namespace, not a new unverified object adapter. Failed publication may leave
unreferenced artifacts; retain and reconcile them rather than deleting shared
objects. Local backup, restore and reconciliation include referenced completed-run
artifacts. Restore records active-run requeueing and clears obsolete leases.

Human review binds a completed result digest and expected review revision. Append
decisions rather than overwrite them. Actor identity comes from authentication.
Flag runs whose parent investigation has advanced; do not erase their review.
Export a consistent snapshot with a specifically selected review revision;
revision zero explicitly pins no review. Omitted review selection means latest
within the export transaction. The UI pins its displayed review explicitly.

## Alternatives

- Reuse mock events or attach mutable output to investigation snapshots: rejected; it changes scientific meaning or immutable history.
- Compute during an API write transaction: rejected; it holds locks across slow processing and fails durable-job semantics.
- Let a worker's queue acknowledgment alone protect result publication: rejected; stale workers could commit before acknowledging.
- Treat a confirmed spectral rule or analyst review as independent labels: rejected; neither establishes scientific ground truth.

## Consequences and evidence

Extension, 2026-09-15: ADR 0006 adds explicit preview-and-accept evidence refresh.
Its new investigation revisions use the stale-source behavior here without
rewriting any existing run/review or automatically queueing replacement analysis.

Code: `earthwatch/repositories/analysis_runs.py`,
`earthwatch/services/analyst/analysis_runs.py`, `processing.py`,
`earthwatch/storage/analysis_artifacts.py`, `maintenance.py`, catalog API/UI and
the SQLite/PostGIS migrations.

Tests cover idempotent/concurrent request and review, stale source revisions,
cancel/replacement fencing, checksum errors, manifests, quality abstention,
same-runtime reproduction, role/tenant isolation, restart, artifact recovery and
frontend revision binding. Scripted SQL and the live-service gate are explicitly
distinguished. See `docs/WORKFLOW_INCREMENT.md` and `docs/VERIFICATION.md`.

Remaining gates: full-resolution COG inputs, sensor-specific registration/QC,
independent labels and calibrated models, production event linkage/migration,
distributed load/fault tests, browser accessibility acceptance and PostGIS/S3
backup/restore. The cooperative budget is not OS-level CPU/memory isolation.
Same-runtime deterministic reproduction is not scientific accuracy or cross-
hardware numerical reproducibility. No full-product phase is closed by this ADR.