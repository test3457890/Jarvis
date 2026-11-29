import assert from 'node:assert/strict';
import { test } from 'node:test';
import { CANVAS_KEY, CANVAS_RETENTION_KEY, readCanvas, readRetention, saveCanvas, validateVisualEvent } from '../src/visualEvents.ts';

const common = { id: 'card_1', title: 'Evidence', provenance: 'assistant-response' };

test('the canvas drops executable content and invalid links', () => {
  assert.equal(validateVisualEvent({ ...common, kind: 'source', text: 'link', url: 'javascript:alert(1)' }), null);
  assert.equal(validateVisualEvent({ ...common, kind: 'source', text: 'link', url: 'https://user:pass@example.org' }), null);
  assert.equal(validateVisualEvent({ ...common, kind: 'html', html: '<script>bad()</script>' }), null);
  assert.equal(validateVisualEvent({ ...common, kind: 'summary', assistant: 'tuki', text: 'Checked', provenance: 'actual' }), null);
  assert.deepEqual(validateVisualEvent({ ...common, kind: 'summary', assistant: 'tuki', text: 'Checked', html: '<script>bad()</script>' }),
    { ...common, kind: 'summary', assistant: 'tuki', text: 'Checked' });
});

test('the canvas rejects invalid measurement and oversized table data', () => {
  assert.equal(validateVisualEvent({ ...common, kind: 'progress', value: Infinity }), null);
  assert.equal(validateVisualEvent({ ...common, kind: 'progress', value: 101 }), null);
  assert.equal(validateVisualEvent({ ...common, kind: 'comparison', columns: ['A'], rows: [['one', 'two']] }), null);
  assert.equal(validateVisualEvent({ ...common, kind: 'comparison', columns: ['A'], rows: Array.from({ length: 31 }, () => ['x']) }), null);
});

test('browser persistence requires an explicit opt-in and expires', () => {
  const data = new Map();
  const storage = { getItem: key => data.get(key) ?? null, setItem: (key, value) => data.set(key, value), removeItem: key => data.delete(key) };
  const good = { ...common, kind: 'progress', value: 45 };
  data.set(CANVAS_KEY, JSON.stringify([good])); // previously persisted without consent
  assert.equal(readRetention(storage), 'off');
  assert.deepEqual(readCanvas(storage, 0), []);
  saveCanvas(storage, [good], '1d', 1000);
  assert.deepEqual(readCanvas(storage, 1001), [good]);
  assert.deepEqual(readCanvas(storage, 1000 + 86400001), []);
  saveCanvas(storage, [good], 'off');
  assert.equal(data.has(CANVAS_KEY), false);
  assert.equal(data.has(CANVAS_RETENTION_KEY), false);
  assert.deepEqual(readCanvas(storage, 1001), []);
});

test('malformed saved data cannot restore untrusted cards', () => {
  const storage = { getItem: key => key === CANVAS_RETENTION_KEY ? '7d' : '{bad' };
  assert.deepEqual(readCanvas(storage), []);
  const invalid = { getItem: key => key === CANVAS_RETENTION_KEY ? '7d' : JSON.stringify({ version: 2, expiresAt: Date.now() + 1000, cards: [{ ...common, kind: 'progress', value: -1 }] }) };
  assert.deepEqual(readCanvas(invalid), []);
});
