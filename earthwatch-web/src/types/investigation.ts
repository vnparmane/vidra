export type EventStatus = 'confirmed' | 'review' | 'contradicted' | 'reviewed' | 'rejected' | 'withdrawn';
export type EventType = 'built_up_signal' | 'vegetation_loss';

export interface EarthWatchEvent {
  event_id: string;
  site_id: string;
  site_name?: string;
  event_type: EventType;
  status: EventStatus;
  bbox: [number, number, number, number];
  first_detected: string;
  last_observed: string;
  synthetic: boolean;
  revision: string;
  baseline_scene_ids?: string[];
  evidence?: Array<{ scene_id: string; ndvi: number; ndbi: number }>;
}