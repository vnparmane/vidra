export type ChangeClassKey =
  | 'urban_expansion'
  | 'new_construction'
  | 'vegetation_loss'
  | 'land_use_change'
  | 'water_body_change'
  | 'infrastructure_development'
  | 'feature_disappearance';

export type SpectralLayerKey = 'none' | 'true_color' | 'false_color' | 'ndvi' | 'ndwi' | 'ndbi';

export type BasemapStyle = 'satellite' | 'tactical' | 'hybrid';

export interface GeoPolygon {
  type: 'Polygon';
  coordinates: [number, number][][];
}

export interface DiscoveredScene {
  scene_id: string;
  acquired_at: string;
  date: string;
  cloud_cover: number;
  platform: string;
  constellation: string;
  sun_elevation: number | null;
  sun_azimuth: number | null;
  mgrs_tile: string | null;
  processing_baseline: string | null;
  bbox: [number, number, number, number];
  collection: string;
  provider: string;
  assets: Record<string, string>;
}

export interface GeoDiscoverResponse {
  bbox: [number, number, number, number];
  aoi_area_ha: number;
  provider: string;
  collection: string;
  total_matched: number;
  scenes: DiscoveredScene[];
}

export interface ChangeCluster {
  pixels: number;
  area_ha: number;
  bbox: [number, number, number, number];
  centroid: [number, number];
}

export interface ChangeClassMetric {
  label: string;
  color: string;
  description: string;
  pixels: number;
  area_ha: number;
  pct_of_aoi: number;
  confidence_score: number;
  first_appeared_at: string | null;
  seasonal_ndvi_offset?: number;
  registration?: {
    aligned: boolean;
    row_shift: number;
    column_shift: number;
    correlation: number;
  };
  mean_d_ndvi: number;
  mean_d_ndbi: number;
  mean_d_ndwi: number;
  clusters: ChangeCluster[];
}

export interface RankedChangeItem {
  change_class: ChangeClassKey;
  label: string;
  color: string;
  area_ha: number;
  pct_of_aoi: number;
  pixels: number;
  confidence_score: number;
  first_appeared_at: string | null;
  mean_d_ndvi: number;
  mean_d_ndbi: number;
  mean_d_ndwi: number;
  clusters: ChangeCluster[];
}

export interface GeoObservation {
  scene_id: string;
  acquired_at: string;
  date: string;
  cloud_cover: number;
  platform: string;
  constellation: string;
  sun_elevation: number | null;
  sun_azimuth: number | null;
  mgrs_tile: string | null;
  processing_baseline: string | null;
  bbox: [number, number, number, number];
  collection: string;
  provider: string;
  usable_fraction: number;
  usable_pct: number;
  valid_pixels: number;
  aoi_pixels: number;
  spectral: {
    ndvi: number | null;
    ndbi: number | null;
    ndwi: number | null;
    bsi: number | null;
  };
  changes: Record<ChangeClassKey, ChangeClassMetric>;
  ranked_changes: RankedChangeItem[];
  total_changed_ha: number;
}

export interface GeoAnalysisResponse {
  analysis_id: string;
  bbox: [number, number, number, number];
  aoi_area_ha: number;
  baseline_scene_id: string;
  change_classes: Record<ChangeClassKey, { label: string; hex: string; description: string }>;
  observations: GeoObservation[];
  provider: string;
  collection: string;
  indexed_patches?: number;
}

export interface PatchMatch {
  patch_id: string;
  analysis_id: string;
  scene_id: string;
  acquired_at: string;
  bbox: [number, number, number, number];
  centroid: [number, number];
  similarity: number;
  water_fraction: number;
  veg_fraction: number;
  built_fraction: number;
  change_tags: string[];
}

export interface ParsedGeoQuery {
  raw_query: string;
  intents: string[];
  spatial_context: string[];
  start_date: string;
  end_date: string;
  sensor: string;
}

export interface SemanticSearchResponse {
  parsed_query: ParsedGeoQuery;
  patch_matches: PatchMatch[];
  stac_discovery: (GeoDiscoverResponse & { error?: string }) | null;
}

export interface SimilarityCluster {
  cluster_id: number;
  label: string;
  color: string;
  count: number;
  avg_water_fraction: number;
  avg_veg_fraction: number;
  avg_built_fraction: number;
  patches: PatchMatch[];
}

export interface GeoReview {
  review_id: string;
  analysis_id: string;
  change_class: string;
  decision: 'confirmed' | 'rejected' | 'needs_review';
  note: string;
  reviewer: string;
  confidence_score: number | null;
  created_at: string;
}

export interface GeoHistoryEntry {
  entry_id: string;
  analysis_id: string;
  event_type: string;
  summary: string;
  actor: string;
  created_at: string;
}
