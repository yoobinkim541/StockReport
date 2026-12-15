'use client';

import { useEffect, useRef, useState } from 'react';
import {
  MousePointer2,
  Slash,
  Minus,
  Columns2,
  Eye,
  EyeOff,
  Undo2,
  Redo2,
  Copy,
  ClipboardPaste,
  Lock,
  LockOpen,
  Trash2,
  RotateCcw,
  Play,
  Pause,
  X,
  LayoutGrid,
  ChartNoAxesCombined,
  PanelTopClose,
} from 'lucide-react';
import Canvas, { Mini, formatPrice, type Options } from './Canvas';
import { type Plot, type Tool, geometry } from './Overlay';
import { empty, group, sizes, type Shape, type Drawing, useDrawings } from './drawings';
import { intervals, measured, useSeries, type Series } from './series';
import { PUBLIC } from './mode';

type Props = { symbol: string; interval: string; change: (interval: string) => void; light: boolean };
const tools: [Tool, string, typeof Minus][] = [
  ['pan', '이동', MousePointer2],
  ['line', '추세선', Slash],
  ['chan', '평행 채널', Columns2],
  ['hline', '수평선', Minus],
  ['vline', '수직선', Minus],
];

export default function Chart(props: Props) {
  return <Workspace key={props.symbol + ':' + props.interval} {...props} />;
}

function Workspace({ symbol, interval, change, light }: Props) {
  const { series, error, older, retry } = useSeries(symbol, interval);
  const [compare, setCompare] = useState('');
  const comparison = useSeries(compare || symbol, interval);
  const [options, setOptions] = useState({ volume: true, average: true, rsi: false, log: false });
  const [panels, setPanels] = useState<string[]>([]);
  const [reset, setReset] = useState(0);
  const [zoom, setZoom] = useState(0);
  const [replay, setReplay] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [quote, setQuote] = useState<{ price: number; asOf: string }>();
  useEffect(() => {
    if (!playing || !series) return;
    if (replay >= series.bars.length) {
      setPlaying(false);
      return;
    }
    const timer = setTimeout(() => setReplay((i) => i + 1), 650);
    return () => clearTimeout(timer);
  }, [playing, replay, series]);
  useEffect(() => {
    if (!series || replay) return;
    const ctrl = new AbortController();
    let timer: number;
    async function tick() {
      if (!document.hidden) {
        try {
          const r = await fetch('/api/v1/quote?symbol=' + encodeURIComponent(symbol), {
            signal: AbortSignal.any([ctrl.signal, AbortSignal.timeout(7500)]),
          });
          const q = r.ok ? await r.json() : null;
          if (!ctrl.signal.aborted) setQuote(q?.price ? q : undefined);
        } catch {
          if (!ctrl.signal.aborted) setQuote(undefined);
        }
      }
      // Public quotes come from a shared 30 s server cache; faster polling only adds load.
      if (!ctrl.signal.aborted) timer = window.setTimeout(tick, PUBLIC ? 20000 : 8000);
    }
    void tick();
    return () => {
      ctrl.abort();
      window.clearTimeout(timer);
    };
  }, [symbol, !!series, !!replay]);
  const bars = series?.bars || [];
  const last = bars[(replay || bars.length) - 1],
    prev = bars[(replay || bars.length) - 2];
  const price = replay ? last?.[4] : (quote?.price ?? last?.[4]);
  const diff = prev && prev[4] && last ? (last[4] / prev[4] - 1) * 100 : null;
  const settings = { ...options, light };
  const add = (value: string) => {
    const ticker = value.trim().toUpperCase();
    if (ticker && ticker !== symbol && !panels.includes(ticker) && panels.length < 3)
      setPanels([...panels, ticker]);
  };
  return (
    <div className="chart-shell">
      <div className="chart-top">
        <div className="price-title">
          <b>{series?.symbol || symbol}</b>
          {price != null && (
            <>
              <strong>
                {series?.currency === 'KRW' ? '₩' : '$'}
                {formatPrice(price, series?.currency === 'KRW')}
              </strong>
              {quote && !replay ? (
                <small>
                  현재가{' '}
                  {Number(quote.asOf) > 0 &&
                    new Date(Number(quote.asOf) * 1000).toLocaleTimeString('ko-KR', {
                      timeZone: series?.timezone,
                    })}
                </small>
              ) : (
                diff !== null && (
                  <span title="직전 봉 대비" style={{ color: diff < 0 ? 'var(--down)' : 'var(--up)' }}>
                    {diff >= 0 ? '+' : ''}
                    {diff.toFixed(2)}%
                  </span>
                )
              )}
            </>
          )}
        </div>
        <div className="tf">
          {Object.entries(intervals).map(([tf, label]) => (
            <button key={tf} aria-pressed={tf === interval} onClick={() => change(tf)}>
              {label}
            </button>
          ))}
        </div>
        <div className="plot-menus">
          <details name="options">
            <summary>
              <ChartNoAxesCombined size={16} />
              지표
            </summary>
            <div className="choices">
              {(
                [
                  ['average', '이동평균 20 · 60 · 120'],
                  ['volume', '거래량'],
                  ['rsi', 'RSI 14'],
                  ['log', '로그 눈금'],
                ] as const
              ).map(([key, label]) => (
                <label key={key}>
                  <input
                    type="checkbox"
                    checked={options[key]}
                    onChange={() => setOptions({ ...options, [key]: !options[key] })}
                  />
                  {label}
                </label>
              ))}
            </div>
          </details>
          <details name="options">
            <summary>
              <LayoutGrid size={15} />
              비교·분할
            </summary>
            <div className="choices">
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  setCompare(String(new FormData(e.currentTarget).get('code')).trim().toUpperCase());
                }}
              >
                <input name="code" aria-label="비교 종목" placeholder="비교 종목 코드" required />
                <button>겹치기</button>
              </form>
              {compare && <button onClick={() => setCompare('')}>{compare} 비교 종료</button>}
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  add(String(new FormData(e.currentTarget).get('code')));
                  e.currentTarget.reset();
                }}
              >
                <input name="code" placeholder="분할 종목 코드" aria-label="분할 종목" required />
                <button disabled={panels.length >= 3}>추가</button>
              </form>
              {panels.map((s) => (
                <button key={s} onClick={() => setPanels(panels.filter((i) => i !== s))}>
                  {s} 닫기
                </button>
              ))}
            </div>
          </details>
          <button
            disabled={bars.length < 3}
            aria-pressed={!!replay}
            onClick={() => {
              setPlaying(false);
              setReplay(replay ? 0 : Math.max(2, bars.length - 60));
            }}
          >
            봉 재생
          </button>
          <button title="전체 구간" onClick={() => setZoom((n) => n + 1)}>
            <PanelTopClose size={16} />
          </button>
          <button
            title="화면 초기화"
            onClick={() => {
              setZoom(0);
              setReset((n) => n + 1);
            }}
          >
            <RotateCcw size={16} />
          </button>
        </div>
      </div>
      {replay > 0 && (
        <div className="playback">
          <button aria-label="재생 또는 일시 정지" onClick={() => setPlaying(!playing)}>
            {playing ? <Pause size={15} /> : <Play size={15} />}
          </button>
          <input
            aria-label="재생 위치"
            type="range"
            min={2}
            max={bars.length}
            value={replay}
            onChange={(e) => setReplay(+e.target.value)}
          />
          <span>
            {replay} / {bars.length}
          </span>
        </div>
      )}
      {compare && (
        <div className="playback">
          {compare} · {comparison.error || '겹치는 첫 봉 가격을 기준으로 환산'}
          <button title="비교 종료" onClick={() => setCompare('')}>
            <X size={14} />
          </button>
        </div>
      )}
      {series ? (
        <div className={'plot-grid panels-' + (1 + panels.length)}>
          <Editor
            key={series.symbol}
            {...{ series, older, reset, zoom, replay }}
            options={settings}
            other={compare ? comparison.series : undefined}
          />
          {panels.map((s) => (
            <Mini key={s} symbol={s} interval={interval} options={settings} />
          ))}
        </div>
      ) : (
        <div className="chart-empty" role="status">
          {error || '가격과 거래량을 불러오는 중'}
          {error && <button onClick={retry}>다시 조회</button>}
        </div>
      )}
      {series && (
        <footer className="chart-foot">
          <span>
            {replay
              ? '재생 중'
              : error
                ? '갱신 지연 · 마지막 정상 봉'
                : series.freshness === 'stale'
                  ? '지연된 봉'
                  : '최근 봉'}{' '}
            · {new Date(last?.[0] ?? series.asOf).toLocaleString('ko-KR', { timeZone: series.timezone })}
          </span>
          <span>
            {series.timezone} · {series.currency} ·{' '}
            {series.adjustment === 'adjusted'
              ? '수정주가'
              : series.adjustment === 'raw'
                ? '원주가'
                : '수정 여부 미확인'}
          </span>
          <a href="https://www.tradingview.com/" target="_blank" rel="noreferrer">
            TradingView Lightweight Charts™
          </a>
        </footer>
      )}
    </div>
  );
}

function Editor({
  series,
  older,
  options,
  other,
  replay,
  reset,
  zoom,
}: {
  series: Series;
  older: () => void;
  options: Options;
  other?: Series;
  replay: number;
  reset: number;
  zoom: number;
}) {
  const plot = useRef<Plot | null>(null);
  const editor = useDrawings(series.symbol, 'price');
  const { doc, editable, hidden, commit } = editor;
  const [selected, choose] = useState(-1);
  const [tool, setTool] = useState<Tool>('pan');
  const [color, setColor] = useState('#f6aa42'),
    [stroke, setStroke] = useState(2);
  const [clip, setClip] = useState<Shape[]>();
  const focused = selected >= 0 && doc.shapes[selected] ? group(doc.shapes, selected) : null;
  const locked = focused?.items.some((s) => s.editable === false);
  function finish(next: Drawing, index = -1) {
    const anns = next.anns.filter((a) => a.name !== 'tool-hline' && a.name !== 'tool-vline');
    for (const s of next.shapes) {
      const label = {
        name: s.name,
        showarrow: false,
        bgcolor: '#333d4b',
        font: { size: 10, color: '#ffffff' },
      };
      if (s.name === 'tool-hline')
        anns.push({
          ...label,
          xref: 'paper',
          x: 1,
          yref: 'y',
          y: s.y0,
          text: formatPrice(s.y0, series.currency === 'KRW'),
        });
      if (s.name === 'tool-vline')
        anns.push({ ...label, xref: 'x', x: s.x0, yref: 'paper', y: 1, text: String(s.x0).slice(0, 10) });
    }
    setTool('pan');
    choose(index);
    commit({ ...next, anns });
  }
  function modify(edit: (s: Shape) => Shape) {
    if (!focused) return;
    const shapes = doc.shapes.slice();
    shapes.splice(focused.index, focused.count, ...focused.items.map(edit));
    finish({ ...doc, shapes }, focused.index);
  }
  function remove() {
    if (!focused || locked) return;
    const shapes = doc.shapes.slice();
    shapes.splice(focused.index, focused.count);
    finish({ ...doc, shapes });
  }
  function activate(t: Tool) {
    if (t !== 'pan') editor.setHidden(false);
    choose(-1);
    setTool(t);
  }
  function paste() {
    if (!clip || !plot.current) return;
    const { shift } = geometry(plot.current);
    editor.setHidden(false);
    finish(
      { ...doc, shapes: doc.shapes.concat(clip.map((s) => ({ ...shift(s, 18, 18), editable: true }))) },
      doc.shapes.length,
    );
  }
  useEffect(() => {
    function key(e: KeyboardEvent) {
      if (
        !editable ||
        e.target instanceof HTMLInputElement ||
        e.target instanceof HTMLSelectElement ||
        e.target instanceof HTMLTextAreaElement
      )
        return;
      const k = e.key.toLowerCase();
      if (e.metaKey || e.ctrlKey) {
        if (k === 'c' && focused) setClip(focused.items);
        else if (k === 'v' && clip) paste();
        else if (k === 'z') {
          const dest = e.shiftKey ? editor.redo : editor.undo;
          if (dest) {
            choose(-1);
            commit(dest, e.shiftKey ? 'redo' : 'undo');
          }
        } else return;
      } else if (k === 'escape') activate('pan');
      else if (k === 'delete' || k === 'backspace') remove();
      else if (k === 'l') activate('line');
      else if (k === 'c') activate('chan');
      else return;
      e.preventDefault();
    }
    window.addEventListener('keydown', key);
    return () => window.removeEventListener('keydown', key);
  });
  const noChange = !editable || hidden;
  return (
    <section className="primary-chart">
      <div className="drawing-bar">
        {tools.map(([id, label, Icon]) => (
          <button
            key={id}
            disabled={!editable && id !== 'pan'}
            title={label}
            aria-label={label}
            aria-pressed={tool === id}
            onClick={() => activate(tool === id ? 'pan' : id)}
          >
            <Icon
              size={17}
              style={{
                transform: id === 'vline' ? 'rotate(90deg)' : id === 'chan' ? 'rotate(60deg)' : 'none',
              }}
            />
            <span>{label}</span>
          </button>
        ))}
        <i />
        <button
          title={hidden ? '선 표시' : '선 숨기기'}
          aria-pressed={hidden}
          onClick={() => {
            const t = performance.now();
            activate('pan');
            editor.setHidden(!hidden);
            requestAnimationFrame(() => measured('visibility', t));
          }}
        >
          {hidden ? <EyeOff size={17} /> : <Eye size={17} />}
        </button>
        <button
          title="실행 취소"
          disabled={noChange || !editor.undo}
          onClick={() => {
            choose(-1);
            commit(editor.undo!, 'undo');
          }}
        >
          <Undo2 size={16} />
        </button>
        <button
          title="다시 실행"
          disabled={noChange || !editor.redo}
          onClick={() => {
            choose(-1);
            commit(editor.redo!, 'redo');
          }}
        >
          <Redo2 size={16} />
        </button>
        <input
          aria-label="선 색상"
          type="color"
          value={color}
          onChange={(e) => {
            setColor(e.target.value);
            if (focused) modify((s) => ({ ...s, line: { ...s.line, color: e.target.value } }));
          }}
        />
        <select
          aria-label="선 굵기"
          value={stroke}
          onChange={(e) => {
            const width = +e.target.value;
            setStroke(width);
            if (focused) modify((s) => ({ ...s, line: { ...s.line, width } }));
          }}
        >
          {[1, 2, 3, 4].map((w) => (
            <option key={w} value={w}>
              {w}px
            </option>
          ))}
        </select>
        {focused && (
          <>
            <button title="복사" onClick={() => setClip(focused.items)}>
              <Copy size={16} />
            </button>
            <button
              title={locked ? '잠금 해제' : '위치 잠금'}
              aria-pressed={!!locked}
              onClick={() => modify((s) => ({ ...s, editable: !!locked }))}
            >
              {locked ? <Lock size={16} /> : <LockOpen size={16} />}
            </button>
            <button title="선택 삭제" disabled={locked} onClick={remove}>
              <Trash2 size={16} />
            </button>
          </>
        )}
        {clip && (
          <button title="붙여넣기" disabled={!editable} onClick={paste}>
            <ClipboardPaste size={16} />
          </button>
        )}
        <button
          disabled={noChange || (!doc.shapes.length && !doc.anns.length && !doc.vwaps.length)}
          title="전체 삭제"
          onClick={() => finish(empty)}
        >
          전체 삭제
        </button>
        <button
          className="save-label"
          disabled={!editor.conflict && !editor.status.includes('실패')}
          onClick={editor.reload}
        >
          {editor.status}
        </button>
        {editor.conflict && <button onClick={editor.resolve}>내 그림으로 교체</button>}
      </div>
      <Canvas
        data={series}
        older={older}
        options={options}
        plotRef={plot}
        compare={other}
        replay={replay}
        reset={reset}
        zoom={zoom}
        overlay={{
          doc: hidden
            ? {
                ...doc,
                shapes: doc.shapes.filter((s) => !sizes[s.name || 'tool-line']),
                anns: doc.anns.filter((a) => !sizes[a.name || '']),
              }
            : doc,
          selected,
          choose,
          tool,
          editable: editable && !hidden,
          finish,
          color,
          stroke,
        }}
      />
    </section>
  );
}
