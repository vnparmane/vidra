import json
import math

from .contracts import identifier


class ReferenceDatasets:
    def __init__(self, catalog):
        self.catalog = catalog

    def import_features(self, tenant, dataset_id, collection, *, license, source, version, approved=False):
        identifier(dataset_id)
        if approved is not True or not all(isinstance(value, str) and 3 <= len(value) <= 1000 for value in (license, source, version)):
            raise ValueError("Operator data-use approval and source/license/version are required")
        if collection.get("type") != "FeatureCollection" or not 1 <= len(collection.get("features", [])) <= 1000:
            raise ValueError("Expected a bounded GeoJSON FeatureCollection")
        if len(json.dumps(collection, allow_nan=False).encode()) > 4 * 1024 * 1024:
            raise ValueError("Reference dataset exceeds import budget")
        with self.catalog.transaction(tenant) as connection:
            for feature in collection["features"]:
                feature_id = identifier(str(feature["id"]))
                geometry = feature["geometry"]
                if geometry.get("type") not in {"Polygon", "MultiPolygon"}:
                    raise ValueError("Only WGS84 polygon reference features are supported")
                polygons = [geometry["coordinates"]] if geometry["type"] == "Polygon" else geometry["coordinates"]
                if not polygons:
                    raise ValueError("Empty multipolygons are not supported")
                for polygon in polygons:
                    if not polygon:
                        raise ValueError("Empty polygons are not supported")
                    for ring in polygon:
                        if len(ring) < 4 or ring[0] != ring[-1]:
                            raise ValueError("Polygon rings must be closed")
                        for coordinate in ring:
                            if not isinstance(coordinate, list) or len(coordinate) != 2 or not all(type(value) in {int, float} and math.isfinite(value) for value in coordinate):
                                raise ValueError("Expected finite two-dimensional coordinates")
                            if not -180 <= coordinate[0] <= 180 or not -90 <= coordinate[1] <= 90:
                                raise ValueError("Reference dataset must be WGS84 longitude/latitude")
                connection.execute("""INSERT INTO ew_reference_features
                    (tenant_id,dataset_id,feature_id,geometry,properties,license,source,version)
                    VALUES (%s,%s,%s,ST_Multi(ST_SetSRID(ST_GeomFromGeoJSON(%s),4326)),%s::jsonb,%s,%s,%s)""",
                    (tenant, dataset_id, feature_id, json.dumps(geometry), json.dumps(feature.get("properties", {})), license, source, version))
        return len(collection["features"])

    def nearby_tiles(self, tenant, dataset_id, *, distance_meters=5000, limit=100):
        identifier(dataset_id)
        if not 0 <= distance_meters <= 100000 or not 1 <= limit <= 1000:
            raise ValueError("Invalid distance/result budget")
        with self.catalog.transaction(tenant) as connection:
            return [row["document"] for row in connection.execute("""SELECT document FROM ew_tiles AS tiles
                WHERE tenant_id=%s AND EXISTS (SELECT 1 FROM ew_reference_features AS features
                WHERE features.tenant_id=tiles.tenant_id AND dataset_id=%s
                AND ST_DWithin(tiles.footprint::geography,features.geometry::geography,%s))
                ORDER BY tile_id LIMIT %s""", (tenant, dataset_id, distance_meters, limit)).fetchall()]