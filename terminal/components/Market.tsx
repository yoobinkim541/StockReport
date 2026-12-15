'use client';
import { useCallback, useEffect, useMemo, useRef, useState, type PointerEvent } from 'react';
import { RefreshCw } from 'lucide-react';
import { screenHref } from './mode';

type FearGreed = { score: number; rating: string; prevWeek: number | null; prevMonth: number | null };
type Index = {
  symbol: string;
  name: string;
  price: number | null;
  pct: number | null;
  rsiDaily: number | null;
  rsiWeekly: number | null;
};
type Macro = {
  symbol: string;
  label: string;
  unit: string;
  price: number;
  chg: number;
  pct: number;
  spark: number[];
};
type Fact = { label: string; value: string; note?: string };
type Overview = {
  asOf: string;
  fearGreed: FearGreed | null;
  indices: Index[];
  macro: Macro[];
  valuation: Fact[];
};

type Row = { symbol: string; name: string; sector: string; sub: string | null; cap: number; pct: number };
type MapData = {
  kind: string;
  title: string;
  asOf: string | null;
  freshness: 'fresh' | 'stale' | 'unavailable';
  rows: Row[];
};

type Load<T> = { data?: T; error: boolean; loading: boolean; reload: () => void };

function useJson<T>(url: string): Load<T> {
  const [state, setState] = useState<{ url: string; data?: T; error: boolean }>({ url: '', error: false });
  const [tick, setTick] = useState(0);
  useEffect(() => {
    const ctrl = new AbortController();
    fetch(url, { signal: ctrl.signal })
      .then(async (r) => {
        if (!r.ok) throw Error();
        const data = (await r.json()) as T;
        if (!ctrl.signal.aborted) setState({ url, data, error: false });
      })
      .catch(() => {
        if (!ctrl.signal.aborted) setState({ url, error: true });
      });
    return () => ctrl.abort();
  }, [url, tick]);
  const current = state.url === url;
  const reload = useCallback(() => {
    setState({ url: '', error: false });
    setTick((n) => n + 1);
  }, []);
  return { data: current ? state.data : undefined, error: current && state.error, loading: !current, reload };
}

const KST = new Intl.DateTimeFormat('ko-KR', {
  timeZone: 'Asia/Seoul',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  hour12: false,
});
function stamp(iso: string | null | undefined) {
  if (!iso) return '';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? '' : KST.format(d) + ' KST';
}

function num(v: number, digits?: number) {
  const d = digits ?? (Math.abs(v) >= 1000 ? 0 : 2);
  return v.toLocaleString('ko-KR', { minimumFractionDigits: d, maximumFractionDigits: d });
}
function signed(v: number, digits = 2) {
  return (v > 0 ? '+' : '') + v.toLocaleString('ko-KR', { minimumFractionDigits: digits, maximumFractionDigits: digits });
}
const tone = (v: number | null | undefined) => (v == null || v === 0 ? '' : v > 0 ? 'up' : 'down');

function Failure({ retry, what }: { retry: () => void; what: string }) {
  return (
    <div className="mk-error" role="alert">
      <p>{what}을(를) 불러오지 못했습니다.</p>
      <button type="button" onClick={retry}>
        <RefreshCw size={14} /> 다시 시도
      </button>
    </div>
  );
}

// ---- 공포·탐욕 게이지 ----
const ZONES = [
  { to: 25, label: '극단적 공포', cls: 'z1' },
  { to: 45, label: '공포', cls: 'z2' },
  { to: 55, label: '중립', cls: 'z3' },
  { to: 75, label: '탐욕', cls: 'z4' },
  { to: 100, label: '극단적 탐욕', cls: 'z5' },
];
const zoneOf = (v: number) => ZONES.find((z) => v <= z.to) ?? ZONES[ZONES.length - 1];
const CX = 110;
const CY = 100;
const R = 82;
function polar(v: number, r: number) {
  const a = Math.PI * (1 - Math.min(100, Math.max(0, v)) / 100);
  return [CX + r * Math.cos(a), CY - r * Math.sin(a)] as const;
}
function arc(from: number, to: number, r: number) {
  const [x1, y1] = polar(from, r);
  const [x2, y2] = polar(to, r);
  return `M${x1.toFixed(2)} ${y1.toFixed(2)}A${r} ${r} 0 0 1 ${x2.toFixed(2)} ${y2.toFixed(2)}`;
}

function Gauge({ data }: { data: FearGreed }) {
  const score = Math.min(100, Math.max(0, data.score));
  const zone = zoneOf(score);
  const [nx, ny] = polar(score, R - 14);
  const marks = [
    { v: data.prevWeek, label: '1주 전' },
    { v: data.prevMonth, label: '1달 전' },
  ].filter((m): m is { v: number; label: string } => m.v != null);
  return (
    <section className="mk-card mk-gauge" aria-label="공포·탐욕 지수">
      <h3>공포 · 탐욕 지수</h3>
      <svg viewBox="0 0 220 120" role="img" aria-label={`공포·탐욕 지수 ${Math.round(score)} ${zone.label}`}>
        {(() => {
          let from = 0;
          return ZONES.map((z) => {
            const d = arc(from, z.to, R);
            from = z.to;
            return <path key={z.cls} d={d} className={`mk-zone ${z.cls}`} />;
          });
        })()}
        {marks.map((m) => {
          const [x, y] = polar(m.v, R);
          return (
            <circle key={m.label} cx={x} cy={y} r={4.5} className="mk-mark">
              <title>{`${m.label} ${Math.round(m.v)}`}</title>
            </circle>
          );
        })}
        <line x1={CX} y1={CY} x2={nx} y2={ny} className="mk-needle" />
        <circle cx={CX} cy={CY} r={5} className="mk-hub" />
        <text x={CX - R} y={CY + 14} className="mk-tick" textAnchor="middle">
          0
        </text>
        <text x={CX + R} y={CY + 14} className="mk-tick" textAnchor="middle">
          100
        </text>
      </svg>
      <div className="mk-score">
        <b className={`mk-zone-text ${zone.cls}`}>{Math.round(score)}</b>
        <span>{zone.label}</span>
      </div>
      {marks.length > 0 && (
        <dl className="mk-prev">
          {marks.map((m) => (
            <div key={m.label}>
              <dt>{m.label}</dt>
              <dd className={zoneOf(m.v).cls + ' mk-zone-text'}>
                {Math.round(m.v)} · {zoneOf(m.v).label}
              </dd>
            </div>
          ))}
        </dl>
      )}
      <ul className="mk-legend" aria-hidden="true">
        {ZONES.map((z) => (
          <li key={z.cls}>
            <i className={`mk-zone ${z.cls}`} />
            {z.label}
          </li>
        ))}
      </ul>
    </section>
  );
}

function IndexCard({ item }: { item: Index }) {
  const rsi = [
    { label: '일봉 RSI', v: item.rsiDaily },
    { label: '주봉 RSI', v: item.rsiWeekly },
  ].filter((r): r is { label: string; v: number } => r.v != null);
  return (
    <section className="mk-card mk-index">
      <h3>{item.name}</h3>
      <div className="mk-price">{item.price == null ? '—' : num(item.price)}</div>
      {item.pct != null && <div className={`mk-pct ${tone(item.pct)}`}>{signed(item.pct)}%</div>}
      {rsi.length > 0 && (
        <dl className="mk-rsi">
          {rsi.map((r) => (
            <div key={r.label}>
              <dt>{r.label}</dt>
              <dd className={r.v >= 70 ? 'up' : r.v <= 30 ? 'down' : ''}>
                {r.v.toFixed(1)}
                {r.v >= 70 ? ' 과매수' : r.v <= 30 ? ' 과매도' : ''}
              </dd>
            </div>
          ))}
        </dl>
      )}
    </section>
  );
}

function Spark({ values, up }: { values: number[]; up: boolean | null }) {
  const pts = useMemo(() => {
    const v = values.filter((n) => Number.isFinite(n));
    if (v.length < 2) return '';
    const lo = Math.min(...v);
    const span = Math.max(...v) - lo || 1;
    return v.map((n, i) => `${((i / (v.length - 1)) * 100).toFixed(1)},${(26 - ((n - lo) / span) * 24).toFixed(1)}`).join(' ');
  }, [values]);
  if (!pts) return <div className="mk-spark" />;
  return (
    <svg className={`mk-spark ${up == null ? '' : up ? 'up' : 'down'}`} viewBox="0 0 100 28" preserveAspectRatio="none" aria-hidden="true">
      <polyline points={pts} vectorEffect="non-scaling-stroke" />
    </svg>
  );
}

function MacroCard({ item }: { item: Macro }) {
  const money = item.unit === '$' || item.unit === '₩';
  const t = tone(item.pct);
  return (
    <a className="mk-card mk-macro" href={screenHref('ticker', { symbol: item.symbol })}>
      <h3>{item.label}</h3>
      <div className="mk-price">
        {money && item.unit}
        {num(item.price)}
        {!money && item.unit && <small>{item.unit}</small>}
      </div>
      <div className={`mk-pct ${t}`}>
        {signed(item.chg)} ({signed(item.pct)}%)
      </div>
      <Spark values={item.spark ?? []} up={t ? t === 'up' : null} />
    </a>
  );
}

function BoardSkeleton() {
  return (
    <div className="mk-skeleton" aria-busy="true" aria-label="시장 현황 불러오는 중">
      <div className="mk-grid mk-top">
        <div className="mk-card mk-gauge mk-sk" style={{ height: 250 }} />
        <div className="mk-card mk-sk" style={{ height: 250 }} />
        <div className="mk-card mk-sk" style={{ height: 250 }} />
      </div>
      <div className="mk-grid mk-macros">
        {Array.from({ length: 8 }, (_, i) => (
          <div key={i} className="mk-card mk-sk" style={{ height: 118 }} />
        ))}
      </div>
    </div>
  );
}

export default function MarketBoard() {
  const { data, error, loading, reload } = useJson<Overview>('/api/v1/market/overview');
  const when = stamp(data?.asOf);
  return (
    <div className="mk-board">
      <header className="mk-head">
        <h2>시장 현황</h2>
        {when && <span className="mk-asof">{when} 기준</span>}
        <button type="button" onClick={reload} disabled={loading} aria-label="새로고침" title="새로고침">
          <RefreshCw size={14} />
        </button>
      </header>
      {loading && <BoardSkeleton />}
      {error && <Failure retry={reload} what="시장 현황" />}
      {data && (
        <>
          {(data.fearGreed || data.indices.length > 0) && (
            <div className={`mk-grid mk-top${data.fearGreed ? '' : ' mk-solo'}`}>
              {data.fearGreed && <Gauge data={data.fearGreed} />}
              {data.indices.length > 0 && (
                <div className="mk-indices">
                  {data.indices.map((i) => (
                    <IndexCard key={i.symbol} item={i} />
                  ))}
                </div>
              )}
            </div>
          )}
          {data.macro.length > 0 && (
            <>
              <h3 className="mk-sub">매크로 자산</h3>
              <div className="mk-grid mk-macros">
                {data.macro.map((m) => (
                  <MacroCard key={m.symbol} item={m} />
                ))}
              </div>
            </>
          )}
          {data.valuation.length > 0 && (
            <>
              <h3 className="mk-sub">S&amp;P 500 밸류에이션</h3>
              <dl className="mk-card mk-facts">
                {data.valuation.map((f) => (
                  <div key={f.label}>
                    <dt>{f.label}</dt>
                    <dd>
                      {f.value}
                      {f.note && <small>{f.note}</small>}
                    </dd>
                  </div>
                ))}
              </dl>
            </>
          )}
        </>
      )}
    </div>
  );
}

// ---- 시장 맵 (squarified treemap) ----
const KINDS = [
  { kind: 'sp500', label: 'S&P 500' },
  { kind: 'nasdaq100', label: '나스닥 100' },
  { kind: 'kospi200', label: '코스피 200' },
  { kind: 'russell2000', label: '러셀 2000' },
];

type Box = { x: number; y: number; w: number; h: number };
type Node = { name: string; value: number; kids?: Node[]; row?: Row };

// vals: 내림차순. 면적은 합이 w*h 가 되도록 정규화한 뒤 줄 단위로 배치한다.
function squarify(vals: number[], x: number, y: number, w: number, h: number): Box[] {
  const n = vals.length;
  const out: Box[] = new Array(n);
  const total = vals.reduce((a, b) => a + b, 0);
  if (!n || total <= 0 || w <= 0 || h <= 0) return vals.map(() => ({ x, y, w: 0, h: 0 }));
  const k = (w * h) / total;
  const areas = vals.map((v) => v * k);
  let i = 0;
  while (i < n) {
    const side = Math.min(w, h);
    let j = i;
    let sum = 0;
    let lo = Infinity;
    let hi = 0;
    let worst = Infinity;
    while (j < n) {
      const a = areas[j];
      const s = sum + a;
      const mn = Math.min(lo, a);
      const mx = Math.max(hi, a);
      const ratio = Math.max((side * side * mx) / (s * s), (s * s) / (side * side * mn));
      if (j > i && ratio > worst) break;
      worst = ratio;
      sum = s;
      lo = mn;
      hi = mx;
      j++;
    }
    if (w >= h) {
      const cw = sum / h;
      let cy = y;
      for (let m = i; m < j; m++) {
        const ch = areas[m] / cw;
        out[m] = { x, y: cy, w: cw, h: ch };
        cy += ch;
      }
      x += cw;
      w -= cw;
    } else {
      const rh = sum / w;
      let cx = x;
      for (let m = i; m < j; m++) {
        const cw = areas[m] / rh;
        out[m] = { x: cx, y, w: cw, h: rh };
        cx += cw;
      }
      y += rh;
      h -= rh;
    }
    i = j;
  }
  return out;
}

function buildTree(rows: Row[]): Node[] {
  const sectors = new Map<string, { node: Node; subs: Map<string, Node> }>();
  rows.forEach((row) => {
    let s = sectors.get(row.sector);
    if (!s) {
      s = { node: { name: row.sector, value: 0, kids: [] }, subs: new Map() };
      sectors.set(row.sector, s);
    }
    s.node.value += row.cap;
    const leaf: Node = { name: row.symbol, value: row.cap, row };
    if (row.sub) {
      let sub = s.subs.get(row.sub);
      if (!sub) {
        sub = { name: row.sub, value: 0, kids: [] };
        s.subs.set(row.sub, sub);
        s.node.kids!.push(sub);
      }
      sub.value += row.cap;
      sub.kids!.push(leaf);
    } else s.node.kids!.push(leaf);
  });
  const sort = (n: Node) => {
    n.kids?.sort((a, b) => b.value - a.value);
    n.kids?.forEach(sort);
  };
  const roots = [...sectors.values()].map((s) => s.node).sort((a, b) => b.value - a.value);
  roots.forEach(sort);
  return roots;
}

type Leaf = Box & { row: Row };
type Head = Box & { text: string; depth: number };
type Layout = { leaves: Leaf[]; heads: Head[] };

function layoutTree(roots: Node[], width: number, height: number): Layout {
  const leaves: Leaf[] = [];
  const heads: Head[] = [];
  const place = (nodes: Node[], box: Box, depth: number) => {
    const boxes = squarify(nodes.map((n) => n.value), box.x, box.y, box.w, box.h);
    nodes.forEach((n, i) => {
      const b = boxes[i];
      if (n.row) {
        leaves.push({ ...b, row: n.row });
        return;
      }
      const hh = depth === 0 ? 15 : 12;
      const head = b.w >= 44 && b.h >= hh + 22;
      if (head) heads.push({ ...b, h: hh, text: n.name, depth });
      const pad = depth === 0 ? 1 : 0.5;
      const inner = {
        x: b.x + pad,
        y: b.y + (head ? hh : pad),
        w: Math.max(0, b.w - pad * 2),
        h: Math.max(0, b.h - (head ? hh : pad) - pad),
      };
      place(n.kids!, inner, depth + 1);
    });
  };
  place(roots, { x: 0, y: 0, w: width, h: height }, 0);
  return { leaves, heads };
}

const CLAMP = 3;
const STEPS = 6;
function fillClass(pct: number) {
  const level = Math.round((Math.min(CLAMP, Math.abs(pct)) / CLAMP) * STEPS);
  return level === 0 ? 'n' : (pct > 0 ? 'u' : 'd') + level;
}

// 글자 폭 추정: 한글 등 전각 1.0em, 라틴·숫자 k em.
const glyphs = (s: string, k = 0.66) => {
  let w = 0;
  for (const ch of s) w += ch.charCodeAt(0) > 255 ? 1 : k;
  return w;
};
function clip(text: string, width: number, fs: number, k = 0.66) {
  const avail = width - 2;
  if (glyphs(text, k) * fs <= avail) return text;
  let n = text.length;
  while (n > 1 && glyphs(text.slice(0, n), k) * fs + fs > avail) n--;
  return n > 1 ? text.slice(0, n) + '…' : '';
}

function cap(v: number, krw: boolean) {
  if (krw) {
    return v >= 1e12
      ? (v / 1e12).toLocaleString('ko-KR', { maximumFractionDigits: 1 }) + '조원'
      : Math.round(v / 1e8).toLocaleString('ko-KR') + '억원';
  }
  return v >= 1e12
    ? '$' + (v / 1e12).toFixed(2) + 'T'
    : '$' + (v / 1e9).toLocaleString('en-US', { maximumFractionDigits: v >= 1e10 ? 0 : 1 }) + 'B';
}

function Tiles({ layout, krw }: { layout: Layout; krw: boolean }) {
  return (
    <>
      {layout.leaves.map((l, i) => {
        if (l.w < 0.8 || l.h < 0.8) return null;
        const pct = l.row.pct;
        const label = krw ? l.row.name : l.row.symbol;
        const pctText = signed(pct) + '%';
        const avail = l.w - 6;
        const gl = Math.max(1, glyphs(label));
        const gp = glyphs(pctText, 0.6);
        let fs = Math.min(20, avail / gl);
        let fp = 0;
        let text: string | null = null;
        if (fs >= 8 && l.h >= fs + 4) {
          text = label;
          // 퍼센트 줄: 글꼴을 줄이다 한계 아래면 퍼센트를 버린다.
          const f = Math.min(fs, (l.h - 4) / 2.2);
          const p = Math.min(f * 0.82, avail / gp);
          if (f >= 8 && p >= 7.5 && f + p * 1.1 + 2 <= l.h) {
            fs = f;
            fp = p;
          } else fs = Math.min(fs, l.h - 4);
        } else if (krw && l.w >= 26 && l.h >= 13) {
          fs = Math.min(10, l.h - 3);
          const short = clip(label, l.w - 4, fs, 1);
          if (short && fs >= 8) text = short;
        }
        const cx = l.x + l.w / 2;
        const cy = l.y + l.h / 2;
        const block = fs + fp * 1.1;
        const top = cy - block / 2;
        return (
          <a
            key={l.row.symbol + i}
            href={screenHref('ticker', { symbol: l.row.symbol })}
            data-i={i}
            tabIndex={l.w * l.h >= 1600 ? 0 : -1}
            aria-label={`${l.row.name} ${pctText}`}
            className="hm-leaf"
          >
            <rect x={l.x} y={l.y} width={l.w} height={l.h} className={`hm-t ${fillClass(pct)}`} />
            {text && (
              <text x={cx} y={top + fs * 0.8} fontSize={fs} className="hm-label" textAnchor="middle">
                {text}
              </text>
            )}
            {text && fp > 0 && (
              <text x={cx} y={top + fs + fp * 0.9} fontSize={fp} className="hm-pct" textAnchor="middle">
                {pctText}
              </text>
            )}
          </a>
        );
      })}
      {layout.heads.map((h, i) => (
        <g key={i} className={`hm-head d${h.depth}`}>
          <rect x={h.x} y={h.y} width={h.w} height={h.h} />
          <text x={h.x + 4} y={h.y + h.h / 2} dominantBaseline="central" fontSize={h.depth === 0 ? 10.5 : 9.5}>
            {clip(h.text, h.w - 8, h.depth === 0 ? 10.5 : 9.5, 0.7)}
          </text>
        </g>
      ))}
    </>
  );
}

function MapView({ data }: { data: MapData }) {
  const wrap = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  const [tip, setTip] = useState<{ i: number; x: number; y: number }>();
  useEffect(() => {
    const el = wrap.current;
    if (!el) return;
    const ro = new ResizeObserver(([e]) => setWidth(Math.floor(e.contentRect.width)));
    ro.observe(el);
    setWidth(Math.floor(el.clientWidth));
    return () => ro.disconnect();
  }, []);
  const rows = data.rows;
  const krw = data.kind === 'kospi200';
  const roots = useMemo(() => buildTree(rows), [rows]);
  const narrow = width < 760;
  const dense = rows.length > 800;
  const height = Math.round(
    Math.min(
      narrow ? 1100 : 760,
      Math.max(narrow ? 460 : 420, narrow ? width * 1.2 : width * 0.55),
    ) * (dense ? (narrow ? 1.6 : 1.5) : 1),
  );
  const layout = useMemo(() => (width > 0 ? layoutTree(roots, width, height) : { leaves: [], heads: [] }), [roots, width, height]);
  const tiles = useMemo(() => <Tiles layout={layout} krw={krw} />, [layout, krw]);
  const hovered = tip ? layout.leaves[tip.i] : undefined;

  function move(e: PointerEvent<SVGSVGElement>) {
    const a = (e.target as Element).closest?.('a[data-i]');
    const box = wrap.current!.getBoundingClientRect();
    setTip(a ? { i: Number((a as SVGAElement).dataset.i), x: e.clientX - box.left, y: e.clientY - box.top } : undefined);
  }

  return (
    <div className="hm-wrap" ref={wrap}>
      {width > 0 && (
        <svg width={width} height={height} viewBox={`0 0 ${width} ${height}`} className="hm-svg" role="group" aria-label={data.title} onPointerMove={move} onPointerLeave={() => setTip(undefined)}>
          {tiles}
        </svg>
      )}
      {hovered && tip && (
        <div className="hm-tip" role="tooltip" style={{ left: Math.min(tip.x + 14, Math.max(0, width - 200)), top: tip.y + 16 + 110 > height ? tip.y - 110 : tip.y + 16 }}>
          <b>{hovered.row.name}</b>
          <span>
            {hovered.row.symbol} · {hovered.row.sector}
            {hovered.row.sub ? ` / ${hovered.row.sub}` : ''}
          </span>
          <span className={tone(hovered.row.pct)}>{signed(hovered.row.pct)}%</span>
          <span>시가총액 {cap(hovered.row.cap, krw)}</span>
        </div>
      )}
    </div>
  );
}

export function Heatmap() {
  const [kind, setKind] = useState(KINDS[0].kind);
  const { data, error, loading, reload } = useJson<MapData>('/api/v1/market/heatmap/' + kind);
  const usable = data && data.rows.length > 0 ? data : undefined;
  const when = stamp(data?.asOf);
  return (
    <div className="mk-board hm-board">
      <header className="mk-head">
        <h2>시장 맵</h2>
        <div className="hm-tabs" role="group" aria-label="시장 선택">
          {KINDS.map((k) => (
            <button key={k.kind} type="button" aria-pressed={kind === k.kind} onClick={() => setKind(k.kind)}>
              {k.label}
            </button>
          ))}
        </div>
        {data && when && <span className="mk-asof">{when} 기준</span>}
        {data?.freshness === 'stale' && (
          <span className="hm-stale" title="스냅샷이 오래되었습니다">
            지연
          </span>
        )}
      </header>
      <p className="mk-note">타일 크기 = 시가총액 · 색 = 당일 등락(빨강 상승 / 파랑 하락, ±3% 기준) · 타일 클릭 → 종목 분석</p>
      {loading && <div className="hm-wrap mk-sk hm-load" aria-busy="true" aria-label="시장 맵 불러오는 중" />}
      {error && <Failure retry={reload} what="시장 맵" />}
      {data && !usable && <p className="mk-empty">시장 맵 스냅샷이 없습니다. 갱신 뒤 다시 열어 주세요.</p>}
      {usable && <MapView key={usable.kind} data={usable} />}
    </div>
  );
}
