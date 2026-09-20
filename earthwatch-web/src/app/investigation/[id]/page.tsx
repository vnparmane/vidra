'use client';
import { use } from 'react';
import { useEarthWatchData, useProtectedImage } from '@/lib/hooks';
import { useAuth } from '@/lib/AuthContext';
import { fetchEarthWatch } from '@/lib/api';
import { SwipeSlider } from '@/components/viewer/SwipeSlider';

export default function InvestigationPage({ params }: { params: Promise<{ id: string }> }) {
  const resolvedParams = use(params);
  const eventId = resolvedParams.id;
  const { token } = useAuth();
  
  const { data: eventData, loading } = useEarthWatchData(`/api/analyst/events/${eventId}`);

  const baselineSceneId = eventData?.baseline_scene_ids?.[0];
  const afterSceneId = eventData?.evidence?.[eventData.evidence.length - 1]?.scene_id;

  const { imgSrc: beforeImgSrc } = useProtectedImage(
    baselineSceneId ? `/api/analyst/scenes/${baselineSceneId}/preview?product=natural` : null
  );
  
  const { imgSrc: afterImgSrc } = useProtectedImage(
    afterSceneId ? `/api/analyst/scenes/${afterSceneId}/preview?product=natural` : null
  );

  const handleReview = async (decision: 'accept' | 'reject') => {
    if (!eventData?.revision) return;
    try {
      await fetchEarthWatch(`/api/analyst/events/${eventId}/reviews`, token, {
        method: 'POST',
        body: JSON.stringify({
          decision,
          note: "Committed via Next.js Workstation",
          revision: eventData.revision,
          reviewer: "Analyst"
        })
      });
      alert(`Review successfully committed: ${decision}`);
      window.location.reload();
    } catch (e: any) {
      alert(`Review failed: ${e.message}`);
    }
  };

  if (loading || !eventData) {
    return <div className="p-8 text-outline animate-pulse font-mono text-xs">Loading investigation data from backend...</div>;
  }

  return (
    <div className="flex flex-1 h-[calc(100vh-3.5rem)] w-full overflow-hidden">
      {/* Left Telemetry Panel */}
      <aside className="w-72 bg-surface-container-low border-r border-outline-variant/30 flex flex-col p-4 gap-3">
        <h2 className="font-bold text-xs uppercase tracking-wider text-outline">Spatial Telemetry</h2>
        <div className="flex flex-col gap-2 font-mono text-xs">
          <div className="flex justify-between"><span className="text-outline">Status:</span> <span className="text-primary">{eventData.status}</span></div>
          <div className="flex justify-between"><span className="text-outline">Type:</span> <span>{eventData.event_type}</span></div>
          <div className="flex justify-between"><span className="text-outline">Site:</span> <span>{eventData.site_id}</span></div>
        </div>
      </aside>

      {/* Center Viewer */}
      <main className="flex-1 flex flex-col p-4 bg-surface-container-lowest min-w-0">
        <div className="mb-3 flex items-center justify-between">
          <span className="font-mono font-bold text-sm bg-primary-container text-on-primary-container px-2.5 py-1 rounded">
            {eventId}
          </span>
        </div>
        <div className="flex-1 flex flex-col min-h-0">
          {beforeImgSrc && afterImgSrc ? (
            <SwipeSlider 
              beforeImgSrc={beforeImgSrc}
              afterImgSrc={afterImgSrc}
              beforeLabel={`BASELINE [${baselineSceneId}]`}
              afterLabel={`POST-EVENT [${afterSceneId}]`}
            />
          ) : (
            <div className="flex-1 flex items-center justify-center border border-dashed border-outline-variant/30 rounded-xl text-outline font-mono text-xs">
              Loading secure raster tiles...
            </div>
          )}
        </div>
      </main>

      {/* Right Triage Panel */}
      <aside className="w-80 bg-surface-container-low border-l border-outline-variant/30 flex flex-col p-4 gap-4">
        <h3 className="font-bold text-xs uppercase tracking-wider text-outline">Validation Verdict</h3>
        <div className="flex flex-col gap-2">
          <button 
            onClick={() => handleReview('accept')}
            className="w-full py-2.5 bg-tertiary text-on-tertiary rounded-lg font-bold text-xs flex items-center justify-center gap-2 shadow hover:brightness-110 transition-all"
          >
            <span className="material-symbols-outlined text-[16px]">check_circle</span>
            CONFIRM VALID CHANGE
          </button>
          <button 
            onClick={() => handleReview('reject')}
            className="w-full py-2.5 bg-error-container text-on-error-container rounded-lg font-semibold text-xs flex items-center justify-center gap-2 hover:brightness-110 transition-all"
          >
            <span className="material-symbols-outlined text-[16px]">cancel</span>
            REJECT / FALSE POSITIVE
          </button>
        </div>
      </aside>
    </div>
  );
}