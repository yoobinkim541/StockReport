import { useSyncExternalStore } from 'react';

// The public app keeps every visitor's data in this browser only. No account, no server copy.
export type Watch = { symbol: string; folder: string; added: string };
export type Holding = { symbol: string; shares: number; avg: number };
export type Book = { v: 1; watchlist: Watch[]; holdings: Holding[] };
export type Quote = {
  symbol: string;
  name: string;
  price: number | null;
  change: number | null;
  currency: string;
  asOf: string;
};

const KEY = 'stockreport:book:v1';
// Drawings use the chart's existing per-symbol keys so backups and sync carry them too.
const BACKUP_PREFIXES = ['stockreport:', 'tndraw:'];
const DIRTY = 'srsync:dirty';
export const isPersonal = (key: string) => BACKUP_PREFIXES.some((p) => key.startsWith(p));

/** Personal keys changed since the last sync; '*' means every local key. */
export function dirtyKeys(): string[] {
  try {
    const keys = JSON.parse(localStorage.getItem(DIRTY) || '[]');
    return Array.isArray(keys) ? keys : [];
  } catch {
    return [];
  }
}
export function clearDirty(done: string[]) {
  const left = dirtyKeys().filter((k) => !done.includes(k));
  if (left.length) localStorage.setItem(DIRTY, JSON.stringify(left));
  else localStorage.removeItem(DIRTY);
}
/** Records a personal change so sync can upload it. */
export function touched(key: string) {
  try {
    const keys = dirtyKeys();
    if (!keys.includes(key) && !keys.includes('*')) localStorage.setItem(DIRTY, JSON.stringify([...keys, key]));
  } catch {}
  window.dispatchEvent(new Event('sr:dirty'));
}
export function personalData() {
  const data: Record<string, string> = {};
  for (let i = 0; i < localStorage.length; i++) {
    const key = localStorage.key(i)!;
    if (isPersonal(key)) data[key] = localStorage.getItem(key)!;
  }
  return data;
}
/** Makes `data` this device's personal data and tells open screens to reload. */
export function replacePersonal(data: Record<string, string>) {
  for (let i = localStorage.length - 1; i >= 0; i--) {
    const key = localStorage.key(i)!;
    if (isPersonal(key) && !(key in data)) localStorage.removeItem(key);
  }
  for (const [key, value] of Object.entries(data)) if (isPersonal(key)) localStorage.setItem(key, value);
  cache = undefined;
  notify();
  window.dispatchEvent(new Event('sr:applied'));
}
/** Removes everything this app stored on this device, including the sync link and chart cache. */
export function wipeDevice() {
  for (let i = localStorage.length - 1; i >= 0; i--) {
    const key = localStorage.key(i)!;
    if (isPersonal(key) || key.startsWith('srsync:') || key.startsWith('srbars:')) localStorage.removeItem(key);
  }
  sessionStorage.clear();
  cache = undefined;
  notify();
  window.dispatchEvent(new Event('sr:applied'));
}
const blank: Book = { v: 1, watchlist: [], holdings: [] };
const SYMBOL = /^[A-Z0-9][A-Z0-9.^=-]{0,19}$/;
export const isSymbol = (s: string) => SYMBOL.test(s);
export const isKorean = (s: string) => /\.(KS|KQ)$/.test(s);

function clean(raw: unknown): Book {
  const book = raw as Partial<Book> | null;
  if (!book || book.v !== 1) return blank;
  const watchlist = (Array.isArray(book.watchlist) ? book.watchlist : [])
    .filter((w) => w && typeof w.symbol === 'string' && isSymbol(w.symbol))
    .map((w) => ({
      symbol: w.symbol,
      folder: String(w.folder || '기본').slice(0, 40),
      added: String(w.added || '').slice(0, 10),
    }))
    .slice(0, 200);
  const holdings = (Array.isArray(book.holdings) ? book.holdings : [])
    .filter(
      (h) =>
        h &&
        typeof h.symbol === 'string' &&
        isSymbol(h.symbol) &&
        Number.isFinite(h.shares) &&
        h.shares > 0 &&
        Number.isFinite(h.avg) &&
        h.avg >= 0,
    )
    .map((h) => ({ symbol: h.symbol, shares: h.shares, avg: h.avg }))
    .slice(0, 200);
  return { v: 1, watchlist, holdings };
}

let cache: Book | undefined;
const listeners = new Set<() => void>();
function read(): Book {
  if (!cache) {
    try {
      cache = clean(JSON.parse(localStorage.getItem(KEY) || 'null'));
    } catch {
      cache = blank;
    }
  }
  return cache;
}
function notify() {
  listeners.forEach((fn) => fn());
}
function onStorage(e: StorageEvent) {
  if (e.key === null || e.key === KEY) {
    cache = undefined;
    notify();
  }
}
function subscribe(fn: () => void) {
  if (!listeners.size) window.addEventListener('storage', onStorage);
  listeners.add(fn);
  return () => {
    listeners.delete(fn);
    if (!listeners.size) window.removeEventListener('storage', onStorage);
  };
}
export function useBook() {
  return useSyncExternalStore(subscribe, read, () => blank);
}
/** Throws when the browser refuses to store (private mode or a full quota). */
export function updateBook(change: (book: Book) => Book) {
  const next = clean(change(read()));
  localStorage.setItem(KEY, JSON.stringify(next));
  cache = next;
  notify();
  touched(KEY);
}
export function addWatch(symbol: string, folder: string) {
  updateBook((b) => ({
    ...b,
    watchlist: [
      ...b.watchlist.filter((w) => w.symbol !== symbol),
      { symbol, folder: folder.trim() || '기본', added: new Date().toISOString().slice(0, 10) },
    ],
  }));
}
export function removeWatch(symbol: string) {
  updateBook((b) => ({ ...b, watchlist: b.watchlist.filter((w) => w.symbol !== symbol) }));
}
export function setHolding(holding: Holding) {
  updateBook((b) => ({
    ...b,
    holdings: [...b.holdings.filter((h) => h.symbol !== holding.symbol), holding],
  }));
}
export function removeHolding(symbol: string) {
  updateBook((b) => ({ ...b, holdings: b.holdings.filter((h) => h.symbol !== symbol) }));
}

export function exportBackup() {
  return JSON.stringify({ app: 'stock-report', exported: new Date().toISOString(), data: personalData() });
}
/** Replaces this device's data with a backup file. Returns the number of restored entries. */
export function importBackup(text: string) {
  const parsed = JSON.parse(text);
  const data = parsed?.app === 'stock-report' ? parsed.data : null;
  if (!data || typeof data !== 'object') throw Error('Stock Report 백업 파일이 아닙니다.');
  const entries = Object.entries(data).filter(
    ([key, value]) => isPersonal(key) && typeof value === 'string',
  ) as [string, string][];
  for (const [, value] of entries) JSON.parse(value);
  replacePersonal(Object.fromEntries(entries));
  touched('*');
  return entries.length;
}
