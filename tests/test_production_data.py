import hashlib
import io
import json
from datetime import datetime, timezone

import httpx
import numpy as np
import pytest

from earthwatch.production.contracts import SceneRecord
from earthwatch.production.gis import decode_quality, harmonize, measure_registration, scale_reflectance, shift_grid
from earthwatch.production.object_store import S3ObjectStore
from earthwatch.production.postgis import PostgisCatalog, PostgresTaskQueue
from earthwatch.production.stac import StacBackfill


QUERY = {"name": "test", "bbox": [72, 23, 73, 24], "start": "2024-01-01T00:00:00Z", "end": "2025-01-01T00:00:00Z"}


def item(name):
    return {"id": name, "collection": "sentinel-2-l2a", "properties": {"eo:cloud_cover": 5}}


def test_backfill_pagination_checkpoint_and_restart(workspace):
    calls = []

    def respond(request):
        calls.append(str(request.url))
        if request.method == "POST":
            return httpx.Response(200, json={"type": "FeatureCollection", "features": [item("first")], "links": [{"rel": "next", "href": "/page2"}]})
        return httpx.Response(200, json={"type": "FeatureCollection", "features": [item("second")], "links": []})

    transport = httpx.MockTransport(respond)
    backfill = StacBackfill(workspace, "https://catalog.example/search", transport=transport)
    backfill.create("subscription", QUERY)
    consumed = {}
    consume = lambda feature: consumed.update({feature["id"]: feature})
    assert backfill.run("subscription", consume, max_pages=1)["complete"] is False
    restarted = StacBackfill(workspace, "https://catalog.example/search", transport=transport)
    assert restarted.run("subscription", consume)["complete"] is True
    assert set(consumed) == {"first", "second"}
    assert restarted.run("subscription", consume)["pages"] == 0
    assert len(calls) == 2
    restarted.run("subscription", consume, until=datetime(2025, 2, 1, tzinfo=timezone.utc))
    assert len(calls) == 4


def test_backfill_consumer_failure_does_not_advance(workspace):
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"type": "FeatureCollection", "features": [item("first"), item("second")], "links": []}))
    backfill = StacBackfill(workspace, "https://catalog.example/search", transport=transport)
    backfill.create("retry", QUERY)
    consumed = set()

    def failing(feature):
        consumed.add(feature["id"])
        raise RuntimeError("Database unavailable")

    with pytest.raises(RuntimeError):
        backfill.run("retry", failing)
    assert backfill.status("retry")["generation"] == 0
    backfill.run("retry", lambda feature: consumed.add(feature["id"]))
    assert consumed == {"first", "second"}
    with pytest.raises(ValueError, match="different"):
        backfill.create("retry", {**QUERY, "max_cloud": 20})


def test_backfill_blocks_cross_origin_pagination(workspace):
    calls = []

    def respond(request):
        calls.append(request.url.host)
        return httpx.Response(200, json={"type": "FeatureCollection", "features": [], "links": [{"rel": "next", "href": "https://private.example/secret"}]})

    backfill = StacBackfill(workspace, "https://catalog.example/search", transport=httpx.MockTransport(respond))
    backfill.create("bounded", QUERY)
    with pytest.raises(ValueError, match="Cross-origin"):
        backfill.run("bounded", lambda feature: None)
    assert calls == ["catalog.example"]


def test_backfill_rejects_oversized_page(workspace):
    backfill = StacBackfill(workspace, "https://catalog.example/search", max_bytes=50,
                            transport=httpx.MockTransport(lambda request: httpx.Response(200, content=b"x" * 100)))
    backfill.create("bounded", QUERY)
    with pytest.raises(ValueError, match="budget"):
        backfill.run("bounded", lambda feature: None)
    assert backfill.status("bounded")["generation"] == 0


def test_sensor_qa_and_radiometry():
    scl = np.arange(12, dtype=np.uint16).reshape(3, 4)
    assert decode_quality(scl, "sentinel-2-scl").sum() == 3
    quality = np.array([[0, 1, 2, 4], [8, 16, 32, 64]], dtype=np.uint16)
    saturation = np.zeros_like(quality)
    assert decode_quality(quality, "landsat-c2-qa-pixel", saturation).sum() == 2
    saturation[0, 0] = 1
    assert decode_quality(quality, "landsat-c2-qa-pixel", saturation).sum() == 1
    with pytest.raises(ValueError, match="RADSAT"):
        decode_quality(quality, "landsat-c2-qa-pixel")
    reflectance, valid = scale_reflectance([[0, 10000, 20000, float("nan")]], [[True] * 4], scale=.0001, offset=-.1)
    assert valid.tolist() == [[False, True, False, False]]
    assert reflectance[0, 1] == pytest.approx(.9)


def test_registration_no_wrapping_and_abstention():
    reference = np.random.default_rng(42).uniform(0, 1, (32, 32))
    valid = np.ones_like(reference, dtype=bool)
    moving = shift_grid(reference, 2, -1)
    moving_valid = shift_grid(valid, 2, -1, fill=False)
    report = measure_registration(reference, moving, valid, moving_valid)
    assert report["accepted"]
    assert (report["row_shift"], report["column_shift"]) == (-2, 1)
    assert report["residual_rmse"] < 1e-8
    assert not measure_registration(np.ones((16, 16)), np.ones((16, 16)), np.ones((16, 16), bool), np.ones((16, 16), bool))["accepted"]


def test_harmonization_version_and_invalid_values():
    arrays = {name: np.full((4, 4), .5) for name in ("red", "green", "nir", "swir")}
    arrays["valid_mask"] = np.ones((4, 4), dtype=bool)
    output, provenance = harmonize(arrays, {name: [1.1, 0] for name in ("red", "green", "nir", "swir")}, source_sensor="sensor-a", target_sensor="sensor-b", version="measured-v1")
    assert np.allclose(output["nir"], .55)
    assert provenance["empirical_validation_required"]
    with pytest.raises(ValueError):
        harmonize(arrays, {}, source_sensor="a", target_sensor="a", version="")


class ObjectClient:
    def __init__(self):
        self.objects = {}

    def put_object(self, **request):
        assert request["IfNoneMatch"] == "*"
        key = request["Key"]
        if key in self.objects:
            error = RuntimeError("Exists")
            error.response = {"Error": {"Code": "PreconditionFailed"}}
            raise error
        self.objects[key] = request["Body"]

    def get_object(self, **request):
        content = self.objects[request["Key"]]
        return {"Body": io.BytesIO(content), "ContentLength": len(content)}


def test_object_storage_immutable_replay_scope_and_checksum():
    client = ObjectClient()
    storage = S3ObjectStore("test-bucket", "tenant-a", client=client)
    result = storage.put(b"raster-bytes")
    assert storage.put(b"raster-bytes") == result
    assert storage.get(result["checksum"]) == b"raster-bytes"
    assert "/tenant-a/" in result["storage_uri"]
    client.objects[next(iter(client.objects))] = b"corruption"
    with pytest.raises(ValueError, match="checksum"):
        storage.get(result["checksum"])
    with pytest.raises(ValueError):
        storage.get("../secret")
    with pytest.raises(ValueError):
        S3ObjectStore("test-bucket", "../tenant", client=client)


class RecordingConnection:
    def __init__(self):
        self.calls = []
        self.rowcount = 1
        self.row = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, statement, arguments=None):
        self.calls.append((statement, arguments))
        if "INSERT INTO ew_scenes" in statement:
            self.row = {"digest": arguments[-2]}
        return self

    def fetchone(self):
        return self.row

    def fetchall(self):
        return []


def test_postgis_tenant_scope_and_parameterized_catalog():
    connection = RecordingConnection()
    catalog = PostgisCatalog(connect=lambda: connection)
    record = SceneRecord(scene_id="scene", collection="collection", acquired_at="2024-01-01T00:00:00Z", sensor="sensor",
                         bbox=[72, 23, 73, 24], crs="EPSG:4326", resolution=10, processing_level="L2A",
                         assets={"red": {"href": "https://assets.example/red.tif", "media_type": "image/tiff"}})
    digest = catalog.put_scene("tenant", record)
    assert len(digest) == 64
    assert connection.calls[0][1] == ("tenant",)
    assert "ST_MakeEnvelope" in connection.calls[1][0]
    catalog.scenes("tenant", [72, 23, 73, 24], datetime(2024, 1, 1, tzinfo=timezone.utc), datetime(2025, 1, 1, tzinfo=timezone.utc))
    assert "ST_Intersects" in connection.calls[-1][0]
    with pytest.raises(ValueError):
        catalog.put_scene("tenant'; DROP TABLE ew_scenes; --", record)


def test_postgres_queue_claim_and_fencing_protocol():
    connection = RecordingConnection()
    queue = PostgresTaskQueue(PostgisCatalog(connect=lambda: connection))
    assert queue.enqueue("tenant", {"kind": "catalog"}) == queue.enqueue("tenant", {"kind": "catalog"})
    queue.claim("tenant")
    assert "SKIP LOCKED" in connection.calls[-1][0]
    assert "lease_token" in connection.calls[-1][0]
    connection.rowcount = 0
    with pytest.raises(RuntimeError, match="Stale"):
        queue.finish("tenant", "task", "stale-token")


def test_stac_pagination_cycle_is_detected_across_restarts(workspace):
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"type": "FeatureCollection", "features": [], "links": [{"rel": "next", "href": "https://catalog.example/search", "method": "POST", "body": json.loads(request.content)}]}))
    backfill = StacBackfill(workspace, "https://catalog.example/search", transport=transport)
    backfill.create("loop", QUERY)
    assert backfill.run("loop", lambda feature: None, max_pages=1)["complete"] is False
    restarted = StacBackfill(workspace, "https://catalog.example/search", transport=transport)
    with pytest.raises(ValueError, match="loop"):
        restarted.run("loop", lambda feature: None)


def test_stac_normalization_requires_explicit_resolution_and_projection():
    from earthwatch.production.pipeline import normalize_stac
    feature = {**item("scene"), "bbox": [72, 23, 73, 24], "properties": {"datetime": "2024-01-01T00:00:00Z", "platform": "sentinel-2a", "eo:cloud_cover": 2},
               "assets": {"red": {"href": "https://assets.example/red.tif", "type": "image/tiff"}}}
    with pytest.raises(ValueError):
        normalize_stac(feature, {"processing_level": "L2A"})
    record = normalize_stac(feature, {"processing_level": "L2A", "resolution": 10, "crs": "EPSG:32643"})
    assert record.resolution == 10
    assert record.provenance["imagery_processed"] is False


def test_reference_dataset_rejects_unapproved_or_wrong_crs():
    from earthwatch.production.datasets import ReferenceDatasets
    connection = RecordingConnection()
    datasets = ReferenceDatasets(PostgisCatalog(connect=lambda: connection))
    collection = {"type": "FeatureCollection", "features": [{"type": "Feature", "id": "one", "geometry": {"type": "Polygon", "coordinates": [[[1000, 2000], [1001, 2000], [1001, 2001], [1000, 2000]]]}, "properties": {}}]}
    with pytest.raises(ValueError, match="approval"):
        datasets.import_features("tenant", "protected", collection, license="test-license", source="fixture", version="test-v1")
    with pytest.raises(ValueError, match="WGS84"):
        datasets.import_features("tenant", "protected", collection, license="test-license", source="fixture", version="test-v1", approved=True)


@pytest.mark.parametrize("dependency,operation", [
    ("psycopg", lambda: PostgisCatalog("postgresql://configured-but-driver-missing")),
    ("boto3", lambda: S3ObjectStore("test-bucket", "tenant")),
    ("rasterio", lambda: __import__("earthwatch.production.gis", fromlist=["CogPreprocessor"]).CogPreprocessor().prepare({}, {}, "missing.tif", "sentinel-2-scl")),
])
def test_missing_optional_dependencies_fail_without_fallback(monkeypatch, dependency, operation):
    import sys
    monkeypatch.setitem(sys.modules, dependency, None)
    with pytest.raises(RuntimeError, match="requires"):
        operation()