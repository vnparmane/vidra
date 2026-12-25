'use client';

import type { GeoObservation } from '@/types/geo';

interface HistoricalTimelineProps {
  observations: GeoObservation[];
  baselineSceneId: string;
  activeSceneId: string;
  onSelectTarget: (sceneId: string) => void;
  onSelectBaseline: (sceneId: string) => void;
  playing: boolean;
  onTogglePlay: () => void;
}

export function HistoricalTimeline({
  observations,
  baselineSceneId,
  activeSceneId,
  onSelectTarget,
  onSelectBaseline,
  playing,
  onTogglePlay,
}: HistoricalTimelineProps) {
  if (observations.length === 0) return null;

  const maxChanged = Math.max(1, ...observations.map((o) => o.total_changed_ha));
  const activeObs = observations.find((o) => o.scene_id === activeSceneId) || observations[observations.length - 1];
  const baseObs = observations.find((o) => o.scene_id === baselineSceneId) || observations[0];

  return (
    <div className="bg-surface-container-low/95 backdrop-blur-md border-t border-outline-variant/30 px-4 py-2.5 flex flex-col gap-2">
      <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] font-mono">
        <div className="flex items-center gap-3">
          <button
            type="button"
            onClick={onTogglePlay}
            className="px-2.5 py-1 rounded bg-primary-container text-on-primary-container font-bold hover:brightness-110 transition-all cursor-pointer"
          >
            {playing ? '❚❚ Pause' : '▶ Play Evolution'}
          </button>
          <span className="text-outline uppercase tracking-wider font-semibold">Historical Timeline</span>
          <span className="px-2 py-0.5 rounded bg-surface-container text-primary border border-primary/30">
            Baseline T0: {baseObs?.date}
          </span>
          <span className="px-2 py-0.5 rounded bg-surface-container text-tertiary border border-tertiary/30">
            Target T1: {activeObs?.date}
          </span>
        </div>
        <div className="text-outline">
          {observations.length} Sentinel-2 L2A acquisitions · Click date for T1 · Pin icon for T0
        </div>
      </div>

      <div className="flex items-end gap-1.5 overflow-x-auto pb-1">
        {observations.map((obs) => {
          const isTarget = obs.scene_id === activeSceneId;
          const isBaseline = obs.scene_id === baselineSceneId;
          const barHeightPct = Math.max(12, Math.round((obs.total_changed_ha / maxChanged) * 100));

          return (
            <div
              key={obs.scene_id}
              className={`group relative flex-1 min-w-[96px] rounded-lg border p-2 transition-all flex flex-col gap-1.5 ${
                isTarget
                  ? 'bg-surface-container-high border-tertiary/70 shadow-[0_0_12px_rgba(52,211,153,0.18)]'
                  : isBaseline
                    ? 'bg-surface-container border-primary/60'
                    : 'bg-surface-container/70 border-outline-variant/25 hover:bg-surface-container-high'
              }`}
            >
              <div className="flex items-center justify-between gap-1">
                <button
                  type="button"
                  onClick={() => onSelectTarget(obs.scene_id)}
                  className="text-left font-mono text-[11px] font-bold text-on-surface hover:text-primary cursor-pointer"
                >
                  {obs.date}
                </button>
                <button
                  type="button"
                  title="Pin as Baseline (T0)"
                  onClick={() => onSelectBaseline(obs.scene_id)}
                  className={`px-1.5 py-0.5 rounded text-[9px] font-mono uppercase cursor-pointer transition-colors ${
                    isBaseline
                      ? 'bg-primary text-on-primary font-bold'
                      : 'bg-surface-container-highest text-outline hover:text-on-surface'
                  }`}
                >
                  {isBaseline ? 'T0' : 'Pin'}
                </button>
              </div>

              {/* Change intensity bar */}
              <button
                type="button"
                onClick={() => onSelectTarget(obs.scene_id)}
                className="w-full h-6 bg-surface-container-lowest rounded overflow-hidden flex items-end cursor-pointer"
              >
                <div
                  className={`w-full transition-all ${
                    isTarget ? 'bg-tertiary' : isBaseline ? 'bg-primary/60' : 'bg-amber-400/75'
                  }`}
                  style={{ height: `${barHeightPct}%` }}
                />
              </button>

              <div className="flex items-center justify-between text-[10px] font-mono text-outline">
                <span>☁ {obs.cloud_cover.toFixed(0)}%</span>
                <span className="text-on-surface-variant">{obs.total_changed_ha.toFixed(1)} ha</span>
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
