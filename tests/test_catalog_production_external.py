import os
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

from earthwatch.demo import scene_payload
from earthwatch.domain.errors import Conflict
from earthwatch.domain.models import SceneInput, SiteInput
from earthwatch.production.analyst_catalog import PostgisAnalystRepository
from earthwatch.production.catalog_runtime import PostgisCatalogWorkspaces, publish_prepared_scene
from earthwatch.production.object_store import S3ObjectStore
from earthwatch.production.postgis import PostgisCatalog
from earthwatch.production.outbox import CatalogOutbox
from earthwatch.services.catalog.analysis_runs import AnalysisRequest, AnalysisReview
from earthwatch.services.catalog.catalog_contracts import CatalogSearchInput, EditInvestigationInput, RefreshAnalysisInput, RefreshEvidenceInput, SaveInvestigationInput
from earthwatch.composition import Store


def test_real_postgis_s3_catalog_lifecycle(workspace):
    pytest.importorskip("psycopg", reason="Live catalog acceptance requires psycopg, migrated PostGIS and S3")
    boto3 = pytest.importorskip("boto3", reason="Live catalog acceptance requires boto3")
    dsn = os.environ.get("EARTHWATCH_TEST_POSTGRES_DSN")
    bucket = os.environ.get("EARTHWATCH_TEST_S3_BUCKET")
    if not dsn or not bucket:
        pytest.skip("Set disposable EARTHWATCH_TEST_POSTGRES_DSN and EARTHWATCH_TEST_S3_BUCKET to run live acceptance")
    tenant, other = "catalog-" + uuid4().hex, "catalog-" + uuid4().hex
    catalog = PostgisCatalog(dsn)
    with catalog.transaction(tenant) as connection:
        role = connection.execute("SELECT rolsuper,rolbypassrls FROM pg_roles WHERE rolname=current_user").fetchone()
        assert not role["rolsuper"] and not role["rolbypassrls"]
        tables = connection.execute("""SELECT relrowsecurity,relforcerowsecurity,pg_get_userbyid(relowner)=current_user AS owned
            FROM pg_class WHERE relname IN ('ew_catalog_scopes','ew_catalog_assets','ew_catalog_observations',
            'ew_catalog_investigations','ew_catalog_versions','ew_catalog_memberships','ew_catalog_outbox',
            'ew_catalog_deliveries','ew_catalog_series','ew_catalog_investigation_views',
            'ew_catalog_analysis_runs','ew_catalog_analysis_run_events','ew_catalog_analysis_run_reviews',
            'ew_catalog_analysis_refresh_requests')""").fetchall()
        assert len(tables) == 14 and all(row["relrowsecurity"] and row["relforcerowsecurity"] and not row["owned"] for row in tables)
    object_client = boto3.client("s3")
    objects = S3ObjectStore(bucket, tenant, client=object_client)
    repository = PostgisAnalystRepository(catalog, tenant)
    source = Store(workspace)
    site = source.create_site(SiteInput(name="Storage acceptance fixture", bbox=[1, 1, 2, 2]))
    scene = source.ingest(SceneInput.model_validate(scene_payload(site, 0, size=8)))["scene"]
    checksum = scene["storage_checksum"]
    checksums = {checksum}
    try:
        assert not publish_prepared_scene(source, scene["scene_id"], repository, objects)["duplicate"]
        assert publish_prepared_scene(source, scene["scene_id"], repository, objects)["duplicate"]
        workspaces = PostgisCatalogWorkspaces(PostgisCatalog(dsn), bucket, object_client=object_client)
        service = workspaces.get(tenant)
        assert service.search(CatalogSearchInput(synthetic=True, bbox=[1, 1, 2, 2])).total == 1
        assert workspaces.get(other).search(CatalogSearchInput(synthetic=None)).total == 0
        assert service.preview(scene["scene_id"]) == source.imagery.preview(scene["scene_id"])
        payload = SaveInvestigationInput(request_id=uuid4(), title="Storage fixture", scene_ids=[scene["scene_id"]])
        with ThreadPoolExecutor(max_workers=2) as executor:
            saved = list(executor.map(lambda sequence: workspaces.get(tenant).save(payload, "Reviewer"), range(2)))
        assert saved[0] == saved[1]
        edit = EditInvestigationInput(expected_revision=1, title="Revised")

        def revise(sequence):
            try:
                return workspaces.get(tenant).edit(saved[0].investigation_id, edit, "Reviewer").revision
            except Conflict:
                return "conflict"

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(revise, range(2)))
        assert results.count(2) == results.count("conflict") == 1
        reopened = PostgisCatalogWorkspaces(PostgisCatalog(dsn), bucket, object_client=boto3.client("s3")).get(tenant)
        assert reopened.export(saved[0].investigation_id, 1)["investigation"] == saved[0]
        with catalog.transaction(tenant) as connection:
            assert connection.execute("SELECT count(*) AS count FROM ew_catalog_outbox WHERE tenant_id=%s", (tenant,)).fetchone()["count"] == 3
        with catalog.transaction(other) as connection:
            assert connection.execute("SELECT count(*) AS count FROM ew_catalog_observations WHERE tenant_id=%s", (tenant,)).fetchone()["count"] == 0
        outbox = CatalogOutbox(repository)
        assert outbox.status()["undispatched"] == 3
        for sequence in range(3):
            assert outbox.once()["state"] == "complete"
        assert outbox.once()["state"] == "idle"
        assert outbox.status()["counts"]["complete"] == 3
        assert outbox.series(site["site_id"])["items"][0]["observation_count"] == 1
        run = service.analysis.request(saved[0].investigation_id, AnalysisRequest(investigation_revision=1), "Analyst")
        assert service.analysis.once()["state"] == "complete"
        completed = reopened.analysis.repository.get(run["run_id"])
        assert completed["result"]["outcome"] == "UNCERTAIN" and completed["source_revision_stale"]
        review = AnalysisReview(result_digest=completed["result_digest"], expected_review_revision=0,
                                decision="uncertain", note="Storage fixture only")
        reopened.analysis.repository.review(run["run_id"], review, "Reviewer")
        assert reopened.analysis.repository.export(run["run_id"], 1)["run"]["review"]["actor"] == "Reviewer"
        with catalog.transaction(other) as connection:
            assert connection.execute("SELECT count(*) AS count FROM ew_catalog_analysis_runs WHERE tenant_id=%s", (tenant,)).fetchone()["count"] == 0
        arrival = source.ingest(SceneInput.model_validate(scene_payload(site, 1, size=8)))["scene"]
        checksums.add(arrival["storage_checksum"])
        publish_prepared_scene(source, arrival["scene_id"], repository, objects)
        preview = reopened.preview_refresh(saved[0].investigation_id)
        assert len(preview.candidates) == 1
        refreshed = reopened.refresh(saved[0].investigation_id,
                                     RefreshEvidenceInput(expected_revision=2, preview_digest=preview.preview_digest,
                                                          scene_ids=[arrival["scene_id"]], note="Include arrived fixture"), "Reviewer")
        assert refreshed.revision == 3 and len(refreshed.observations) == 2
        assert reopened.get(saved[0].investigation_id, 1) == saved[0]
        with catalog.transaction(tenant) as connection:
            assert connection.execute("SELECT count(*) AS count FROM ew_catalog_memberships WHERE tenant_id=%s AND investigation_id=%s",
                                      (tenant, saved[0].investigation_id)).fetchone()["count"] == 2
        assert outbox.once()["state"] == "complete"
        assert outbox.once()["state"] == "complete"
        assert outbox.once()["state"] == "idle"
        next_arrival = source.ingest(SceneInput.model_validate(scene_payload(site, 2, size=8)))["scene"]
        checksums.add(next_arrival["storage_checksum"])
        publish_prepared_scene(source, next_arrival["scene_id"], repository, objects)
        proposal = reopened.preview_refresh(saved[0].investigation_id)
        combined = RefreshAnalysisInput(request_id=uuid4(), expected_revision=3, preview_digest=proposal.preview_digest,
                                        scene_ids=[next_arrival["scene_id"]], note="Queue after refresh")
        with ThreadPoolExecutor(max_workers=2) as executor:
            receipts = list(executor.map(lambda sequence: workspaces.get(tenant).refresh_and_analyze(saved[0].investigation_id, combined, "Analyst"), range(2)))
        assert receipts[0] == receipts[1] and receipts[0].investigation.revision == 4
        assert reopened.refresh_receipt(saved[0].investigation_id, combined.request_id) == receipts[0]
        assert reopened.analysis.repository.get(receipts[0].run_id)["state"] == "queued"
        with catalog.transaction(other) as connection:
            assert connection.execute("SELECT count(*) AS count FROM ew_catalog_analysis_refresh_requests WHERE tenant_id=%s", (tenant,)).fetchone()["count"] == 0
    finally:
        with catalog.transaction(tenant) as connection:
            for table in ("ew_catalog_analysis_refresh_requests", "ew_catalog_analysis_run_reviews", "ew_catalog_analysis_run_events", "ew_catalog_analysis_runs",
                          "ew_catalog_deliveries", "ew_catalog_series", "ew_catalog_investigation_views",
                          "ew_catalog_outbox", "ew_catalog_memberships", "ew_catalog_versions", "ew_catalog_investigations",
                          "ew_catalog_observations", "ew_catalog_assets", "ew_catalog_scopes"):
                connection.execute("DELETE FROM " + table + " WHERE tenant_id=%s", (tenant,))
        for checksum in checksums:
            object_client.delete_object(Bucket=bucket, Key=objects._key(checksum))