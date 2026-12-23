'use client';
import { useState, useEffect, useCallback } from 'react';
import { useAuth } from './AuthContext';
import { fetchEarthWatch } from './api';

interface FetchState<T> {
  key: string | null;
  data: T | null;
  error: string | null;
}

interface ImageState {
  key: string | null;
  imgSrc: string | null;
  error: string | null;
}

export function useEarthWatchData<T = unknown>(endpoint: string | null) {
  const { authVersion } = useAuth();
  const [reloadKey, setReloadKey] = useState(0);
  const requestKey = endpoint ? `${endpoint}::${authVersion}::${reloadKey}` : null;

  const [state, setState] = useState<FetchState<T>>({
    key: null,
    data: null,
    error: null,
  });

  const refetch = useCallback(() => {
    setReloadKey((prev) => prev + 1);
  }, []);

  useEffect(() => {
    if (!endpoint || !requestKey) {
      return;
    }

    const controller = new AbortController();
    fetchEarthWatch<T>(endpoint, { signal: controller.signal })
      .then((res) => {
        if (!controller.signal.aborted) {
          setState({ key: requestKey, data: res, error: null });
        }
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) {
          setState({
            key: requestKey,
            data: null,
            error: err instanceof Error ? err.message : String(err),
          });
        }
      });

    return () => {
      controller.abort();
    };
  }, [endpoint, requestKey]);

  const loading = Boolean(requestKey) && state.key !== requestKey;
  const data = requestKey && state.key === requestKey ? state.data : null;
  const error = requestKey && state.key === requestKey ? state.error : null;

  return { data, loading, error, refetch };
}

export function useProtectedImage(endpoint: string | null) {
  const { authVersion } = useAuth();
  const requestKey = endpoint ? `${endpoint}::${authVersion}` : null;

  const [state, setState] = useState<ImageState>({
    key: null,
    imgSrc: null,
    error: null,
  });

  useEffect(() => {
    if (!endpoint || !requestKey) {
      return;
    }

    const controller = new AbortController();
    let objectUrl: string | null = null;

    fetch(endpoint, { signal: controller.signal })
      .then(async (res) => {
        if (!res.ok) {
          throw new Error(`Image fetch failed (${res.status})`);
        }
        return res.blob();
      })
      .then((blob) => {
        objectUrl = URL.createObjectURL(blob);
        if (!controller.signal.aborted) {
          setState({ key: requestKey, imgSrc: objectUrl, error: null });
        } else {
          URL.revokeObjectURL(objectUrl);
          objectUrl = null;
        }
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) {
          setState({
            key: requestKey,
            imgSrc: null,
            error: err instanceof Error ? err.message : String(err),
          });
        }
      });

    return () => {
      controller.abort();
      if (objectUrl) {
        URL.revokeObjectURL(objectUrl);
      }
    };
  }, [endpoint, requestKey]);

  const loading = Boolean(requestKey) && state.key !== requestKey;
  const imgSrc = requestKey && state.key === requestKey ? state.imgSrc : null;
  const error = requestKey && state.key === requestKey ? state.error : null;

  return { imgSrc, loading, error };
}
