import { NextRequest, NextResponse } from 'next/server';
import {
  getBackendUrl,
  isSafeSameOriginWrite,
  MAX_PROXY_BODY_BYTES,
  PROXY_TIMEOUT_MS,
  sanitizeProxyPath,
  SESSION_COOKIE,
} from '@/lib/bff';

async function proxyRequest(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> }
) {
  const hasBody = !['GET', 'HEAD'].includes(request.method);
  if (hasBody && !isSafeSameOriginWrite(request.headers)) {
    return NextResponse.json({ detail: 'Cross-origin writes are disabled' }, { status: 403 });
  }

  const { path } = await context.params;
  const safePath = sanitizeProxyPath(path);
  if (!safePath) {
    return NextResponse.json({ detail: 'Invalid API path' }, { status: 400 });
  }

  const contentLengthHeader = request.headers.get('content-length');
  if (contentLengthHeader && Number(contentLengthHeader) > MAX_PROXY_BODY_BYTES) {
    return NextResponse.json({ detail: 'Request exceeds 4 MiB limit' }, { status: 413 });
  }

  const targetUrl = `${getBackendUrl()}/api/${safePath}${request.nextUrl.search}`;
  const headers = new Headers();

  const contentType = request.headers.get('content-type');
  if (contentType) headers.set('content-type', contentType);
  const accept = request.headers.get('accept');
  if (accept) headers.set('accept', accept);

  const clientAuth = request.headers.get('authorization');
  const sessionToken = request.cookies.get(SESSION_COOKIE)?.value;
  if (clientAuth) {
    headers.set('authorization', clientAuth);
  } else if (sessionToken) {
    headers.set('authorization', `Bearer ${sessionToken}`);
  }

  const body = hasBody ? await request.arrayBuffer() : undefined;
  if (body && body.byteLength > MAX_PROXY_BODY_BYTES) {
    return NextResponse.json({ detail: 'Request exceeds 4 MiB limit' }, { status: 413 });
  }

  let backendResponse: Response;
  try {
    backendResponse = await fetch(targetUrl, {
      method: request.method,
      headers,
      body: body && body.byteLength > 0 ? body : undefined,
      cache: 'no-store',
      signal: AbortSignal.timeout(PROXY_TIMEOUT_MS),
    });
  } catch {
    return NextResponse.json(
      { detail: 'EarthWatch backend service is unreachable' },
      { status: 502 }
    );
  }

  const responseHeaders = new Headers();
  for (const headerName of ['content-type', 'content-disposition', 'cache-control']) {
    const value = backendResponse.headers.get(headerName);
    if (value) responseHeaders.set(headerName, value);
  }
  if (!responseHeaders.has('cache-control')) {
    responseHeaders.set('cache-control', 'no-store');
  }

  return new NextResponse(backendResponse.body, {
    status: backendResponse.status,
    headers: responseHeaders,
  });
}

export const GET = proxyRequest;
export const POST = proxyRequest;
export const PUT = proxyRequest;
export const PATCH = proxyRequest;
export const DELETE = proxyRequest;
export const HEAD = proxyRequest;
