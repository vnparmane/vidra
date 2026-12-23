import io
import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from earthwatch.api.app import create_app
from earthwatch.common import fingerprint
from earthwatch.demo import scene_payload
from earthwatch.domain.errors import BackendUnavailable, Conflict, IntegrityFailure, NotFound
from earthwatch.domain.investigations import new_investigation
from earthwatch.domain.models import SceneInput, SiteInput
from earthwatch.production.analyst_catalog import PostgisAnalystRepository
from earthwatch.production.catalog_runtime import PostgisCatalogWorkspaces, S3PreparedGridStorage, publish_prepared_scene
from earthwatch.production.object_store import S3ObjectStore
from earthwatch.production.postgis import PostgisCatalog
from earthwatch.production.tenancy import TenantManager
from earthwatch.services.catalog.catalog_contracts import CatalogSearchInput, EditInvestigationInput, SaveInvestigationInput
from earthwatch.composition import Store


class Rows:
    def __init__(self, rows):
        self.rows = rows

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def __iter__(self):
        return iter(self.rows)


class ScriptedConnection:
    def __init__(self, steps):
        self.steps = list(steps)
        self.calls = []
        self.committed = False
        self.rolled_back = False

    def __enter__(self):
        return self

    def __exit__(self, kind, error, traceback):
        self.committed = kind is None
        self.rolled_back = kind is not None
        if kind is None:
            assert not self.steps, self.steps

    def execute(self, sql, parameters=()):
        sql = " ".join(sql.split())
        self.calls.append((sql, parameters))
        if sql.startswith("SET TRANSACTION") or "set_config(" in sql or "ew_catalog_scopes" in sql:
            return Rows([{"tenant_id": "alpha"}])
        expected, result = self.steps.pop(0)
        assert expected in sql, (expected, sql)
        if isinstance(result, Exception):
            raise result
        return Rows(result)


class MemoryObjects:
    def __init__(self):
        self.data = {}
        self.reads = []

    def put_object(self, **arguments):
        key = (arguments["Bucket"], arguments["Key"])
        if key in self.data:
            error = RuntimeError("already exists")
            error.response = {"Error": {"Code": "PreconditionFailed"}}
            raise error
        self.data[key] = arguments["Body"]

    def get_object(self, **arguments):
        key = (arguments["Bucket"], arguments["Key"])
        self.reads.append(key)
        data = self.data[key]
        return {"Body": io.BytesIO(data), "ContentLength": len(data)}


@pytest.fixture
def source(workspace):
    store = Store(workspace)
    site = store.create_site(SiteInput(name="Publication fixture", bbox=[1, 1, 2, 2]))
    scene = store.ingest(SceneInput.model_validate(scene_payload(site, 0, size=8)))["scene"]
    return store, scene


def repository(steps, tenant="alpha"):
    connection = ScriptedConnection(steps)
    return PostgisAnalystRepository(PostgisCatalog(connect=lambda: connection), tenant), connection


def test_publication_verifies_bytes_before_metadata_and_is_replay_safe(source):
    store, scene = source
    client = MemoryObjects()
    objects = S3ObjectStore("fixture-bucket", "alpha", client=client)
    published = {}

    def publish(document, asset):
        assert objects.get(asset["checksum"]) == store.storage.path(scene["storage_uri"]).read_bytes()
        duplicate = bool(published)
        if published:
            assert document == published["document"]
        published.update(document=deepcopy(document), asset=asset)
        return {"duplicate": duplicate, "scene_id": document["scene_id"]}

    target = SimpleNamespace(tenant="alpha", publish=publish)
    assert not publish_prepared_scene(store, scene["scene_id"], target, objects)["duplicate"]
    assert publish_prepared_scene(store, scene["scene_id"], target, objects)["duplicate"]
    assert store.catalog.scene(scene["scene_id"]) == scene
    assert published["document"]["digest"] == scene["digest"]
    assert published["document"]["source_storage_uri"] == scene["storage_uri"]
    assert len(client.data) == 1
    assert S3PreparedGridStorage(objects).read(published["asset"]["storage_uri"], published["asset"]["checksum"])["red"].shape == (8, 8)


def test_failed_catalog_commit_leaves_reusable_object_not_partial_source(source):
    store, scene = source
    objects = S3ObjectStore("fixture-bucket", "alpha", client=MemoryObjects())
    target = SimpleNamespace(tenant="alpha", publish=lambda *arguments: (_ for _ in ()).throw(BackendUnavailable("offline")))
    with pytest.raises(BackendUnavailable):
        publish_prepared_scene(store, scene["scene_id"], target, objects)
    assert len(objects.client.data) == 1
    assert store.catalog.scene(scene["scene_id"]) == scene
    assert store.analyst_catalog.list(0, 20).total == 0


def test_wrong_tenant_corrupt_source_and_corrupt_upload_cannot_publish(source):
    store, scene = source
    objects = S3ObjectStore("fixture-bucket", "alpha", client=MemoryObjects())
    target = SimpleNamespace(tenant="beta", publish=lambda *arguments: pytest.fail("must not publish"))
    with pytest.raises(ValueError, match="tenants differ"):
        publish_prepared_scene(store, scene["scene_id"], target, objects)
    target.tenant = "alpha"
    with patch.object(objects, "get", return_value=b"wrong bytes"):
        with pytest.raises(IntegrityFailure):
            publish_prepared_scene(store, scene["scene_id"], target, objects)
    store.storage.path(scene["storage_uri"]).write_bytes(b"corrupt")
    with pytest.raises(IntegrityFailure):
        publish_prepared_scene(store, scene["scene_id"], target, objects)


def test_s3_preview_rejects_foreign_references_before_network(source):
    store, scene = source
    client = MemoryObjects()
    objects = S3ObjectStore("fixture-bucket", "alpha", client=client)
    asset = objects.put(store.storage.path(scene["storage_uri"]).read_bytes())
    reader = S3PreparedGridStorage(objects)
    for uri in (asset["storage_uri"].replace("/alpha/", "/beta/"), "https://untrusted.example", scene["storage_uri"]):
        with pytest.raises(IntegrityFailure):
            reader.read(uri, asset["checksum"])
    assert client.reads == []
    client.data[(objects.bucket, objects._key(asset["checksum"]))] = b"wrong bytes"
    with pytest.raises(IntegrityFailure):
        reader.read(asset["storage_uri"], asset["checksum"])


def test_postgis_search_uses_snapshot_bound_filters_and_native_spatial_predicate(source):
    _, scene = source
    target, connection = repository([("count(*)", [{"count": 1}]), ("SELECT document", [{"document": scene}])])
    query = CatalogSearchInput(sensor="' OR 1=1 --", synthetic=True, bbox=[1, 1, 2, 2],
                               start="2020-01-01T00:00:00Z", end="2026-01-01T00:00:00Z", limit=1, offset=2)
    assert target.search(query) == ([scene], 1)
    assert connection.calls[0][0] == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
    assert connection.calls[1][1] == ("alpha",)
    sql, parameters = connection.calls[-1]
    assert "ST_Intersects" in sql and "acquired_at<%s" in sql and "ORDER BY acquired_at DESC,scene_id ASC" in sql
    assert query.sensor not in sql and query.sensor in parameters and parameters[-2:] == [1, 2]
    assert connection.committed


def test_postgis_publish_atomically_records_asset_observation_and_outbox(source):
    _, scene = source
    asset = {"storage_uri": "s3://fixture-bucket/tenants/alpha/objects/aa/" + "a" * 64, "checksum": "a" * 64, "bytes": 100}
    scene = {**scene, "storage_uri": asset["storage_uri"], "storage_checksum": asset["checksum"]}
    steps = [("SELECT digest", []), ("INSERT INTO ew_catalog_assets", []),
             ("SELECT storage_uri", [{"storage_uri": asset["storage_uri"], "byte_size": 100}]),
             ("INSERT INTO ew_catalog_observations", []), ("INSERT INTO ew_catalog_outbox", [])]
    target, connection = repository(steps)
    assert not target.publish(scene, asset)["duplicate"]
    assert connection.committed and "FOR UPDATE" in connection.calls[3][0]
    target, connection = repository([("SELECT digest", [{"digest": fingerprint(scene)}])])
    assert target.publish(scene, asset)["duplicate"]
    assert not any("outbox" in sql for sql, parameters in connection.calls)
    target, connection = repository([("SELECT digest", [{"digest": "different"}])])
    with pytest.raises(Conflict):
        target.publish(scene, asset)
    assert connection.rolled_back
    target, connection = repository([*steps[:-1], ("INSERT INTO ew_catalog_outbox", RuntimeError("interrupted"))])
    with pytest.raises(BackendUnavailable):
        target.publish(scene, asset)
    assert connection.rolled_back and not connection.committed


def test_postgis_save_replay_conflict_and_outbox_transaction(source):
    _, scene = source
    payload = SaveInvestigationInput(request_id=uuid4(), title="Pinned", scene_ids=[scene["scene_id"]])
    steps = [("SELECT investigation_id,request_digest", []), ("count(*)", [{"count": 0}]),
             ("SELECT document FROM ew_catalog_observations", [{"document": scene}]),
             ("INSERT INTO ew_catalog_investigations", []), ("INSERT INTO ew_catalog_memberships", []),
             ("INSERT INTO ew_catalog_versions", []), ("INSERT INTO ew_catalog_outbox", [])]
    target, connection = repository(steps)
    saved = target.save(payload, "Actor")
    assert saved["created_by"] == "Actor" and saved["scenes"] == [scene]
    assert connection.committed
    digest = fingerprint({"payload": payload.model_dump(mode="json"), "actor": "Actor"})
    target, connection = repository([("SELECT investigation_id,request_digest", [{"investigation_id": saved["investigation_id"], "request_digest": digest}]),
                                     ("SELECT document FROM ew_catalog_investigations", [{"document": saved}])])
    assert target.save(payload, "Actor") == saved
    target, connection = repository([("SELECT investigation_id,request_digest", [{"request_digest": digest}])])
    with pytest.raises(Conflict):
        target.save(payload, "Another actor")
    assert connection.rolled_back
    target, connection = repository([*steps[:-1], ("INSERT INTO ew_catalog_outbox", RuntimeError("failed"))])
    with pytest.raises(BackendUnavailable):
        target.save(payload, "Actor")
    assert connection.rolled_back


def test_postgis_revision_history_and_read_projections(source):
    _, scene = source
    payload = SaveInvestigationInput(request_id=uuid4(), title="Pinned", scene_ids=[scene["scene_id"]])
    saved = new_investigation(payload, "Actor", [scene])
    edit = EditInvestigationInput(expected_revision=1, title="New title")
    target, connection = repository([("SELECT document", [{"document": saved}]), ("UPDATE ew_catalog_investigations", []),
                                     ("INSERT INTO ew_catalog_versions", []), ("INSERT INTO ew_catalog_outbox", [])])
    updated = target.edit(saved["investigation_id"], edit, "Editor")
    assert updated["revision"] == 2 and updated["updated_by"] == "Editor" and saved["revision"] == 1
    target, connection = repository([("SELECT document", [{"document": updated}])])
    with pytest.raises(Conflict):
        target.edit(saved["investigation_id"], edit, "Editor")
    assert connection.rolled_back
    target, _ = repository([("SELECT document FROM ew_catalog_versions", [{"document": saved}])])
    assert target.get(saved["investigation_id"], 1) == saved
    target, _ = repository([("SELECT document", [{"document": updated}]), ("SELECT document FROM ew_catalog_versions", [{"document": saved}, {"document": updated}])])
    assert target.history(saved["investigation_id"]) == [saved, updated]
    target, _ = repository([("count(*)", [{"count": 1}]), ("SELECT document", [{"document": updated}])])
    assert target.list(0, 20) == ([updated], 1)
    target, _ = repository([("SELECT document", [])])
    with pytest.raises(NotFound):
        target.scene("foreign-scene")


def test_opt_in_remote_api_uses_authenticated_tenant_without_local_fallback(workspace):
    manager = TenantManager(workspace + "/tenants", watch=False)
    token = manager.identities.provision("alpha", "Owner")["token"]
    connection = ScriptedConnection([("count(*)", RuntimeError("offline"))])
    workspaces = PostgisCatalogWorkspaces(PostgisCatalog(connect=lambda: connection), "fixture-bucket", object_client=MemoryObjects())
    with pytest.raises(ValueError, match="tenant authentication"):
        create_app(workspace + "/invalid", watch=False, catalog_workspaces=workspaces)
    from earthwatch.config import Settings
    with TestClient(create_app(settings=Settings(data_dir=workspace + "/system", watch=False, enable_demo_routes=True), tenancy=manager, catalog_workspaces=workspaces)) as client:
        assert client.get("/api/analyst/catalog/workspace").status_code == 401
        headers = {"Authorization": "Bearer " + token}
        metadata = client.get("/api/analyst/catalog/workspace", headers=headers).json()
        assert metadata["storage"] == "postgis-s3-prepared-grid"
        assert metadata["capabilities"]["production_storage"] == "experimental"
        assert client.post("/api/analyst/catalog/search", headers=headers, json={}).status_code == 503
        assert connection.calls[1][1] == ("alpha",)
        assert client.get("/api/health", headers=headers).json()["counts"]["scenes"] == 0
        assert client.post("/api/analyst/search", headers=headers, json={}).json()["data_mode"] == "mock"


def test_schema_defines_scoped_keys_retention_references_and_forced_rls():
    from pathlib import Path
    schema = Path("earthwatch/production/catalog_schema.sql.txt").read_text()
    for table in ("scopes", "assets", "observations", "investigations", "versions", "memberships", "outbox"):
        assert "CREATE TABLE IF NOT EXISTS ew_catalog_" + table in schema
        assert "'ew_catalog_" + table + "'" in schema
    assert "FORCE ROW LEVEL SECURITY" in schema and "WITH CHECK" in schema
    assert "FOREIGN KEY(tenant_id,scene_id)" in schema
    assert "UNIQUE(tenant_id,aggregate_id,event_type,revision)" in schema


def test_remote_service_preview_reads_s3_not_local_raster(source):
    store, scene = source
    client = MemoryObjects()
    objects = S3ObjectStore("fixture-bucket", "alpha", client=client)
    asset = objects.put(store.storage.path(scene["storage_uri"]).read_bytes())
    published = {**scene, "storage_uri": asset["storage_uri"], "storage_checksum": asset["checksum"]}
    expected = store.imagery.preview(scene["scene_id"])
    store.storage.path(scene["storage_uri"]).unlink()
    connections = iter([ScriptedConnection([("SELECT document", [{"document": published}])]) for _ in range(2)])
    workspaces = PostgisCatalogWorkspaces(PostgisCatalog(connect=lambda: next(connections)), "fixture-bucket", object_client=client)
    assert workspaces.get("alpha").preview(scene["scene_id"]) == expected
    assert client.reads == [(objects.bucket, objects._key(asset["checksum"]))]


def test_autocommit_connections_are_rejected_before_publishing():
    target, connection = repository([])
    connection.autocommit = True
    with pytest.raises(ValueError, match="autocommit disabled"):
        target.list(0, 20)
    assert not connection.calls and connection.rolled_back