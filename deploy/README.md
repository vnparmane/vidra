# Optional service infrastructure

These are operator templates, not evidence of a deployed/accepted system. The
workspace has no Docker, PostgreSQL, S3, Qdrant, Rasterio, psycopg or boto3. Nothing
is downloaded or installed by the application. Core requirements describe the
existing Python runtime; optional service drivers must be provisioned elsewhere.

1. Supply reviewed image digests and secrets through your secret manager. Run
   `docker compose -f deploy/compose.services.yaml config` then `up -d` in a
   Docker-equipped environment. Do not expose database/vector ports publicly.
2. Use the migrator account only for `PostgisCatalog.migrate()`. Create a separate
   application role with SELECT/INSERT/UPDATE/DELETE on `ew_*` tables, USAGE on
   schema public, no superuser/BYPASSRLS/DDL privileges. It must not own tables.
   Each operation sets the transaction-local tenant. Run the external acceptance
   test using the restricted role, never the migrator role.
3. Configure S3 encryption, versioning, access logging and least-privilege prefix
   policies for each tenant. The supplied lifecycle rule only aborts incomplete
   uploads. It deliberately does not delete referenced evidence or noncurrent
   versions. Define retention and legal holds with the data owner first.
4. Serve the Python tenant application on localhost using the production CLI.
   Keep one API process for each local runtime. The optional PostgreSQL task
   queue supports separate consumers; it does not make the SQLite event engine
   horizontally distributed. Provision a TLS/auth-aware gateway and review host,
   origin, quota, upload, proxy, audit and key handling before public deployment.
5. Scrape authenticated `/api/metrics` for catalog/queue/worker gauges. Configure
   alerts for worker errors, growing backlog and resource usage in your monitoring
   system. Request latency histograms/tracing and measured SLOs remain required.
6. Back up each tenant's catalog/raster store using the existing CLI, plus control
   databases, model artifacts, preprocessing records and outbox separately while
   stopped. Existing local backup commands do not capture those added components.
   PostgreSQL PITR, S3 version recovery and Qdrant snapshot restore need independent
   volume-scale drills. Never infer disaster recovery from a template.

Webhooks: configure an HTTPS destination and `EARTHWATCH_WEBHOOK_SECRET` in the
operator environment. Schedule `deliver-once` regularly; each invocation syncs
up to 1000 durable source alerts then attempts one delivery. Receiver verifies
HMAC-SHA256(timestamp + '.' + exact body), accepts a bounded timestamp skew and
persists `Idempotency-Key`. Delivery is at least once, not exactly once. Configure
outbound egress/DNS policy: operator destinations are trusted, not public inputs.