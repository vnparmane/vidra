import test from 'node:test';
import assert from 'node:assert/strict';
import {
  getBackendUrl,
  isSafeSameOriginWrite,
  MAX_PROXY_BODY_BYTES,
  sanitizeProxyPath,
} from '../src/lib/bff.ts';

test('sanitizeProxyPath accepts valid segments and rejects traversal or injection', () => {
  assert.equal(sanitizeProxyPath(['events', 'evt-123']), 'events/evt-123');
  assert.equal(sanitizeProxyPath(['sites', 'site 1', 'scenes']), 'sites/site%201/scenes');

  assert.equal(sanitizeProxyPath([]), null);
  assert.equal(sanitizeProxyPath(['..', 'admin']), null);
  assert.equal(sanitizeProxyPath(['%2e%2e', 'admin']), null);
  assert.equal(sanitizeProxyPath(['.', 'health']), null);
  assert.equal(sanitizeProxyPath(['events?admin=1']), null);
  assert.equal(sanitizeProxyPath(['events#frag']), null);
  assert.equal(sanitizeProxyPath(['events\\secret']), null);
  assert.equal(sanitizeProxyPath(['%ff']), null);
});

test('isSafeSameOriginWrite blocks cross-site and mismatched Origin writes', () => {
  assert.equal(
    isSafeSameOriginWrite(new Headers({ host: 'localhost:3000', origin: 'http://localhost:3000' })),
    true
  );
  assert.equal(
    isSafeSameOriginWrite(new Headers({ host: 'localhost:3000', 'sec-fetch-site': 'same-origin' })),
    true
  );
  assert.equal(
    isSafeSameOriginWrite(new Headers({ host: 'localhost:3000', 'sec-fetch-site': 'cross-site' })),
    false
  );
  assert.equal(
    isSafeSameOriginWrite(new Headers({ host: 'localhost:3000', origin: 'https://evil.example' })),
    false
  );
  assert.equal(
    isSafeSameOriginWrite(new Headers({ origin: 'http://localhost:3000' })),
    false
  );
});

test('MAX_PROXY_BODY_BYTES is 4 MiB and getBackendUrl strips trailing slash', () => {
  assert.equal(MAX_PROXY_BODY_BYTES, 4 * 1024 * 1024);
  const prev = process.env.EARTHWATCH_BACKEND_URL;
  try {
    process.env.EARTHWATCH_BACKEND_URL = 'http://backend:8000/';
    assert.equal(getBackendUrl(), 'http://backend:8000');
  } finally {
    if (prev === undefined) {
      delete process.env.EARTHWATCH_BACKEND_URL;
    } else {
      process.env.EARTHWATCH_BACKEND_URL = prev;
    }
  }
});
