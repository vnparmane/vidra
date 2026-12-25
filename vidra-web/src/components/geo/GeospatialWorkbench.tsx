'use client';

import { useEffect, useState } from 'react';
import { fetchVidra } from '@/lib/api';
import type {
  BasemapStyle,
  ChangeClassKey,
  GeoAnalysisResponse,
  GeoDiscoverResponse,
  GeoPolygon,
  PatchMatch,
  SemanticSearchResponse,
  SpectralLayerKey,
} from '@/types/geo';
import { GeospatialMap, type DrawMode } from './GeospatialMap';
import { HistoricalTimeline } from './HistoricalTimeline';
import { ObservationPanel } from './ObservationPanel';

interface HotspotPreset {
  name: string;
  center: [number, number]; // [lon, lat]
  zoom: number;
  polygon: GeoPolygon;
}

const HOTSPOT_PRESETS: HotspotPreset[] = [
  {
    name: 'Jewar Airport Corridor, IN',
    center: [77.61, 28.13],
    zoom: 12.2,
    polygon: {
      type: 'Polygon',
      coordinates: [[[77.575, 28.105], [77.645, 28.105], [77.645, 28.155], [77.575, 28.155], [77.575, 28.105]]],
    },
  },
  {
    name: 'Bengaluru Urban Edge, IN',
    center: [77.74, 12.97],
    zoom: 12.2,
    polygon: {
      type: 'Polygon',
      coordinates: [[[77.705, 12.945], [77.775, 12.945], [77.775, 12.995], [77.705, 12.995], [77.705, 12.945]]],
    },
  },
  {
    name: 'Lake Mead Hoover Dam, US',
    center: [-114.74, 36.04],
    zoom: 12.0,
    polygon: {
      type: 'Polygon',
      coordinates: [[[-114.78, 36.01], [-114.70, 36.01], [-114.70, 36.07], [-114.78, 36.07], [-114.78, 36.01]]],
    },
  },
  {
    name: 'New Cairo Expansion, EG',
    center: [31.65, 30.01],
    zoom: 12.0,
    polygon: {
      type: 'Polygon',
      coordinates: [[[31.61, 29.98], [31.69, 29.98], [31.69, 30.04], [31.61, 30.04], [31.61, 29.98]]],
    },
  },
];

const DEFAULT_CHANGE_LAYERS: Record<ChangeClassKey, boolean> = {
  urban_expansion: true,
  new_construction: true,
  vegetation_loss: true,
  land_use_change: false,
  water_body_change: true,
  infrastructure_development: true,
  feature_disappearance: true,
};

const CHANGE_META: { key: ChangeClassKey; label: string; color: string }[] = [
  { key: 'urban_expansion', label: 'Urban Expansion', color: '#f97316' },
  { key: 'new_construction', label: 'New Construction', color: '#ef4444' },
  { key: 'vegetation_loss', label: 'Vegetation Loss', color: '#eab308' },
  { key: 'land_use_change', label: 'Land-Use Change', color: '#a855f7' },
  { key: 'water_body_change', label: 'Water-Body Changes', color: '#06b6d4' },
  { key: 'infrastructure_development', label: 'Infrastructure Dev', color: '#3b82f6' },
  { key: 'feature_disappearance', label: 'Feature Disappearance', color: '#ec4899' },
];

export function GeospatialWorkbench() {
  const [center, setCenter] = useState<[number, number]>(HOTSPOT_PRESETS[0].center);
  const [zoom, setZoom] = useState<number>(HOTSPOT_PRESETS[0].zoom);
  const [flyToKey, setFlyToKey] = useState(0);
  const [coordInput, setCoordInput] = useState('28.1300, 77.6100');

  const [basemap, setBasemap] = useState<BasemapStyle>('satellite');
  const [drawMode, setDrawMode] = useState<DrawMode>('pan');
  const [aoiPolygon, setAoiPolygon] = useState<GeoPolygon | null>(HOTSPOT_PRESETS[0].polygon);

  const [startDate, setStartDate] = useState('2024-01-01');
  const [endDate, setEndDate] = useState('2026-12-25');
  const [maxCloud, setMaxCloud] = useState(20);
  const [selectedSensors, setSelectedSensors] = useState<string[]>(['sentinel-2-c1-l2a']);

  const [discovering, setDiscovering] = useState(false);
  const [analyzing, setAnalyzing] = useState(false);
  const [statusError, setStatusError] = useState<string | null>(null);
  const [discovered, setDiscovered] = useState<GeoDiscoverResponse | null>(null);
  const [analysis, setAnalysis] = useState<GeoAnalysisResponse | null>(null);

  const [activeSceneId, setActiveSceneId] = useState<string | null>(null);
  const [baselineSceneId, setBaselineSceneId] = useState<string | null>(null);
  const [playing, setPlaying] = useState(false);

  const [spectralLayer, setSpectralLayer] = useState<SpectralLayerKey>('true_color');
  const [spectralOpacity, setSpectralOpacity] = useState(0.85);
  const [activeChangeLayers, setActiveChangeLayers] = useState<Record<ChangeClassKey, boolean>>(DEFAULT_CHANGE_LAYERS);
  const [changeLayerOpacity, setChangeLayerOpacity] = useState(0.85);
  const [compareMode, setCompareMode] = useState(false);

  // AI Semantic Search + Reference Image + Similarity highlight state
  const [nlQuery, setNlQuery] = useState('Find newly constructed buildings near rivers between January 2023 and December 2025');
  const [searching, setSearching] = useState(false);
  const [searchResult, setSearchResult] = useState<SemanticSearchResponse | null>(null);
  const [highlightPatches, setHighlightPatches] = useState<PatchMatch[]>([]);

  // Playback timer for historical timeline
  useEffect(() => {
    if (!playing || !analysis || analysis.observations.length < 2) return;
    const timer = setInterval(() => {
      setActiveSceneId((prev) => {
        const idx = analysis.observations.findIndex((o) => o.scene_id === prev);
        const nextIdx = (idx + 1) % analysis.observations.length;
        return analysis.observations[nextIdx].scene_id;
      });
    }, 1600);
    return () => clearInterval(timer);
  }, [playing, analysis]);

  const handleFlyToCoords = (e: React.FormEvent) => {
    e.preventDefault();
    setStatusError(null);
    const parts = coordInput.split(',').map((s) => Number(s.trim()));
    if (parts.length !== 2 || parts.some((n) => !Number.isFinite(n))) {
      setStatusError('Enter coordinates as: lat, lon (e.g. 28.13, 77.61)');
      return;
    }
    const [lat, lon] = parts;
    if (lat < -85 || lat > 85 || lon < -180 || lon > 180) {
      setStatusError('Latitude must be [-85, 85] and Longitude [-180, 180]');
      return;
    }
    setCenter([lon, lat]);
    setZoom(12.2);
    setFlyToKey((k) => k + 1);
  };

  const handleSelectPreset = (preset: HotspotPreset) => {
    setCenter(preset.center);
    setZoom(preset.zoom);
    setCoordInput(`${preset.center[1].toFixed(4)}, ${preset.center[0].toFixed(4)}`);
    setAoiPolygon(preset.polygon);
    setFlyToKey((k) => k + 1);
    setDiscovered(null);
    setAnalysis(null);
    setStatusError(null);
  };

  const handleDiscoverAndAnalyze = async (autoAnalyze: boolean) => {
    if (!aoiPolygon) {
      setStatusError('Draw or select an AOI polygon on the map first.');
      return;
    }
    setStatusError(null);
    setDiscovering(true);
    try {
      const disc = await fetchVidra<GeoDiscoverResponse>('/api/geo/discover', {
        method: 'POST',
        body: JSON.stringify({
          geometry: aoiPolygon,
          start: `${startDate}T00:00:00Z`,
          end: `${endDate}T23:59:59Z`,
          max_cloud: maxCloud,
          max_scenes: 8,
        }),
      });
      if (!disc) throw new Error('Empty discovery response');
      setDiscovered(disc);
      if (disc.scenes.length < 2) {
        setStatusError(
          `Found only ${disc.scenes.length} cloud-filtered scene(s). Widen date range or increase max cloud %.`
        );
        setDiscovering(false);
        return;
      }

      if (autoAnalyze) {
        setDiscovering(false);
        await runAnalysis(aoiPolygon, disc.scenes);
      }
    } catch (err: unknown) {
      setStatusError(err instanceof Error ? err.message : String(err));
    } finally {
      setDiscovering(false);
    }
  };

  const runAnalysis = async (poly: GeoPolygon, scenes: GeoDiscoverResponse['scenes']) => {
    setAnalyzing(true);
    setStatusError(null);
    try {
      const res = await fetchVidra<GeoAnalysisResponse>('/api/geo/analyze', {
        method: 'POST',
        body: JSON.stringify({
          geometry: poly,
          scenes,
        }),
      });
      if (!res) throw new Error('Empty analysis response');
      setAnalysis(res);
      setBaselineSceneId(res.baseline_scene_id);
      setActiveSceneId(res.observations[res.observations.length - 1]?.scene_id ?? null);
    } catch (err: unknown) {
      setStatusError(err instanceof Error ? err.message : String(err));
    } finally {
      setAnalyzing(false);
    }
  };

  const toggleChangeLayer = (key: ChangeClassKey) => {
    setActiveChangeLayers((prev) => ({ ...prev, [key]: !prev[key] }));
  };

  const handleSemanticSearch = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!nlQuery.trim()) return;
    setSearching(true);
    setStatusError(null);
    try {
      const bbox = aoiPolygon
        ? [
            Math.min(...aoiPolygon.coordinates[0].map((p) => p[0])),
            Math.min(...aoiPolygon.coordinates[0].map((p) => p[1])),
            Math.max(...aoiPolygon.coordinates[0].map((p) => p[0])),
            Math.max(...aoiPolygon.coordinates[0].map((p) => p[1])),
          ]
        : null;

      // Query both NL intent parser/STAC discovery AND RemoteCLIP + Qdrant tile index
      const [res, qdrantRes] = await Promise.all([
        fetchVidra<SemanticSearchResponse>('/api/geo/search', {
          method: 'POST',
          body: JSON.stringify({
            query: nlQuery.trim(),
            geometry: aoiPolygon,
            max_cloud: maxCloud,
          }),
        }),
        fetchVidra<{ hits: PatchMatch[] }>('/api/geo/search/text', {
          method: 'POST',
          body: JSON.stringify({
            query: nlQuery.trim(),
            bbox,
            sensor: selectedSensors[0] || null,
            start_date: `${startDate}T00:00:00Z`,
            end_date: `${endDate}T23:59:59Z`,
          }),
        }).catch(() => ({ hits: [] })),
      ]);
      if (!res) return;
      setSearchResult(res);
      const combinedHits = [...(qdrantRes?.hits || []), ...(res.patch_matches || [])];
      setHighlightPatches(combinedHits);
      setStartDate(res.parsed_query.start_date.slice(0, 10));
      setEndDate(res.parsed_query.end_date.slice(0, 10));
      if (res.stac_discovery && res.stac_discovery.scenes?.length >= 2) {
        setDiscovered(res.stac_discovery);
        await runAnalysis(aoiPolygon!, res.stac_discovery.scenes);
      }
    } catch (err: unknown) {
      setStatusError(err instanceof Error ? err.message : String(err));
    } finally {
      setSearching(false);
    }
  };

  const handleRerankWithFeedback = async () => {
    if (!analysis || !nlQuery.trim()) return;
    setSearching(true);
    try {
      const res = await fetchVidra<{ hits: PatchMatch[] }>('/api/geo/search/rerank', {
        method: 'POST',
        body: JSON.stringify({
          investigation_id: analysis.analysis_id,
          query: nlQuery.trim(),
          bbox: analysis.bbox,
        }),
      });
      if (res?.hits) setHighlightPatches(res.hits);
    } catch (err: unknown) {
      setStatusError(err instanceof Error ? err.message : String(err));
    } finally {
      setSearching(false);
    }
  };

  const handleImageSearch = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setSearching(true);
    setStatusError(null);
    try {
      const resp = await fetch('/api/geo/search/by-image', {
        method: 'POST',
        headers: { 'Content-Type': file.type || 'image/png' },
        body: file,
      });
      if (!resp.ok) {
        throw new Error(`Image search failed (${resp.status})`);
      }
      const data = (await resp.json()) as { filename: string; matches: PatchMatch[] };
      setHighlightPatches(data.matches);
      if (data.matches[0]?.centroid) {
        setCenter(data.matches[0].centroid);
        setZoom(13.2);
        setFlyToKey((k) => k + 1);
      }
    } catch (err: unknown) {
      setStatusError(err instanceof Error ? err.message : String(err));
    } finally {
      setSearching(false);
      e.target.value = '';
    }
  };

  const activeObservation =
    analysis?.observations.find((o) => o.scene_id === activeSceneId) ||
    analysis?.observations[analysis.observations.length - 1] ||
    null;
  const baselineObservation =
    analysis?.observations.find((o) => o.scene_id === baselineSceneId) ||
    analysis?.observations[0] ||
    null;

  return (
    <div className="flex w-full h-[calc(100vh-3.5rem)] overflow-hidden bg-surface-container-lowest">
      {/* LEFT ANALYST CONTROL RAIL */}
      <aside className="w-80 shrink-0 bg-surface-container-low border-r border-outline-variant/30 flex flex-col overflow-y-auto p-3.5 gap-3.5">
        {/* Step 1: Coordinates & Location */}
        <section className="bg-surface-container rounded-lg p-3 border border-outline-variant/25 flex flex-col gap-2">
          <div className="flex items-center justify-between">
            <span className="text-[10px] font-mono uppercase tracking-wider text-primary font-bold">
              1. Target Coordinates
            </span>
            <select
              aria-label="Basemap style"
              value={basemap}
              onChange={(e) => setBasemap(e.target.value as BasemapStyle)}
              className="rounded bg-surface-container-highest border border-outline-variant/30 px-1.5 py-0.5 text-[10px] font-mono text-on-surface"
            >
              <option value="satellite">Satellite</option>
              <option value="hybrid">Hybrid</option>
              <option value="tactical">Tactical Dark</option>
            </select>
          </div>
          <form onSubmit={handleFlyToCoords} className="flex gap-1.5">
            <input
              type="text"
              value={coordInput}
              onChange={(e) => setCoordInput(e.target.value)}
              placeholder="lat, lon"
              className="flex-1 min-w-0 px-2.5 py-1.5 rounded bg-surface-container-lowest border border-outline-variant/30 text-xs font-mono text-on-surface"
            />
            <button
              type="submit"
              className="px-2.5 py-1.5 rounded bg-surface-container-high border border-outline-variant/40 text-xs font-mono font-semibold text-primary hover:bg-primary-container hover:text-on-primary-container cursor-pointer"
            >
              Fly
            </button>
          </form>
          <div className="flex flex-col gap-1">
            <span className="text-[10px] font-mono text-outline">Quick AOI Presets:</span>
            <select
              aria-label="Select preset AOI"
              onChange={(e) => {
                const p = HOTSPOT_PRESETS.find((x) => x.name === e.target.value);
                if (p) handleSelectPreset(p);
              }}
              className="w-full rounded bg-surface-container-lowest border border-outline-variant/30 px-2 py-1.5 text-[11px] font-mono text-on-surface"
            >
              {HOTSPOT_PRESETS.map((p) => (
                <option key={p.name} value={p.name}>
                  {p.name}
                </option>
              ))}
            </select>
          </div>
        </section>

        {/* Step 2: AOI Polygon & Satellite Discovery */}
        <section className="bg-surface-container rounded-lg p-3 border border-outline-variant/25 flex flex-col gap-2.5">
          <span className="text-[10px] font-mono uppercase tracking-wider text-primary font-bold">
            2. AOI Polygon & Date Range
          </span>
          <div className="grid grid-cols-3 gap-1.5 text-[11px] font-mono">
            <button
              type="button"
              onClick={() => setDrawMode(drawMode === 'draw_polygon' ? 'pan' : 'draw_polygon')}
              className={`py-1.5 rounded border font-semibold cursor-pointer ${
                drawMode === 'draw_polygon'
                  ? 'bg-amber-500 text-slate-950 border-amber-400'
                  : 'bg-surface-container-high text-on-surface border-outline-variant/30 hover:border-primary/50'
              }`}
            >
              Polygon
            </button>
            <button
              type="button"
              onClick={() => setDrawMode(drawMode === 'draw_box' ? 'pan' : 'draw_box')}
              className={`py-1.5 rounded border font-semibold cursor-pointer ${
                drawMode === 'draw_box'
                  ? 'bg-amber-500 text-slate-950 border-amber-400'
                  : 'bg-surface-container-high text-on-surface border-outline-variant/30 hover:border-primary/50'
              }`}
            >
              Box AOI
            </button>
            <button
              type="button"
              onClick={() => {
                setAoiPolygon(null);
                setAnalysis(null);
                setDiscovered(null);
              }}
              className="py-1.5 rounded border bg-surface-container-lowest text-outline border-outline-variant/30 hover:text-error cursor-pointer"
            >
              Clear
            </button>
          </div>

          <div className="grid grid-cols-2 gap-1.5 text-[11px] font-mono">
            <label className="flex flex-col gap-0.5 text-outline">
              <span>Start</span>
              <input
                type="date"
                value={startDate}
                onChange={(e) => setStartDate(e.target.value)}
                className="px-2 py-1 rounded bg-surface-container-lowest border border-outline-variant/30 text-on-surface"
              />
            </label>
            <label className="flex flex-col gap-0.5 text-outline">
              <span>End</span>
              <input
                type="date"
                value={endDate}
                onChange={(e) => setEndDate(e.target.value)}
                className="px-2 py-1 rounded bg-surface-container-lowest border border-outline-variant/30 text-on-surface"
              />
            </label>
          </div>

          <label className="flex flex-col gap-1 text-[11px] font-mono text-outline">
            <div className="flex justify-between">
              <span>Max Cloud Cover</span>
              <span className="text-on-surface">{maxCloud}%</span>
            </div>
            <input
              type="range"
              min={5}
              max={60}
              step={5}
              value={maxCloud}
              onChange={(e) => setMaxCloud(Number(e.target.value))}
              className="accent-primary cursor-pointer"
            />
          </label>

          <div className="flex flex-wrap gap-1 text-[10px] font-mono">
            {[
              ['sentinel-2-c1-l2a', 'S2 C1 L2A'],
              ['sentinel-1-rtc', 'S1 RTC SAR'],
              ['landsat-c2-l2', 'Landsat C2'],
              ['bhuvan', 'Bhuvan'],
            ].map(([id, label]) => {
              const active = selectedSensors.includes(id);
              return (
                <button
                  key={id}
                  type="button"
                  onClick={() =>
                    setSelectedSensors((prev) =>
                      prev.includes(id) ? (prev.length > 1 ? prev.filter((x) => x !== id) : prev) : [...prev, id]
                    )
                  }
                  className={`px-2 py-0.5 rounded border cursor-pointer ${
                    active
                      ? 'bg-primary-container text-on-primary-container border-primary/50 font-bold'
                      : 'bg-surface-container-lowest text-outline border-outline-variant/30'
                  }`}
                >
                  {label}
                </button>
              );
            })}
          </div>

          <button
            type="button"
            disabled={discovering || analyzing || !aoiPolygon}
            onClick={() => handleDiscoverAndAnalyze(true)}
            className="w-full py-2 rounded-lg bg-primary text-on-primary font-bold text-xs uppercase tracking-wider hover:brightness-110 disabled:opacity-50 cursor-pointer transition-all"
          >
            {discovering
              ? 'Querying Sentinel-2 STAC...'
              : analyzing
                ? 'Analyzing Multi-Date COGs...'
                : 'Ingest & Analyze AOI'}
          </button>

          {discovered && (
            <div className="text-[10px] font-mono text-outline flex justify-between">
              <span>STAC Matched: {discovered.total_matched} dates</span>
              <span>Analyzed: {discovered.scenes.length}</span>
            </div>
          )}
          {statusError && (
            <div className="p-2 rounded bg-error-container/60 border border-error/40 text-[11px] font-mono text-on-error-container">
              {statusError}
            </div>
          )}
        </section>

        {/* Step 3: Spectral & Change-Detection Layer Stack */}
        <section className="bg-surface-container rounded-lg p-3 border border-outline-variant/25 flex flex-col gap-2.5">
          <div className="flex items-center justify-between">
            <span className="text-[10px] font-mono uppercase tracking-wider text-primary font-bold">
              3. Intelligence Layers
            </span>
            {analysis && (
              <button
                type="button"
                onClick={() => setCompareMode((c) => !c)}
                className={`px-2 py-0.5 rounded text-[10px] font-mono font-bold cursor-pointer ${
                  compareMode
                    ? 'bg-primary text-on-primary'
                    : 'bg-surface-container-high text-outline hover:text-on-surface'
                }`}
              >
                {compareMode ? 'Swipe: ON' : 'Swipe T0/T1'}
              </button>
            )}
          </div>

          {/* Spectral Product Selector */}
          <div className="flex flex-col gap-1">
            <span className="text-[10px] font-mono text-outline">Satellite Raster Layer</span>
            <select
              aria-label="Satellite spectral layer"
              value={spectralLayer}
              onChange={(e) => setSpectralLayer(e.target.value as SpectralLayerKey)}
              className="w-full rounded bg-surface-container-lowest border border-outline-variant/30 px-2 py-1.5 text-xs font-mono text-on-surface"
            >
              <option value="none">None (Basemap Only)</option>
              <option value="true_color">Sentinel-2 True Color (RGB)</option>
              <option value="false_color">False Color (NIR-R-G)</option>
              <option value="ndvi">NDVI (Vegetation Index)</option>
              <option value="ndwi">NDWI (Water Index)</option>
              <option value="ndbi">NDBI (Built-Up Index)</option>
            </select>
            {spectralLayer !== 'none' && (
              <input
                type="range"
                min={0.1}
                max={1}
                step={0.05}
                value={spectralOpacity}
                onChange={(e) => setSpectralOpacity(Number(e.target.value))}
                aria-label="Spectral layer opacity"
                className="w-full accent-primary cursor-pointer mt-1"
              />
            )}
          </div>

          {/* 6 Independent Change-Detection Layers */}
          <div className="flex flex-col gap-1.5 pt-1 border-t border-outline-variant/25">
            <div className="flex items-center justify-between text-[10px] font-mono text-outline">
              <span>Change-Detection Masks</span>
              <span>{Math.round(changeLayerOpacity * 100)}%</span>
            </div>
            <input
              type="range"
              min={0.1}
              max={1}
              step={0.05}
              value={changeLayerOpacity}
              onChange={(e) => setChangeLayerOpacity(Number(e.target.value))}
              aria-label="Change mask opacity"
              className="w-full accent-primary cursor-pointer"
            />
            {CHANGE_META.map((item) => {
              const checked = activeChangeLayers[item.key];
              const metric = activeObservation?.changes[item.key];
              return (
                <label
                  key={item.key}
                  className="flex items-center justify-between gap-2 px-2 py-1.5 rounded bg-surface-container-lowest/70 hover:bg-surface-container-high cursor-pointer text-xs"
                >
                  <div className="flex items-center gap-2 min-w-0">
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={() => toggleChangeLayer(item.key)}
                      className="accent-primary cursor-pointer"
                    />
                    <span className="w-2.5 h-2.5 rounded-sm shrink-0" style={{ backgroundColor: item.color }} />
                    <span className="truncate text-[11px] font-medium text-on-surface">{item.label}</span>
                  </div>
                  {metric && (
                    <span className="font-mono text-[10px] text-outline shrink-0">
                      {metric.area_ha.toFixed(1)} ha
                    </span>
                  )}
                </label>
              );
            })}
          </div>
        </section>
      </aside>

      {/* CENTER PRIMARY WORKSPACE: AI SEARCH BAR + INTERACTIVE MAP + HISTORICAL TIMELINE */}
      <div className="flex-1 flex flex-col min-w-0 h-full">
        {/* AI Semantic Search & Reference Image Bar */}
        <div className="bg-surface-container-low/95 border-b border-outline-variant/30 px-4 py-2 flex flex-col gap-1.5">
          <form onSubmit={handleSemanticSearch} className="flex items-center gap-2">
            <input
              type="text"
              value={nlQuery}
              onChange={(e) => setNlQuery(e.target.value)}
              placeholder="Ask in plain English (e.g., Find newly constructed buildings near rivers between January 2023 and December 2025)"
              className="flex-1 min-w-0 px-3 py-1.5 rounded-lg bg-surface-container-lowest border border-outline-variant/40 text-xs font-mono text-on-surface focus:border-primary outline-none"
            />
            <button
              type="submit"
              disabled={searching || analyzing}
              className="px-3.5 py-1.5 rounded-lg bg-primary text-on-primary font-bold text-xs uppercase tracking-wider hover:brightness-110 disabled:opacity-50 cursor-pointer shrink-0"
            >
              {searching ? 'Searching...' : 'AI Search'}
            </button>
            <label className="px-3 py-1.5 rounded-lg bg-surface-container-high border border-outline-variant/40 text-xs font-mono text-on-surface hover:border-primary/60 cursor-pointer shrink-0">
              <span>Ref Image</span>
              <input type="file" accept="image/png,image/jpeg" onChange={handleImageSearch} className="hidden" />
            </label>
          </form>

          {(searchResult || highlightPatches.length > 0) && (
            <div className="flex flex-wrap items-center gap-1.5 text-[10px] font-mono">
              {searchResult && (
                <>
                  <span className="text-primary font-bold">Intent:</span>
                  {searchResult.parsed_query.intents.map((i) => (
                    <span key={i} className="px-1.5 py-0.5 rounded bg-primary-container/60 text-on-primary-container">
                      {i}
                    </span>
                  ))}
                  {searchResult.parsed_query.spatial_context.map((sc) => (
                    <span key={sc} className="px-1.5 py-0.5 rounded bg-cyan-950 text-cyan-300 border border-cyan-500/30">
                      {sc}
                    </span>
                  ))}
                  <span className="text-outline">
                    {searchResult.parsed_query.start_date.slice(0, 10)} → {searchResult.parsed_query.end_date.slice(0, 10)}
                  </span>
                </>
              )}
              {highlightPatches.length > 0 && (
                <div className="ml-auto flex items-center gap-2">
                  {analysis && (
                    <button
                      type="button"
                      onClick={handleRerankWithFeedback}
                      className="text-primary hover:underline cursor-pointer"
                    >
                      Rerank with Feedback
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={() => setHighlightPatches([])}
                    className="text-outline hover:text-on-surface underline cursor-pointer"
                  >
                    Clear {highlightPatches.length} match(es)
                  </button>
                </div>
              )}
            </div>
          )}
        </div>

        <div className="flex-1 relative min-h-0">
          <GeospatialMap
            center={center}
            zoom={zoom}
            flyToKey={flyToKey}
            basemap={basemap}
            drawMode={drawMode}
            onDrawModeChange={setDrawMode}
            aoiPolygon={aoiPolygon}
            onAoiChange={(poly) => {
              setAoiPolygon(poly);
              setAnalysis(null);
              setDiscovered(null);
            }}
            analysis={analysis}
            activeSceneId={activeSceneId}
            baselineSceneId={baselineSceneId}
            spectralLayer={spectralLayer}
            spectralOpacity={spectralOpacity}
            activeChangeLayers={activeChangeLayers}
            changeLayerOpacity={changeLayerOpacity}
            compareMode={compareMode}
            highlightPatches={highlightPatches}
          />
        </div>

        {analysis && activeSceneId && baselineSceneId && (
          <HistoricalTimeline
            observations={analysis.observations}
            baselineSceneId={baselineSceneId}
            activeSceneId={activeSceneId}
            onSelectTarget={(sid) => {
              setPlaying(false);
              setActiveSceneId(sid);
            }}
            onSelectBaseline={(sid) => setBaselineSceneId(sid)}
            playing={playing}
            onTogglePlay={() => setPlaying((p) => !p)}
          />
        )}
      </div>

      {/* RIGHT DETAILED OBSERVATION PANEL */}
      {analysis && activeObservation && baselineObservation && (
        <ObservationPanel
          analysis={analysis}
          activeObservation={activeObservation}
          baselineObservation={baselineObservation}
          activeChangeLayers={activeChangeLayers}
          onToggleChangeLayer={toggleChangeLayer}
          onHighlightPatches={(patches, flyTo) => {
            setHighlightPatches(patches);
            if (flyTo) {
              setCenter(flyTo);
              setZoom(13.0);
              setFlyToKey((k) => k + 1);
            }
          }}
        />
      )}
    </div>
  );
}
