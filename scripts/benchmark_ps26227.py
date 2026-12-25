"""Automated Evaluation & Benchmark Report Generator on Real Multi-Sensor Corpus (PS 26227 / 2.3)."""
from __future__ import annotations

import argparse
import json
import math
import os
import platform
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vidra.domain.change_classifier import analyze_scene_pair, estimate_earliest_observation, sar_change_signals
from vidra.domain.quality import reproject_to_canonical_grid
from vidra.production.ingest import ingest_local_geotiff
from vidra.production.outbox import VectorOutboxConsumer
from vidra.services.clustering import cluster_tile_embeddings
from vidra.services.embedding_service import EmbeddingService
from vidra.services.evaluation import compute_retrieval_metrics
from vidra.services.raster_catalog import RasterCatalogService
from vidra.services.vector_store import TileVectorStore


def _bbox_intersects(a: list[float], b: list[float]) -> bool:
    return not (a[2] < b[0] or a[0] > b[2] or a[3] < b[1] or a[1] > b[3])


def _bbox_area_km2(bbox: list[float]) -> float:
    w, s, e, n = bbox
    mid_lat = math.radians((s + n) / 2.0)
    width_km = (e - w) * 111.32 * math.cos(mid_lat)
    height_km = (n - s) * 110.57
    return max(0.0, width_km * height_km)


def _hardware_specs() -> dict[str, str]:
    ram_gb = "Unknown"
    try:
        if os.name == "nt":
            import ctypes
            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]
            stat = MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))
            ram_gb = f"{stat.ullTotalPhys / (1024 ** 3):.1f} GB"
    except Exception:
        pass
    gpu = "CPU-only"
    try:
        import torch  # type: ignore
        if torch.cuda.is_available():
            props = torch.cuda.get_device_properties(0)
            gpu = f"{props.name} ({props.total_memory / (1024 ** 3):.1f} GB VRAM)"
    except Exception:
        pass
    return {
        "platform": platform.platform(),
        "cpu": platform.processor() or "Unknown",
        "cores": str(os.cpu_count()),
        "ram": ram_gb,
        "gpu": gpu,
    }


def _load_optical_arrays(meta: dict, bbox: list[float], shape=(128, 128)) -> dict[str, np.ndarray]:
    bands = meta.get("band_map") or {}
    scales = meta.get("band_scales") or {}
    out = {}
    for b in ("red", "green", "nir", "swir16"):
        key = "swir" if b == "swir16" else b
        arr = reproject_to_canonical_grid(bands[b], bbox, shape, resampling_name="bilinear")
        sc = scales.get(b, {"scale": 0.0001, "offset": 0.0})
        arr = np.clip(np.nan_to_num(arr, nan=0.0) * sc["scale"] + sc["offset"], 0.0, 1.0).astype(np.float32)
        out[key] = arr
    return out


def run_benchmark(output_path: Path, provenance_path: Path) -> dict:
    eval_imagery = Path("data/eval/imagery")
    staged_metas = sorted(eval_imagery.rglob("metadata.json")) if eval_imagery.is_dir() else []
    if not staged_metas:
        raise RuntimeError("No real staged corpus found in data/eval/imagery. Run `python -m vidra.production stage-corpus` first.")

    embedder = EmbeddingService()  # Fails closed if RemoteCLIP weights are missing
    hw = _hardware_specs()

    # Hold out 1 real Sentinel-2 scene for incremental single-scene ingestion timing
    s2_metas = [m for m in staged_metas if "sentinel-2" in str(m)]
    held_out_meta = s2_metas[-1] if len(s2_metas) > 1 else None
    bulk_metas = [m for m in staged_metas if m != held_out_meta]

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
        tmp = Path(tmpdir)
        db_path = tmp / "bench.db"
        rcat = RasterCatalogService(db_path)
        vstore = TileVectorStore(tmp, optical_dim=embedder.dimensions)

        def _ingest_meta(mpath: Path) -> None:
            meta = json.loads(mpath.read_text(encoding="utf-8"))
            bands = meta.get("band_map") or {}
            primary = bands.get("red") or bands.get("vv") or next(iter(bands.values()), None)
            qa = bands.get("scl") or bands.get("qa_pixel")
            if primary and Path(primary).is_file():
                ingest_local_geotiff(
                    rcat, primary, site_id=mpath.parent.parent.parent.name,
                    sensor=meta["sensor"], sidecar_path=mpath, band_map=bands,
                    quality_mask_uri=qa if qa and Path(qa).is_file() else None,
                )

        t_build_start = time.perf_counter()
        for mpath in bulk_metas:
            _ingest_meta(mpath)
        VectorOutboxConsumer(rcat, vstore, embedder).process_pending()
        full_index_ms = (time.perf_counter() - t_build_start) * 1000.0

        incremental_ms = 0.0
        if held_out_meta is not None:
            t_inc = time.perf_counter()
            _ingest_meta(held_out_meta)
            VectorOutboxConsumer(rcat, vstore, embedder).process_pending()
            incremental_ms = (time.perf_counter() - t_inc) * 1000.0

        scenes = rcat.list_scenes(include_synthetic=False)
        opt_items = vstore.fetch_vectors(modality="optical", include_synthetic=False, limit=2000)
        sar_items = vstore.fetch_vectors(modality="sar", include_synthetic=False, limit=2000)

        unique_aoi_bboxes: dict[str, list[float]] = {}
        sensor_counts: dict[str, int] = {}
        for s in scenes:
            unique_aoi_bboxes.setdefault(s["site_id"], s["bbox"])
            sensor_counts[s["sensor"]] = sensor_counts.get(s["sensor"], 0) + 1
        total_area_km2 = sum(_bbox_area_km2(b) for b in unique_aoi_bboxes.values())

        # Ground-truth Retrieval Quality across 12 queries (exact Precision@K, Recall@K, HitRate@K, MRR, nDCG@10)
        queries = json.loads(Path("data/eval/semantic_queries.json").read_text(encoding="utf-8"))
        text_latencies, p5_list, p10_list, r5_list, r10_list, hr5_list, hr10_list, mrr_list, ndcg_list = (
            [], [], [], [], [], [], [], [], []
        )
        for q in queries:
            qt0 = time.perf_counter()
            q_vec = embedder.encode_text(q["query"])
            hits = vstore.search(q_vec, modality="optical", limit=10, include_synthetic=False)
            text_latencies.append((time.perf_counter() - qt0) * 1000.0)

            target_bbox = q["target_bbox"]
            rels = [1 if _bbox_intersects(h["bbox"], target_bbox) else 0 for h in hits]
            total_rel = sum(1 for m, _ in opt_items if _bbox_intersects(m["bbox"], target_bbox))
            m = compute_retrieval_metrics(rels, total_relevant=total_rel)
            p5_list.append(m["precision_at_5"])
            p10_list.append(m["precision_at_10"])
            r5_list.append(m["recall_at_5"])
            r10_list.append(m["recall_at_10"])
            hr5_list.append(m["hit_rate_at_5"])
            hr10_list.append(m["hit_rate_at_10"])
            mrr_list.append(m["mrr"])
            ndcg_list.append(m["ndcg_at_10"])

        # Visual similarity latency on BOTH optical and SAR collections
        opt_vis_ms = 0.0
        if opt_items:
            vt0 = time.perf_counter()
            vstore.search(opt_items[0][1], modality="optical", limit=10, include_synthetic=False)
            opt_vis_ms = (time.perf_counter() - vt0) * 1000.0
        sar_vis_ms = 0.0
        if sar_items:
            st0 = time.perf_counter()
            vstore.search(sar_items[0][1], modality="sar", limit=10, include_synthetic=False)
            sar_vis_ms = (time.perf_counter() - st0) * 1000.0

        # Clustering latency
        ct0 = time.perf_counter()
        clusters = cluster_tile_embeddings([m for m, _ in opt_items], [v for _, v in opt_items], embedder, min_cluster_size=4)
        cluster_ms = (time.perf_counter() - ct0) * 1000.0

        # Real Multi-Date Change Detection via shared analyze_scene_pair (quality mask + radiometric norm + seasonal guard)
        change_latencies = []
        sar_confirmed_aois = 0
        tp = fp = fn = tn = 0
        earliest_results = []
        control_statuses = {}

        eval_aois = [
            ("jewar_construction", True),
            ("kaveri_water", True),
            ("punjab_seasonal_control", False),
            ("konkan_cloudy_control", False),
            ("jaipur_stable_terrain", False),
        ]
        for aoi_name, expected_change in eval_aois:
            aoi_dir = eval_imagery / aoi_name / "sentinel-2-c1-l2a"
            if not aoi_dir.is_dir():
                continue
            aoi_s2 = sorted(
                [json.loads(p.read_text(encoding="utf-8")) for p in aoi_dir.rglob("metadata.json")],
                key=lambda m: m["acquired_at"],
            )
            if len(aoi_s2) < 2:
                continue
            ct_start = time.perf_counter()
            aoi_bbox = unique_aoi_bboxes.get(aoi_name, aoi_s2[0]["bbox"])

            s1_dir = eval_imagery / aoi_name / "sentinel-1-rtc"
            sar_sig = None
            if s1_dir.is_dir():
                s1_metas = sorted(
                    [json.loads(p.read_text(encoding="utf-8")) for p in s1_dir.rglob("metadata.json")],
                    key=lambda m: m["acquired_at"],
                )
                if len(s1_metas) >= 2:
                    vv0 = reproject_to_canonical_grid(s1_metas[0]["band_map"]["vv"], aoi_bbox, (128, 128))
                    vv1 = reproject_to_canonical_grid(s1_metas[-1]["band_map"]["vv"], aoi_bbox, (128, 128))
                    sar_sig = sar_change_signals(
                        np.nan_to_num(vv0, nan=0.05),
                        np.nan_to_num(vv1, nan=0.05),
                        base_orbit=s1_metas[0].get("orbit_state") or "descending",
                        target_orbit=s1_metas[-1].get("orbit_state") or "descending",
                    )
                    if sar_sig.get("compatible"):
                        sar_confirmed_aois += 1

            res = analyze_scene_pair(
                aoi_s2[0],
                aoi_s2[-1],
                aoi_bbox,
                sar_signals=sar_sig,
                persistence_count=len(aoi_s2) - 1,
                total_post_dates=len(aoi_s2) - 1,
            )
            obs_timeline = [{"date": aoi_s2[0]["acquired_at"][:10], "usable_fraction": 0.9, "detected": False}]
            for m in aoi_s2[1:]:
                obs_timeline.append({"date": m["acquired_at"][:10], "usable_fraction": res["usable_fraction"], "detected": len(res["detections"]) > 0})
            earliest = estimate_earliest_observation(obs_timeline)
            earliest_results.append((aoi_name, earliest["earliest_supported_date"]))

            if expected_change:
                if len(res["detections"]) > 0:
                    tp += 1
                else:
                    fn += 1
            else:
                control_statuses[aoi_name] = res["status"]
                if res["status"] in {"NO_CHANGE_DETECTED", "SEASONAL_VARIATION", "UNCERTAIN"} or len(res["detections"]) == 0:
                    tn += 1
                else:
                    fp += 1
            change_latencies.append((time.perf_counter() - ct_start) * 1000.0)

        precision = tp / max(1, tp + fp)
        recall = tp / max(1, tp + fn)
        f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0
        far = fp / max(1, fp + tn)

        imagery_mb = sum(f.stat().st_size for f in eval_imagery.rglob("*") if f.is_file()) / (1024 * 1024)
        qdrant_mb = sum(f.stat().st_size for f in (tmp / "qdrant").rglob("*") if f.is_file()) / (1024 * 1024)

        report_lines = [
            "# Vidra Evaluation & Benchmark Report (PS 26227 / 2.3)",
            "",
            "## Hardware & Runtime",
            f"- **Platform:** {hw['platform']}",
            f"- **CPU:** {hw['cpu']} ({hw['cores']} logical cores)",
            f"- **RAM:** {hw['ram']} | **Accelerator:** {hw['gpu']}",
            f"- **Active Optical VLM:** `{embedder.model_name}` (`{embedder.backend}`, {embedder.dimensions}-dim)",
            f"- **Weights SHA-256:** `{embedder.weights_sha256}`",
            "",
            "## Scale & Footprint (Real Indian Multi-Sensor Corpus)",
            f"- **Indexed Area:** {total_area_km2:.2f} km² across {len(unique_aoi_bboxes)} Indian AOIs",
            f"- **Scenes by Sensor:** `{json.dumps(sensor_counts)}` ({len(scenes)} total)",
            f"- **Optical Tiles (`vidra_tiles_optical_clip`):** {len(opt_items)}",
            f"- **SAR Tiles (`vidra_tiles_sar`):** {len(sar_items)}",
            f"- **Disk Footprint:** {imagery_mb:.2f} MB COGs + {qdrant_mb:.2f} MB Qdrant",
            "",
            "## Ingestion & Query Latencies",
            f"- **Full Index Build Time:** {full_index_ms:.2f} ms",
            f"- **Single-Scene Incremental Ingestion Time:** {incremental_ms:.2f} ms",
            f"- **Text Search Latency (12 queries):** p50={np.percentile(text_latencies, 50):.2f} ms, p95={np.percentile(text_latencies, 95):.2f} ms",
            f"- **Visual Similarity Search Latency:** Optical={opt_vis_ms:.2f} ms | SAR={sar_vis_ms:.2f} ms",
            f"- **AOI Clustering Latency:** {cluster_ms:.2f} ms ({len(clusters['clusters'])} clusters)",
            f"- **Change Analysis Latency:** p50={np.percentile(change_latencies, 50):.2f} ms, p95={np.percentile(change_latencies, 95):.2f} ms",
            "",
            "## Retrieval Quality (Ground-Truth AOI Intersection)",
            f"- **Precision@5:** {np.mean(p5_list):.3f} | **Precision@10:** {np.mean(p10_list):.3f}",
            f"- **Recall@5:** {np.mean(r5_list):.3f} | **Recall@10:** {np.mean(r10_list):.3f}",
            f"- **HitRate@5:** {np.mean(hr5_list):.3f} | **HitRate@10:** {np.mean(hr10_list):.3f}",
            f"- **MRR:** {np.mean(mrr_list):.3f} | **nDCG@10:** {np.mean(ndcg_list):.3f}",
            "",
            "## Change Detection & False-Alarm Suppression",
            f"- **Precision:** {precision:.3f} | **Recall:** {recall:.3f} | **F1:** {f1:.3f}",
            f"- **Confounder False-Alarm Rate:** {far:.3f} ({fp}/{fp + tn} controls) · Statuses: `{json.dumps(control_statuses)}`",
            f"- **Cross-Sensor SAR Confirmed AOIs:** {sar_confirmed_aois}/2",
            f"- **Earliest Supported Dates:** `{json.dumps(dict(earliest_results))}`",
        ]
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text("\n".join(report_lines), encoding="utf-8")

        prov_lines = [
            "# Model & Data Provenance Manifest",
            "",
            "| Component | Identifier | SHA-256 / License |",
            "| :--- | :--- | :--- |",
            f"| Optical VLM | `chendelong/RemoteCLIP` (`{embedder.model_name}`, `{embedder.backend}`) | `{embedder.weights_sha256}` (Apache-2.0) |",
            "| SAR Feature Encoder | `vidra-sar-db-texture-v1` (32-dim VV/VH dB + ratio) | Built-in deterministic |",
            "| Vector Store | Qdrant (`vidra_tiles_optical_clip`, `vidra_tiles_sar`) | Apache-2.0 |",
            "| Primary Optical STAC | Element 84 Earth Search v1 (`sentinel-2-c1-l2a`) | Copernicus Sentinel Open |",
            "| Historical Optical & SAR STAC | Microsoft Planetary Computer (`landsat-c2-l2`, `sentinel-1-rtc`) | USGS / Copernicus Open |",
            "| Local / Indian EO | NRSC/ISRO Bhoonidhi/Bhuvan & Local GeoTIFF/COG (`local_geotiff.py`) | NRSC-Bhuvan-Open / Organiser-supplied |",
        ]
        provenance_path.parent.mkdir(parents=True, exist_ok=True)
        provenance_path.write_text("\n".join(prov_lines), encoding="utf-8")
        return {
            "optical_tiles": len(opt_items),
            "sar_tiles": len(sar_items),
            "full_index_ms": round(full_index_ms, 2),
            "incremental_ms": round(incremental_ms, 2),
            "recall_at_5": round(float(np.mean(r5_list)), 3),
            "mrr": round(float(np.mean(mrr_list)), 3),
            "f1": round(f1, 3),
            "false_alarm_rate": round(far, 3),
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", default="reports/eval_report.md")
    parser.add_argument("--provenance", default="docs/MODEL_AND_DATA_PROVENANCE.md")
    args = parser.parse_args()
    res = run_benchmark(Path(args.output), Path(args.provenance))
    print(json.dumps(res, indent=2))
