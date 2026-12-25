'use client';

import { useEffect, useState } from 'react';
import { fetchVidra } from '@/lib/api';
import { Icon } from '@/components/ui/Icon';
import type {
  ChangeClassKey,
  GeoAnalysisResponse,
  GeoHistoryEntry,
  GeoObservation,
  GeoReview,
  PatchMatch,
  SimilarityCluster,
} from '@/types/geo';

interface ObservationPanelProps {
  analysis: GeoAnalysisResponse;
  activeObservation: GeoObservation;
  baselineObservation: GeoObservation;
  activeChangeLayers: Record<ChangeClassKey, boolean>;
  onToggleChangeLayer: (key: ChangeClassKey) => void;
  onHighlightPatches: (patches: PatchMatch[], flyTo?: [number, number]) => void;
}

type PanelTab = 'intelligence' | 'similarity' | 'history';

function SpectralEvolutionChart({ observations }: { observations: GeoObservation[] }) {
  if (observations.length < 2) return null;
  const width = 300;
  const height = 96;
  const padX = 12;
  const padY = 12;

  const toPoints = (getter: (o: GeoObservation) => number | null) => {
    const vals = observations.map((o) => getter(o) ?? 0);
    return vals
      .map((v, idx) => {
        const x = padX + (idx / Math.max(1, vals.length - 1)) * (width - padX * 2);
        const clamped = Math.max(-0.5, Math.min(0.8, v));
        const norm = (clamped + 0.5) / 1.3;
        const y = height - padY - norm * (height - padY * 2);
        return `${x.toFixed(1)},${y.toFixed(1)}`;
      })
      .join(' ');
  };

  return (
    <div className="bg-surface-container rounded-lg p-3 border border-outline-variant/25 flex flex-col gap-2">
      <div className="flex items-center justify-between text-[10px] font-mono uppercase tracking-wider text-outline">
        <span>Spectral Trajectory</span>
        <div className="flex items-center gap-2">
          <span className="text-emerald-400">● NDVI</span>
          <span className="text-orange-400">● NDBI</span>
          <span className="text-cyan-400">● NDWI</span>
        </div>
      </div>
      <svg viewBox={`0 0 ${width} ${height}`} className="w-full h-22 overflow-visible">
        <line x1={padX} y1={height / 2} x2={width - padX} y2={height / 2} stroke="#334155" strokeDasharray="3 3" strokeWidth="1" />
        <polyline fill="none" stroke="#34d399" strokeWidth="2" points={toPoints((o) => o.spectral.ndvi)} />
        <polyline fill="none" stroke="#fb923c" strokeWidth="2" points={toPoints((o) => o.spectral.ndbi)} />
        <polyline fill="none" stroke="#22d3ee" strokeWidth="2" points={toPoints((o) => o.spectral.ndwi)} />
      </svg>
      <div className="flex justify-between text-[9px] font-mono text-outline">
        <span>{observations[0].date}</span>
        <span>{observations[observations.length - 1].date}</span>
      </div>
    </div>
  );
}

export function ObservationPanel({
  analysis,
  activeObservation,
  baselineObservation,
  activeChangeLayers,
  onToggleChangeLayer,
  onHighlightPatches,
}: ObservationPanelProps) {
  const [tab, setTab] = useState<PanelTab>('intelligence');
  const [reviews, setReviews] = useState<GeoReview[]>([]);
  const [history, setHistory] = useState<GeoHistoryEntry[]>([]);
  const [submittingClass, setSubmittingClass] = useState<string | null>(null);
  const [reviewError, setReviewError] = useState<string | null>(null);

  const [clusters, setClusters] = useState<SimilarityCluster[]>([]);
  const [clustering, setClustering] = useState(false);

  const loadReviewsAndHistory = async () => {
    try {
      const res = await fetchVidra<{ reviews: GeoReview[]; history: GeoHistoryEntry[] }>(
        `/api/geo/analyses/${analysis.analysis_id}/reviews`
      );
      if (res) {
        setReviews(res.reviews);
        setHistory(res.history);
      }
    } catch {
      // ignore initial load error
    }
  };

  useEffect(() => {
    let active = true;
    fetchVidra<{ reviews: GeoReview[]; history: GeoHistoryEntry[] }>(
      `/api/geo/analyses/${analysis.analysis_id}/reviews`
    )
      .then((res) => {
        if (active && res) {
          setReviews(res.reviews);
          setHistory(res.history);
        }
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, [analysis.analysis_id]);

  const handleReview = async (changeClass: string, decision: 'confirmed' | 'rejected', confidence: number) => {
    setSubmittingClass(changeClass);
    setReviewError(null);
    try {
      await Promise.all([
        fetchVidra(`/api/geo/analyses/${analysis.analysis_id}/reviews`, {
          method: 'POST',
          body: JSON.stringify({
            change_class: changeClass,
            decision,
            note: `Analyst ${decision} on ${activeObservation.date}`,
            confidence_score: confidence,
          }),
        }),
        fetchVidra('/api/geo/feedback', {
          method: 'POST',
          body: JSON.stringify({
            investigation_id: analysis.analysis_id,
            decision: decision === 'confirmed' ? 'confirm' : 'reject',
            change_id: changeClass,
            note: `Analyst ${decision} on ${activeObservation.date}`,
          }),
        }),
      ]);
      await loadReviewsAndHistory();
    } catch (err: unknown) {
      setReviewError(err instanceof Error ? err.message : String(err));
    } finally {
      setSubmittingClass(null);
    }
  };

  const handleDiscoverClusters = async () => {
    setClustering(true);
    try {
      const res = await fetchVidra<{ clusters: SimilarityCluster[] }>('/api/geo/discover/clusters', {
        method: 'POST',
        body: JSON.stringify({ bbox: analysis.bbox, min_cluster_size: 2 }),
      });
      if (res && res.clusters?.length) {
        setClusters(res.clusters);
      } else {
        const fallback = await fetchVidra<{ clusters: SimilarityCluster[] }>('/api/geo/similarity/discover', {
          method: 'POST',
        });
        if (fallback) setClusters(fallback.clusters);
      }
    } finally {
      setClustering(false);
    }
  };

  const ranked = activeObservation.ranked_changes || [];
  const firstReg = Object.values(activeObservation.changes)[0]?.registration;
  const seasonalOff = Object.values(activeObservation.changes)[0]?.seasonal_ndvi_offset;

  return (
    <aside className="w-80 xl:w-96 bg-surface-container-low/95 backdrop-blur-md border-l border-outline-variant/30 flex flex-col h-full overflow-hidden">
      {/* Header + Export Buttons */}
      <div className="p-3.5 border-b border-outline-variant/30 flex items-center justify-between gap-2">
        <div>
          <h2 className="text-xs font-bold uppercase tracking-wider text-on-surface">Intelligence Dossier</h2>
          <p className="text-[10px] font-mono text-outline mt-0.5">
            {baselineObservation.date} → {activeObservation.date}
          </p>
        </div>
        <div className="flex items-center gap-1.5">
          <a
            href={`/api/geo/export?format=geojson&analysis_id=${encodeURIComponent(analysis.analysis_id)}&scene_id=${encodeURIComponent(activeObservation.scene_id)}`}
            download={`vidra-provenance-${analysis.analysis_id.slice(0, 8)}.geojson`}
            className="px-2 py-1 rounded bg-surface-container-high border border-outline-variant/40 text-[10px] font-mono text-on-surface hover:border-primary/60 flex items-center gap-1"
          >
            <Icon name="download" size={12} />
            <span>GeoJSON</span>
          </a>
          <a
            href={`/api/geo/export?format=csv&analysis_id=${encodeURIComponent(analysis.analysis_id)}&scene_id=${encodeURIComponent(activeObservation.scene_id)}`}
            download={`vidra-provenance-${analysis.analysis_id.slice(0, 8)}.csv`}
            className="px-2 py-1 rounded bg-surface-container-high border border-outline-variant/40 text-[10px] font-mono text-on-surface hover:border-primary/60 flex items-center gap-1"
          >
            <Icon name="download" size={12} />
            <span>CSV</span>
          </a>
          <a
            href={`/api/geo/analyses/${analysis.analysis_id}/report?scene_id=${encodeURIComponent(activeObservation.scene_id)}`}
            download={`vidra-report-${analysis.analysis_id.slice(0, 8)}.md`}
            className="px-2 py-1 rounded bg-primary-container text-on-primary-container text-[10px] font-mono font-bold hover:brightness-110 flex items-center gap-1"
          >
            <Icon name="download" size={12} />
            <span>Report</span>
          </a>
        </div>
      </div>

      {/* Sub-navigation Tabs */}
      <div className="grid grid-cols-3 border-b border-outline-variant/30 text-[10px] font-mono uppercase">
        {(
          [
            ['intelligence', 'Changes & Review'],
            ['similarity', 'Similarity'],
            ['history', `History (${history.length})`],
          ] as const
        ).map(([key, label]) => (
          <button
            key={key}
            type="button"
            onClick={() => setTab(key)}
            className={`py-2 text-center font-bold cursor-pointer transition-colors ${
              tab === key
                ? 'text-primary border-b-2 border-primary bg-surface-container'
                : 'text-outline hover:text-on-surface'
            }`}
          >
            {label}
          </button>
        ))}
      </div>

      <div className="flex-1 overflow-y-auto p-3.5 flex flex-col gap-3.5">
        {tab === 'intelligence' && (
          <>
            {/* Data Source & False-Positive Controls */}
            <div className="bg-surface-container rounded-lg p-3 border border-outline-variant/25 flex flex-col gap-1.5 text-[11px] font-mono">
              <div className="text-[10px] uppercase tracking-wider text-primary font-bold">
                Acquisition & False-Positive Guard
              </div>
              <div className="flex justify-between gap-2">
                <span className="text-outline">Provider:</span>
                <span className="text-on-surface text-right">{activeObservation.provider}</span>
              </div>
              <div className="flex justify-between gap-2">
                <span className="text-outline">Scene ID:</span>
                <span className="text-on-surface truncate max-w-[180px]" title={activeObservation.scene_id}>
                  {activeObservation.scene_id}
                </span>
              </div>
              <div className="flex justify-between gap-2">
                <span className="text-outline">Cloud / Clear AOI:</span>
                <span className="text-tertiary">
                  {activeObservation.cloud_cover.toFixed(1)}% cloud · {activeObservation.usable_pct.toFixed(1)}% clear
                </span>
              </div>
              {firstReg && (
                <div className="flex justify-between gap-2">
                  <span className="text-outline">Image Alignment:</span>
                  <span className="text-on-surface">
                    {firstReg.aligned ? `Shift (${firstReg.row_shift}, ${firstReg.column_shift}) · r=${firstReg.correlation}` : 'Nominal'}
                  </span>
                </div>
              )}
              {seasonalOff !== undefined && (
                <div className="flex justify-between gap-2">
                  <span className="text-outline">Seasonal NDVI Norm:</span>
                  <span className="text-on-surface">{seasonalOff >= 0 ? '+' : ''}{seasonalOff.toFixed(3)}</span>
                </div>
              )}
            </div>

            {/* Ranked Change Detections with Confidence + Confirm/Reject */}
            <div className="flex flex-col gap-2">
              <div className="flex items-center justify-between text-[10px] font-mono uppercase tracking-wider text-outline">
                <span>Ranked Change Detections</span>
                <span>{ranked.length} active</span>
              </div>
              {reviewError && (
                <div className="p-2 rounded bg-error-container/60 text-[11px] font-mono text-on-error-container">
                  {reviewError}
                </div>
              )}
              {ranked.length === 0 && (
                <div className="p-3 rounded bg-surface-container text-[11px] font-mono text-outline text-center">
                  No significant changes above threshold on this date.
                </div>
              )}
              {ranked.map((item) => {
                const active = activeChangeLayers[item.change_class];
                const latestRev = reviews.find((r) => r.change_class === item.change_class);
                const confPct = Math.round(item.confidence_score * 100);
                return (
                  <div
                    key={item.change_class}
                    className={`p-2.5 rounded-lg border flex flex-col gap-2 ${
                      active ? 'bg-surface-container-high border-primary/50' : 'bg-surface-container/70 border-outline-variant/25'
                    }`}
                  >
                    <button
                      type="button"
                      onClick={() => onToggleChangeLayer(item.change_class)}
                      className="text-left flex flex-col gap-1 w-full cursor-pointer"
                    >
                      <div className="flex items-center justify-between w-full gap-2">
                        <div className="flex items-center gap-2 min-w-0">
                          <span className="w-2.5 h-2.5 rounded-sm shrink-0" style={{ backgroundColor: item.color }} />
                          <span className="text-xs font-semibold text-on-surface truncate">{item.label}</span>
                        </div>
                        <span className="px-1.5 py-0.5 rounded bg-surface-container-lowest text-[10px] font-mono font-bold text-primary shrink-0">
                          {confPct}% conf
                        </span>
                      </div>
                      <div className="flex items-center justify-between text-[10px] font-mono text-outline">
                        <span>{item.area_ha.toFixed(2)} ha ({item.pct_of_aoi.toFixed(1)}%)</span>
                        <span>T0: {baselineObservation.date} → First: {item.first_appeared_at || activeObservation.date}</span>
                      </div>
                      <div className="text-[10px] font-mono text-on-surface-variant">
                        ΔNDVI {item.mean_d_ndvi >= 0 ? '+' : ''}{item.mean_d_ndvi.toFixed(2)} · ΔNDBI {item.mean_d_ndbi >= 0 ? '+' : ''}{item.mean_d_ndbi.toFixed(2)} · ΔNDWI {item.mean_d_ndwi >= 0 ? '+' : ''}{item.mean_d_ndwi.toFixed(2)}
                      </div>
                    </button>

                    <div className="flex items-center justify-between gap-2 pt-1.5 border-t border-outline-variant/20">
                      <span className="text-[10px] font-mono uppercase text-outline">
                        {latestRev ? `Status: ${latestRev.decision}` : 'Unreviewed'}
                      </span>
                      <div className="flex items-center gap-1.5">
                        <button
                          type="button"
                          disabled={submittingClass === item.change_class}
                          onClick={() => handleReview(item.change_class, 'confirmed', item.confidence_score)}
                          className={`px-2 py-0.5 rounded text-[10px] font-mono font-bold cursor-pointer ${
                            latestRev?.decision === 'confirmed'
                              ? 'bg-emerald-500 text-slate-950'
                              : 'bg-surface-container-lowest text-emerald-400 border border-emerald-500/40 hover:bg-emerald-500/20'
                          }`}
                        >
                          Confirm
                        </button>
                        <button
                          type="button"
                          disabled={submittingClass === item.change_class}
                          onClick={() => handleReview(item.change_class, 'rejected', item.confidence_score)}
                          className={`px-2 py-0.5 rounded text-[10px] font-mono font-bold cursor-pointer ${
                            latestRev?.decision === 'rejected'
                              ? 'bg-red-500 text-white'
                              : 'bg-surface-container-lowest text-red-400 border border-red-500/40 hover:bg-red-500/20'
                          }`}
                        >
                          Reject
                        </button>
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>

            <SpectralEvolutionChart observations={analysis.observations} />
          </>
        )}

        {tab === 'similarity' && (
          <div className="flex flex-col gap-3">
            <button
              type="button"
              disabled={clustering}
              onClick={handleDiscoverClusters}
              className="w-full py-2 rounded-lg bg-primary-container text-on-primary-container font-bold text-xs uppercase tracking-wider hover:brightness-110 disabled:opacity-50 cursor-pointer"
            >
              {clustering ? 'Clustering Spatial Embeddings...' : 'Discover Similar Locations'}
            </button>

            {clusters.length === 0 && (
              <div className="p-3 rounded bg-surface-container text-[11px] font-mono text-outline">
                Click above to cluster 64-dim spectral-spatial patch embeddings across all analyzed AOIs.
              </div>
            )}

            {clusters.map((cluster) => (
              <div
                key={cluster.cluster_id}
                className="p-3 rounded-lg bg-surface-container border border-outline-variant/25 flex flex-col gap-2"
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span className="w-2.5 h-2.5 rounded-full shrink-0" style={{ backgroundColor: cluster.color }} />
                    <span className="text-xs font-semibold text-on-surface">{cluster.label}</span>
                  </div>
                  <span className="text-[10px] font-mono text-primary">{cluster.count} patches</span>
                </div>
                <div className="text-[10px] font-mono text-outline">
                  Water {(cluster.avg_water_fraction * 100).toFixed(0)}% · Veg {(cluster.avg_veg_fraction * 100).toFixed(0)}% · Built {(cluster.avg_built_fraction * 100).toFixed(0)}%
                </div>
                <button
                  type="button"
                  onClick={() =>
                    onHighlightPatches(
                      cluster.patches,
                      cluster.patches[0]?.centroid as [number, number] | undefined
                    )
                  }
                  className="py-1 px-2 rounded bg-surface-container-high border border-outline-variant/30 text-[10px] font-mono text-primary hover:border-primary cursor-pointer"
                >
                  Highlight Cluster on Map
                </button>
              </div>
            ))}
          </div>
        )}

        {tab === 'history' && (
          <div className="flex flex-col gap-2">
            {history.length === 0 && (
              <div className="p-3 rounded bg-surface-container text-[11px] font-mono text-outline text-center">
                No processing or review events recorded yet.
              </div>
            )}
            {history.map((entry) => (
              <div
                key={entry.entry_id}
                className="p-2.5 rounded-lg bg-surface-container border border-outline-variant/20 flex flex-col gap-1 text-[11px] font-mono"
              >
                <div className="flex justify-between text-[10px] text-primary">
                  <span className="uppercase font-bold">{entry.event_type}</span>
                  <span className="text-outline">{entry.created_at.slice(0, 19).replace('T', ' ')}</span>
                </div>
                <div className="text-on-surface">{entry.summary}</div>
                <div className="text-[10px] text-outline">Actor: {entry.actor}</div>
              </div>
            ))}
          </div>
        )}
      </div>
    </aside>
  );
}
