'use client';
import React, { createContext, useContext, useState, useEffect } from 'react';

interface AuthContextType {
  token: string | null;
  setToken: (token: string) => void;
  clearToken: () => void;
  isAuthenticated: boolean;
}

const AuthContext = createContext<AuthContextType>({
  token: null,
  setToken: () => {},
  clearToken: () => {},
  isAuthenticated: false,
});

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [token, setTokenState] = useState<string | null>(null);

  useEffect(() => {
    const savedToken = sessionStorage.getItem('ew_bearer_token');
    if (savedToken) setTokenState(savedToken);
  }, []);

  const setToken = (newToken: string) => {
    const trimmed = newToken.trim();
    setTokenState(trimmed);
    sessionStorage.setItem('ew_bearer_token', trimmed);
  };

  const clearToken = () => {
    setTokenState(null);
    sessionStorage.removeItem('ew_bearer_token');
  };

  return (
    <AuthContext.Provider value={{ token, setToken, clearToken, isAuthenticated: !!token }}>
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth() {
  return useContext(AuthContext);
}