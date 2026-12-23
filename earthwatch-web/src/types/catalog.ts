// src/types/catalog.ts

export interface SiteRecord {
  site_id: string;
  name: string;
  bbox: [number, number, number, number];
}

export interface QueueHealthResponse {
  status: 'ok' | 'degraded';
  worker: {
    running: boolean;
    last_error: string | null;
    analysis_last_error?: string | null;
  };
  counts: {
    sites?: number;
    scenes?: number;
    observations?: number;
    candidates?: number;
    events?: number;
  };
  queue?: Record<string, number>;
}

export interface ActivityLogItem {
  event_id: string;
  event_type: string;
  status: string;
  created_at: string;
}
