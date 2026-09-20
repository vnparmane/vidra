"""Run the ingestion vertical slice."""
from earthwatch.production.ingest import ingest_aoi

BBOX = [77.5400, 12.9200, 77.6000, 12.9700]  # Bangalore construction
START = "2024-01-01"
END = "2024-06-30"

if __name__ == "__main__":
    results = ingest_aoi(
        bbox=BBOX,
        start=START,
        end=END,
        cloud_cover=20,
        max_scenes=5,  # start small — prove it works, then scale
    )
    for r in results:
        print(f"  {r.observation_id}  {r.scene_id}  {r.acquired_at}")