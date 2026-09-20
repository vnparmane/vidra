'use client';
import { useEarthWatchData } from '@/lib/hooks';

export default function ProcessingJobsPage() {
  const { data: queueData } = useEarthWatchData('/api/queue');
  const { data: healthData } = useEarthWatchData('/api/health');

  return (
    <div className="flex flex-col w-full h-[calc(100vh-3.5rem)] p-4 gap-4 overflow-hidden">
      <header className="bg-surface-container-low p-4 rounded border border-outline-variant/20 flex justify-between items-center">
        <h1 className="text-lg font-bold uppercase">Processing Jobs & Queue</h1>
        <span className="font-mono text-xs text-tertiary">Worker: {healthData?.worker?.running ? 'RUNNING' : 'IDLE'}</span>
      </header>
      <div className="flex-1 bg-surface-container-low rounded border border-outline-variant/20 p-4 overflow-y-auto font-mono text-xs">
        <pre>{JSON.stringify(queueData, null, 2)}</pre>
      </div>
    </div>
  );
}