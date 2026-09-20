# ADR 0006: explicit, revision-safe evidence refresh

- Date: 2026-09-15
- Status: Accepted; implemented for local and opt-in remote prepared-grid catalogs; live-service acceptance open
- Builds on: ADRs 0003–0005; does not supersede their immutable-evidence decisions

## Context

An observation arriving after an investigation was saved does not belong to that
pinned snapshot. The analyst needs to discover and deliberately incorporate new
evidence, including older acquisitions arriving late. Replacing a saved selection
automatically would change the context of historical runs and reviews. Replaying
the original search is also ambiguous: it may have been paginated or have a fixed
date range, and the analyst may have selected only some of its results.

## Decision

Provide an explicit preview followed by an authenticated acceptance operation.
Preview searches the authoritative catalog at sites represented by the pinned
observations, not an asynchronous projection or the fixture backend. Candidates
must match a pinned site's sensor, grid, CRS, bbox, band set, processing level and
synthetic label. They must have a recorded checksum and not share a UTC day with
an already pinned observation in that compatible series. Report incompatible,
missing-checksum and same-day exclusions separately. Do not present metadata
compatibility as measured registration, verified source authenticity or usable
scientific evidence.

The policy is `compatible-pinned-series-v1`. Saved search filters remain historical
context and are not reapplied; the API/UI disclose that behavior. Include later
acquisitions and backfills/gaps, ordered by acquisition time and identifier.
Bound the authoritative scan at 10000 observations and the candidate set at 200.
Exceeding either bound rejects the preview rather than silently truncating it.

A preview digest binds the policy, investigation/revision, pinned metadata and
complete eligible candidate metadata. Acceptance supplies that digest, the
expected investigation revision, explicitly selected candidate IDs and a rationale.
Recompute the preview inside the write transaction. Changed eligible candidates
or revisions cause 409; irrelevant excluded arrivals do not change the digest.
Validate the combined 200-observation limit and reject selecting multiple new
observations on the same UTC day within a compatible series.

Append observations in a new investigation revision; never remove or rewrite old
snapshots. Record the selected IDs, previous revision, preview digest, policy and
rationale. Record metadata-derived baseline membership changes so a backfill's
potential impact is visible, not mistaken for actual raster analysis. Actor and
time use the authenticated mutation context. Subsequent title/notes edits clear
the current revision's evidence-update marker while retaining it in history.

Use the existing SQLite write transaction or PostGIS tenant scope-row transaction.
In PostGIS, new memberships, updated current snapshot, archived revision and
outbox event commit together. No new database migration is necessary. Publication
and refresh writers must use these adapters' shared locking convention.

Do not automatically queue or mutate analysis. Existing runs/reviews retain their
input/result identities and report a stale source revision through ADR 0005's
existing contract. The analyst can explicitly queue the newly displayed revision.
This separates acceptance of evidence from acceptance of a machine conclusion.

## Alternatives

- Silently union every arrival into saved investigations: rejected; historical evidence becomes mutable and scope changes without analyst approval.
- Replay saved filters: rejected as the implicit default because pagination/date constraints and manual selections do not define a monitoring policy.
- Accept a client-generated replacement scene list: rejected; it could remove pinned evidence or bypass candidate compatibility checks.
- Trust a preview generated before a concurrent catalog update: rejected; acceptance must validate authoritative state under the write transaction.
- Auto-run analysis after a successful HTTP refresh: deferred; doing it as a separate untracked write creates partial-success ambiguity. Future subscription scheduling needs its own durable contract.

## Consequences and evidence

Extension, 2026-09-17: ADR 0007 supplies a separate, explicitly requested atomic
refresh-and-analysis command with durable retry receipts. The original
refresh-only endpoint and its 409-on-replay behavior remain unchanged; neither
command is an automatic monitoring subscription.

GET `/api/analyst/investigations/{id}/evidence-preview` is viewer-readable. POST
`/api/analyst/investigations/{id}/evidence-refresh` requires analyst rights and
server-derived actor identity. Unknown/foreign investigations remain inaccessible.
The UI clears previews/selections on investigation or credential changes and
does not permit applying a preview against an older displayed revision.

Repeated acceptance of an already applied preview returns 409, not another
revision. After an ambiguous network response, reload the investigation/history
before retrying. Existing exports retain their archived membership; the additive
`evidence_update` contract is null for older snapshots and ordinary metadata edits.

Code: `earthwatch/domain/evidence_refresh.py`, local/PostGIS analyst repositories,
catalog contracts/service/API and `earthwatch/web/catalog/app.js.txt`.
`tests/test_evidence_refresh.py` covers real local mutation/restart, prior-run and
review preservation, backfill baseline effects, concurrent acceptance, bounds,
exclusions and rollback. Scripted PostgreSQL tests check transactional statement
contracts, not executed SQL or locks. The provisioned live-service gate has been
extended but remains open without drivers/services. Frontend runtime tests check
preview binding and clearing, not graphical browser/accessibility acceptance.

Remaining work: monitoring subscriptions, automatic affected-run scheduling,
large-corpus indexed candidate planning, generalized AOI/window selection, native
imagery validation and live concurrency/recovery. This increment does not close
the full temporal-engine or full-product acceptance gates.