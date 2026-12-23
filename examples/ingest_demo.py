"""Run the Sentinel-2 COG ingestion vertical slice against a local Earthwatch store."""
import os

from earthwatch.composition import Store
from earthwatch.config import Settings
from earthwatch.domain.models import SiteInput
from earthwatch.production.ingest import ingest_aoi

BBOX = [77.5400, 12.9200, 77.6000, 12.9700]  # Bangalore construction
START = "2024-01-01T00:00:00Z"
END = "2024-06-30T23:59:59Z"

if __name__ == "__main__":
    settings = Settings.from_env(data_dir=os.environ.get("EARTHWATCH_DATA", "data"), watch=False)
    store = Store(settings=settings)
    sites = store.sites()
    if sites:
        site_id = sites[0]["site_id"]
    else:
        site_id = store.create_site(SiteInput(name="Bangalore AOI", bbox=BBOX))["site_id"]
    results = ingest_aoi(store, site_id, START, END, cloud_cover=20, max_scenes=5)
    for r in results:
        print(f"  {r['scene']['scene_id']}  {r['scene']['acquired_at']}")
