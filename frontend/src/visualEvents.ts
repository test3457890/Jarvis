// Visual events carry data, never executable markup or action authority.
export type Provenance = 'assistant-response' | 'measured' | 'source-record' | 'verified' | 'machine-observation' | 'simulation' | 'placeholder';
export type VisualEvent =
  | { id: string; kind: 'summary'; title: string; text: string; assistant: 'jarvis' | 'tuki'; provenance: Provenance }
  | { id: string; kind: 'observation'; title: string; text: string; provenance: 'machine-observation' }
  | { id: string; kind: 'source'; title: string; url: string; text: string; provenance: Provenance }
  | { id: string; kind: 'comparison'; title: string; columns: string[]; rows: string[][]; provenance: Provenance }
  | { id: string; kind: 'progress'; title: string; value: number; provenance: Provenance };

const text = (x: unknown, max = 5000): x is string => typeof x === 'string' && x.length > 0 && x.length <= max;
const provenance = (x: unknown): x is Provenance =>
  x === 'assistant-response' || x === 'measured' || x === 'source-record' || x === 'verified' || x === 'machine-observation' || x === 'simulation' || x === 'placeholder';

export function validateVisualEvent(value: unknown): VisualEvent | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null;
  const x = value as Record<string, unknown>;
  if (!text(x.id, 100) || !/^[a-zA-Z0-9_-]+$/.test(x.id) || !text(x.title, 160) || !provenance(x.provenance)) return null;
  if (x.kind === 'summary' && text(x.text) && (x.assistant === 'jarvis' || x.assistant === 'tuki'))
    return { id: x.id, kind: 'summary', title: x.title, text: x.text, assistant: x.assistant, provenance: x.provenance };
  if (x.kind === 'observation' && x.provenance === 'machine-observation' && text(x.text))
    return { id: x.id, kind: 'observation', title: x.title, text: x.text, provenance: x.provenance };
  if (x.kind === 'source' && text(x.text) && text(x.url, 2048)) {
    try {
      const url = new URL(x.url);
      if (url.protocol !== 'https:' || url.username || url.password) return null;
      return { id: x.id, kind: 'source', title: x.title, text: x.text, url: url.href, provenance: x.provenance };
    } catch { return null; }
  }
  if (x.kind === 'progress' && typeof x.value === 'number' && Number.isFinite(x.value) && x.value >= 0 && x.value <= 100)
    return { id: x.id, kind: 'progress', title: x.title, value: x.value, provenance: x.provenance };
  if (x.kind === 'comparison' && Array.isArray(x.columns) && x.columns.length > 0 && x.columns.length <= 6 && x.columns.every(c => text(c, 160)) && Array.isArray(x.rows) && x.rows.length <= 30 && x.rows.every(row => Array.isArray(row) && row.length === (x.columns as unknown[]).length && row.every(cell => text(cell, 500))))
    return { id: x.id, kind: 'comparison', title: x.title, columns: x.columns, rows: x.rows, provenance: x.provenance };
  return null;
}

export type Retention = 'off' | '1d' | '7d';
export const CANVAS_KEY = 'jarvis-intelligence-canvas-v1';
export const CANVAS_RETENTION_KEY = 'jarvis-intelligence-canvas-retention-v2';
type ReadStorage = Pick<Storage, 'getItem'>;
type WriteStorage = Pick<Storage, 'setItem' | 'removeItem'>;

export function readRetention(storage: ReadStorage): Retention {
  try {
    const value = storage.getItem(CANVAS_RETENTION_KEY);
    return value === '1d' || value === '7d' ? value : 'off';
  } catch { return 'off'; }
}

export function readCanvas(storage: ReadStorage, now = Date.now()): VisualEvent[] {
  try {
    if (readRetention(storage) === 'off') return [];
    const raw = storage.getItem(CANVAS_KEY);
    if (!raw || raw.length > 300000) return [];
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return [];
    const saved = parsed as { version?: unknown; expiresAt?: unknown; cards?: unknown };
    if (saved.version !== 2 || typeof saved.expiresAt !== 'number' || saved.expiresAt <= now || !Array.isArray(saved.cards)) return [];
    return saved.cards.slice(0, 40).map(validateVisualEvent).filter((e): e is VisualEvent => e !== null);
  } catch { return []; }
}

export function saveCanvas(storage: WriteStorage, cards: VisualEvent[], retention: Retention, now = Date.now()): void {
  if (retention === 'off') {
    storage.removeItem(CANVAS_KEY);
    storage.removeItem(CANVAS_RETENTION_KEY);
    return;
  }
  const period = retention === '1d' ? 86400000 : 604800000;
  storage.setItem(CANVAS_RETENTION_KEY, retention);
  storage.setItem(CANVAS_KEY, JSON.stringify({ version: 2, expiresAt: now + period, cards: cards.slice(0, 40) }));
}
