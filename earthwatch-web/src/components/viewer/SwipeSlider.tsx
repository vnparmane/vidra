'use client';
import { useState, useRef } from 'react';
import { Icon } from '@/components/ui/Icon';

interface SwipeSliderProps {
  beforeImgSrc: string;
  afterImgSrc: string;
  beforeLabel?: string;
  afterLabel?: string;
}

export function SwipeSlider({ beforeImgSrc, afterImgSrc, beforeLabel, afterLabel }: SwipeSliderProps) {
  const [positionPct, setPositionPct] = useState(55);
  const [isDragging, setIsDragging] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);

  const updatePosition = (clientX: number) => {
    if (!containerRef.current) return;
    const rect = containerRef.current.getBoundingClientRect();
    let x = clientX - rect.left;
    if (x < 0) x = 0;
    if (x > rect.width) x = rect.width;
    setPositionPct((x / rect.width) * 100);
  };

  const handlePointerDown = (clientX: number) => {
    setIsDragging(true);
    updatePosition(clientX);
  };

  const handlePointerMove = (clientX: number) => {
    if (!isDragging) return;
    updatePosition(clientX);
  };

  const handlePointerUp = () => setIsDragging(false);

  return (
    <div 
      ref={containerRef}
      className="relative flex-1 w-full overflow-hidden bg-[#070A0E] select-none rounded-xl shadow-2xl h-full"
      onMouseDown={(e) => handlePointerDown(e.clientX)}
      onMouseMove={(e) => handlePointerMove(e.clientX)}
      onMouseUp={handlePointerUp}
      onMouseLeave={handlePointerUp}
      onTouchStart={(e) => { if (e.touches.length > 0) handlePointerDown(e.touches[0].clientX); }}
      onTouchMove={(e) => { if (e.touches.length > 0) handlePointerMove(e.touches[0].clientX); }}
      onTouchEnd={handlePointerUp}
    >
      {/* BASELINE LAYER */}
      <div className="absolute inset-0 z-0">
        <div className="w-full h-full bg-cover bg-center" style={{ backgroundImage: `url('${beforeImgSrc}')` }} />
        {beforeLabel && (
          <div className="absolute top-4 left-4 z-10 px-3 py-1 bg-surface-container-low/90 backdrop-blur-md rounded-lg shadow-sm">
            <span className="font-mono text-xs text-outline font-semibold tracking-wider">{beforeLabel}</span>
          </div>
        )}
      </div>

      {/* POST-EVENT COMPARISON LAYER */}
      <div 
        className="absolute inset-0 z-10 overflow-hidden pointer-events-none" 
        style={{ clipPath: `polygon(${positionPct}% 0, 100% 0, 100% 100%, ${positionPct}% 100%)` }}
      >
        <div className="w-full h-full bg-cover bg-center pointer-events-none" style={{ backgroundImage: `url('${afterImgSrc}')` }} />
        {afterLabel && (
          <div className="absolute top-4 right-4 z-10 px-3 py-1 bg-surface-container-low/90 backdrop-blur-md rounded-lg shadow-sm text-right">
            <span className="font-mono text-xs text-primary font-semibold tracking-wider">{afterLabel}</span>
          </div>
        )}
      </div>

      {/* DRAG HANDLE */}
      <div className="absolute top-0 bottom-0 z-20 pointer-events-none" style={{ left: `${positionPct}%` }}>
        <div className="w-0.5 h-full bg-primary-container relative flex items-center justify-center">
          <div className="w-6 h-10 -ml-[11px] bg-surface-container-low text-primary rounded shadow-xl flex items-center justify-center pointer-events-auto cursor-ew-resize">
            <Icon name="drag_indicator" size={16} />
          </div>
        </div>
      </div>
    </div>
  );
}