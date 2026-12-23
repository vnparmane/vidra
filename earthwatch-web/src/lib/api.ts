export function normalizeApiUrl(endpoint: string): string {
  return endpoint.startsWith('/api')
    ? endpoint
    : `/api${endpoint.startsWith('/') ? endpoint : `/${endpoint}`}`;
}

export async function fetchEarthWatch<T = unknown>(
  endpoint: string,
  options: RequestInit = {}
): Promise<T | null> {
  const url = normalizeApiUrl(endpoint);

  const headers: HeadersInit = {
    'Content-Type': 'application/json',
    ...options.headers,
  };

  const response = await fetch(url, { ...options, headers });

  if (!response.ok) {
    let errorMessage = `HTTP Error ${response.status}`;
    const rawText = await response.text();
    if (rawText) {
      try {
        const errorBody = JSON.parse(rawText) as { detail?: string };
        errorMessage = errorBody.detail || errorMessage;
      } catch {
        errorMessage = rawText;
      }
    }
    throw new Error(errorMessage);
  }

  const text = await response.text();
  return text ? (JSON.parse(text) as T) : null;
}
