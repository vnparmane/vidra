'use client';
import { use, useState } from 'react';
import Link from 'next/link';
import { useEarthWatchData, useProtectedImage } from '@/lib/hooks';
import { fetchEarthWatch } from '@/lib/api';
import { SwipeSlider } from '@/components/viewer/SwipeSlider';
import { Icon } from '@/components/ui/Icon';
import type { EarthWatchEvent } from '@/types/investigation';

type PreviewProduct = 'false_color' | 'change';

export default function InvestigationPage({ params }: { params: Promise<{ id: string }> }) {
  const resolvedParams = use(params);
  const eventId = resolvedParams.id;
  const [note, setNote] = useState('Committed via Next.js Workstation');
  const [product, setProduct] = useState<PreviewProduct>('false_color');
  const [submitting, setSubmitting] = useState(false);
  const [reviewError, setReviewError] = useState<string | null>(null);
  const [reviewSuccess, setReviewSuccess] = useState<string | null>(null);

  const { data: eventData, loading, error, refetch } = useEarthWatchData<EarthWatchEvent>(`/api/events/${eventId}`);

  const baselineSceneId = eventData?.baseline_scene_ids?.[0];
  const afterSceneId = eventData?.evidence?.[eventData.evidence.length - 1]?.scene_id;

  const {
    imgSrc: beforeImgSrc,
    loading: beforeLoading,
    error: beforeError,
  } = useProtectedImage(
    baselineSceneId ? `/api/scenes/${baselineSceneId}/preview?product=false_color` : null
  );

  const {
    imgSrc: afterImgSrc,
    loading: afterLoading,
    error: afterError,
  } = useProtectedImage(
    afterSceneId && eventData
      ? `/api/scenes/${afterSceneId}/preview?product=${product}&kind=${eventData.event_type}`
      : null
  );

  const handleReview = async (decision: 'accept' | 'reject' | 'needs_review') => {
    if (!eventData?.revision || submitting) return;
    const trimmedNote = note.trim();
    if (trimmedNote.length < 3) {
      setReviewError('Review note must be at least 3 characters.');
      setReviewSuccess(null);
      return;
    }
    setSubmitting(true);
    setReviewError(null);
    setReviewSuccess(null);
    try {
      await fetchEarthWatch(`/api/events/${eventId}/reviews`, {
        method: 'POST',
        body: JSON.stringify({
          decision,
          note: trimmedNote,
          revision: eventData.revision,
          reviewer: 'Analyst',
        }),
      });
      setReviewSuccess(`Review committed (${decision}).`);
      refetch();
    } catch (e: unknown) {
      setReviewError(e instanceof Error ? e.message : String(e));
    } finally {
      setSubmitting(false);
    }
  };

  if (loading) {
    return <div className="p-8 text-outline animate-pulse font-mono text-xs">Loading investigation data from backend...</div>;
  }

  if (error || !eventData) {
    return (
      <div className="p-8 flex flex-col gap-3 font-mono text-xs">
        <div className="text-error">Failed to load investigation {eventId}: {error || 'Event not found'}</div>
        <Link href="/search" className="text-primary underline w-fit">Return to Search</Link>
      </div>
    );
  }

  const imageError = beforeError || afterError;
  const imageLoading = beforeLoading || afterLoading;
  const hasScenes = Boolean(baselineSceneId && afterSceneId);

  return (
    <div className="flex flex-1 h-[calc(100vh-3.5rem)] w-full overflow-hidden">
      {/* Left Telemetry Panel */}
      <aside className="w-72 bg-surface-container-low border-r border-outline-variant/30 flex flex-col p-4 gap-3 overflow-y-auto">
        <h2 className="font-bold text-xs uppercase tracking-wider text-outline">Spatial Telemetry</h2>
        <div className="flex flex-col gap-2 font-mono text-xs">
          <div className="flex justify-between"><span className="text-outline">Status:</span> <span className="text-primary">{eventData.status}</span></div>
          <div className="flex justify-between"><span className="text-outline">Type:</span> <span>{eventData.event_type}</span></div>
          <div className="flex justify-between"><span className="text-outline">Site:</span> <span>{eventData.site_name || eventData.site_id}</span></div>
          <div className="flex justify-between"><span className="text-outline">Evidence:</span> <span>{eventData.evidence?.length ?? 0} scenes</span></div>
        </div>
        <a
          href={`/api/events/${eventId}/export`}
          download={`event-${eventId}.geojson`}
          className="mt-2 py-2 px-3 rounded bg-surface-container-high text-on-surface text-xs font-mono flex items-center justify-center gap-2 hover:brightness-110 transition-all border border-outline-variant/30"
        >
          <Icon name="download" size={14} />
          <span>Export GeoJSON</span>
        </a>
      </aside>

      {/* Center Viewer & Evidence */}
      <main className="flex-1 flex flex-col p-4 bg-surface-container-lowest min-w-0 gap-3 overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <span className="font-mono font-bold text-sm bg-primary-container text-on-primary-container px-2.5 py-1 rounded">
              {eventId}
            </span>
            <span className="font-mono text-[11px] px-2 py-1 rounded bg-surface-container-highest text-outline border border-outline-variant/30 uppercase">
              Status: {eventData.status}{eventData.synthetic ? ' · Synthetic' : ''}
            </span>
          </div>
          <div className="flex items-center gap-1 font-mono text-[11px]">
            {(['false_color', 'change'] as const).map((mode) => (
              <button
                key={mode}
                type="button"
                onClick={() => setProduct(mode)}
                className={`px-2.5 py-1 rounded border transition-colors ${
                  product === mode
                    ? 'bg-primary-container text-on-primary-container border-primary/50 font-semibold'
                    : 'bg-surface-container text-outline border-outline-variant/30 hover:text-on-surface'
                }`}
              >
                {mode === 'false_color' ? 'False Color' : 'Change Mask'}
              </button>
            ))}
          </div>
        </div>

        <div className="flex-1 flex flex-col min-h-0">
          {beforeImgSrc && afterImgSrc ? (
            <SwipeSlider
              beforeImgSrc={beforeImgSrc}
              afterImgSrc={afterImgSrc}
              beforeLabel={`BASELINE [${baselineSceneId}]`}
              afterLabel={`${product === 'change' ? 'CHANGE' : 'POST-EVENT'} [${afterSceneId}]`}
            />
          ) : (
            <div className="flex-1 flex items-center justify-center border border-dashed border-outline-variant/30 rounded-xl text-outline font-mono text-xs">
              {!hasScenes
                ? 'No baseline or post-event raster scenes available for preview.'
                : imageError
                  ? `Failed to load raster tiles: ${imageError}`
                  : imageLoading
                    ? 'Loading secure raster tiles...'
                    : 'Raster tiles unavailable.'}
            </div>
          )}
        </div>

        {eventData.evidence && eventData.evidence.length > 0 && (
          <div className="max-h-40 overflow-y-auto rounded-lg border border-outline-variant/30 bg-surface-container-low p-3">
            <h3 className="text-[10px] font-mono uppercase tracking-wider text-outline mb-2">Temporal Evidence</h3>
            <table className="w-full text-left font-mono text-[11px] border-collapse">
              <thead>
                <tr className="border-b border-outline-variant/30 text-outline">
                  <th className="py-1 pr-3">Scene ID</th>
                  <th className="py-1 pr-3">Timestamp</th>
                  <th className="py-1 pr-3">Outcome</th>
                  <th className="py-1 pr-3">NDVI</th>
                  <th className="py-1">NDBI</th>
                </tr>
              </thead>
              <tbody>
                {eventData.evidence.map((item) => (
                  <tr key={item.scene_id} className="border-b border-outline-variant/15">
                    <td className="py-1 pr-3 text-primary">{item.scene_id}</td>
                    <td className="py-1 pr-3 text-outline">{item.timestamp}</td>
                    <td className="py-1 pr-3 uppercase">{item.outcome}</td>
                    <td className="py-1 pr-3">{item.ndvi !== undefined ? item.ndvi.toFixed(3) : '—'}</td>
                    <td className="py-1">{item.ndbi !== undefined ? item.ndbi.toFixed(3) : '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </main>

      {/* Right Triage Panel */}
      <aside className="w-80 bg-surface-container-low border-l border-outline-variant/30 flex flex-col p-4 gap-4 overflow-y-auto">
        <h3 className="font-bold text-xs uppercase tracking-wider text-outline">Validation Verdict</h3>
        <label className="flex flex-col gap-1 text-xs font-mono text-outline">
          <span>Review Note</span>
          <textarea
            value={note}
            onChange={(e) => setNote(e.target.value)}
            rows={3}
            className="w-full rounded bg-surface-container border border-outline-variant/30 p-2 text-xs text-on-surface"
          />
        </label>
        {reviewError && <div className="text-xs font-mono text-error">{reviewError}</div>}
        {reviewSuccess && <div className="text-xs font-mono text-tertiary">{reviewSuccess}</div>}
        <div className="flex flex-col gap-2">
          <button
            type="button"
            disabled={submitting}
            onClick={() => handleReview('accept')}
            className="w-full py-2.5 bg-tertiary text-on-tertiary rounded-lg font-bold text-xs flex items-center justify-center gap-2 shadow hover:brightness-110 disabled:opacity-50 transition-all"
          >
            <Icon name="check_circle" size={16} />
            CONFIRM VALID CHANGE
          </button>
          <button
            type="button"
            disabled={submitting}
            onClick={() => handleReview('needs_review')}
            className="w-full py-2.5 bg-surface-container-high text-on-surface rounded-lg font-semibold text-xs flex items-center justify-center gap-2 border border-outline-variant/30 hover:brightness-110 disabled:opacity-50 transition-all"
          >
            <Icon name="pending" size={16} />
            NEEDS FURTHER REVIEW
          </button>
          <button
            type="button"
            disabled={submitting}
            onClick={() => handleReview('reject')}
            className="w-full py-2.5 bg-error-container text-on-error-container rounded-lg font-semibold text-xs flex items-center justify-center gap-2 hover:brightness-110 disabled:opacity-50 transition-all"
          >
            <Icon name="cancel" size={16} />
            REJECT / FALSE POSITIVE
          </button>
        </div>
        {eventData.reviews && eventData.reviews.length > 0 && (
          <div className="mt-2 border-t border-outline-variant/30 pt-3 flex flex-col gap-2">
            <span className="text-[10px] font-mono uppercase tracking-wider text-outline">Recent Reviews</span>
            {eventData.reviews.map((rev, idx) => (
              <div key={rev.review_id ?? idx} className="p-2 rounded bg-surface-container text-xs font-mono flex flex-col gap-1">
                <div className="flex justify-between text-primary">
                  <span>{rev.decision}</span>
                  <span>{rev.reviewer}</span>
                </div>
                <div className="text-outline text-[11px]">{rev.note}</div>
              </div>
            ))}
          </div>
        )}
      </aside>
    </div>
  );
}
