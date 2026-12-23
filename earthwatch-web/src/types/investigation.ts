export type EventStatus = 'confirmed' | 'review' | 'contradicted' | 'reviewed' | 'rejected' | 'withdrawn';
export type EventType = 'built_up_signal' | 'vegetation_loss';

export interface EventEvidenceItem {
  scene_id: string;
  timestamp: string;
  outcome: 'supports' | 'contradicts' | 'unknown';
  ndvi?: number;
  ndbi?: number;
}

export interface EventReviewItem {
  review_id?: number;
  decision: 'accept' | 'reject' | 'needs_review';
  reviewer: string;
  note: string;
  revision: string;
  created_at?: string;
}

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
  evidence?: EventEvidenceItem[];
  reviews?: EventReviewItem[];
}