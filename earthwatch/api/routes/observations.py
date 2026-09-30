"""Observation retrieval API."""
from __future__ import annotations

import io

import boto3
import rasterio
from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import create_engine, text
from ..policy import requires, Role

router = APIRouter(prefix="/observations", tags=["observations"])

POSTGIS_URL = "postgresql+psycopg://earthwatch:earthwatch@localhost:5432/earthwatch"
MINIO_ENDPOINT = "http://localhost:9000"


def get_engine():
    return create_engine(POSTGIS_URL)


def get_s3():
    return boto3.client(
        "s3",
        endpoint_url=MINIO_ENDPOINT,
        aws_access_key_id="earthwatch",
        aws_secret_access_key="earthwatch-dev",
    )


@router.get("")
@requires(Role.VIEWER)
def list_observations(
    bbox: str | None = Query(None, description="minx,miny,maxx,maxy"),
    start: str | None = Query(None, description="ISO 8601 start date"),
    end: str | None = Query(None, description="ISO 8601 end date"),
    limit: int = Query(50, ge=1, le=200),
):
    """List observations with optional spatial and temporal filters."""
    engine = get_engine()
    conditions = []
    params: dict = {"limit": limit}

    if bbox:
        parts = [float(x) for x in bbox.split(",")]
        if len(parts) != 4:
            raise HTTPException(400, "bbox must be minx,miny,maxx,maxy")
        conditions.append(
            "geometry && ST_MakeEnvelope(:minx, :miny, :maxx, :maxy, 4326)"
        )
        params.update(dict(zip(["minx", "miny", "maxx", "maxy"], parts)))

    if start:
        conditions.append("acquisition_time >= :start")
        params["start"] = start
    if end:
        conditions.append("acquisition_time <= :end")
        params["end"] = end

    where = f"WHERE {' AND '.join(conditions)}" if conditions else ""

    with engine.connect() as conn:
        rows = conn.execute(
            text(f"""
                SELECT
                    id, scene_id, acquisition_time, sensor, platform,
                    ST_AsGeoJSON(geometry) AS geometry,
                    crs, resolution_x, resolution_y,
                    cloud_cover, processing_version, created_at
                FROM observations
                {where}
                ORDER BY acquisition_time
                LIMIT :limit
            """),
            params,
        ).mappings().all()

        # Fetch assets for each observation
        results = []
        for row in rows:
            assets = conn.execute(
                text("""
                    SELECT band, s3_uri, sha256, width, height, dtype
                    FROM observation_assets
                    WHERE observation_id = :oid
                """),
                {"oid": row["id"]},
            ).mappings().all()

            results.append({
                **dict(row),
                "geometry": __import__("json").loads(row["geometry"]),
                "assets": {a["band"]: {
                    "uri": a["s3_uri"],
                    "sha256": a["sha256"],
                    "width": a["width"],
                    "height": a["height"],
                    "dtype": a["dtype"],
                } for a in assets},
            })

    return {"observations": results, "count": len(results)}


@router.get("/{observation_id}")
@requires(Role.VIEWER)
def get_observation(observation_id: str):
    """Get a single observation by ID."""
    engine = get_engine()
    with engine.connect() as conn:
        row = conn.execute(
            text("""
                SELECT
                    id, scene_id, acquisition_time, sensor, platform,
                    ST_AsGeoJSON(geometry) AS geometry,
                    crs, resolution_x, resolution_y,
                    cloud_cover, processing_version, created_at
                FROM observations
                WHERE id = :oid
            """),
            {"oid": observation_id},
        ).mappings().first()

        if not row:
            raise HTTPException(404, f"Observation {observation_id} not found")

        assets = conn.execute(
            text("""
                SELECT band, s3_uri, sha256, width, height, dtype, nodata
                FROM observation_assets
                WHERE observation_id = :oid
            """),
            {"oid": observation_id},
        ).mappings().all()

    import json
    return {
        **dict(row),
        "geometry": json.loads(row["geometry"]),
        "assets": {a["band"]: dict(a) for a in assets},
    }


@router.get("/{observation_id}/asset/{band}")
@requires(Role.VIEWER)
def get_observation_asset(observation_id: str, band: str):
    """Stream a COG asset from MinIO."""
    engine = get_engine()
    with engine.connect() as conn:
        row = conn.execute(
            text("""
                SELECT s3_uri, sha256 FROM observation_assets
                WHERE observation_id = :oid AND band = :band
            """),
            {"oid": observation_id, "band": band.upper()},
        ).first()

    if not row:
        raise HTTPException(404, f"Asset {band} not found for observation {observation_id}")

    s3_uri, expected_sha = row
    # Parse s3://bucket/key
    parts = s3_uri.replace("s3://", "").split("/", 1)
    bucket, key = parts[0], parts[1]

    s3 = get_s3()
    try:
        obj = s3.get_object(Bucket=bucket, Key=key)
        data = obj["Body"].read()
    except s3.exceptions.NoSuchKey:
        raise HTTPException(404, f"Object {key} not found in storage")

    # Verify checksum
    import hashlib
    actual_sha = hashlib.sha256(data).hexdigest()
    if actual_sha != expected_sha:
        raise HTTPException(500, "Checksum mismatch â€” data corruption detected")

    from fastapi.responses import Response
    return Response(
        content=data,
        media_type="image/tiff",
        headers={
            "Content-Disposition": f'attachment; filename="{band.upper()}.tif"',
            "X-Checksum-SHA256": actual_sha,
        },
    )
