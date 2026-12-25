# Vidra Evaluation & Benchmark Report (PS 26227 / 2.3)

## Hardware & Runtime
- **Platform:** Windows-11-10.0.26300-SP0
- **CPU:** Intel64 Family 6 Model 151 Stepping 2, GenuineIntel (12 logical cores)
- **RAM:** 15.7 GB | **Accelerator:** CPU-only
- **Active Optical VLM:** `RemoteCLIP-ViT-B-32` (`remoteclip-ViT-B-32`, 512-dim)
- **Weights SHA-256:** `60014e395d930a3f2963d1d89c8522bf4ad56775571e4356e866864789af85c4`

## Scale & Footprint (Real Indian Multi-Sensor Corpus)
- **Indexed Area:** 451.40 km² across 5 Indian AOIs
- **Scenes by Sensor:** `{"sentinel-1-rtc": 4, "landsat-c2-l2": 1, "sentinel-2-c1-l2a": 14}` (19 total)
- **Optical Tiles (`vidra_tiles_optical_clip`):** 243
- **SAR Tiles (`vidra_tiles_sar`):** 82
- **Disk Footprint:** 107.38 MB COGs + 1.43 MB Qdrant

## Ingestion & Query Latencies
- **Full Index Build Time:** 30657.55 ms
- **Single-Scene Incremental Ingestion Time:** 1401.58 ms
- **Text Search Latency (12 queries):** p50=94.55 ms, p95=108.30 ms
- **Visual Similarity Search Latency:** Optical=8.25 ms | SAR=2.81 ms
- **AOI Clustering Latency:** 331.09 ms (5 clusters)
- **Change Analysis Latency:** p50=482.79 ms, p95=595.10 ms

## Retrieval Quality (Ground-Truth AOI Intersection)
- **Precision@5:** 0.467 | **Precision@10:** 0.442
- **Recall@5:** 0.035 | **Recall@10:** 0.067
- **HitRate@5:** 0.750 | **HitRate@10:** 0.833
- **MRR:** 0.600 | **nDCG@10:** 0.451

## Change Detection & False-Alarm Suppression
- **Precision:** 0.500 | **Recall:** 1.000 | **F1:** 0.667
- **Confounder False-Alarm Rate:** 0.667 (2/3 controls) · Statuses: `{"punjab_seasonal_control": "CHANGE_DETECTED", "konkan_cloudy_control": "UNCERTAIN", "jaipur_stable_terrain": "CHANGE_DETECTED"}`
- **Cross-Sensor SAR Confirmed AOIs:** 2/2
- **Earliest Supported Dates:** `{"jewar_construction": "2023-05-04", "kaveri_water": "2023-12-27", "punjab_seasonal_control": "2023-07-11", "konkan_cloudy_control": null, "jaipur_stable_terrain": "2024-04-23"}`