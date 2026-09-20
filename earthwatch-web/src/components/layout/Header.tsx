'use client';
import { useAuth } from '@/lib/AuthContext';
import { useEarthWatchData } from '@/lib/hooks';

export function Header() {
  const { token, setToken, clearToken } = useAuth();
  const { data: healthData } = useEarthWatchData('/api/health');

  const handleAuth = () => {
    if (token) {
      clearToken();
    } else {
      const input = prompt("Enter EarthWatch Named Bearer Token (Stored in memory only):");
      if (input) setToken(input);
    }
  };

  return (
    <header className="fixed top-0 left-0 right-0 z-50 h-14 bg-surface-container-low/95 backdrop-blur-md shadow-md flex items-center justify-between px-6 border-b border-outline-variant/30">
      <div className="flex items-center gap-4">
        <div className="w-8 h-8 rounded bg-gradient-to-br from-primary to-blue-700 flex items-center justify-center text-[#0B0F14] font-bold">
          <span className="material-symbols-outlined text-[16px]">satellite_alt</span>
        </div>
        <div className="flex flex-col">
          <span className="text-sm font-bold tracking-tight uppercase">EarthWatch</span>
          <span className="text-[10px] text-primary tracking-widest uppercase">Intelligence Workstation</span>
        </div>
      </div>

      <div className="flex items-center gap-4">
        {healthData && (
          <div className="hidden xl:flex items-center gap-2 px-3 py-1 bg-surface-container rounded text-xs">
            <span className={`w-2 h-2 rounded-full ${healthData.status === 'ok' ? 'bg-tertiary animate-pulse' : 'bg-error'}`}></span>
            <span className="uppercase">{healthData.status}</span>
            <span className="text-outline">|</span>
            <span className="text-primary">EPSG:3857</span>
          </div>
        )}
        <button 
          onClick={handleAuth}
          className={`px-3 py-1.5 rounded text-xs font-semibold flex items-center gap-1.5 transition-all ${token ? 'bg-primary text-on-primary' : 'bg-surface-container-high text-outline hover:text-on-surface'}`}
        >
          <span className="material-symbols-outlined text-[14px]">{token ? 'person' : 'key'}</span>
          <span>{token ? 'Authenticated' : 'Authenticate'}</span>
        </button>
      </div>
    </header>
  );
}