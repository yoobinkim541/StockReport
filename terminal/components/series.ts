import { useSyncExternalStore } from 'react';
import { PUBLIC } from './mode';

export const intervals: Record<string, string> = {
  '5m': '5분',
  '1h': '1시간',
  '2h': '2시간',
  '4h': '4시간',
  '1d': '1일',
  '1wk': '주',
  '1mo': '월',
};
export type Bar = [number, number, number, number, number, number | null];
export type Series = {
  symbol: string;
  interval: string;
  currency: string;
  timezone: string;
  asOf: number;
  adjustment: string;
  freshness: string;
  revalidated?: boolean;
  // Restored from this device: shown at once, then brought up to date with `since`.
  device?: boolean;
  bars: Bar[];
  before: number | null;
  reset: boolean;
};
export type Snapshot = { series?: Series; error?: string; quote?: number; loading?: boolean };
let start = 0;
export function markStart() {
  start = performance.now();
}
export function measured(name: string, since: number) {
  const ms = performance.now() - since;
  performance.measure('terminal:' + name, { start: since, duration: ms });
  if (PUBLIC) return;
  fetch('/api/v1/metrics', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name, ms }),
  }).catch(() => {});
}
export function ready() {
  measured(start ? 'change' : 'ready', start);
  start = 0;
}

// Recent windows live on the device so a revisit draws immediately and asks only for new bars.
const CACHE = 'srbars:',
  CACHE_INDEX = 'srbars:index',
  CACHE_BARS = 1250,
  CACHE_SERIES = 24;
function restore(key: string): Series | undefined {
  try {
    const s: Series | null = JSON.parse(localStorage.getItem(CACHE + key) || 'null');
    return s?.bars?.length ? { ...s, device: true, revalidated: false } : undefined;
  } catch {
    return undefined;
  }
}
function remember(key: string, s: Series) {
  const cut = Math.max(0, s.bars.length - CACHE_BARS);
  const value = JSON.stringify({
    ...s,
    device: undefined,
    revalidated: undefined,
    bars: s.bars.slice(cut),
    before: cut ? s.bars[cut][0] : s.before,
  });
  try {
    let index: string[] = JSON.parse(localStorage.getItem(CACHE_INDEX) || '[]');
    index = [...index.filter((k) => k !== key), key];
    while (index.length > CACHE_SERIES) localStorage.removeItem(CACHE + index.shift());
    localStorage.setItem(CACHE_INDEX, JSON.stringify(index));
    localStorage.setItem(CACHE + key, value);
  } catch {
    // Full quota: the chart still works from the network.
  }
}

class ProviderDelay extends Error {}
// Each symbol/interval has one request queue even in a four-pane workspace.
class Feed {
  snapshot: Snapshot = {};
  listeners = new Set<() => void>();
  generation = 0;
  controller?: AbortController;
  timer?: number;
  paging = false;
  constructor(
    readonly key: string,
    readonly intraday: boolean,
  ) {
    const seed = restore(key);
    if (seed) this.snapshot = { series: seed };
  }
  read = () => this.snapshot;
  publish(change: Snapshot) {
    this.snapshot = { ...this.snapshot, ...change };
    this.listeners.forEach((fn) => fn());
  }
  subscribe = (notify: () => void) => {
    this.listeners.add(notify);
    if (this.listeners.size === 1) {
      document.addEventListener('visibilitychange', this.resume);
      window.addEventListener('online', this.resume);
      this.resume();
    }
    return () => {
      this.listeners.delete(notify);
      if (!this.listeners.size) {
        this.cancel();
        document.removeEventListener('visibilitychange', this.resume);
        window.removeEventListener('online', this.resume);
      }
    };
  };
  cancel() {
    this.generation++;
    this.controller?.abort();
    clearTimeout(this.timer);
    this.paging = false;
  }
  resume = () => {
    this.cancel();
    if (document.hidden || !this.listeners.size) return;
    this.controller = new AbortController();
    void this.refresh(this.generation);
  };
  async request(suffix: string): Promise<Series> {
    const r = await fetch('/api/v1/bars?' + this.key + suffix, {
      signal: AbortSignal.any([this.controller!.signal, AbortSignal.timeout(18000)]),
    });
    if (r.status === 503) throw new ProviderDelay('시세 공급자 지연');
    if (!r.ok)
      throw Error(
        r.status === 429
          ? '요청이 많습니다 · 잠시 후 자동 재시도'
          : r.status === 401
          ? '세션 만료 · 새로고침 후 로그인하세요.'
          : r.status === 404
            ? '이 주기의 봉 데이터가 없습니다.'
            : '시세를 가져올 수 없습니다.',
      );
    return r.json();
  }
  async refresh(generation: number) {
    const old = this.snapshot.series;
    if (!old) this.publish({ loading: true });
    try {
      // Cold intraday history may require stitching 90–180 local session files.
      // Try the bounded provider window before opening that archive.
      let fresh = !!old || this.intraday;
      let next: Series;
      const since = old ? `&since=${old.asOf}&basis=${encodeURIComponent(old.adjustment)}` : '';
      try {
        next = await this.request(fresh ? '&refresh=1' + since : '');
      } catch (e) {
        const cold = !old || old.device;
        if (!cold || !fresh || generation !== this.generation || !(e instanceof ProviderDelay)) throw e;
        fresh = false;
        next = await this.request(since);
      }
      next.revalidated = fresh;
      if (generation !== this.generation) return;
      const current = this.snapshot.series;
      if (current && !next.reset) {
        const last = current.bars[current.bars.length - 1];
        next.before = current.before;
        next.bars =
          next.bars.length === 1 && last.every((v, i) => v === next.bars[0][i])
            ? current.bars
            : current.bars.slice(0, -1).concat(next.bars);
      }
      this.publish({ series: next, loading: false, error: undefined });
      remember(this.key, next);
    } catch (e) {
      if (generation === this.generation)
        this.publish({ loading: false, error: e instanceof Error ? e.message : '시세 오류' });
    }
    if (generation === this.generation)
      this.timer = window.setTimeout(
        () => this.refresh(generation),
        old || this.snapshot.series?.revalidated ? 15000 : 1000,
      );
  }
  older = async () => {
    const cursor = this.snapshot.series?.before;
    if (!cursor || this.paging || !this.listeners.size || document.hidden) return;
    const gen = this.generation;
    this.paging = true;
    try {
      const refreshed = this.snapshot.series?.revalidated;
      const page = await this.request('&before=' + cursor + (refreshed ? '&refresh=1' : ''));
      const latest = this.snapshot.series;
      if (this.generation === gen && latest?.before === cursor && latest.revalidated === refreshed)
        this.publish({ series: { ...latest, before: page.before, bars: page.bars.concat(latest.bars) } });
    } catch {
      if (gen === this.generation) this.publish({ error: '과거 봉 조회 실패' });
    } finally {
      if (gen === this.generation) this.paging = false;
    }
  };
}
const feeds = new Map<string, Feed>();
export function useSeries(symbol: string, interval: string) {
  const key = new URLSearchParams({ symbol, interval }).toString();
  let feed = feeds.get(key);
  if (!feed) {
    if (feeds.size >= 12)
      for (const [id, f] of feeds)
        if (!f.listeners.size) {
          feeds.delete(id);
          break;
        }
    feed = new Feed(key, ['5m', '1h', '2h', '4h'].includes(interval));
    feeds.set(key, feed);
  }
  return {
    ...useSyncExternalStore(feed.subscribe, feed.read, feed.read),
    older: feed.older,
    retry: feed.resume,
  };
}
