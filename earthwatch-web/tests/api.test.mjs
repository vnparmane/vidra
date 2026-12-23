import test from 'node:test';
import assert from 'node:assert/strict';
import { fetchEarthWatch, normalizeApiUrl } from '../src/lib/api.ts';

test('normalizeApiUrl prefixes /api when missing', () => {
  assert.equal(normalizeApiUrl('events'), '/api/events');
  assert.equal(normalizeApiUrl('/sites'), '/api/sites');
  assert.equal(normalizeApiUrl('/api/health'), '/api/health');
});

test('fetchEarthWatch parses JSON response and handles empty body', async () => {
  const originalFetch = globalThis.fetch;
  try {
    globalThis.fetch = async (input, init) => {
      assert.equal(input, '/api/health');
      assert.equal(init?.headers?.['Content-Type'], 'application/json');
      return new Response(JSON.stringify({ status: 'ok' }), { status: 200 });
    };
    const result = await fetchEarthWatch('/api/health');
    assert.deepEqual(result, { status: 'ok' });

    globalThis.fetch = async () => new Response(null, { status: 204 });
    const empty = await fetchEarthWatch('/api/auth/session', { method: 'DELETE' });
    assert.equal(empty, null);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('fetchEarthWatch surfaces JSON detail or HTTP status on error', async () => {
  const originalFetch = globalThis.fetch;
  try {
    globalThis.fetch = async () =>
      new Response(JSON.stringify({ detail: 'A valid bearer token is required' }), { status: 401 });
    await assert.rejects(
      () => fetchEarthWatch('/api/events'),
      /A valid bearer token is required/
    );

    globalThis.fetch = async () => new Response('', { status: 502 });
    await assert.rejects(() => fetchEarthWatch('/api/events'), /HTTP Error 502/);
  } finally {
    globalThis.fetch = originalFetch;
  }
});
