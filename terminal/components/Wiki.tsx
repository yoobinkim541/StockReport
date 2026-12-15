'use client';
import { useEffect, useRef, useState, type PointerEvent } from 'react';
import { GripHorizontal, X, Maximize2, RefreshCw, ZoomIn, ZoomOut } from 'lucide-react';
import { measured } from './series';
import { screenHref } from './mode';

type Node = {
  id: string;
  title: string;
  kind: string;
  summary?: string;
  links: string[];
  ticker?: string;
  facts?: string[];
  sources?: { id: string; title: string }[];
};
type Network = { nodes: Node[]; total: number; matches: string[] };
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

export default function Wiki({ symbol }: { symbol: string }) {
  const [mode, setMode] = useState('ontology');
  const [text, setText] = useState('');
  const [graph, setGraph] = useState<Network>();
  const [selected, setSelected] = useState('');
  const [article, setArticle] = useState('');
  const [retry, setRetry] = useState(0);
  const [error, setError] = useState('');
  const [offset, setOffset] = useState({ x: 0, y: 0, z: 1 });
  const drag = useRef<{ x: number; y: number } | null>(null);
  useEffect(() => {
    const ctrl = new AbortController();
    let timer: number;
    async function refresh() {
      if (!document.hidden)
        try {
          const r = await fetch('/api/v1/wiki?' + new URLSearchParams({ mode, q: text }), {
            signal: ctrl.signal,
          });
          if (!r.ok) throw Error();
          const result: Network = await r.json();
          if (!ctrl.signal.aborted) {
            setGraph((old) => {
              if (!old || old.nodes.length !== result.nodes.length) return result;
              const updates = new Map(result.nodes.map((n) => [n.id, n]));
              if (!old.nodes.every((n) => updates.has(n.id))) return result;
              return { ...result, nodes: old.nodes.map((n) => updates.get(n.id)!) };
            });
            setError('');
          }
        } catch {
          if (!ctrl.signal.aborted) setError('갱신 실패 · 이전 내용을 유지합니다.');
        }
      if (!ctrl.signal.aborted) timer = window.setTimeout(refresh, 60000);
    }
    timer = window.setTimeout(refresh, 180);
    return () => {
      ctrl.abort();
      window.clearTimeout(timer);
    };
  }, [mode, text, retry]);
  function pick(node: Node) {
    const start = performance.now();
    setSelected(node.id);
    setArticle(node.sources ? node.sources[0]?.id || '' : node.id);
    requestAnimationFrame(() => measured('wiki', start));
  }
  const nodes = graph?.nodes || [];
  const focused = nodes.find((n) => n.id === selected);
  const points = nodes.map((node, i) => {
    const angle = i * 2.39996,
      r = 315 * Math.sqrt(i / Math.max(nodes.length, 1));
    return { ...node, x: 500 + r * 1.32 * Math.cos(angle), y: 350 + r * Math.sin(angle) };
  });
  const byId = new Map(points.map((n) => [n.id, n]));
  const visible = new Set(graph?.matches);
  return (
    <div className="wiki-app">
      <div className="wiki-controls">
        {['ontology', 'docs'].map((key) => (
          <button
            key={key}
            aria-pressed={mode === key}
            onClick={() => {
              setMode(key);
              setGraph(undefined);
              setSelected('');
              setText('');
            }}
          >
            {key === 'ontology' ? '온톨로지' : '문서'}
          </button>
        ))}
        <input
          type="search"
          aria-label="위키 검색"
          placeholder="개체 또는 문서 검색"
          value={text}
          onChange={(e) => setText(e.target.value)}
        />
        <button onClick={() => setText(symbol)}>{symbol}</button>
        <button title="새로고침" onClick={() => setRetry((n) => n + 1)}>
          <RefreshCw size={15} />
        </button>
        <small>
          {error ||
            (graph
              ? `${nodes.length}개 표시 · 전체 ${graph.total.toLocaleString()}개`
              : '지식을 연결하는 중')}
        </small>
      </div>
      <aside className="wiki-list">
        {nodes
          .filter((n) => visible.has(n.id))
          .map((n) => (
            <button key={n.id} onClick={() => pick(n)} aria-pressed={selected === n.id}>
              {n.title}
              <small>{n.kind}</small>
            </button>
          ))}
        {graph && !nodes.length && <p>일치하는 항목이 없습니다.</p>}
      </aside>
      <section className="network">
        <div className="zoom">
          <button title="확대" onClick={() => setOffset({ ...offset, z: Math.min(5, offset.z * 1.3) })}>
            <ZoomIn size={17} />
          </button>
          <button title="축소" onClick={() => setOffset({ ...offset, z: Math.max(0.4, offset.z / 1.3) })}>
            <ZoomOut size={17} />
          </button>
        </div>
        <svg
          viewBox="0 0 1000 700"
          onPointerDown={(e) => {
            drag.current = { x: e.clientX, y: e.clientY };
            e.currentTarget.setPointerCapture(e.pointerId);
          }}
          onPointerUp={() => {
            drag.current = null;
          }}
          onPointerCancel={() => {
            drag.current = null;
          }}
          onPointerMove={(e) => {
            if (!drag.current) return;
            const scale =
              1 / Math.min(e.currentTarget.clientWidth / 1000, e.currentTarget.clientHeight / 700);
            const x = (e.clientX - drag.current.x) * scale,
              y = (e.clientY - drag.current.y) * scale;
            drag.current = { x: e.clientX, y: e.clientY };
            setOffset((o) => ({ ...o, x: o.x + x, y: o.y + y }));
          }}
        >
          <g
            transform={`translate(${offset.x + 500} ${offset.y + 350}) scale(${offset.z}) translate(-500 -350)`}
          >
            {points.flatMap((n) =>
              n.links.map((id, i) => {
                const other = byId.get(id);
                const on = n.id === selected || id === selected;
                return (
                  other && (
                    <line
                      key={n.id + i}
                      x1={n.x}
                      y1={n.y}
                      x2={other.x}
                      y2={other.y}
                      stroke={on ? 'var(--accent)' : 'var(--line)'}
                      strokeWidth={on ? 2 : 1}
                    />
                  )
                );
              }),
            )}
            {points.map((n) => {
              const on = n.id === selected;
              return (
                <g
                  key={n.id}
                  transform={`translate(${n.x} ${n.y})`}
                  role="button"
                  tabIndex={0}
                  aria-label={n.title}
                  aria-pressed={on}
                  onPointerDown={(e) => e.stopPropagation()}
                  onClick={() => pick(n)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') pick(n);
                  }}
                >
                  <title>{n.title}</title>
                  <circle r={on ? 13 : 7} fill={on ? '#efa445' : n.ticker ? '#35b49b' : 'var(--accent)'} />
                  {(on || points.length < 60 || offset.z > 1.5 || n.links.includes(selected)) && (
                    <text y="26" fill="var(--ink)" textAnchor="middle">
                      {n.title.slice(0, 15)}
                    </text>
                  )}
                </g>
              );
            })}
          </g>
        </svg>
        {focused && (
          <div className="wiki-evidence">
            <strong>{focused.title}</strong>
            {focused.ticker && (
              <a href={screenHref('ticker', { symbol: focused.ticker })}>종목 분석</a>
            )}
            <p>{focused.summary || focused.facts?.slice(0, 3).join(' · ')}</p>
            {focused.sources?.map((s) => (
              <button key={s.id} onClick={() => setArticle(s.id)}>
                {s.title}
              </button>
            ))}
          </div>
        )}
      </section>
      {article && <Reader id={article} close={() => setArticle('')} />}
    </div>
  );
}
