declare global {
  interface Window {
    __JARVIS_SESSION__?: string;
  }
}

export function sessionKey(): string {
  return window.__JARVIS_SESSION__ || '';
}

export async function api<T = any>(path: string, body?: Record<string, unknown>): Promise<T> {
  const headers: Record<string, string> = { 'X-Jarvis-Key': sessionKey() };
  const init: RequestInit = { method: body ? 'POST' : 'GET', headers };
  if (body) {
    headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(body);
  }
  const res = await fetch(path, init);
  const data = await res.json().catch(() => ({ error: `HTTP ${res.status}` }));
  if (data.error === 'forbidden') {
    throw new Error('This page is not signed in. Open Jarvis again from its shortcut, or run "python -m jarvis open" in a terminal.');
  }
  if (!res.ok) {
    throw new Error(data.error || `HTTP ${res.status}`);
  }
  return data as T;
}

export function subscribeEvents(onEvent: (ev: { kind: string; data: any }) => void): () => void {
  const key = sessionKey();
  if (!key) return () => {};
  const es = new EventSource(`/api/events?key=${encodeURIComponent(key)}`);
  es.onmessage = (msg) => {
    try {
      const parsed = JSON.parse(msg.data);
      if (parsed && parsed.kind) onEvent(parsed);
    } catch {
      // ignore keep-alive or malformed lines
    }
  };
  return () => es.close();
}

// Fail closed even when a transport or test double ignores AbortController.
export async function cameraAuthorized(timeoutMs = 3000): Promise<boolean> {
  const key = sessionKey();
  if (!key) throw new Error('Camera authorization unavailable');
  const controller = new AbortController();
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    const operation = fetch('/api/state', {
      headers: { 'X-Jarvis-Key': key }, signal: controller.signal, cache: 'no-store',
    }).then(async response => {
      if (!response.ok) throw new Error('Camera authorization unavailable');
      const state: unknown = await response.json();
      if (!state || typeof state !== 'object' || typeof (state as Record<string, unknown>).lockdown !== 'boolean')
        throw new Error('Invalid camera authorization response');
      return !(state as { lockdown: boolean }).lockdown;
    });
    return await Promise.race([operation, new Promise<never>((_, reject) => {
      timer = setTimeout(() => {
        controller.abort();
        reject(new Error('Camera authorization timed out'));
      }, timeoutMs);
    })]);
  } finally {
    if (timer) clearTimeout(timer);
  }
}
