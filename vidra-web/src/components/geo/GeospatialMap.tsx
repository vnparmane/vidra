'use client';

import { useEffect, useRef, useState } from 'react';
import * as maplibregl from 'maplibre-gl';
import 'maplibre-gl/dist/maplibre-gl.css';

// MapLibre's default worker URL is resolved next to the bundled module, which
// breaks under Turbopack. Point it at the worker emitted by the bundler instead.
if (typeof window !== 'undefined') {
  maplibregl.setWorkerUrl(
    new URL('maplibre-gl/dist/maplibre-gl-worker.mjs', import.meta.url).href
  );
}
import type {
  BasemapStyle,
  ChangeClassKey,
  GeoAnalysisResponse,
  GeoPolygon,
  PatchMatch,
  SpectralLayerKey,
} from '@/types/geo';

export type DrawMode = 'pan' | 'draw_polygon' | 'draw_box';

interface GeospatialMapProps {
  center: [number, number]; // [lon, lat]
  zoom: number;
  flyToKey: number;
  basemap: BasemapStyle;
  drawMode: DrawMode;
  onDrawModeChange: (mode: DrawMode) => void;
  aoiPolygon: GeoPolygon | null;
  onAoiChange: (poly: GeoPolygon | null) => void;
  analysis: GeoAnalysisResponse | null;
  activeSceneId: string | null;
  baselineSceneId: string | null;
  spectralLayer: SpectralLayerKey;
  spectralOpacity: number;
  activeChangeLayers: Record<ChangeClassKey, boolean>;
  changeLayerOpacity: number;
  compareMode: boolean;
  highlightPatches?: PatchMatch[];
}

const CHANGE_KEYS: ChangeClassKey[] = [
  'urban_expansion',
  'new_construction',
  'vegetation_loss',
  'land_use_change',
  'water_body_change',
  'infrastructure_development',
  'feature_disappearance',
];

function createStyleSpec(basemap: BasemapStyle): maplibregl.StyleSpecification {
  const sources: maplibregl.StyleSpecification['sources'] = {
    esri: {
      type: 'raster',
      tiles: ['https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}'],
      tileSize: 256,
      attribution: 'Esri World Imagery',
    },
    carto_dark: {
      type: 'raster',
      tiles: ['https://basemaps.cartocdn.com/dark_all/{z}/{y}/{x}.png'],
      tileSize: 256,
      attribution: 'CartoDB Dark Matter',
    },
    carto_labels: {
      type: 'raster',
      tiles: ['https://basemaps.cartocdn.com/dark_only_labels/{z}/{y}/{x}.png'],
      tileSize: 256,
    },
  };

  const layers: maplibregl.LayerSpecification[] = [];
  if (basemap === 'satellite') {
    layers.push({ id: 'base-esri', type: 'raster', source: 'esri' });
  } else if (basemap === 'tactical') {
    layers.push({ id: 'base-carto', type: 'raster', source: 'carto_dark' });
  } else {
    layers.push({ id: 'base-esri', type: 'raster', source: 'esri' });
    layers.push({ id: 'base-labels', type: 'raster', source: 'carto_labels', paint: { 'raster-opacity': 0.85 } });
  }

  return { version: 8, sources, layers };
}

function emptyFeatureCollection(): GeoJSON.FeatureCollection {
  return { type: 'FeatureCollection', features: [] };
}

export function GeospatialMap({
  center,
  zoom,
  flyToKey,
  basemap,
  drawMode,
  onDrawModeChange,
  aoiPolygon,
  onAoiChange,
  analysis,
  activeSceneId,
  baselineSceneId,
  spectralLayer,
  spectralOpacity,
  activeChangeLayers,
  changeLayerOpacity,
  compareMode,
  highlightPatches = [],
}: GeospatialMapProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<maplibregl.Map | null>(null);
  const [mapReady, setMapReady] = useState(false);
  const [cursorCoords, setCursorCoords] = useState<{ lat: number; lon: number } | null>(null);
  const [draftVertices, setDraftVertices] = useState<[number, number][]>([]);
  const [swipePct, setSwipePct] = useState(50);

  const drawModeRef = useRef(drawMode);
  const draftRef = useRef(draftVertices);
  useEffect(() => {
    drawModeRef.current = drawMode;
    draftRef.current = draftVertices;
  }, [drawMode, draftVertices]);

  // Initialize MapLibre
  useEffect(() => {
    if (!containerRef.current || mapRef.current) return;
    const map = new maplibregl.Map({
      container: containerRef.current,
      style: createStyleSpec(basemap),
      center,
      zoom,
      attributionControl: false,
    });
    map.addControl(new maplibregl.NavigationControl({ showCompass: true }), 'top-right');
    map.addControl(new maplibregl.ScaleControl({ maxWidth: 120, unit: 'metric' }), 'bottom-right');

    map.on('load', () => {
      setMapReady(true);
    });

    map.on('mousemove', (e) => {
      setCursorCoords({ lat: e.lngLat.lat, lon: e.lngLat.lng });
    });

    mapRef.current = map;
    return () => {
      map.remove();
      mapRef.current = null;
      setMapReady(false);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Update basemap style
  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;
    setMapReady(false);
    map.setStyle(createStyleSpec(basemap));
    map.once('style.load', () => setMapReady(true));
  }, [basemap]);

  // Fly to coordinate when triggered
  useEffect(() => {
    const map = mapRef.current;
    if (!map || flyToKey === 0) return;
    map.flyTo({ center, zoom, duration: 1100 });
  }, [center, zoom, flyToKey]);

  // Handle map clicks for drawing AOI polygon / box
  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;

    const canvas = map.getCanvas();
    canvas.style.cursor = drawMode === 'pan' ? '' : 'crosshair';

    const onClick = (e: maplibregl.MapMouseEvent) => {
      const mode = drawModeRef.current;
      if (mode === 'pan') return;
      const pt: [number, number] = [
        Number(e.lngLat.lng.toFixed(6)),
        Number(e.lngLat.lat.toFixed(6)),
      ];

      if (mode === 'draw_box') {
        const current = draftRef.current;
        if (current.length === 0) {
          setDraftVertices([pt]);
        } else {
          const [lon0, lat0] = current[0];
          const [lon1, lat1] = pt;
          const w = Math.min(lon0, lon1);
          const eLon = Math.max(lon0, lon1);
          const s = Math.min(lat0, lat1);
          const n = Math.max(lat0, lat1);
          if (eLon - w > 0.001 && n - s > 0.001) {
            onAoiChange({
              type: 'Polygon',
              coordinates: [[[w, s], [eLon, s], [eLon, n], [w, n], [w, s]]],
            });
          }
          setDraftVertices([]);
          onDrawModeChange('pan');
        }
        return;
      }

      if (mode === 'draw_polygon') {
        setDraftVertices((prev) => [...prev, pt]);
      }
    };

    const onDblClick = (e: maplibregl.MapMouseEvent) => {
      if (drawModeRef.current !== 'draw_polygon') return;
      e.preventDefault();
      const verts = draftRef.current;
      if (verts.length >= 3) {
        onAoiChange({
          type: 'Polygon',
          coordinates: [[...verts, verts[0]]],
        });
        setDraftVertices([]);
        onDrawModeChange('pan');
      }
    };

    map.on('click', onClick);
    map.on('dblclick', onDblClick);
    return () => {
      map.off('click', onClick);
      map.off('dblclick', onDblClick);
    };
  }, [drawMode, onAoiChange, onDrawModeChange]);

  const visibleDraftVertices = drawMode === 'pan' ? [] : draftVertices;

  // Sync AOI + draft vector layers
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapReady) return;

    const aoiGeoJson: GeoJSON.FeatureCollection = aoiPolygon
      ? {
          type: 'FeatureCollection',
          features: [{ type: 'Feature', geometry: aoiPolygon, properties: {} }],
        }
      : emptyFeatureCollection();

    const draftFeatures: GeoJSON.Feature[] = [];
    if (visibleDraftVertices.length >= 2) {
      draftFeatures.push({
        type: 'Feature',
        geometry: { type: 'LineString', coordinates: visibleDraftVertices },
        properties: {},
      });
    }
    for (const v of visibleDraftVertices) {
      draftFeatures.push({
        type: 'Feature',
        geometry: { type: 'Point', coordinates: v },
        properties: {},
      });
    }
    const draftGeoJson: GeoJSON.FeatureCollection = {
      type: 'FeatureCollection',
      features: draftFeatures,
    };

    if (!map.getSource('aoi-source')) {
      map.addSource('aoi-source', { type: 'geojson', data: aoiGeoJson });
      map.addLayer({
        id: 'aoi-fill',
        type: 'fill',
        source: 'aoi-source',
        paint: { 'fill-color': '#38bdf8', 'fill-opacity': 0.08 },
      });
      map.addLayer({
        id: 'aoi-outline',
        type: 'line',
        source: 'aoi-source',
        paint: { 'line-color': '#38bdf8', 'line-width': 2.2, 'line-dasharray': [2, 1] },
      });
    } else {
      (map.getSource('aoi-source') as maplibregl.GeoJSONSource).setData(aoiGeoJson);
    }

    if (!map.getSource('draft-source')) {
      map.addSource('draft-source', { type: 'geojson', data: draftGeoJson });
      map.addLayer({
        id: 'draft-line',
        type: 'line',
        source: 'draft-source',
        filter: ['==', '$type', 'LineString'],
        paint: { 'line-color': '#fbbf24', 'line-width': 2 },
      });
      map.addLayer({
        id: 'draft-points',
        type: 'circle',
        source: 'draft-source',
        filter: ['==', '$type', 'Point'],
        paint: {
          'circle-radius': 4.5,
          'circle-color': '#fbbf24',
          'circle-stroke-width': 1.5,
          'circle-stroke-color': '#0b0f14',
        },
      });
    } else {
      (map.getSource('draft-source') as maplibregl.GeoJSONSource).setData(draftGeoJson);
    }

    const patchGeoJson: GeoJSON.FeatureCollection = {
      type: 'FeatureCollection',
      features: highlightPatches.map((p) => {
        const [w, s, e, n] = p.bbox;
        return {
          type: 'Feature',
          geometry: { type: 'Polygon', coordinates: [[[w, s], [e, s], [e, n], [w, n], [w, s]]] },
          properties: { similarity: p.similarity, patch_id: p.patch_id },
        };
      }),
    };
    if (!map.getSource('patch-source')) {
      map.addSource('patch-source', { type: 'geojson', data: patchGeoJson });
      map.addLayer({
        id: 'patch-fill',
        type: 'fill',
        source: 'patch-source',
        paint: { 'fill-color': '#34d399', 'fill-opacity': 0.14 },
      });
      map.addLayer({
        id: 'patch-outline',
        type: 'line',
        source: 'patch-source',
        paint: { 'line-color': '#34d399', 'line-width': 2 },
      });
    } else {
      (map.getSource('patch-source') as maplibregl.GeoJSONSource).setData(patchGeoJson);
    }
  }, [mapReady, aoiPolygon, visibleDraftVertices, highlightPatches]);

  // Sync georeferenced Sentinel-2 raster & change-detection PNG overlays
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapReady) return;

    const cleanupOverlay = (sourceId: string, layerId: string) => {
      if (map.getLayer(layerId)) map.removeLayer(layerId);
      if (map.getSource(sourceId)) map.removeSource(sourceId);
    };

    if (!analysis || !activeSceneId) {
      cleanupOverlay('spectral-raster-src', 'spectral-raster-layer');
      for (const k of CHANGE_KEYS) {
        cleanupOverlay(`chg-src-${k}`, `chg-layer-${k}`);
      }
      return;
    }

    const [west, south, east, north] = analysis.bbox;
    const coords: [[number, number], [number, number], [number, number], [number, number]] = [
      [west, north],
      [east, north],
      [east, south],
      [west, south],
    ];

    // 1. Spectral / Imagery Overlay
    if (spectralLayer !== 'none') {
      const url = `/api/geo/analyses/${analysis.analysis_id}/layers/${spectralLayer}?scene_id=${encodeURIComponent(activeSceneId)}`;
      const existing = map.getSource('spectral-raster-src') as maplibregl.ImageSource | undefined;
      if (existing) {
        existing.updateImage({ url, coordinates: coords });
      } else {
        map.addSource('spectral-raster-src', { type: 'image', url, coordinates: coords });
        map.addLayer(
          {
            id: 'spectral-raster-layer',
            type: 'raster',
            source: 'spectral-raster-src',
            paint: { 'raster-opacity': spectralOpacity, 'raster-fade-duration': 0 },
          },
          map.getLayer('aoi-outline') ? 'aoi-outline' : undefined
        );
      }
      if (map.getLayer('spectral-raster-layer')) {
        map.setPaintProperty('spectral-raster-layer', 'raster-opacity', spectralOpacity);
      }
    } else {
      cleanupOverlay('spectral-raster-src', 'spectral-raster-layer');
    }

    // 2. Six Independent Change-Detection Layers
    const baseId = baselineSceneId || analysis.baseline_scene_id;
    for (const key of CHANGE_KEYS) {
      const srcId = `chg-src-${key}`;
      const lyrId = `chg-layer-${key}`;
      if (activeChangeLayers[key]) {
        const url = `/api/geo/analyses/${analysis.analysis_id}/layers/${key}?scene_id=${encodeURIComponent(activeSceneId)}&baseline_scene_id=${encodeURIComponent(baseId)}`;
        const existing = map.getSource(srcId) as maplibregl.ImageSource | undefined;
        if (existing) {
          existing.updateImage({ url, coordinates: coords });
        } else {
          map.addSource(srcId, { type: 'image', url, coordinates: coords });
          map.addLayer(
            {
              id: lyrId,
              type: 'raster',
              source: srcId,
              paint: { 'raster-opacity': changeLayerOpacity, 'raster-fade-duration': 0 },
            },
            map.getLayer('aoi-outline') ? 'aoi-outline' : undefined
          );
        }
        if (map.getLayer(lyrId)) {
          map.setPaintProperty(lyrId, 'raster-opacity', changeLayerOpacity);
        }
      } else {
        cleanupOverlay(srcId, lyrId);
      }
    }
  }, [
    mapReady,
    analysis,
    activeSceneId,
    baselineSceneId,
    spectralLayer,
    spectralOpacity,
    activeChangeLayers,
    changeLayerOpacity,
  ]);

  const finishDraftPolygon = () => {
    if (draftVertices.length >= 3) {
      onAoiChange({
        type: 'Polygon',
        coordinates: [[...draftVertices, draftVertices[0]]],
      });
      setDraftVertices([]);
      onDrawModeChange('pan');
    }
  };

  const baseComparisonUrl =
    compareMode && analysis && baselineSceneId
      ? `/api/geo/analyses/${analysis.analysis_id}/layers/${spectralLayer === 'none' ? 'true_color' : spectralLayer}?scene_id=${encodeURIComponent(baselineSceneId)}`
      : null;
  const targetComparisonUrl =
    compareMode && analysis && activeSceneId
      ? `/api/geo/analyses/${analysis.analysis_id}/layers/${spectralLayer === 'none' ? 'true_color' : spectralLayer}?scene_id=${encodeURIComponent(activeSceneId)}`
      : null;

  return (
    <div className="relative w-full h-full bg-[#070A0E] overflow-hidden select-none">
      <div ref={containerRef} className="w-full h-full" />

      {/* Drawing Instruction Pill */}
      {drawMode !== 'pan' && (
        <div className="absolute top-3 left-1/2 -translate-x-1/2 z-20 flex items-center gap-3 px-4 py-2 rounded-full bg-surface-container-low/95 border border-amber-400/50 shadow-xl backdrop-blur-md text-xs font-mono">
          <span className="w-2 h-2 rounded-full bg-amber-400 animate-pulse" />
          <span className="text-on-surface">
            {drawMode === 'draw_polygon'
              ? `Click vertices on map (${draftVertices.length} placed) · Double-click to close`
              : draftVertices.length === 0
                ? 'Click first corner of AOI box'
                : 'Click opposite corner to complete AOI box'}
          </span>
          {drawMode === 'draw_polygon' && draftVertices.length >= 3 && (
            <button
              type="button"
              onClick={finishDraftPolygon}
              className="px-2.5 py-0.5 rounded bg-amber-500 text-slate-950 font-bold hover:brightness-110 cursor-pointer"
            >
              Complete AOI
            </button>
          )}
          <button
            type="button"
            onClick={() => {
              setDraftVertices([]);
              onDrawModeChange('pan');
            }}
            className="text-outline hover:text-on-surface cursor-pointer"
          >
            Cancel
          </button>
        </div>
      )}

      {/* Before / After Comparison Lens Overlay */}
      {compareMode && baseComparisonUrl && targetComparisonUrl && (
        <div className="absolute top-14 right-14 z-20 w-80 rounded-xl bg-surface-container-low/95 border border-primary/40 shadow-2xl backdrop-blur-md p-3 flex flex-col gap-2">
          <div className="flex items-center justify-between text-[11px] font-mono">
            <span className="text-primary font-bold uppercase tracking-wider">T0 vs T1 Visual Swipe</span>
            <span className="text-outline">{swipePct}%</span>
          </div>
          <div className="relative w-full aspect-square rounded-lg overflow-hidden bg-surface-container-lowest border border-outline-variant/30">
            <img src={targetComparisonUrl} alt="Target observation" className="absolute inset-0 w-full h-full object-contain" />
            <div className="absolute inset-0 overflow-hidden" style={{ clipPath: `inset(0 ${100 - swipePct}% 0 0)` }}>
              <img src={baseComparisonUrl} alt="Baseline observation" className="w-full h-full object-contain" />
            </div>
            <div
              className="absolute top-0 bottom-0 w-0.5 bg-primary shadow-[0_0_8px_#38bdf8]"
              style={{ left: `${swipePct}%` }}
            />
            <span className="absolute bottom-1.5 left-1.5 px-1.5 py-0.5 rounded bg-black/75 text-[10px] font-mono text-primary">
              T0: {analysis?.observations.find((o) => o.scene_id === baselineSceneId)?.date}
            </span>
            <span className="absolute bottom-1.5 right-1.5 px-1.5 py-0.5 rounded bg-black/75 text-[10px] font-mono text-tertiary">
              T1: {analysis?.observations.find((o) => o.scene_id === activeSceneId)?.date}
            </span>
          </div>
          <input
            type="range"
            min={0}
            max={100}
            value={swipePct}
            onChange={(e) => setSwipePct(Number(e.target.value))}
            aria-label="Baseline vs Target visual swipe"
            className="w-full accent-primary cursor-pointer"
          />
        </div>
      )}

      {/* Bottom-Left Coordinate & Telemetry HUD */}
      <div className="absolute bottom-4 left-4 z-10 flex items-center gap-3 px-3 py-1.5 rounded-lg bg-surface-container-low/90 border border-outline-variant/30 backdrop-blur-md text-[11px] font-mono text-on-surface-variant">
        <span className="text-primary font-semibold">EPSG:4326</span>
        <span className="text-outline">|</span>
        <span>
          {cursorCoords
            ? `${cursorCoords.lat.toFixed(5)}°, ${cursorCoords.lon.toFixed(5)}°`
            : `${center[1].toFixed(5)}°, ${center[0].toFixed(5)}°`}
        </span>
        {analysis && (
          <>
            <span className="text-outline">|</span>
            <span className="text-tertiary">AOI {analysis.aoi_area_ha.toLocaleString()} ha</span>
          </>
        )}
      </div>
    </div>
  );
}
