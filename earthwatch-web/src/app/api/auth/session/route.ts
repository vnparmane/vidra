import { NextRequest, NextResponse } from 'next/server';
import {
  getBackendUrl,
  isSafeSameOriginWrite,
  PROXY_TIMEOUT_MS,
  SESSION_COOKIE,
} from '@/lib/bff';

function isHttpsRequest(request: NextRequest): boolean {
  return (
    request.nextUrl.protocol === 'https:' ||
    request.headers.get('x-forwarded-proto') === 'https'
  );
}

export async function GET(request: NextRequest) {
  const token = request.cookies.get(SESSION_COOKIE)?.value;
  return NextResponse.json(
    { authenticated: Boolean(token) },
    { headers: { 'Cache-Control': 'no-store' } }
  );
}

export async function POST(request: NextRequest) {
  if (!isSafeSameOriginWrite(request.headers)) {
    return NextResponse.json({ detail: 'Cross-origin writes are disabled' }, { status: 403 });
  }

  let body: unknown;
  try {
    body = await request.json();
  } catch {
    return NextResponse.json({ detail: 'Invalid JSON payload' }, { status: 400 });
  }

  const rawToken =
    typeof body === 'object' && body !== null && 'token' in body
      ? (body as { token?: unknown }).token
      : undefined;

  if (typeof rawToken !== 'string' || !rawToken.trim()) {
    return NextResponse.json({ detail: 'A non-empty bearer token is required' }, { status: 400 });
  }

  const trimmed = rawToken.trim();

  let verifyRes: Response;
  try {
    verifyRes = await fetch(`${getBackendUrl()}/api/health`, {
      method: 'GET',
      headers: { Authorization: `Bearer ${trimmed}` },
      cache: 'no-store',
      signal: AbortSignal.timeout(PROXY_TIMEOUT_MS),
    });
  } catch {
    return NextResponse.json(
      { detail: 'EarthWatch backend service is unreachable' },
      { status: 502 }
    );
  }

  if (!verifyRes.ok) {
    const status = verifyRes.status === 401 || verifyRes.status === 403 ? verifyRes.status : 401;
    return NextResponse.json(
      { detail: 'Invalid bearer token' },
      { status, headers: { 'Cache-Control': 'no-store' } }
    );
  }

  const response = NextResponse.json(
    { authenticated: true },
    { headers: { 'Cache-Control': 'no-store' } }
  );
  response.cookies.set({
    name: SESSION_COOKIE,
    value: trimmed,
    httpOnly: true,
    sameSite: 'lax',
    secure: isHttpsRequest(request),
    path: '/',
  });
  return response;
}

export async function DELETE(request: NextRequest) {
  if (!isSafeSameOriginWrite(request.headers)) {
    return NextResponse.json({ detail: 'Cross-origin writes are disabled' }, { status: 403 });
  }

  const response = NextResponse.json(
    { authenticated: false },
    { headers: { 'Cache-Control': 'no-store' } }
  );
  response.cookies.set({
    name: SESSION_COOKIE,
    value: '',
    httpOnly: true,
    sameSite: 'lax',
    secure: isHttpsRequest(request),
    path: '/',
    maxAge: 0,
  });
  return response;
}
