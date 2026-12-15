import { useEffect, useRef, useState } from 'react';
import { PUBLIC } from './mode';
import { touched } from './local';

export type Shape = {
  name?: string;
  type?: string;
  x0: string | number;
  x1: string | number;
  y0: number;
  y1: number;
  xref?: string;
  yref?: string;
  editable?: boolean;
  line?: { color?: string; width?: number; dash?: string };
  fillcolor?: string;
};
export type Drawing = {
  v: 1;
  coordinates: 'time-price';
  shapes: Shape[];
  anns: { name?: string; x: string | number; y: number; text: string; xref?: string; yref?: string }[];
  vwaps: number[];
};
type Snapshot = { version: number; drawing: Drawing | null; writable: boolean };
export const empty: Drawing = { v: 1, coordinates: 'time-price', shapes: [], anns: [], vwaps: [] };
export const sizes: Record<string, number> = {
  'tool-line': 1,
  'tool-chan': 3,
  'tool-reg': 3,
  'tool-hline': 1,
  'tool-vline': 1,
  'tool-cross': 2,
  'tool-ray': 1,
  'tool-ext': 1,
};
export function group(shapes: Shape[], i: number) {
  const name = shapes[i].name || 'tool-line';
  const count = sizes[name] || 1;
  let first = i;
  while (first > 0 && shapes[first - 1].name === name) first--;
  const index = i - ((i - first) % count);
  return { index, count, items: shapes.slice(index, index + count) };
}

// Only the last pending geometry is sent after a save. The version advances
// from that save's acknowledgement, never from a background refetch.
export function useDrawings(symbol: string, scope: string) {
  const url = '/api/v1/drawings?' + new URLSearchParams({ symbol, scope });
  const draftKey = 'terminal:draft:' + url;
  const [doc, setDoc] = useState(empty);
  const [status, setStatus] = useState('그림 조회 중');
  const [editable, setEditable] = useState(false);
  const [conflict, setConflict] = useState(false);
  const [revision, setRevision] = useState(0);
  const version = useRef(0),
    saving = useRef(false),
    pending = useRef<Drawing | null>(null);
  const undo = useRef<Drawing[]>([]),
    redo = useRef<Drawing[]>([]);
  const [hidden, setHidden] = useState(() => sessionStorage.getItem('terminal:hide:' + url) === '1');
  const deviceKey = `tndraw:${symbol}:${scope}`;
  useEffect(() => {
    const ctrl = new AbortController();
    async function load() {
      if (PUBLIC) {
        let stored: Drawing | null = null;
        try {
          stored = JSON.parse(localStorage.getItem(deviceKey) || 'null');
        } catch {}
        setDoc(
          stored?.v === 1 && Array.isArray(stored.shapes) && Array.isArray(stored.anns)
            ? { ...empty, shapes: stored.shapes, anns: stored.anns, vwaps: stored.vwaps ?? [] }
            : empty,
        );
        setEditable(true);
        setConflict(false);
        setStatus('이 기기에 저장');
        return;
      }
      try {
        const resp = await fetch(url, { signal: ctrl.signal });
        if (!resp.ok) throw Error();
        const data: Snapshot = await resp.json();
        if (ctrl.signal.aborted) return;
        version.current = data.version;
        const draft = sessionStorage.getItem(draftKey);
        const server = data.drawing ?? empty;
        if (draft) {
          setDoc(JSON.parse(draft));
          setConflict(true);
          setEditable(false);
          setStatus('미저장 그림 · 충돌 확인');
          return;
        }
        // Before server synchronization the legacy editor saved only in this
        // browser. A versioned empty server snapshot still wins over stale data.
        if (data.version === 0 && !data.drawing) {
          const local = localStorage.getItem(`tndraw:${symbol}:${scope}`);
          if (local) {
            const cached = JSON.parse(local);
            if (
              cached?.v === 1 &&
              cached.coordinates === 'time-price' &&
              Array.isArray(cached.shapes) &&
              Array.isArray(cached.anns)
            ) {
              setDoc({ ...empty, shapes: cached.shapes, anns: cached.anns, vwaps: cached.vwaps ?? [] });
              setStatus('이 기기 그림 · 기존 화면에서 공유');
              setEditable(false);
              return;
            }
          }
        }
        setDoc(server);
        setEditable(data.writable);
        setConflict(false);
        setStatus(data.writable ? '자동 저장' : '읽기 전용');
      } catch {
        if (!ctrl.signal.aborted) setStatus('그림 조회 실패 · 재시도');
      }
    }
    void load();
    return () => ctrl.abort();
  }, [url, revision, draftKey, symbol, scope, deviceKey]);
  useEffect(() => {
    if (!PUBLIC) return;
    // Sync or a restored backup replaced this device's drawings.
    const again = () => setRevision((n) => n + 1);
    window.addEventListener('sr:applied', again);
    return () => window.removeEventListener('sr:applied', again);
  }, []);

  async function save(next: Drawing) {
    if (PUBLIC) {
      try {
        if (next.shapes.length || next.anns.length || next.vwaps.length)
          localStorage.setItem(deviceKey, JSON.stringify(next));
        else localStorage.removeItem(deviceKey);
        touched(deviceKey);
        setStatus('이 기기에 저장됨');
      } catch {
        setStatus('브라우저 저장 공간 부족 · 이 탭에서만 유지');
      }
      return;
    }
    sessionStorage.setItem(draftKey, JSON.stringify(next));
    pending.current = next;
    if (saving.current) return;
    saving.current = true;
    setStatus('저장 중');
    try {
      while (pending.current) {
        const drawing: Drawing = pending.current;
        pending.current = null;
        const clear = !drawing.shapes.length && !drawing.anns.length && !drawing.vwaps.length;
        const r = await fetch(url, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ drawing, version: version.current, clear }),
          signal: AbortSignal.timeout(15000),
        });
        if (!r.ok) throw Error();
        const ack: Snapshot = await r.json();
        version.current = ack.version;
        if (!pending.current && sessionStorage.getItem(draftKey) === JSON.stringify(drawing))
          sessionStorage.removeItem(draftKey);
      }
      setStatus('저장됨');
    } catch {
      pending.current = null;
      setEditable(false);
      setConflict(true);
      setStatus('저장 실패 · 이 탭에 보관');
    } finally {
      saving.current = false;
    }
  }
  function commit(next: Drawing, step: 'edit' | 'undo' | 'redo' = 'edit') {
    if (!editable) return;
    if (
      !next.shapes.length &&
      !next.anns.length &&
      !next.vwaps.length &&
      !window.confirm('이 종목의 저장된 그림을 모두 지울까요?')
    )
      return;
    if (step === 'undo') {
      undo.current.pop();
      redo.current.push(doc);
    } else {
      if (step === 'edit') redo.current = [];
      else redo.current.pop();
      undo.current.push(doc);
      if (undo.current.length > 40) undo.current.shift();
    }
    setDoc(next);
    void save(next);
  }
  function reload() {
    if (conflict) {
      if (!window.confirm('이 탭에 보관한 변경을 버리고 서버 그림을 불러올까요?')) return;
      sessionStorage.removeItem(draftKey);
    }
    setEditable(false);
    undo.current = [];
    redo.current = [];
    setRevision((n) => n + 1);
  }
  async function resolve() {
    const resp = await fetch(url);
    if (!resp.ok) {
      setStatus('재조회 실패 · 로컬 보관');
      return;
    }
    const snapshot: Snapshot = await resp.json();
    if (!snapshot.writable) {
      setStatus('읽기 전용 · 로컬 보관');
      return;
    }
    if (
      !window.confirm(
        `서버의 버전 ${snapshot.version} 그림 ${snapshot.drawing?.shapes.length ?? 0}개를 이 탭의 그림으로 교체할까요?`,
      )
    )
      return;
    version.current = snapshot.version;
    setConflict(false);
    setEditable(true);
    void save(doc);
  }
  return {
    doc,
    commit,
    hidden,
    setHidden: (value: boolean) => {
      sessionStorage.setItem('terminal:hide:' + url, value ? '1' : '0');
      setHidden(value);
    },
    status,
    editable,
    conflict,
    reload,
    resolve,
    undo: undo.current.at(-1),
    redo: redo.current.at(-1),
  };
}
