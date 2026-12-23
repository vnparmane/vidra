'use client';
import React, { createContext, useContext, useState, useEffect, useCallback } from 'react';

interface AuthContextType {
  isAuthenticated: boolean;
  authLoading: boolean;
  authVersion: number;
  setToken: (token: string) => Promise<void>;
  clearToken: () => Promise<void>;
}

const AuthContext = createContext<AuthContextType>({
  isAuthenticated: false,
  authLoading: true,
  authVersion: 0,
  setToken: async () => {},
  clearToken: async () => {},
});

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [isAuthenticated, setIsAuthenticated] = useState(false);
  const [authLoading, setAuthLoading] = useState(true);
  const [authVersion, setAuthVersion] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    fetch('/api/auth/session', { signal: controller.signal, cache: 'no-store' })
      .then((res) => (res.ok ? res.json() : { authenticated: false }))
      .then((data: { authenticated?: boolean }) => {
        setIsAuthenticated(Boolean(data.authenticated));
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          setIsAuthenticated(false);
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) {
          setAuthLoading(false);
        }
      });

    return () => {
      controller.abort();
    };
  }, []);

  const setToken = useCallback(async (newToken: string) => {
    const trimmed = newToken.trim();
    if (!trimmed) {
      throw new Error('Token cannot be empty');
    }
    const res = await fetch('/api/auth/session', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token: trimmed }),
    });
    if (!res.ok) {
      const errBody = await res.json().catch(() => ({}));
      throw new Error((errBody as { detail?: string }).detail || 'Failed to store session');
    }
    setIsAuthenticated(true);
    setAuthVersion((v) => v + 1);
  }, []);

  const clearToken = useCallback(async () => {
    await fetch('/api/auth/session', { method: 'DELETE' });
    setIsAuthenticated(false);
    setAuthVersion((v) => v + 1);
  }, []);

  return (
    <AuthContext.Provider value={{ isAuthenticated, authLoading, authVersion, setToken, clearToken }}>
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth() {
  return useContext(AuthContext);
}
