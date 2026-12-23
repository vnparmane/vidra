"""Composition root: builds and wires the application's object graph.

This is the only module that knows how every adapter, repository and service is
constructed. Everything else receives its collaborators through a constructor or
a FastAPI dependency, which is what keeps modules independently testable.

``Store`` is retained as an alias of :class:`ApplicationServices` so existing
callers keep working; new code should use ``ApplicationServices``.
"""
from .config import Settings
from .repositories.catalog import CatalogRepository
from .repositories.analyst_catalog import AnalystCatalogRepository
from .repositories.analysis_runs import AnalysisRunRepository
from .repositories.database import Database
from .repositories.events import EventRepository
from .repositories.queue import QueueRepository
from .services.analysis import SpectralPersistenceEngine
from .services.catalog.catalog import CatalogAnalystService
from .services.catalog.analysis_runs import AnalysisRunService
from .services.events import EventService
from .services.imagery import ImageryService
from .services.ingestion import IngestionService
from .services.queue import QueueService
from .storage.local import LocalRasterStorage
from .storage.analysis_artifacts import AnalysisArtifacts
from .storage.maintenance import MaintenanceService


class ApplicationServices:
    """The wired application: repositories, services and the durable queue."""

    def __init__(self, root="data", *, settings=None, storage=None, analyzer=None, analyst_repository_factory=None):
        self.settings = settings or Settings(data_dir=root)
        self.database = Database(self.settings.data_dir)
        self.root = self.database.root
        self.lock = self.database.lock
        self.storage = storage or LocalRasterStorage(self.root)
        self.catalog = CatalogRepository(self.database, self.storage)
        self.event_repository = EventRepository(self.database, self.catalog)
        self.event_service = EventService(self.database, self.event_repository)
        self.analyzer = analyzer or SpectralPersistenceEngine()
        self.ingestion = IngestionService(self.database, self.catalog, self.storage, self.analyzer, self.event_service)
        self.imagery = ImageryService(self.database, self.catalog)
        self.analyst_repository = (analyst_repository_factory or AnalystCatalogRepository)(self.database, self.catalog)
        self.analysis_runs = AnalysisRunService(AnalysisRunRepository(self.analyst_repository), self.storage, AnalysisArtifacts(self.root))
        self.analyst_catalog = CatalogAnalystService(self.analyst_repository, self.imagery, analysis=self.analysis_runs)
        self.queue_repository = QueueRepository(self.database, self.settings)
        self.queue = QueueService(self.queue_repository, self.ingestion, self.catalog, self.settings)
        self.maintenance = MaintenanceService(self.database, self.storage)

    def connect(self):
        return self.database.connect()

    def create_site(self, payload, site_id=None):
        return self.catalog.create_site(payload, site_id)

    def site(self, site_id):
        return self.catalog.site(site_id)

    def sites(self, offset=0, limit=200):
        return self.catalog.sites(offset=offset, limit=limit)

    def scenes(self, site_id, offset=0, limit=200):
        return self.catalog.list_scenes(site_id, offset=offset, limit=limit)

    def ingest(self, payload):
        return self.ingestion.ingest(payload)

    def events(self, **filters):
        return self.event_repository.list(**filters)

    def event(self, event_id):
        return self.event_repository.detail(event_id)

    def review(self, event_id, payload):
        return self.event_service.review(event_id, payload)

    def activity(self):
        return self.event_repository.activity()

    def process_inbox(self):
        return self.queue.process()

    def preview(self, scene_id, product="false_color", kind="built_up_signal"):
        return self.imagery.preview(scene_id, product, kind)


# Backwards-compatible name for the same composition root.
Store = ApplicationServices
