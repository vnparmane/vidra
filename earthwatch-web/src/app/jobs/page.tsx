'use client';
import { useState } from 'react';
import { fetchEarthWatch } from '@/lib/api';
import { useEarthWatchData } from '@/lib/hooks';

interface QueueTask {
  task_id: string;
  state: string;
  attempts: number;
  created_at: string;
  last_error?: string | null;
}

export default function ProcessingJobsPage() {
  const { data: queueData, loading, error, refetch } = useEarthWatchData<{ tasks: QueueTask[]; counts: Record<string, number> }>('/api/queue');
  const { data: healthData } = useEarthWatchData<{ worker: { running: boolean; last_error?: string | null; analysis_last_error?: string | null } }>('/api/health');
  const [retryingId, setRetryingId] = useState<string | null>(null);
  const [retryError, setRetryError] = useState<string | null>(null);

  const tasks = queueData?.tasks ?? [];
  const counts = queueData?.counts ?? {};
  const worker = healthData?.worker;

  const handleRetry = async (taskId: string) => {
    if (retryingId) return;
    setRetryingId(taskId);
    setRetryError(null);
    try {
      await fetchEarthWatch(`/api/queue/${taskId}/retry`, { method: 'POST' });
      refetch();
    } catch (err: unknown) {
      setRetryError(err instanceof Error ? err.message : String(err));
    } finally {
      setRetryingId(null);
    }
  };

  return (
    <div className="flex flex-col w-full h-[calc(100vh-3.5rem)] p-4 gap-4 overflow-hidden">
      <header className="bg-surface-container-low p-4 rounded border border-outline-variant/20 flex justify-between items-center gap-4">
        <div className="flex flex-col">
          <h1 className="text-lg font-bold uppercase">Processing Jobs & Queue</h1>
          <span className="text-xs font-mono text-outline">
            Queued: {counts.queued ?? 0} · Running: {counts.running ?? 0} · Failed: {counts.failed ?? 0}
          </span>
        </div>
        <div className="flex items-center gap-3">
          <span className={`font-mono text-xs ${worker?.last_error || worker?.analysis_last_error ? 'text-error' : 'text-tertiary'}`}>
            Worker: {worker?.running ? 'RUNNING' : 'IDLE'}
            {worker?.last_error ? ` (${worker.last_error})` : ''}
            {worker?.analysis_last_error ? ` (${worker.analysis_last_error})` : ''}
          </span>
          <button
            type="button"
            onClick={refetch}
            className="px-3 py-1 rounded bg-surface-container-high text-xs font-mono hover:brightness-110"
          >
            Refresh
          </button>
        </div>
      </header>
      <div className="flex-1 bg-surface-container-low rounded border border-outline-variant/20 p-4 overflow-y-auto flex flex-col gap-3">
        {retryError && <div className="font-mono text-xs text-error">Retry failed: {retryError}</div>}
        {loading && <div className="font-mono text-xs text-outline">Loading queue...</div>}
        {error && <div className="font-mono text-xs text-error">Error: {error}</div>}
        {!loading && !error && tasks.length === 0 && (
          <div className="font-mono text-xs text-outline">No tasks in queue.</div>
        )}
        {!loading && !error && tasks.length > 0 && (
          <table className="w-full text-left font-mono text-xs border-collapse">
            <thead>
              <tr className="border-b border-outline-variant/30 text-outline">
                <th className="py-2 pr-4">Task ID</th>
                <th className="py-2 pr-4">State</th>
                <th className="py-2 pr-4">Attempts</th>
                <th className="py-2 pr-4">Created</th>
                <th className="py-2 pr-4">Error</th>
                <th className="py-2 text-right">Action</th>
              </tr>
            </thead>
            <tbody>
              {tasks.map((task) => (
                <tr key={task.task_id} className="border-b border-outline-variant/15">
                  <td className="py-2 pr-4 text-primary">{task.task_id}</td>
                  <td className="py-2 pr-4 uppercase">{task.state}</td>
                  <td className="py-2 pr-4">{task.attempts}</td>
                  <td className="py-2 pr-4 text-outline">{task.created_at}</td>
                  <td className="py-2 pr-4 text-error">{task.last_error || '—'}</td>
                  <td className="py-2 text-right">
                    {task.state === 'failed' ? (
                      <button
                        type="button"
                        disabled={retryingId === task.task_id}
                        onClick={() => handleRetry(task.task_id)}
                        className="px-2.5 py-1 rounded bg-primary-container text-on-primary-container font-semibold hover:brightness-110 disabled:opacity-50"
                      >
                        {retryingId === task.task_id ? 'Retrying...' : 'Retry'}
                      </button>
                    ) : (
                      <span className="text-outline">—</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
