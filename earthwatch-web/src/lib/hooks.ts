'use client';
import { useState, useEffect } from 'react';
import { useAuth } from './AuthContext';
import { fetchEarthWatch } from './api';

export function useEarthWatchData<T = any>(endpoint: string | null) {
  const { token } = useAuth();
  const [data, setData] = useState<T | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!endpoint) return;
    let mounted = true;
    setLoading(true);
    
    fetchEarthWatch(endpoint, token)
      .then(res => { if (mounted) { setData(res); setError(null); } })
      .catch(err => { if (mounted) setError(err.message); })
      .finally(() => { if (mounted) setLoading(false); });
      
    return () => { mounted = false; };
  }, [endpoint, token]);

  return { data, loading, error };
}

export function useProtectedImage(endpoint: string | null) {
  const { token } = useAuth();
  const [imgSrc, setImgSrc] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    if (!endpoint) return;
    let mounted = true;
    setLoading(true);

    const headers: HeadersInit = token ? { Authorization: `Bearer ${token}` } : {};

    fetch(endpoint, { headers })
      .then(res => {
        if (!res.ok) throw new Error('Image fetch failed');
        return res.blob();
      })
      .then(blob => {
        if (mounted) setImgSrc(URL.createObjectURL(blob));
      })
      .catch(err => console.error("Protected image fetch error:", err))
      .finally(() => { if (mounted) setLoading(false); });

    return () => {
      mounted = false;
      if (imgSrc) URL.revokeObjectURL(imgSrc);
    };
  }, [endpoint, token]);

  return { imgSrc, loading };
}