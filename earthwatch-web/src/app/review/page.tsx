'use client';
import { useState } from 'react';
import Link from 'next/link';
import { useEarthWatchData } from '@/lib/hooks';
import { Icon } from '@/components/ui/Icon';
import type { EarthWatchEvent } from '@/types/investigation';

type QueueFilter = 'pending' | 'review' | 'all';

export default function ReviewQueuePage() {
  const [filter, setFilter] = useState<QueueFilter>('pending');
  const { data: queueData, loading, error } = useEarthWatchData<{ events: EarthWatchEvent[] }>('/api/events');

  const events = (queueData?.events ?? []).filter((item) => {
    if (filter === 'review') return item.status === 'review';
    if (filter === 'pending') return !['reviewed', 'rejected', 'withdrawn'].includes(item.status);
    return true;
  });

  return (
    <div className="w-full flex flex-col lg:flex-row min-h-[calc(100vh-3.5rem)] bg-surface-container-lowest">
      <section className="w-full lg:w-96 shrink-0 bg-surface-container-low flex flex-col border-r border-outline-variant/30">
        <div className="p-4 bg-surface-container-low border-b border-outline-variant/30 flex items-center justify-between gap-2">
          <span className="font-bold uppercase tracking-wider text-xs">Review Queue</span>
          <span className="font-mono text-xs text-tertiary bg-surface-container-highest px-2 py-0.5 rounded">
            {events.length} SHOWN
          </span>
        </div>
        <div className="px-3 py-2 border-b border-outline-variant/20 flex gap-1 font-mono text-[11px]">
          {([
            ['pending', 'Pending Triage'],
            ['review', 'Review Only'],
            ['all', 'All'],
          ] as const).map(([key, label]) => (
            <button
              key={key}
              type="button"
              onClick={() => setFilter(key)}
              className={`px-2 py-1 rounded transition-colors ${
                filter === key
                  ? 'bg-primary-container text-on-primary-container font-semibold'
                  : 'bg-surface-container text-outline hover:text-on-surface'
              }`}
            >
              {label}
            </button>
          ))}
        </div>
        <div className="flex-1 overflow-y-auto p-3 flex flex-col gap-2">
          {loading && <div className="text-center p-4 text-outline font-mono text-xs">Loading queue...</div>}
          {error && <div className="text-center p-4 text-error font-mono text-xs">Error: {error}</div>}
          {!loading && !error && events.length === 0 && (
            <div className="text-center p-4 text-outline font-mono text-xs">No events match this filter.</div>
          )}
          {!loading && events.map((item) => (
            <Link href={`/investigation/${item.event_id}`} key={item.event_id}>
              <article className="p-3 rounded-lg bg-surface-container hover:bg-surface-container-high transition-all border border-outline-variant/20 flex flex-col gap-1">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-mono font-semibold text-primary text-sm">{item.event_id}</span>
                  <span className="text-[10px] uppercase px-1.5 py-0.5 rounded bg-surface-container-highest text-outline font-mono">
                    {item.status}
                  </span>
                </div>
                <p className="text-xs text-on-surface">{item.event_type}</p>
              </article>
            </Link>
          ))}
        </div>
      </section>
      <main className="flex-1 flex flex-col items-center justify-center p-8 text-outline">
        <Icon name="fact_check" size={48} className="opacity-40" />
        <p className="text-sm mt-2">Select an event from the backend queue to begin triage.</p>
      </main>
    </div>
  );
}