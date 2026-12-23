from copy import deepcopy

from ..repositories.analysis_runs import AnalysisRunRepository
from ..services.catalog.analysis_runs import AnalysisRunService
from ..storage.analysis_artifacts import AnalysisArtifacts

from ..common import MAX_UPLOAD_BYTES
from ..domain.errors import BackendUnavailable, IntegrityFailure
from ..domain.spectral import indices
from ..services.catalog.catalog import CatalogAnalystService
from ..services.imagery import false_color, render_rgb
from ..storage.grid_codec import decode_grid
from .analyst_catalog import PostgisAnalystRepository
from .object_store import S3ObjectStore


class S3PreparedGridStorage:
    def __init__(self, objects):
        self.objects = objects

    def read(self, uri, checksum=None):
        try:
            if checksum is None or uri != self.objects.uri(checksum):
                raise IntegrityFailure("Raster reference is not in the configured tenant bucket/prefix")
            return decode_grid(self.objects.get(checksum), checksum)
        except IntegrityFailure:
            raise
        except Exception as error:
            raise IntegrityFailure("S3 raster unavailable or unreadable") from error


class PublishedImagery:
    def __init__(self, repository, storage):
        self.repository = repository
        self.storage = storage

    def preview(self, scene_id, product="false_color"):
        if product != "false_color":
            raise ValueError("Published catalog only supports stored false-color previews")
        scene = self.repository.scene(scene_id)
        arrays = self.storage.read(scene["storage_uri"], scene["storage_checksum"])
        return render_rgb(false_color(arrays), indices(arrays)["valid"])


class PostgisCatalogWorkspaces:
    def __init__(self, catalog, bucket, *, object_client=None):
        self.catalog = catalog
        self.bucket = bucket
        self.object_client = S3ObjectStore(bucket, "preflight", client=object_client, max_bytes=MAX_UPLOAD_BYTES).client

    def get(self, tenant):
        objects = S3ObjectStore(self.bucket, tenant, client=self.object_client, max_bytes=MAX_UPLOAD_BYTES)
        repository = PostgisAnalystRepository(self.catalog, tenant)
        storage = S3PreparedGridStorage(objects)
        analysis = AnalysisRunService(AnalysisRunRepository(repository, postgres=True), storage, AnalysisArtifacts(objects=objects))
        return CatalogAnalystService(repository, PublishedImagery(repository, storage), storage_mode="postgis-s3-prepared-grid", analysis=analysis)


def publish_prepared_scene(source, scene_id, repository, objects):
    if repository.tenant != objects.tenant:
        raise ValueError("Catalog and object-store tenants differ")
    source.analyst_catalog.scene(scene_id)
    scene = source.catalog.scene(scene_id)
    if scene.get("storage_checksum") is None:
        raise IntegrityFailure("Publishing requires a recorded source raster checksum")
    with source.storage.path(scene["storage_uri"]).open("rb") as stream:
        content = stream.read(MAX_UPLOAD_BYTES + 1)
    arrays = decode_grid(content, scene["storage_checksum"])
    if list(arrays["red"].shape) != scene["shape"]:
        raise IntegrityFailure("Raster dimensions differ from catalog metadata")
    try:
        asset = objects.put(content)
        verified = objects.get(asset["checksum"])
    except Exception as error:
        raise BackendUnavailable("S3 upload/readback failed; catalog not published") from error
    if verified != content:
        raise IntegrityFailure("Uploaded raster did not verify; catalog not published")
    published = deepcopy(scene)
    published["source_storage_uri"] = scene["storage_uri"]
    published.update(storage_uri=asset["storage_uri"], storage_checksum=asset["checksum"])
    return {**repository.publish(published, asset), "tenant": repository.tenant, "asset": asset,
            "representation": "prepared-grid-npz", "production_acceptance": False}