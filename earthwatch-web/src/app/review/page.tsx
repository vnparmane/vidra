'use client';
import Link from 'next/link';
import { useEarthWatchData } from '@/lib/hooks';

export default function ReviewQueuePage() {
  const { data: queueData, loading, error } = useEarthWatchData('/api/events?status=review');

  return (
    <div className="w-full flex flex-col lg:flex-row min-h-[calc(100vh-3.5rem)] bg-surface-container-lowest">
      <section className="w-full lg:w-96 shrink-0 bg-surface-container-low flex flex-col border-r border-outline-variant/30">
        <div className="p-4 bg-surface-container-low border-b border-outline-variant/30 flex items-center justify-between">
          <span className="font-bold uppercase tracking-wider text-xs">Review Queue</span>
          <span className="font-mono text-xs text-tertiary bg-surface-container-highest px-2 py-0.5 rounded">
            {queueData?.events?.length || 0} PENDING
          </span>
        </div>
        <div className="flex-1 overflow-y-auto p-3 flex flex-col gap-2">
          {loading && <div className="text-center p-4 text-outline font-mono text-xs">Loading queue...</div>}
          {error && <div className="text-center p-4 text-error font-mono text-xs">Error: {error}</div>}
          {!loading && queueData?.events?.map((item: any) => (
            <Link href={`/investigation/${item.event_id}`} key={item.event_id}>
              <article className="p-3 rounded-lg bg-surface-container hover:bg-surface-container-high transition-all border border-outline-variant/20 flex flex-col gap-1">
                <span className="font-mono font-semibold text-primary text-sm">{item.event_id}</span>
                <p className="text-xs text-on-surface">{item.event_type}</p>
              </article>
            </Link>
          ))}
        </div>
      </section>
      <main className="flex-1 flex flex-col items-center justify-center p-8 text-outline">
        <span className="material-symbols-outlined text-[48px] opacity-40">fact_check</span>
        <p className="text-sm mt-2">Select an event from the backend queue to begin triage.</p>
      </main>
    </div>
  );
}