export const SESSION_COOKIE = 'ew_session';
export const MAX_PROXY_BODY_BYTES = 4 * 1024 * 1024;
export const PROXY_TIMEOUT_MS = 30_000;

export function getBackendUrl(): string {
  return (process.env.EARTHWATCH_BACKEND_URL || 'http://127.0.0.1:8000').replace(/\/$/, '');
}

export function isSafeSameOriginWrite(headers: Headers): boolean {
  const secFetchSite = headers.get('sec-fetch-site');
  if (secFetchSite === 'cross-site') {
    return false;
  }

  const origin = headers.get('origin');
  if (!origin) {
    return true;
  }

  const host = headers.get('x-forwarded-host') || headers.get('host');
  if (!host) {
    return false;
  }

  try {
    return new URL(origin).host === host;
  } catch {
    return false;
  }
}

export function sanitizeProxyPath(segments: string[]): string | null {
  if (!Array.isArray(segments) || segments.length === 0) {
    return null;
  }

  const encodedSegments: string[] = [];
  for (const segment of segments) {
    let decoded: string;
    try {
      decoded = decodeURIComponent(segment);
    } catch {
      return null;
    }
    if (
      !decoded ||
      decoded === '.' ||
      decoded === '..' ||
      decoded.includes('/') ||
      decoded.includes('\\') ||
      decoded.includes('?') ||
      decoded.includes('#') ||
      decoded.includes('\0')
    ) {
      return null;
    }
    encodedSegments.push(encodeURIComponent(decoded));
  }
  return encodedSegments.join('/');
}
