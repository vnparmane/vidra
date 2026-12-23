'use client';
import { useEffect, useState } from 'react';
import { useAuth } from '@/lib/AuthContext';
import { useEarthWatchData } from '@/lib/hooks';
import { Icon } from '@/components/ui/Icon';
import type { QueueHealthResponse } from '@/types/catalog';

export function Header() {
  const { isAuthenticated, setToken, clearToken } = useAuth();
  const { data: healthData } = useEarthWatchData<QueueHealthResponse>('/api/health');
  const [modalOpen, setModalOpen] = useState(false);
  const [tokenInput, setTokenInput] = useState('');
  const [authError, setAuthError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    if (!modalOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setModalOpen(false);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [modalOpen]);

  const handleAuthClick = async () => {
    if (isAuthenticated) {
      await clearToken();
    } else {
      setAuthError(null);
      setTokenInput('');
      setModalOpen(true);
    }
  };

  const handleSubmitToken = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!tokenInput.trim() || submitting) return;
    setSubmitting(true);
    setAuthError(null);
    try {
      await setToken(tokenInput);
      setTokenInput('');
      setModalOpen(false);
    } catch (err: unknown) {
      setAuthError(err instanceof Error ? err.message : String(err));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <>
      <header className="fixed top-0 left-0 right-0 z-50 h-14 bg-surface-container-low/95 backdrop-blur-md shadow-md flex items-center justify-between px-6 border-b border-outline-variant/30">
        <div className="flex items-center gap-4">
          <div className="w-8 h-8 rounded bg-gradient-to-br from-primary to-blue-700 flex items-center justify-center text-[#0B0F14] font-bold">
            <Icon name="satellite_alt" size={16} />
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
              <span className="text-primary">EPSG:4326</span>
            </div>
          )}
          <button
            type="button"
            onClick={handleAuthClick}
            className={`px-3 py-1.5 rounded text-xs font-semibold flex items-center gap-1.5 transition-all ${isAuthenticated ? 'bg-primary text-on-primary' : 'bg-surface-container-high text-outline hover:text-on-surface'}`}
          >
            <Icon name={isAuthenticated ? 'person' : 'key'} size={14} />
            <span>{isAuthenticated ? 'Authenticated' : 'Authenticate'}</span>
          </button>
        </div>
      </header>

      {modalOpen && (
        <div
          role="dialog"
          aria-modal="true"
          aria-labelledby="auth-dialog-title"
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-sm p-4"
        >
          <form
            onSubmit={handleSubmitToken}
            className="w-full max-w-md rounded-xl bg-surface-container-low border border-outline-variant/30 p-6 shadow-2xl flex flex-col gap-4"
          >
            <div className="flex items-center justify-between">
              <h2 id="auth-dialog-title" className="text-sm font-bold uppercase tracking-wider">
                Authenticate Session
              </h2>
              <button
                type="button"
                onClick={() => setModalOpen(false)}
                className="text-outline hover:text-on-surface text-xs font-mono"
              >
                ESC
              </button>
            </div>
            <p className="text-xs text-on-surface-variant">
              Enter your EarthWatch Named Bearer Token. It is stored in an HttpOnly session cookie.
            </p>
            <input
              type="password"
              autoFocus
              autoComplete="off"
              placeholder="Bearer token"
              value={tokenInput}
              onChange={(e) => setTokenInput(e.target.value)}
              className="w-full rounded bg-surface-container border border-outline-variant/30 px-3 py-2 text-xs font-mono text-on-surface"
            />
            {authError && <div className="text-xs font-mono text-error">{authError}</div>}
            <div className="flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setModalOpen(false)}
                className="px-3 py-1.5 rounded bg-surface-container-high text-xs font-mono text-on-surface-variant hover:text-on-surface"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={submitting || !tokenInput.trim()}
                className="px-4 py-1.5 rounded bg-primary-container text-on-primary-container text-xs font-bold hover:brightness-110 disabled:opacity-50"
              >
                {submitting ? 'Saving...' : 'Sign In'}
              </button>
            </div>
          </form>
        </div>
      )}
    </>
  );
}
