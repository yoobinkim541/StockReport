'use client';
import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent, type PointerEvent } from 'react';
import { FileText, Focus, GripHorizontal, Maximize2, RefreshCw, Scan, Search, X, ZoomIn, ZoomOut } from 'lucide-react';
import { measured } from './series';
import { screenHref } from './mode';
import { clip, fit, layout, placeLabels, type Pt, type View } from './wikiGraph';

type Article = { id: string; title: string; summary: string; updated: string; body: string };

function Reader({ id, close }: { id: string; close: () => void }) {
  const [page, setPage] = useState<Article>();
  const [error, setError] = useState(false);
  const [wide, setWide] = useState(false);
  const ref = useRef<HTMLElement>(null);
  const move = useRef<
    | { x: number; y: number; left: number; top: number; width: number; height: number; resize: boolean }
    | undefined
  >(undefined);
  useEffect(() => {
    const panel = ref.current!;
    const saved = sessionStorage.getItem('terminal:reader');
    if (saved) {
      const { left, top, width, height } = JSON.parse(saved);
      panel.style.width = Math.min(width, innerWidth - 8) + 'px';
      panel.style.height = Math.min(height, innerHeight - 8) + 'px';
      panel.style.left = Math.max(4, Math.min(left, innerWidth - width - 4)) + 'px';
      panel.style.top = Math.max(4, Math.min(top, innerHeight - height - 4)) + 'px';
    }
    setPage(undefined);
    setError(false);
    const ctrl = new AbortController();
    fetch('/api/v1/wiki/' + encodeURIComponent(id), { signal: ctrl.signal })
      .then(async (r) => {
        if (!r.ok) throw Error();
        const article = await r.json();
        if (!ctrl.signal.aborted && article.id === id) setPage(article);
      })
      .catch(() => {
        if (!ctrl.signal.aborted) setError(true);
      });
    return () => ctrl.abort();
  }, [id]);
  function begin(e: PointerEvent, resize: boolean) {
    if (wide || !ref.current) return;
    const rect = ref.current.getBoundingClientRect();
    move.current = {
      x: e.clientX,
      y: e.clientY,
      left: rect.left,
      top: rect.top,
      width: rect.width,
      height: rect.height,
      resize,
    };
    e.currentTarget.setPointerCapture(e.pointerId);
  }
  return (
    <article
      className={'reader' + (wide ? ' wide' : '')}
      ref={ref}
      aria-label="위키 문서"
      onPointerMove={(e) => {
        const d = move.current,
          el = ref.current;
        if (!d || !el) return;
        const dx = e.clientX - d.x,
          dy = e.clientY - d.y;
        if (d.resize) {
          el.style.left = d.left + 'px';
          el.style.top = d.top + 'px';
          el.style.width = Math.min(innerWidth - d.left - 6, Math.max(290, d.width + dx)) + 'px';
          el.style.height = Math.min(innerHeight - d.top - 6, Math.max(200, d.height + dy)) + 'px';
        } else {
          el.style.left = Math.max(4, Math.min(innerWidth - d.width - 4, d.left + dx)) + 'px';
          el.style.top = Math.max(4, Math.min(innerHeight - d.height - 4, d.top + dy)) + 'px';
        }
      }}
      onPointerUp={() => {
        if (move.current && ref.current)
          sessionStorage.setItem('terminal:reader', JSON.stringify(ref.current.getBoundingClientRect()));
        move.current = undefined;
      }}
      onPointerCancel={() => {
        move.current = undefined;
      }}
    >
      <header>
        <div onPointerDown={(e) => begin(e, false)}>
          <GripHorizontal size={16} />
          문서 읽기
        </div>
        <button title="화면 맞춤" onClick={() => setWide(!wide)}>
          <Maximize2 size={16} />
        </button>
        <button title="문서 닫기" onClick={close}>
          <X size={17} />
        </button>
      </header>
      <section key={id}>
        {error ? (
          '문서를 불러오지 못했습니다.'
        ) : page?.id === id ? (
          <>
            <small>{page.updated?.slice(0, 10)}</small>
            <h1>{page.title}</h1>
            {page.summary && page.summary !== page.body && <p>{page.summary}</p>}
            <div>{page.body}</div>
          </>
        ) : (
          '문서를 불러오는 중'
        )}
      </section>
      {!wide && <div className="resizer" onPointerDown={(e) => begin(e, true)} />}
    </article>
  );
}


type GNode = {
  id: string;
  title: string;
  kind?: string | null;
  ticker?: string | null;
  degree: number;
  claims?: number;
  summary?: string;
};
type GEdge = {
  id: string;
  from: string;
  to: string;
  type: string;
  label: string;
  sym: boolean;
  state?: string | null;
  modality?: string | null;
  sources: number;
};
type Graph = {
  ready?: boolean;
  nodes: GNode[];
  edges: GEdge[];
  total: number;
  matches: string[];
  focus?: string | null;
  kindLabels?: Record<string, string>;
  stateLabels?: Record<string, string>;
  asOf?: string;
};
type Doc = { id: string; title: string };
type Relation = {
  id: string;
  other: { id: string; title: string; kind: string };
  dir: 'in' | 'out' | 'both';
  state?: string | null;
  modality?: string | null;
  sources: number;
  note: string;
  docs: Doc[];
};
type Detail = {
  id: string;
  title: string;
  kind: string;
  ticker?: string | null;
  aliases: string[];
  claims: number;
  pages: number;
  sources: number;
  publishers: number;
  firstSeen?: string | null;
  lastSeen?: string | null;
  groups: { type: string; label: string; items: Relation[] }[];
  docs: Doc[];
  coMentions: { id: string; title: string; kind: string; count: number }[];
};
type RawDocs = {
  nodes: { id: string; title: string; kind?: string; summary?: string; links: string[] }[];
  total: number;
  matches: string[];
};

const TYPE_COLORS: Record<string, string> = {
  company: '#38bdf8',
  asset: '#f59e0b',
  indicator: '#a78bfa',
  institution: '#34d399',
  person: '#f472b6',
  region: '#94a3b8',
  sector: '#fb923c',
  theme: '#facc15',
  event: '#f87171',
};
const PALETTE = Object.values(TYPE_COLORS);
const DIRECTION = { out: '→', in: '←', both: '↔' };
const FONT = 12;
const ARROWS: Record<string, [number, number]> = {
  ArrowRight: [1, 0],
  ArrowLeft: [-1, 0],
  ArrowDown: [0, 1],
  ArrowUp: [0, -1],
};

const radius = (n: GNode, on: boolean) => 6 + Math.min(10, Math.sqrt(n.degree) * 2.2) + (on ? 2 : 0);
const ago = (s?: string | null) => s?.slice(0, 10) || '';

// The docs mode returns page links; present them as the same graph shape as the ontology.
function fromDocs(raw: RawDocs): Graph {
  const ids = new Set(raw.nodes.map((n) => n.id));
  const seen = new Set<string>();
  const degree = new Map<string, number>();
  const edges: GEdge[] = [];
  for (const n of raw.nodes)
    for (const to of n.links) {
      const key = [n.id, to].sort().join('>');
      if (to === n.id || !ids.has(to) || seen.has(key)) continue;
      seen.add(key);
      degree.set(n.id, (degree.get(n.id) || 0) + 1);
      degree.set(to, (degree.get(to) || 0) + 1);
      edges.push({ id: key, from: n.id, to, type: 'link', label: '연결', sym: true, sources: 0 });
    }
  return {
    ready: true,
    nodes: raw.nodes.map((n) => ({ ...n, degree: degree.get(n.id) || 0 })),
    edges,
    total: raw.total,
    matches: raw.matches,
  };
}

const signature = (g: Graph) =>
  [g.asOf, g.nodes.length, g.edges.length, g.focus, g.matches.join(',')].join('|');

export default function Wiki({ symbol }: { symbol: string }) {
  const [mode, setMode] = useState<'ontology' | 'docs'>('ontology');
  const [text, setText] = useState('');
  const [query, setQuery] = useState('');
  const [focusId, setFocusId] = useState('');
  const [byTicker, setByTicker] = useState(true);
  const [graph, setGraph] = useState<Graph>();
  const [loading, setLoading] = useState(true);
  const [slow, setSlow] = useState(false);
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  const [selected, setSelected] = useState('');
  const [hover, setHover] = useState('');
  const [hoverEdge, setHoverEdge] = useState('');
  const [hidden, setHidden] = useState<Set<string>>(new Set());
  const [article, setArticle] = useState('');
  const [view, setView] = useState<View>({ x: 0, y: 0, k: 1 });
  const [size, setSize] = useState({ w: 0, h: 0 });
  const [detail, setDetail] = useState<Detail>();
  const [detailState, setDetailState] = useState<'idle' | 'loading' | 'error'>('idle');
  const [detailRetry, setDetailRetry] = useState(0);
  const stage = useRef<HTMLDivElement>(null);
  const svg = useRef<SVGSVGElement>(null);
  const cache = useRef(new Map<string, Graph>());
  const details = useRef(new Map<string, Detail>());
  const pointers = useRef(new Map<number, { x: number; y: number }>());
  const pinch = useRef(0);
  const moved = useRef(0);
  const raf = useRef(0);
  const viewRef = useRef(view);
  viewRef.current = view;
  const sizeRef = useRef(size);
  sizeRef.current = size;
  const selectedRef = useRef(selected);
  selectedRef.current = selected;
  const fitted = useRef<Graph>(undefined);

  // Network: stale-while-revalidate per request key; a slow or failed request never leaves a blank canvas.
  useEffect(() => {
    const params = new URLSearchParams({ mode, q: query });
    if (focusId) params.set('focus', focusId);
    else if (mode === 'ontology' && !query && byTicker && symbol) params.set('symbol', symbol);
    const key = params.toString();
    const ctrl = new AbortController();
    let timedOut = false;
    let timer = 0;
    const cached = cache.current.get(key);
    if (cached) setGraph(cached);
    setLoading(!cached);
    setSlow(false);
    async function load(silent: boolean) {
      if (document.hidden && silent) return;
      const slowTimer = window.setTimeout(() => setSlow(true), 4000);
      const deadline = window.setTimeout(() => {
        timedOut = true;
        ctrl.abort();
      }, 30000);
      try {
        const r = await fetch('/api/v1/wiki?' + key, { signal: ctrl.signal });
        if (!r.ok) throw Error();
        const raw = await r.json();
        const result: Graph = mode === 'docs' ? fromDocs(raw as RawDocs) : (raw as Graph);
        if (ctrl.signal.aborted) return;
        cache.current.set(key, result);
        setGraph((old) => (old && signature(old) === signature(result) ? old : result));
        if (!silent)
          setSelected((prev) =>
            result.focus ||
            (query ? result.matches[0] || '' : result.nodes.some((n) => n.id === prev) ? prev : ''),
          );
        setError('');
      } catch {
        if (!ctrl.signal.aborted || timedOut)
          setError(timedOut ? '서버 응답이 너무 늦습니다. 잠시 후 다시 시도해 주세요.' : '불러오지 못했습니다.');
      } finally {
        window.clearTimeout(slowTimer);
        window.clearTimeout(deadline);
        if (!ctrl.signal.aborted || timedOut) setLoading(false);
        setSlow(false);
      }
    }
    load(false).then(() => {
      if (!ctrl.signal.aborted) timer = window.setInterval(() => load(true), 300000);
    });
    return () => {
      ctrl.abort();
      window.clearInterval(timer);
    };
  }, [mode, query, focusId, byTicker, symbol, retry]);

  // Typed search: filter the loaded graph at once; ask the server only when nothing loaded matches.
  const needle = text.trim().toLowerCase();
  const nodes = graph?.nodes;
  const hit = useMemo(
    () => (nodes || []).filter((n) => n.title.toLowerCase().includes(needle) || (n.ticker || '').toLowerCase().includes(needle)),
    [nodes, needle],
  );
  useEffect(() => {
    const timer = window.setTimeout(() => {
      if (needle === query.toLowerCase()) return;
      if (needle && hit.length) return;
      setQuery(text.trim());
      if (needle) {
        setFocusId('');
        setByTicker(false);
      }
    }, 350);
    return () => window.clearTimeout(timer);
  }, [text, needle, hit.length, query]);

  useEffect(() => {
    const el = stage.current;
    if (!el) return;
    const ro = new ResizeObserver(([e]) =>
      setSize({ w: Math.round(e.contentRect.width), h: Math.round(e.contentRect.height) }),
    );
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  useEffect(() => () => cancelAnimationFrame(raf.current), []);

  const pos = useMemo(
    () => (graph ? layout(graph.nodes.map((n) => n.id), graph.edges, graph.focus || undefined) : new Map<string, Pt>()),
    [graph],
  );
  const ready = size.w > 0 && size.h > 0;
  useEffect(() => {
    if (!graph || !ready || fitted.current === graph) return;
    fitted.current = graph;
    setView(fit(pos.values(), sizeRef.current.w, sizeRef.current.h));
  }, [graph, pos, ready]);

  const kinds = useMemo(() => {
    const count = new Map<string, number>();
    for (const n of graph?.nodes || []) count.set(n.kind || '', (count.get(n.kind || '') || 0) + 1);
    return [...count].sort((a, b) => b[1] - a[1]);
  }, [graph]);
  const color = (kind?: string | null) =>
    TYPE_COLORS[kind || ''] || PALETTE[Math.max(0, kinds.findIndex(([k]) => k === (kind || ''))) % PALETTE.length];
  const kindName = (kind?: string | null) => graph?.kindLabels?.[kind || ''] || kind || '문서';

  const shown = useMemo(() => (graph?.nodes || []).filter((n) => !hidden.has(n.kind || '')), [graph, hidden]);
  const shownIds = useMemo(() => new Set(shown.map((n) => n.id)), [shown]);
  const edges = useMemo(
    () => (graph?.edges || []).filter((e) => shownIds.has(e.from) && shownIds.has(e.to)),
    [graph, shownIds],
  );
  const active = hover || selected;
  const near = useMemo(() => {
    const set = new Set<string>();
    if (!active) return set;
    set.add(active);
    for (const e of edges) {
      if (e.from === active) set.add(e.to);
      else if (e.to === active) set.add(e.from);
    }
    return set;
  }, [active, edges]);
  const labels = useMemo(
    () =>
      placeLabels(
        shown.flatMap((n) => {
          const p = pos.get(n.id);
          if (!p) return [];
          const on = n.id === selected;
          const priority = on ? 1e6 : n.id === active ? 9e5 : near.has(n.id) ? 5e5 + n.degree : n.degree + (n.claims || 0) / 100;
          return [{ id: n.id, x: p.x * view.k, y: p.y * view.k, r: radius(n, on), text: clip(n.title, 14), priority }];
        }),
        FONT,
        new Set([selected, active]),
      ),
    // Panning leaves relative positions unchanged, so only the zoom level matters.
    [shown, pos, view.k, selected, active, near],
  );

  const animate = useCallback((to: View) => {
    cancelAnimationFrame(raf.current);
    if (matchMedia('(prefers-reduced-motion: reduce)').matches) return setView(to);
    const from = viewRef.current;
    const t0 = performance.now();
    const step = (t: number) => {
      const p = Math.min(1, (t - t0) / 260);
      const e = 1 - (1 - p) ** 3;
      setView({ x: from.x + (to.x - from.x) * e, y: from.y + (to.y - from.y) * e, k: from.k + (to.k - from.k) * e });
      if (p < 1) raf.current = requestAnimationFrame(step);
    };
    raf.current = requestAnimationFrame(step);
  }, []);
  const centerOn = useCallback(
    (id: string) => {
      const p = pos.get(id);
      if (!p) return;
      const k = Math.min(2, Math.max(viewRef.current.k, 1.1));
      animate({ k, x: sizeRef.current.w / 2 - p.x * k, y: sizeRef.current.h / 2 - p.y * k });
    },
    [pos, animate],
  );
  const zoomAt = useCallback((cx: number, cy: number, factor: number) => {
    cancelAnimationFrame(raf.current);
    setView((v) => {
      const k = Math.min(5, Math.max(0.15, v.k * factor));
      const r = k / v.k;
      return { k, x: cx - (cx - v.x) * r, y: cy - (cy - v.y) * r };
    });
  }, []);
  useEffect(() => {
    const el = svg.current;
    if (!el) return;
    const wheel = (e: WheelEvent) => {
      e.preventDefault();
      const rect = el.getBoundingClientRect();
      zoomAt(e.clientX - rect.left, e.clientY - rect.top, Math.exp(-e.deltaY * 0.0015));
    };
    el.addEventListener('wheel', wheel, { passive: false });
    return () => el.removeEventListener('wheel', wheel);
  }, [zoomAt]);

  function pick(id: string, center = true) {
    const start = performance.now();
    setSelected(id);
    if (!pos.has(id)) {
      // Not in this neighbourhood: reload the graph around it.
      setFocusId(id);
      setText('');
      setQuery('');
    } else if (center) centerOn(id);
    if (mode === 'docs') setArticle(id);
    requestAnimationFrame(() => measured('wiki', start));
  }
  function refocus(id: string) {
    setFocusId(id);
    setSelected(id);
    setText('');
    setQuery('');
  }

  // Selected entity's relations, grouped by relation type.
  useEffect(() => {
    if (mode !== 'ontology' || !selected) {
      setDetail(undefined);
      setDetailState('idle');
      return;
    }
    const known = details.current.get(selected);
    if (known) {
      setDetail(known);
      setDetailState('idle');
      return;
    }
    setDetail(undefined);
    setDetailState('loading');
    const ctrl = new AbortController();
    fetch('/api/v1/wiki?' + new URLSearchParams({ mode: 'entity', id: selected }), { signal: ctrl.signal })
      .then(async (r) => {
        if (!r.ok) throw Error();
        const found: Detail = await r.json();
        details.current.set(selected, found);
        if (!ctrl.signal.aborted) {
          setDetail(found);
          setDetailState('idle');
        }
      })
      .catch(() => {
        if (!ctrl.signal.aborted) setDetailState('error');
      });
    return () => ctrl.abort();
  }, [mode, selected, detailRetry]);

  const point = (id: string) => {
    const p = pos.get(id)!;
    return { x: p.x * view.k + view.x, y: p.y * view.k + view.y };
  };
  const byId = new Map(shown.map((n) => [n.id, n]));
  const focused = graph?.nodes.find((n) => n.id === selected);
  const incident = edges.filter((e) => e.from === active || e.to === active);

  function move(dx: number, dy: number, from: string) {
    const origin = pos.get(from);
    if (!origin) return;
    let best = '';
    let bestD = Infinity;
    for (const n of shown) {
      const p = pos.get(n.id);
      if (!p || n.id === from) continue;
      const vx = p.x - origin.x;
      const vy = p.y - origin.y;
      const along = vx * dx + vy * dy;
      const across = Math.abs(vx * dy - vy * dx);
      const d = Math.hypot(vx, vy);
      if (along > 0 && across <= along * 1.2 && d < bestD) [best, bestD] = [n.id, d];
    }
    if (best) svg.current?.querySelector<SVGGElement>(`[data-id="${CSS.escape(best)}"]`)?.focus();
  }
  function reset(next: 'ontology' | 'docs') {
    setMode(next);
    setGraph(undefined);
    setSelected('');
    setText('');
    setQuery('');
    setFocusId('');
    setHidden(new Set());
    setLoading(true);
    setError('');
    fitted.current = undefined;
  }
  function chooseFirst() {
    const exact = hit.find((n) => n.title.toLowerCase() === needle || (n.ticker || '').toLowerCase() === needle);
    const found = exact || hit[0];
    setQuery(text.trim());
    if (needle) {
      setFocusId('');
      setByTicker(false);
    }
    if (found) pick(found.id);
  }

  const empty = graph && !graph.nodes.length;
  const list = [...(needle ? hit : graph?.nodes || [])];
  const rest = needle ? (graph?.nodes || []).filter((n) => !hit.includes(n)) : [];
  const row = (n: GNode) => (
    <button key={n.id} onClick={() => pick(n.id)} aria-pressed={selected === n.id}>
      <i className="wiki-dot" style={{ background: color(n.kind) }} />
      <span>
        {n.title}
        <small>
          {kindName(n.kind)}
          {n.ticker ? ` · ${n.ticker}` : ''} · 관계 {n.degree}
        </small>
      </span>
    </button>
  );

  return (
    <div className="wiki-app">
      <div className="wiki-controls">
        {(['ontology', 'docs'] as const).map((key) => (
          <button key={key} aria-pressed={mode === key} onClick={() => mode !== key && reset(key)}>
            {key === 'ontology' ? '온톨로지' : '문서'}
          </button>
        ))}
        <label className="wiki-search">
          <Search size={15} aria-hidden />
          <input
            type="search"
            aria-label="위키 검색"
            placeholder={mode === 'ontology' ? '개체·티커 검색 (Enter: 이동)' : '문서 검색'}
            value={text}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && chooseFirst()}
          />
        </label>
        {mode === 'ontology' && symbol && (
          <button
            onClick={() => {
              setText('');
              setQuery('');
              setFocusId('');
              setByTicker(true);
            }}
          >
            {symbol}
          </button>
        )}
        <button
          title="새로고침"
          onClick={() => {
            cache.current.clear();
            details.current.clear();
            setError('');
            setLoading(true);
            setRetry((n) => n + 1);
          }}
        >
          <RefreshCw size={15} className={loading ? 'wiki-spin' : undefined} />
        </button>
        <small role="status">
          {error && graph
            ? '갱신 실패 · 이전 내용을 유지합니다.'
            : loading
              ? slow
                ? '서버가 응답하는 중입니다…'
                : '지식을 연결하는 중…'
              : graph
                ? `${shown.length}개 표시 · 전체 ${graph.total.toLocaleString()}개${graph.asOf ? ` · 기준 ${ago(graph.asOf)}` : ''}`
                : ''}
        </small>
      </div>
      <aside className="wiki-list" aria-label="개체 목록">
        {needle && <h3>검색 결과 {hit.length}</h3>}
        {list.map(row)}
        {needle && !hit.length && <p>불러온 그래프에는 없습니다. Enter 로 전체에서 찾아보세요.</p>}
        {rest.length > 0 && <h3>연결된 개체</h3>}
        {rest.map(row)}
        {!graph && loading && Array.from({ length: 6 }, (_, i) => <div key={i} className="wiki-skeleton" />)}
      </aside>
      <section className="network">
        <div
          className="wiki-stage"
          ref={stage}
          tabIndex={0}
          role="group"
          aria-label="지식 그래프. 화살표 키로 개체를 옮기고 Enter 로 선택, + - 로 확대·축소, 0 으로 맞춤"
          onKeyDown={(e: KeyboardEvent) => {
            const t = e.target as Element;
            const id = t.getAttribute?.('data-id') || '';
            const dir = ARROWS[e.key];
            if (dir && id) move(dir[0], dir[1], id);
            else if (dir) animate({ ...viewRef.current, x: view.x - dir[0] * 80, y: view.y - dir[1] * 80 });
            else if (e.key === '+' || e.key === '=') zoomAt(size.w / 2, size.h / 2, 1.3);
            else if (e.key === '-') zoomAt(size.w / 2, size.h / 2, 1 / 1.3);
            else if (e.key === '0') animate(fit(pos.values(), size.w, size.h));
            else if (e.key === 'Escape') setSelected('');
            else if ((e.key === 'Enter' || e.key === ' ') && id) pick(id);
            else return;
            e.preventDefault();
          }}
        >
          {kinds.length > 0 && (
            <div className="wiki-legend" role="group" aria-label="개체 유형 (눌러서 숨기기)">
              {kinds.map(([kind, count]) => (
                <button key={kind} aria-pressed={!hidden.has(kind)} onClick={() => setHidden((h) => {
                  const next = new Set(h);
                  if (!next.delete(kind)) next.add(kind);
                  return next;
                })}>
                  <i className="wiki-dot" style={{ background: color(kind) }} />
                  {kindName(kind)} <small>{count}</small>
                </button>
              ))}
            </div>
          )}
          <div className="zoom">
            <button title="확대" onClick={() => zoomAt(size.w / 2, size.h / 2, 1.3)}>
              <ZoomIn size={17} />
            </button>
            <button title="축소" onClick={() => zoomAt(size.w / 2, size.h / 2, 1 / 1.3)}>
              <ZoomOut size={17} />
            </button>
            <button title="화면 맞춤" onClick={() => animate(fit(pos.values(), size.w, size.h))}>
              <Scan size={17} />
            </button>
          </div>
          <svg
            ref={svg}
            width="100%"
            height="100%"
            aria-label="지식 그래프"
            onPointerDown={(e) => {
              pointers.current.set(e.pointerId, { x: e.clientX, y: e.clientY });
              moved.current = 0;
              if (pointers.current.size === 2) {
                const [a, b] = [...pointers.current.values()];
                pinch.current = Math.hypot(a.x - b.x, a.y - b.y);
              }
              e.currentTarget.setPointerCapture(e.pointerId);
            }}
            onPointerUp={(e) => {
              pointers.current.delete(e.pointerId);
              pinch.current = 0;
            }}
            onPointerCancel={(e) => {
              pointers.current.delete(e.pointerId);
              pinch.current = 0;
            }}
            onPointerMove={(e) => {
              const last = pointers.current.get(e.pointerId);
              if (!last) return;
              cancelAnimationFrame(raf.current);
              const here = { x: e.clientX, y: e.clientY };
              pointers.current.set(e.pointerId, here);
              if (pointers.current.size === 2) {
                const [a, b] = [...pointers.current.values()];
                const d = Math.hypot(a.x - b.x, a.y - b.y);
                const rect = e.currentTarget.getBoundingClientRect();
                if (pinch.current) zoomAt((a.x + b.x) / 2 - rect.left, (a.y + b.y) / 2 - rect.top, d / pinch.current);
                pinch.current = d;
                moved.current = 9;
              } else {
                const dx = here.x - last.x;
                const dy = here.y - last.y;
                moved.current += Math.abs(dx) + Math.abs(dy);
                if (moved.current > 4) setView((v) => ({ ...v, x: v.x + dx, y: v.y + dy }));
              }
            }}
            onClick={() => {
              if (moved.current <= 4) setSelected('');
            }}
          >
            <defs>
              {[
                ['wk-arrow', 'var(--muted)'],
                ['wk-arrow-on', 'var(--accent)'],
              ].map(([id, fill]) => (
                <marker key={id} id={id} markerWidth="9" markerHeight="9" refX="8" refY="4.5" orient="auto" markerUnits="userSpaceOnUse">
                  <path d="M0,0.5 L9,4.5 L0,8.5z" fill={fill} />
                </marker>
              ))}
            </defs>
            {edges.map((e) => {
              const a = point(e.from);
              const b = point(e.to);
              const d = Math.hypot(b.x - a.x, b.y - a.y);
              if (d < 1) return null;
              const to = byId.get(e.to)!;
              const gap = radius(to, e.to === selected) + (e.sym ? 0 : 3);
              const end = { x: b.x - ((b.x - a.x) / d) * gap, y: b.y - ((b.y - a.y) / d) * gap };
              const on = !!active && (e.from === active || e.to === active);
              const dim = !!active && !on;
              const dash = e.state === 'contested' ? '5 3' : e.modality === 'view' ? '2 4' : undefined;
              return (
                <g key={e.id + e.from + e.to} opacity={dim ? 0.12 : 1}>
                  <line
                    x1={a.x}
                    y1={a.y}
                    x2={end.x}
                    y2={end.y}
                    stroke={e.state === 'contested' ? '#ef4444' : on ? 'var(--accent)' : 'var(--muted)'}
                    strokeOpacity={on ? 1 : 0.5}
                    strokeWidth={(on ? 1.4 : 1) + Math.min(3, e.sources) * 0.5}
                    strokeDasharray={dash}
                    markerEnd={e.sym ? undefined : `url(#${on ? 'wk-arrow-on' : 'wk-arrow'})`}
                  />
                  <line
                    x1={a.x}
                    y1={a.y}
                    x2={b.x}
                    y2={b.y}
                    stroke="transparent"
                    strokeWidth={12}
                    onPointerDown={(ev) => ev.stopPropagation()}
                    onPointerEnter={() => setHoverEdge(e.id)}
                    onPointerLeave={() => setHoverEdge('')}
                    onClick={(ev) => {
                      ev.stopPropagation();
                      setHoverEdge(hoverEdge === e.id ? '' : e.id);
                    }}
                  >
                    <title>{e.label}</title>
                  </line>
                </g>
              );
            })}
            {edges
              .filter((e) => e.id === hoverEdge || (incident.length <= 14 && incident.includes(e)))
              .map((e) => {
                const a = point(e.from);
                const b = point(e.to);
                return (
                  <text
                    key={'l' + e.id + e.from}
                    className="wiki-edge-label"
                    x={(a.x + b.x) / 2}
                    y={(a.y + b.y) / 2 - 4}
                    textAnchor="middle"
                    fontSize={FONT}
                  >
                    {e.label}
                    {e.modality === 'view' ? ' · 견해' : ''}
                    {e.state === 'contested' ? ' · 엇갈림' : ''}
                  </text>
                );
              })}
            {shown.map((n) => {
              const p = point(n.id);
              if (p.x < -60 || p.y < -60 || p.x > size.w + 60 || p.y > size.h + 60) return null;
              const on = n.id === selected;
              const r = radius(n, on);
              return (
                <g
                  key={n.id}
                  data-id={n.id}
                  transform={`translate(${p.x} ${p.y})`}
                  role="button"
                  tabIndex={0}
                  aria-label={`${n.title}, ${kindName(n.kind)}, 관계 ${n.degree}개`}
                  aria-pressed={on}
                  opacity={active && !near.has(n.id) ? 0.28 : 1}
                  onPointerDown={(e) => e.stopPropagation()}
                  onPointerEnter={(e) => e.pointerType === 'mouse' && setHover(n.id)}
                  onPointerLeave={() => setHover('')}
                  onFocus={() => setHover(n.id)}
                  onBlur={() => setHover('')}
                  onClick={(e) => {
                    e.stopPropagation();
                    pick(n.id, false);
                  }}
                >
                  <title>{n.title}</title>
                  {on && <circle r={r + 4} fill="none" stroke="var(--accent)" strokeWidth={2} />}
                  <circle r={r} fill={color(n.kind)} stroke="var(--bg)" strokeWidth={1.5} />
                  {labels.has(n.id) && (
                    <text className="wiki-label" y={r + 14} textAnchor="middle" fontSize={FONT}>
                      {clip(n.title, 14)}
                    </text>
                  )}
                </g>
              );
            })}
          </svg>
          {graph && mode === 'ontology' && !empty && (
            <small className="wiki-hint">선 굵기 = 출처 수 · 점선 = 견해·전망 / 빨강 = 엇갈림 · 화살표 = 방향</small>
          )}
          {!graph && !error && (
            <div className="wiki-state" role="status">
              <RefreshCw size={22} className="wiki-spin" />
              <b>지식을 연결하는 중</b>
              <span>{slow ? '서버가 지식 그래프를 계산하고 있습니다. 잠시만 기다려 주세요.' : '개체와 관계를 불러옵니다.'}</span>
            </div>
          )}
          {!graph && error && (
            <div className="wiki-state" role="alert">
              <b>{error}</b>
              <button
                onClick={() => {
                  setError('');
                  setLoading(true);
                  setRetry((n) => n + 1);
                }}
              >
                <RefreshCw size={15} /> 다시 시도
              </button>
            </div>
          )}
          {empty && (
            <div className="wiki-state" role="status">
              <b>{graph.ready === false ? '아직 온톨로지가 만들어지지 않았습니다' : query ? `‘${query}’와 일치하는 개체가 없습니다` : '표시할 항목이 없습니다'}</b>
              {query && (
                <button
                  onClick={() => {
                    setText('');
                    setQuery('');
                    setByTicker(false);
                  }}
                >
                  전체 보기
                </button>
              )}
            </div>
          )}
        </div>
        {focused && (
          <aside className="wiki-detail" aria-label="선택한 항목">
            <header>
              <i className="wiki-dot" style={{ background: color(focused.kind) }} />
              <div>
                <strong>{focused.title}</strong>
                <small>
                  {kindName(focused.kind)}
                  {focused.ticker ? ` · ${focused.ticker}` : ''}
                </small>
              </div>
              <button title="닫기" onClick={() => setSelected('')}>
                <X size={16} />
              </button>
            </header>
            <div className="wiki-detail-body">
              <div className="wiki-actions">
                {focused.ticker && <a href={screenHref('ticker', { symbol: focused.ticker })}>종목 분석</a>}
                {mode === 'ontology' && graph?.focus !== focused.id && (
                  <button onClick={() => refocus(focused.id)}>
                    <Focus size={14} /> 이 개체 중심으로 보기
                  </button>
                )}
                {mode === 'docs' && <button onClick={() => setArticle(focused.id)}>문서 읽기</button>}
              </div>
              {mode === 'docs' && focused.summary && <p>{focused.summary}</p>}
              {mode === 'docs' && (
                <section>
                  <h4>연결된 문서</h4>
                  <ul>
                    {edges
                      .filter((e) => e.from === focused.id || e.to === focused.id)
                      .map((e) => byId.get(e.from === focused.id ? e.to : e.from)!)
                      .map((n) => (
                        <li key={n.id}>
                          <button onClick={() => pick(n.id)}>{n.title}</button>
                        </li>
                      ))}
                  </ul>
                </section>
              )}
              {mode === 'ontology' && detailState === 'loading' && <p role="status">관계를 불러오는 중…</p>}
              {mode === 'ontology' && detailState === 'error' && (
                <p role="alert">
                  관계를 불러오지 못했습니다.{' '}
                  <button onClick={() => setDetailRetry((n) => n + 1)}>다시 시도</button>
                </p>
              )}
              {detail?.id === focused.id && (
                <>
                  <p className="wiki-facts">
                    근거 {detail.claims}건 · 문서 {detail.pages}개 · 출처 {detail.sources}개
                    {detail.publishers ? ` · 발행자 ${detail.publishers}곳` : ''}
                    {detail.lastSeen ? ` · 최근 ${ago(detail.lastSeen)}` : ''}
                  </p>
                  {detail.aliases.length > 0 && <p className="wiki-facts">별칭 {detail.aliases.join(', ')}</p>}
                  {detail.groups.map((g) => (
                    <section key={g.type}>
                      <h4>
                        {g.label} <small>{g.items.length}</small>
                      </h4>
                      <ul>
                        {g.items.map((r) => (
                          <li key={r.id}>
                            <button onClick={() => pick(r.other.id)}>
                              <span aria-label={r.dir === 'out' ? '이 개체에서' : r.dir === 'in' ? '이 개체로' : '서로'}>
                                {DIRECTION[r.dir]}
                              </span>
                              <i className="wiki-dot" style={{ background: color(r.other.kind) }} />
                              {r.other.title}
                            </button>
                            <small>
                              {[
                                graph?.stateLabels?.[r.state || ''],
                                r.modality === 'view' ? '견해·전망' : '',
                                r.sources ? `출처 ${r.sources}개` : '',
                              ]
                                .filter(Boolean)
                                .join(' · ')}
                            </small>
                            {r.note && <em>{r.note}</em>}
                            {r.docs.map((d) => (
                              <button key={d.id} className="wiki-doc" onClick={() => setArticle(d.id)}>
                                <FileText size={13} /> {d.title}
                              </button>
                            ))}
                          </li>
                        ))}
                      </ul>
                    </section>
                  ))}
                  {!detail.groups.length && <p>이 개체와 연결된 관계가 아직 없습니다.</p>}
                  {detail.coMentions.length > 0 && (
                    <section>
                      <h4>자주 함께 언급</h4>
                      <ul className="wiki-chips">
                        {detail.coMentions.map((c) => (
                          <li key={c.id}>
                            <button onClick={() => pick(c.id)}>
                              {c.title} <small>{c.count}</small>
                            </button>
                          </li>
                        ))}
                      </ul>
                    </section>
                  )}
                  {detail.docs.length > 0 && (
                    <section>
                      <h4>관련 문서</h4>
                      <ul>
                        {detail.docs.map((d) => (
                          <li key={d.id}>
                            <button className="wiki-doc" onClick={() => setArticle(d.id)}>
                              <FileText size={13} /> {d.title}
                            </button>
                          </li>
                        ))}
                      </ul>
                    </section>
                  )}
                </>
              )}
            </div>
          </aside>
        )}
      </section>
      {article && <Reader id={article} close={() => setArticle('')} />}
    </div>
  );
}
