# Architecture decision records

Maintain this index whenever an architectural boundary, authoritative store,
transaction guarantee, security boundary or operational assumption changes.

An **Accepted** ADR records the engineering decision implemented in this repo;
it does not mean production acceptance, scientific validation, security approval
or official PS compliance. Those require the separate evidence gates.

| ADR | Decision | Status | Date |
| --- | --- | --- | --- |
| 0001 | Preserve the modular application and separate fixture/local/remote catalog modes | Accepted | 2026-09-15 |
| 0002 | Opt-in tenant-scoped PostGIS/S3 prepared-grid catalog | Accepted; external acceptance open | 2026-09-15 |
| 0003 | Verify objects before transactional metadata/outbox publication | Accepted; consumer deferral superseded by 0004 | 2026-09-15 |
| 0004 | Durable per-record outbox delivery and fenced projections | Accepted; live acceptance open | 2026-09-15 |
| 0005 | Snapshot-bound analysis, immutable artifacts and revision-pinned review | Accepted; experimental | 2026-09-15 |
| 0006 | Analyst-approved evidence refresh with transactional preview validation | Accepted; experimental | 2026-09-15 |
| 0007 | Atomic evidence refresh and analysis submission with durable receipts | Accepted; experimental | 2026-09-17 |

Files: `0001-modular-application-and-catalog-modes.md`,
`0002-postgis-s3-catalog.md`, `0003-publication-and-outbox.md`,
`0004-fenced-outbox-projections.md`, `0005-pinned-analysis-and-review.md`,
`0006-explicit-evidence-refresh.md`, `0007-atomic-refresh-and-analysis.md`.

## Maintenance policy

1. Use the next sequential number and a descriptive filename; never renumber.
2. Include date/status, context, decision, alternatives, consequences, code and
   evidence references, and remaining acceptance gates.
3. Treat accepted decisions as historical records. A changed decision gets a new
   ADR that identifies the old ADR as superseded; update both statuses and index.
4. Update implementation/evidence references without rewriting the historical
   rationale. Record uncertain or deferred capabilities explicitly.
5. Keep execution status in the increment/verification documents, not in claims
   that an ADR or an injected-client test proves a production deployment.

ADR 0001 is a retrospective record of existing implementation, not a claim that
it received a separate historical review. ADRs 0002–0003 record the catalog bridge;
ADRs 0004–0005 record its downstream workflow increment; ADR 0006 extends it with
explicit evidence refresh. ADR 0007 adds the separately requested atomic
refresh/submission command and receipt recovery contract.