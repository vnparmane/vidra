"""Sentinel-2 ingestion vertical slice.

Flow: STAC discovery -> download -> validate -> COG -> MinIO -> PostGIS.
"""
from __future__ import annotations

import hashlib
import logging
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import boto3
import rasterio
from rasterio.crs import CRS
from rasterio.warp import calculate_default_transform, reproject, Resampling
from shapely.geometry import box, mapping
from sqlalchemy import create_engine, text

from earthwatch.providers.earth_search import EarthSearchProvider

logger = logging.getLogger(__name__)

# ── Config ────────────────────────────────────────────────────────────────────

MINIO_ENDPOINT = "http://localhost:9000"
MINIO_ACCESS_KEY = "earthwatch"
MINIO_SECRET_KEY = "earthwatch-dev"
MINIO_BUCKET = "earthwatch"

POSTGIS_URL = "postgresql+psycopg://earthwatch:earthwatch@localhost:5432/earthwatch"

REQUIRED_BANDS = ["B02", "B03", "B04", "B08"]
EXPECTED_CRS = "EPSG:32633"  # adjust to your AOI's UTM zone
MAX_CLOUD_COVER = 20.0
MIN_RESOLUTION_M = 8.0   # Sentinel-2 10m bands
MAX_RESOLUTION_M = 12.0


# ── Data classes ──────────────────────────────────────────────────────────────

@dataclass
class SceneCandidate:
    scene_id: str
    acquired_at: datetime
    geometry: dict          # GeoJSON polygon
    cloud_cover: float
    assets: dict[str, str]  # band -> href


@dataclass
class IngestedObservation:
    observation_id: str
    scene_id: str
    acquired_at: datetime
    asset_uris: dict[str, str] = field(default_factory=dict)
    checksums: dict[str, str] = field(default_factory=dict)


# ── STAC discovery ────────────────────────────────────────────────────────────

def discover_scenes(
    bbox: list[float],
    start: str,
    end: str,
    cloud_cover: float = MAX_CLOUD_COVER,
    max_scenes: int = 10,
) -> list[SceneCandidate]:
    """Search Earth Search STAC for Sentinel-2 L2A scenes."""
    provider = EarthSearchProvider()
    results = provider.search(
        bbox=bbox,
        datetime=f"{start}/{end}",
        collections=["sentinel-2-l2a"],
        query={"eo:cloud_cover": {"lt": cloud_cover}},
        max_items=max_scenes,
    )

    candidates = []
    for item in results:
        assets = {
            band: item["assets"][band]["href"]
            for band in REQUIRED_BANDS
            if band in item["assets"]
        }
        if len(assets) < len(REQUIRED_BANDS):
            logger.warning("Skipping %s: missing bands", item["id"])
            continue

        candidates.append(SceneCandidate(
            scene_id=item["id"],
            acquired_at=datetime.fromisoformat(
                item["properties"]["datetime"].replace("Z", "+00:00")
            ),
            geometry=item["geometry"],
            cloud_cover=item["properties"].get("eo:cloud_cover", 0.0),
            assets=assets,
        ))

    logger.info("Discovered %d candidate scenes", len(candidates))
    return candidates


# ── Download ──────────────────────────────────────────────────────────────────

def download_asset(url: str, dest: Path) -> Path:
    """Download a single band asset to a local temp file."""
    import httpx
    with httpx.stream("GET", url, follow_redirects=True, timeout=300.0) as r:
        r.raise_for_status()
        with open(dest, "wb") as f:
            for chunk in r.iter_bytes(chunk_size=1024 * 1024):
                f.write(chunk)
    logger.info("Downloaded %s -> %s (%d bytes)", url, dest.name, dest.stat().st_size)
    return dest


# ── Validate GeoTIFF ─────────────────────────────────────────────────────────

@dataclass
class RasterValidation:
    crs: str
    bounds: tuple[float, float, float, float]
    resolution: tuple[float, float]
    width: int
    height: int
    dtype: str
    nodata: float | None


def validate_geotiff(path: Path) -> RasterValidation:
    """Open and validate a GeoTIFF against ingestion rules."""
    with rasterio.open(path) as src:
        crs = src.crs
        if crs is None:
            raise ValueError(f"{path.name}: missing CRS")

        res_x, res_y = src.res
        if not (MIN_RESOLUTION_M <= abs(res_x) <= MAX_RESOLUTION_M):
            raise ValueError(
                f"{path.name}: resolution {res_x}m outside "
                f"[{MIN_RESOLUTION_M}, {MAX_RESOLUTION_M}]"
            )

        if src.count < 1:
            raise ValueError(f"{path.name}: no bands")

        return RasterValidation(
            crs=str(crs),
            bounds=tuple(src.bounds),
            resolution=(res_x, res_y),
            width=src.width,
            height=src.height,
            dtype=src.dtypes[0],
            nodata=src.nodata,
        )


# ── Convert to COG ───────────────────────────────────────────────────────────

def convert_to_cog(src_path: Path, dst_path: Path, target_crs: str = EXPECTED_CRS) -> None:
    """Reproject (if needed) and write a Cloud-Optimized GeoTIFF."""
    with rasterio.open(src_path) as src:
        dst_crs = CRS.from_string(target_crs)

        if src.crs == dst_crs:
            # Already in target CRS — just rewrite as COG
            data = src.read()
            profile = src.profile.copy()
        else:
            transform, width, height = calculate_default_transform(
                src.crs, dst_crs, src.width, src.height, *src.bounds
            )
            data = src.read(
                out_shape=(src.count, height, width),
                resampling=Resampling.bilinear,
            )
            profile = src.profile.copy()
            profile.update(
                crs=dst_crs,
                transform=transform,
                width=width,
                height=height,
            )

        profile.update(
            driver="GTiff",
            tiled=True,
            blockxsize=512,
            blockysize=512,
            compress="deflate",
            predictor=2,
            BIGTIFF="IF_SAFER",
        )

        with rasterio.open(dst_path, "w", **profile) as dst:
            dst.write(data)
            dst.build_overviews(
                [2, 4, 8, 16],
                Resampling.average,
            )
            dst.update_tags(ns="rio_overview", resampling="average")

    logger.info("COG written: %s", dst_path.name)


# ── MinIO storage ────────────────────────────────────────────────────────────

def get_s3_client() -> boto3.client:
    return boto3.client(
        "s3",
        endpoint_url=MINIO_ENDPOINT,
        aws_access_key_id=MINIO_ACCESS_KEY,
        aws_secret_access_key=MINIO_SECRET_KEY,
    )


def upload_to_minio(local_path: Path, scene_id: str, band: str) -> tuple[str, str]:
    """Upload COG to MinIO. Returns (s3_uri, sha256)."""
    key = f"scenes/{scene_id}/{band}.tif"
    sha = hashlib.sha256(local_path.read_bytes()).hexdigest()

    s3 = get_s3_client()
    s3.upload_file(
        str(local_path),
        MINIO_BUCKET,
        key,
        ExtraArgs={"ContentType": "image/tiff"},
    )
    uri = f"s3://{MINIO_BUCKET}/{key}"
    logger.info("Uploaded %s -> %s (sha256=%s...)", local_path.name, uri, sha[:12])
    return uri, sha


# ── PostGIS registration ─────────────────────────────────────────────────────

CREATE_OBSERVATIONS_TABLE = """
CREATE TABLE IF NOT EXISTS observations (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    scene_id        TEXT UNIQUE NOT NULL,
    acquisition_time TIMESTAMPTZ NOT NULL,
    sensor          TEXT NOT NULL DEFAULT 'Sentinel-2',
    platform        TEXT NOT NULL DEFAULT 'Sentinel-2',
    geometry        GEOMETRY(POLYGON, 4326) NOT NULL,
    crs             TEXT NOT NULL,
    resolution_x    DOUBLE PRECISION NOT NULL,
    resolution_y    DOUBLE PRECISION NOT NULL,
    width           INTEGER NOT NULL,
    height          INTEGER NOT NULL,
    cloud_cover     DOUBLE PRECISION,
    processing_version TEXT NOT NULL DEFAULT 'ingest-v1',
    created_at      TIMESTAMPTZ DEFAULT NOW()
);
"""

CREATE_ASSETS_TABLE = """
CREATE TABLE IF NOT EXISTS observation_assets (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    observation_id  UUID REFERENCES observations(id) ON DELETE CASCADE,
    band            TEXT NOT NULL,
    s3_uri          TEXT NOT NULL,
    sha256          TEXT NOT NULL,
    width           INTEGER NOT NULL,
    height          INTEGER NOT NULL,
    dtype           TEXT NOT NULL,
    nodata          DOUBLE PRECISION,
    UNIQUE(observation_id, band)
);
"""

CREATE_SPATIAL_INDEX = """
CREATE INDEX IF NOT EXISTS idx_observations_geometry
    ON observations USING GIST (geometry);
"""


def init_postgis_schema(engine) -> None:
    with engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS postgis;"))
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS pgcrypto;"))
        conn.execute(text(CREATE_OBSERVATIONS_TABLE))
        conn.execute(text(CREATE_ASSETS_TABLE))
        conn.execute(text(CREATE_SPATIAL_INDEX))
    logger.info("PostGIS schema initialized")


def register_observation(
    engine,
    candidate: SceneCandidate,
    validation: RasterValidation,
    asset_uris: dict[str, str],
    checksums: dict[str, str],
    band_validations: dict[str, RasterValidation],
) -> str:
    """Insert observation + assets into PostGIS. Returns observation UUID."""
    from shapely.geometry import shape

    geom = shape(candidate.geometry)
    if geom.geom_type != "Polygon":
        geom = geom.envelope  # MultiPolygon -> envelope as Polygon

    first_band = REQUIRED_BANDS[0]
    v = band_validations[first_band]

    with engine.begin() as conn:
        result = conn.execute(
            text("""
                INSERT INTO observations
                    (scene_id, acquisition_time, sensor, platform,
                     geometry, crs, resolution_x, resolution_y,
                     width, height, cloud_cover, processing_version)
                VALUES
                    (:scene_id, :acq, :sensor, :platform,
                     ST_GeomFromGeoJSON(:geom), :crs, :rx, :ry,
                     :w, :h, :cloud, 'ingest-v1')
                ON CONFLICT (scene_id) DO NOTHING
                RETURNING id
            """),
            {
                "scene_id": candidate.scene_id,
                "acq": candidate.acquired_at,
                "sensor": "Sentinel-2",
                "platform": "Sentinel-2",
                "geom": mapping(geom),
                "crs": v.crs,
                "rx": v.resolution[0],
                "ry": v.resolution[1],
                "w": v.width,
                "h": v.height,
                "cloud": candidate.cloud_cover,
            },
        )
        row = result.fetchone()
        if row is None:
            # Already exists — fetch existing ID
            row = conn.execute(
                text("SELECT id FROM observations WHERE scene_id = :sid"),
                {"sid": candidate.scene_id},
            ).fetchone()

        obs_id = str(row[0])

        for band in REQUIRED_BANDS:
            bv = band_validations[band]
            conn.execute(
                text("""
                    INSERT INTO observation_assets
                        (observation_id, band, s3_uri, sha256,
                         width, height, dtype, nodata)
                    VALUES
                        (:oid, :band, :uri, :sha, :w, :h, :dtype, :nodata)
                    ON CONFLICT (observation_id, band) DO NOTHING
                """),
                {
                    "oid": obs_id,
                    "band": band,
                    "uri": asset_uris[band],
                    "sha": checksums[band],
                    "w": bv.width,
                    "h": bv.height,
                    "dtype": bv.dtype,
                    "nodata": bv.nodata,
                },
            )

    logger.info("Registered observation %s (scene=%s)", obs_id, candidate.scene_id)
    return obs_id


# ── Orchestrator ─────────────────────────────────────────────────────────────

def ingest_aoi(
    bbox: list[float],
    start: str,
    end: str,
    cloud_cover: float = MAX_CLOUD_COVER,
    max_scenes: int = 10,
) -> list[IngestedObservation]:
    """Run the full ingestion pipeline for an AOI."""
    engine = create_engine(POSTGIS_URL)
    init_postgis_schema(engine)

    candidates = discover_scenes(bbox, start, end, cloud_cover, max_scenes)
    ingested = []

    for candidate in candidates:
        try:
            obs_id = _ingest_single_scene(candidate, engine)
            ingested.append(IngestedObservation(
                observation_id=obs_id,
                scene_id=candidate.scene_id,
                acquired_at=candidate.acquired_at,
            ))
        except Exception:
            logger.exception("Failed to ingest scene %s", candidate.scene_id)

    logger.info("Ingested %d/%d scenes", len(ingested), len(candidates))
    return ingested


def _ingest_single_scene(candidate: SceneCandidate, engine) -> str:
    """Download, validate, convert, store, and register one scene."""
    asset_uris: dict[str, str] = {}
    checksums: dict[str, str] = {}
    band_validations: dict[str, RasterValidation] = {}

    with tempfile.TemporaryDirectory(prefix=f"ew_{candidate.scene_id[:20]}_") as tmp:
        tmpdir = Path(tmp)

        for band in REQUIRED_BANDS:
            raw_path = tmpdir / f"{band}_raw.tif"
            cog_path = tmpdir / f"{band}.tif"

            # 1. Download
            download_asset(candidate.assets[band], raw_path)

            # 2. Validate
            val = validate_geotiff(raw_path)
            band_validations[band] = val

            # 3. Convert to COG
            convert_to_cog(raw_path, cog_path, target_crs=val.crs)

            # 4. Upload to MinIO
            uri, sha = upload_to_minio(cog_path, candidate.scene_id, band)
            asset_uris[band] = uri
            checksums[band] = sha

        # 5. Register in PostGIS
        obs_id = register_observation(
            engine, candidate,
            validation=band_validations[REQUIRED_BANDS[0]],
            asset_uris=asset_uris,
            checksums=checksums,
            band_validations=band_validations,
        )

    return obs_id