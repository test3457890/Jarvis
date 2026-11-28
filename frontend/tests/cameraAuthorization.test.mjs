import assert from 'node:assert/strict';
import { test } from 'node:test';
import { cameraAuthorized } from '../src/api.ts';

test('camera authorization fails closed for stalled transport and stalled response body', async () => {
  const originalFetch = globalThis.fetch;
  const originalWindow = globalThis.window;
  globalThis.window = { __JARVIS_SESSION__: 'test-key' };
  try {
    let signal;
    globalThis.fetch = (_, options) => { signal = options.signal; return new Promise(() => {}); };
    await assert.rejects(cameraAuthorized(20), /timed out/);
    assert.equal(signal.aborted, true);
    globalThis.fetch = async () => ({ ok: true, json: () => new Promise(() => {}) });
    await assert.rejects(cameraAuthorized(20), /timed out/);
  } finally { globalThis.fetch = originalFetch; globalThis.window = originalWindow; }
});

test('camera authorization rejects missing state, authentication failure and Lockdown', async () => {
  const originalFetch = globalThis.fetch;
  const originalWindow = globalThis.window;
  globalThis.window = { __JARVIS_SESSION__: 'test-key' };
  try {
    globalThis.fetch = async () => ({ ok: false });
    await assert.rejects(cameraAuthorized(100), /unavailable/);
    globalThis.fetch = async () => ({ ok: true, json: async () => ({}) });
    await assert.rejects(cameraAuthorized(100), /Invalid/);
    globalThis.fetch = async () => ({ ok: true, json: async () => ({ lockdown: true }) });
    assert.equal(await cameraAuthorized(100), false);
    globalThis.fetch = async () => ({ ok: true, json: async () => ({ lockdown: false }) });
    assert.equal(await cameraAuthorized(100), true);
  } finally { globalThis.fetch = originalFetch; globalThis.window = originalWindow; }
});
