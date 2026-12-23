'use client';
import { useState } from 'react';
import Link from 'next/link';
import { useEarthWatchData } from '@/lib/hooks';
import { Icon } from '@/components/ui/Icon';
import type { EarthWatchEvent, EventStatus } from '@/types/investigation';

const STATUS_OPTIONS: Array<{ value: '' | EventStatus; label: string }> = [
  { value: '', label: 'All Statuses' },
  { value: 'confirmed', label: 'Confirmed' },
  { value: 'review', label: 'Review' },
  { value: 'contradicted', label: 'Contradicted' },
  { value: 'reviewed', label: 'Reviewed' },
  { value: 'rejected', label: 'Rejected' },
  { value: 'withdrawn', label: 'Withdrawn' },
];

export default function SearchDiscoveryPage() {
  const [statusFilter, setStatusFilter] = useState<'' | EventStatus>('');
  const endpoint = statusFilter ? `/api/events?status=${statusFilter}` : '/api/events';
  const { data: searchResults, loading, error } = useEarthWatchData<{ events: EarthWatchEvent[] }>(endpoint);
  const [activeCandidate, setActiveCandidate] = useState<string | null>(null);

  return (
    <div className="relative w-full h-[calc(100vh-3.5rem)] overflow-hidden bg-surface-container-lowest flex">

      {/* FLOATING SPATIAL CANDIDATES SIDEBAR */}
      <aside className="absolute left-4 top-4 bottom-4 z-20 w-96 flex flex-col bg-surface-container-low/95 backdrop-blur-md rounded-xl shadow-2xl border border-outline-variant/30 overflow-hidden">
        <div className="p-4 bg-surface-container border-b border-outline-variant/30 flex items-center justify-between gap-2">
          <div className="flex flex-col">
            <span className="font-bold text-sm tracking-tight">Spatial Candidates</span>
            <span className="text-[10px] text-outline uppercase tracking-wider">
              {loading ? 'Querying backend index...' : `${searchResults?.events?.length || 0} Matches Found`}
            </span>
          </div>
          <select
            aria-label="Filter events by status"
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value as '' | EventStatus)}
            className="rounded bg-surface-container-highest border border-outline-variant/30 px-2 py-1 text-xs font-mono text-on-surface"
          >
            {STATUS_OPTIONS.map((opt) => (
              <option key={opt.label} value={opt.value}>{opt.label}</option>
            ))}
          </select>
        </div>

        <div className="flex-1 overflow-y-auto p-3 flex flex-col gap-2">
          {loading && <div className="text-center p-6 text-outline font-mono text-xs animate-pulse">Loading spatial candidates...</div>}
          {error && <div className="text-center p-6 text-error font-mono text-xs">Failed to load: {error}</div>}

          {!loading && !error && searchResults?.events?.map((event) => {
            const isActive = activeCandidate === event.event_id;
            return (
              <div
                key={event.event_id}
                className={`p-3 rounded-lg flex flex-col gap-2 transition-all border ${
                  isActive
                    ? 'bg-surface-container-high border-primary/50 shadow-md'
                    : 'bg-surface-container border-outline-variant/20 hover:bg-surface-container-high'
                }`}
              >
                <button
                  type="button"
                  onClick={() => setActiveCandidate(event.event_id)}
                  aria-pressed={isActive}
                  className="text-left flex flex-col gap-2 w-full cursor-pointer"
                >
                  <div className="flex items-center justify-between w-full">
                    <span className="font-mono font-semibold text-primary text-sm">{event.event_id}</span>
                    <span className="text-[10px] uppercase px-2 py-0.5 rounded bg-surface-container-highest text-outline font-mono">
                      {event.status}
                    </span>
                  </div>
                  <div className="text-xs text-on-surface font-medium">{event.event_type}</div>
                  <div className="text-[10px] text-outline font-mono">
                    Site: {event.site_name || event.site_id} | First Seen: {new Date(event.first_detected).toLocaleDateString()}
                  </div>
                </button>

                {isActive && (
                  <Link
                    href={`/investigation/${event.event_id}`}
                    className="mt-2 w-full py-2 bg-primary-container text-on-primary-container rounded font-bold text-xs flex items-center justify-center gap-1 hover:brightness-110 transition-all"
                  >
                    <Icon name="visibility" size={14} />
                    <span>Open Verification Desk</span>
                  </Link>
                )}
              </div>
            );
          })}
        </div>
      </aside>

      {/* BACKGROUND MAP / STAGE CANVAS */}
      <main className="absolute inset-0 z-0 bg-[#070A0E] flex items-center justify-center">
        <div className="flex flex-col items-center gap-2 text-outline/60">
          <Icon name="map" size={48} />
          <span className="font-mono text-xs uppercase tracking-widest">Geospatial Canvas Ready · Select a candidate to lock</span>
        </div>
      </main>

    </div>
  );
}