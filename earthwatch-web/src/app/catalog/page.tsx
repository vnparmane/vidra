'use client';
import { useState } from 'react';
import { fetchEarthWatch } from '@/lib/api';
import { useEarthWatchData } from '@/lib/hooks';
import type { SiteRecord } from '@/types/catalog';

interface SceneRecord {
  scene_id: string;
  site_id: string;
  acquired_at: string;
  sensor?: string;
  synthetic?: boolean;
}

export default function CatalogPage() {
  const { data: sitesData, loading, error, refetch } = useEarthWatchData<SiteRecord[]>('/api/sites');
  const [selectedSiteId, setSelectedSiteId] = useState<string | null>(null);
  const {
    data: scenesData,
    loading: scenesLoading,
    error: scenesError,
    refetch: refetchScenes,
  } = useEarthWatchData<SceneRecord[]>(
    selectedSiteId ? `/api/sites/${selectedSiteId}/scenes` : null
  );

  const [name, setName] = useState('');
  const [bboxText, setBboxText] = useState('77.54, 12.92, 77.60, 12.97');
  const [submitting, setSubmitting] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [reanalyzing, setReanalyzing] = useState(false);
  const [reanalyzeMsg, setReanalyzeMsg] = useState<string | null>(null);

  const handleCreateSite = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim() || submitting) return;
    setFormError(null);
    const parts = bboxText.split(',').map((v) => Number(v.trim()));
    if (parts.length !== 4 || parts.some((n) => !Number.isFinite(n))) {
      setFormError('Enter 4 comma-separated coordinates: west, south, east, north');
      return;
    }
    setSubmitting(true);
    try {
      await fetchEarthWatch('/api/sites', {
        method: 'POST',
        body: JSON.stringify({ name: name.trim(), bbox: parts }),
      });
      setName('');
      refetch();
    } catch (err: unknown) {
      setFormError(err instanceof Error ? err.message : String(err));
    } finally {
      setSubmitting(false);
    }
  };

  const handleReanalyze = async () => {
    if (!selectedSiteId || reanalyzing) return;
    setReanalyzing(true);
    setReanalyzeMsg(null);
    try {
      await fetchEarthWatch(`/api/sites/${selectedSiteId}/reanalyze`, { method: 'POST' });
      setReanalyzeMsg('Site reanalysis completed.');
      refetchScenes();
    } catch (err: unknown) {
      setReanalyzeMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setReanalyzing(false);
    }
  };

  return (
    <div className="flex flex-col w-full h-[calc(100vh-3.5rem)] p-4 gap-4 overflow-hidden">
      <header className="bg-surface-container-low p-4 rounded border border-outline-variant/20 flex flex-col gap-3">
        <h1 className="text-lg font-bold uppercase">Catalog & Sites</h1>
        <form onSubmit={handleCreateSite} className="flex flex-wrap items-center gap-2 font-mono text-xs">
          <input
            type="text"
            placeholder="Site name"
            value={name}
            onChange={(e) => setName(e.target.value)}
            className="px-2.5 py-1.5 rounded bg-surface-container border border-outline-variant/30 text-on-surface"
          />
          <input
            type="text"
            placeholder="west, south, east, north"
            value={bboxText}
            onChange={(e) => setBboxText(e.target.value)}
            className="w-64 px-2.5 py-1.5 rounded bg-surface-container border border-outline-variant/30 text-on-surface"
          />
          <button
            type="submit"
            disabled={submitting}
            className="px-3 py-1.5 rounded bg-primary-container text-on-primary-container font-bold hover:brightness-110 disabled:opacity-50"
          >
            Create Site
          </button>
          {formError && <span className="text-error">{formError}</span>}
        </form>
      </header>

      <div className="flex-1 grid grid-cols-1 lg:grid-cols-3 gap-4 min-h-0">
        <div className="lg:col-span-2 bg-surface-container-low rounded border border-outline-variant/20 p-4 overflow-y-auto grid grid-cols-1 md:grid-cols-2 gap-3 content-start">
          {loading && <div className="font-mono text-xs text-outline">Loading sites...</div>}
          {error && <div className="font-mono text-xs text-error">Error: {error}</div>}
          {!loading && !error && sitesData?.map((site) => {
            const isSelected = selectedSiteId === site.site_id;
            return (
              <button
                key={site.site_id}
                type="button"
                onClick={() => {
                  setSelectedSiteId(site.site_id);
                  setReanalyzeMsg(null);
                }}
                aria-pressed={isSelected}
                className={`text-left p-3 rounded border transition-colors cursor-pointer ${
                  isSelected
                    ? 'bg-surface-container-high border-primary/50'
                    : 'bg-surface-container border-outline-variant/30 hover:bg-surface-container-high'
                }`}
              >
                <div className="font-semibold">{site.name}</div>
                <div className="text-xs text-outline font-mono mt-1">{site.site_id}</div>
                <div className="text-[11px] text-outline font-mono mt-1">
                  [{site.bbox.join(', ')}]
                </div>
              </button>
            );
          })}
        </div>

        <aside className="bg-surface-container-low rounded border border-outline-variant/20 p-4 flex flex-col gap-3 overflow-y-auto">
          <div className="flex items-center justify-between gap-2 border-b border-outline-variant/20 pb-2">
            <h2 className="text-xs font-bold uppercase tracking-wider text-outline">
              {selectedSiteId ? `Scenes · ${selectedSiteId}` : 'Site Scenes'}
            </h2>
            {selectedSiteId && (
              <button
                type="button"
                disabled={reanalyzing}
                onClick={handleReanalyze}
                className="px-2.5 py-1 rounded bg-primary-container text-on-primary-container text-xs font-mono font-semibold hover:brightness-110 disabled:opacity-50"
              >
                {reanalyzing ? 'Reanalyzing...' : 'Reanalyze'}
              </button>
            )}
          </div>
          {reanalyzeMsg && <div className="text-xs font-mono text-tertiary">{reanalyzeMsg}</div>}
          {!selectedSiteId && (
            <div className="text-xs font-mono text-outline">Select a site to inspect its ingested scenes.</div>
          )}
          {selectedSiteId && scenesLoading && (
            <div className="text-xs font-mono text-outline">Loading scenes...</div>
          )}
          {selectedSiteId && scenesError && (
            <div className="text-xs font-mono text-error">Error: {scenesError}</div>
          )}
          {selectedSiteId && !scenesLoading && !scenesError && (scenesData?.length ?? 0) === 0 && (
            <div className="text-xs font-mono text-outline">No scenes ingested for this site.</div>
          )}
          {selectedSiteId && !scenesLoading && !scenesError && scenesData?.map((scene) => (
            <div key={scene.scene_id} className="p-2.5 rounded bg-surface-container border border-outline-variant/20 font-mono text-xs flex flex-col gap-1">
              <div className="text-primary font-semibold">{scene.scene_id}</div>
              <div className="text-[11px] text-outline">{scene.acquired_at}</div>
              <div className="text-[10px] text-outline uppercase">
                {scene.sensor || 'sentinel-2'}{scene.synthetic ? ' · synthetic' : ''}
              </div>
            </div>
          ))}
        </aside>
      </div>
    </div>
  );
}
