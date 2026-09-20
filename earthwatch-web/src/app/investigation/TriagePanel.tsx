'use client';
import { useState } from 'react';
import { useAuth } from '@/lib/AuthContext';
import { fetchEarthWatch } from '@/lib/api';
import { DeltaChart } from '@/components/ui/DeltaChart';
import type { EarthWatchEvent } from '@/types/investigation';

interface TriagePanelProps {
  eventId: string;
  eventData: EarthWatchEvent;
  onReviewSuccess: () => void;
}

export function TriagePanel({ eventId, eventData, onReviewSuccess }: TriagePanelProps) {
  const { token } = useAuth();
  const [submitting, setSubmitting] = useState(false);

  // Dynamically extract spectral values from the event's evidence array[cite: 1]
  const latestEvidence = eventData.evidence?.[eventData.evidence.length - 1];
  const ndvi = latestEvidence?.ndvi || 0;
  const ndbi = latestEvidence?.ndbi || 0;

  const handleReview = async (decision: 'accept' | 'reject') => {
    if (!eventData?.revision) return;
    setSubmitting(true);
    try {
      await fetchEarthWatch(`/api/analyst/events/${eventId}/reviews`, token, {
        method: 'POST',
        body: JSON.stringify({
          decision,
          note: "Reviewed via Workstation UI",
          revision: eventData.revision,
          reviewer: "System" // Replaced by backend identity[cite: 1]
        })
      });
      onReviewSuccess();
    } catch (e: any) {
      alert(`Review failed: ${e.message}`);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <aside className="w-[350px] bg-surface-container-low border-l border-outline-variant/30 flex flex-col shrink-0 overflow-y-auto z-20 p-space-md gap-space-md">
      <div className="flex items-center justify-between pb-space-sm border-b border-outline-variant/30">
        <h3 className="font-headline-md text-headline-md text-on-surface font-semibold uppercase tracking-wider">Validation Verdict</h3>
      </div>

      <div className="flex flex-col gap-space-sm mt-2">
        <button 
          disabled={submitting}
          onClick={() => handleReview('accept')}
          className="w-full py-3 px-space-md bg-tertiary text-on-tertiary rounded-lg font-headline-sm text-headline-sm font-bold flex items-center justify-between shadow-md hover:brightness-110 disabled:opacity-50 transition-all"
        >
          <span className="flex items-center gap-2">
            <span className="material-symbols-outlined text-[20px]">check_circle</span>
            CONFIRM VALID CHANGE
          </span>
        </button>
        <button 
          disabled={submitting}
          onClick={() => handleReview('reject')}
          className="w-full py-2.5 px-space-md bg-error-container text-on-error-container rounded-lg font-headline-sm text-headline-sm font-semibold flex items-center justify-between hover:brightness-110 disabled:opacity-50 transition-all"
        >
          <span className="flex items-center gap-2">
            <span className="material-symbols-outlined text-[20px] text-error">cancel</span>
            REJECT / FALSE POSITIVE
          </span>
        </button>
      </div>

      <div className="p-2.5 rounded bg-surface-container-highest border border-outline-variant/30 flex flex-col gap-2 mt-4">
        <span className="text-[10px] text-outline font-mono uppercase tracking-wider font-semibold">SPECTRAL INDEX (LATEST)</span>
        <div className="grid grid-cols-2 gap-2">
          <DeltaChart label="NDVI Shift" value={ndvi} colorClass="text-error" bgClass="bg-error" />
          <DeltaChart label="NDBI Shift" value={ndbi} colorClass="text-primary" bgClass="bg-primary" />
        </div>
      </div>
    </aside>
  );
}