import os
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import numpy as np
import pytest

from earthwatch.production.contracts import SceneRecord
from earthwatch.production.gis import CogPreprocessor, RasterBand
from earthwatch.production.postgis import PostgisCatalog, PostgresTaskQueue


def test_real_rasterio_georeferencing_and_preprocessing(workspace):
    rasterio = pytest.importorskip("rasterio", reason="Real GIS acceptance requires Rasterio/GDAL")
    from rasterio.transform import from_bounds
    shape = (16, 16)
    bbox = [72, 23, 72.1, 23.1]
    sources = {}
    for name in ("red", "green", "nir", "swir", "qa"):
        path = Path(workspace) / f"{name}.tif"
        with rasterio.open(path, "w", driver="GTiff", width=16, height=16, count=1, dtype="uint16", crs="EPSG:4326",
                           transform=from_bounds(*bbox, width=16, height=16), nodata=0) as target:
            target.write(np.full(shape, 4 if name == "qa" else 2000, dtype=np.uint16), 1)
        if name != "qa":
            sources[name] = RasterBand(str(path), .0001, 0)
    metadata = {"scene_id": "fixture", "site_id": "site", "sensor": "test", "acquired_at": "2024-01-01T00:00:00Z",
                "source": "Generated georeferencing fixture, not satellite validation", "synthetic": True, "bbox": bbox}
    payload, provenance = CogPreprocessor().prepare(metadata, sources, str(Path(workspace) / "qa.tif"), "sentinel-2-scl", shape=shape)
    assert np.allclose(payload.bands["red"], .2)
    assert np.asarray(payload.valid_mask).all()
    assert provenance["target_pixel_size_degrees"] == pytest.approx([.1 / 16, .1 / 16])


def test_real_postgis_restricted_role_rls_replay_and_queue():
    dsn = os.environ.get("EARTHWATCH_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("Requires a migrated PostGIS service and restricted application-role DSN")
    pytest.importorskip("psycopg")
    catalog = PostgisCatalog(dsn)
    tenant = "test-" + uuid4().hex
    other = "test-" + uuid4().hex
    scene = SceneRecord(scene_id="scene", collection="fixture", acquired_at="2024-01-01T00:00:00Z", sensor="fixture",
                        bbox=[72, 23, 73, 24], crs="EPSG:4326", resolution=10, processing_level="surface-reflectance",
                        assets={"red": {"href": "https://fixture.invalid/red.tif", "media_type": "image/tiff"}})
    with catalog.connect() as connection:
        role = connection.execute("SELECT rolsuper,rolbypassrls FROM pg_roles WHERE rolname=current_user").fetchone()
        assert not role["rolsuper"] and not role["rolbypassrls"], "Acceptance must not use a privileged database role"
    try:
        assert catalog.put_scene(tenant, scene) == catalog.put_scene(tenant, scene)
        start, end = datetime(2023, 1, 1, tzinfo=timezone.utc), datetime(2025, 1, 1, tzinfo=timezone.utc)
        assert len(catalog.scenes(tenant, scene.bbox, start, end)) == 1
        assert catalog.scenes(other, scene.bbox, start, end) == []
        with catalog.transaction(other) as connection:
            assert connection.execute("SELECT count(*) AS count FROM ew_scenes WHERE tenant_id=%s", (tenant,)).fetchone()["count"] == 0
        queue = PostgresTaskQueue(catalog)
        task_id = queue.enqueue(tenant, {"kind": "fixture"})
        task = queue.claim(tenant)
        assert task["task_id"] == task_id
        assert queue.claim(tenant) is None
        queue.finish(tenant, task_id, task["lease_token"])
        with pytest.raises(RuntimeError):
            queue.finish(tenant, task_id, task["lease_token"])
    finally:
        with catalog.transaction(tenant) as connection:
            connection.execute("DELETE FROM ew_tasks WHERE tenant_id=%s", (tenant,))
            connection.execute("DELETE FROM ew_scenes WHERE tenant_id=%s", (tenant,))