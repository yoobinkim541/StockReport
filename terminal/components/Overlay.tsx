'use client';

import { useRef, useState, type PointerEvent } from 'react';
import type { IChartApi, ISeriesApi, Logical } from 'lightweight-charts';
import { group, sizes, type Drawing, type Shape } from './drawings';
import { measured, type Bar } from './series';

export type Plot = { chart: IChartApi; candles: ISeriesApi<'Candlestick'>; bars: Bar[] };
export type Tool = 'line' | 'chan' | 'hline' | 'vline' | 'pan';
type Position = { x: number; y: number };
type Drag = { start: Position; index: number; handle: string; pointer: number; when: number };

export function geometry({ chart, candles, bars }: Plot) {
  const scale = chart.timeScale();
  const width = scale.width(),
    height = chart.panes()[0].getHeight();
  // Interpolate *between bars*, not calendar days. Weekends and exchange
  // closures must not shift an existing drawing when changing intervals.
  function x(time: string | number) {
    const ms = typeof time === 'number' ? time : Date.parse(time);
    let lo = 0,
      hi = bars.length - 1;
    while (hi - lo > 1) {
      const i = (lo + hi) >> 1;
      if (bars[i][0] <= ms) lo = i;
      else hi = i;
    }
    const pos = lo + (ms - bars[lo][0]) / (bars[hi][0] - bars[lo][0] || 1);
    return Number(scale.logicalToCoordinate(pos as Logical));
  }
  function time(px: number) {
    const pos = Number(scale.coordinateToLogical(px));
    const i = Math.max(0, Math.min(bars.length - 2, Math.floor(pos)));
    return new Date(bars[i][0] + (pos - i) * ((bars[i + 1]?.[0] ?? bars[i][0]) - bars[i][0])).toISOString();
  }
  const y = (v: number) => Number(candles.priceToCoordinate(v));
  const price = (py: number) => Number(candles.coordinateToPrice(py));
  function points(s: Shape) {
    return {
      x1: s.xref === 'paper' ? 0 : x(s.x0),
      y1: s.yref === 'paper' ? height : y(s.y0),
      x2: s.xref === 'paper' ? width : x(s.x1),
      y2: s.yref === 'paper' ? 0 : y(s.y1),
    };
  }
  function shift(s: Shape, dx: number, dy: number, handle = 'body') {
    const next = { ...s };
    if (s.xref !== 'paper' && dx) {
      if (handle !== 'end') next.x0 = time(x(s.x0) + dx);
      if (handle !== 'start') next.x1 = time(x(s.x1) + dx);
    }
    if (s.yref !== 'paper' && dy) {
      if (handle !== 'end') next.y0 = price(y(s.y0) + dy);
      if (handle !== 'start') next.y1 = price(y(s.y1) + dy);
    }
    return next;
  }
  return { width, height, x, y, time, price, points, shift };
}

type Props = {
  plot: Plot;
  doc: Drawing;
  tool: Tool;
  selected: number;
  editable: boolean;
  color: string;
  stroke: number;
  choose: (i: number) => void;
  finish: (doc: Drawing, index: number) => void;
};

export default function Overlay({
  plot,
  doc,
  tool,
  selected,
  editable,
  color,
  stroke,
  choose,
  finish,
}: Props) {
  const svg = useRef<SVGSVGElement>(null);
  const drag = useRef<Drag | null>(null);
  const [preview, setPreview] = useState<Shape[]>();
  if (!plot.bars.length) return null;
  const { width, height, x, y, time, price, points, shift } = geometry(plot);
  function pos(e: PointerEvent) {
    const r = svg.current!.getBoundingClientRect();
    return {
      x: Math.min(width, Math.max(0, e.clientX - r.left)),
      y: Math.min(height, Math.max(0, e.clientY - r.top)),
    };
  }
  function begin(e: PointerEvent, index = -1, handle = 'body') {
    if (e.button !== 0 || !e.isPrimary || !editable || drag.current) return;
    if (tool !== 'pan') {
      index = -1;
      handle = 'body';
    }
    choose(index);
    if (index >= 0 && doc.shapes[index].editable === false) return;
    e.preventDefault();
    e.stopPropagation();
    svg.current!.setPointerCapture(e.pointerId);
    drag.current = { start: pos(e), index, handle, pointer: e.pointerId, when: performance.now() };
  }
  function transform({ start, index, handle }: Drag, end: Position) {
    const dx = end.x - start.x,
      dy = end.y - start.y;
    const shapes = doc.shapes.slice();
    if (index < 0) {
      const line = { color, width: stroke };
      const base: Shape = {
        name: `tool-${tool}`,
        type: 'line',
        xref: 'x',
        yref: 'y',
        x0: time(start.x),
        y0: price(start.y),
        x1: time(end.x),
        y1: price(end.y),
        editable: true,
        line,
      };
      if (tool === 'hline')
        Object.assign(base, { xref: 'paper', x0: 0, x1: 1, y0: price(end.y), y1: price(end.y) });
      if (tool === 'vline')
        Object.assign(base, { yref: 'paper', y0: 0, y1: 1, x0: time(end.x), x1: time(end.x) });
      shapes.push(base);
      if (tool === 'chan') {
        const offset = (start.y > height / 2 ? -1 : 1) * Math.min(70, height / 6);
        shapes.push(shift(base, 0, offset), {
          ...shift(base, 0, offset / 2),
          line: { ...line, dash: 'dot' },
        });
      }
    } else {
      const { items } = group(shapes, index);
      items.forEach((s, i) => {
        shapes[index + i] =
          handle === 'width' ? shift(s, 0, i === 0 ? 0 : i === 1 ? dy : dy / 2) : shift(s, dx, dy, handle);
      });
    }
    return shapes;
  }
  const shapes = preview ?? doc.shapes;
  function cancel() {
    drag.current = null;
    setPreview(undefined);
  }
  const focused = selected >= 0 && shapes[selected] ? group(shapes, selected) : null;
  function handle(px: number, py: number, kind: string) {
    return (
      <g onPointerDown={(e) => begin(e, selected, kind)} className="handle" key={kind}>
        <circle cx={px} cy={py} r={12} fill="transparent" />
        <circle cx={px} cy={py} r={5} fill="var(--panel)" stroke="var(--accent)" strokeWidth={2} />
      </g>
    );
  }
  return (
    <svg
      className="drawings"
      width={width}
      height={height}
      ref={svg}
      onPointerMove={(e) => {
        const d = drag.current;
        if (!d || d.pointer !== e.pointerId) return;
        setPreview(transform(d, pos(e)));
      }}
      onPointerUp={(e) => {
        const d = drag.current;
        if (!d || d.pointer !== e.pointerId) return;
        const end = pos(e);
        cancel();
        if (
          Math.hypot(end.x - d.start.x, end.y - d.start.y) < 3 &&
          (d.index >= 0 || !['hline', 'vline'].includes(tool))
        )
          return;
        const next = transform(d, end);
        finish({ ...doc, shapes: next }, d.index < 0 ? doc.shapes.length : d.index);
        requestAnimationFrame(() =>
          measured('drag', performance.now() - e.timeStamp > 1000 ? d.when : e.timeStamp),
        );
      }}
      onPointerCancel={cancel}
    >
      {shapes.map((s, i) => {
        if ((s.yref && !['paper', 'y', 'y1'].includes(s.yref)) || s.x0 == null || s.x1 == null) return null;
        const p = points(s),
          g = group(shapes, i);
        if (!Object.values(p).every(Number.isFinite)) return null;
        const active = selected === g.index;
        const stroke = s.line?.color || '#f5b14d';
        const drawing =
          s.type === 'rect' ? (
            <rect
              x={Math.min(p.x1, p.x2)}
              y={Math.min(p.y1, p.y2)}
              width={Math.abs(p.x1 - p.x2)}
              height={Math.abs(p.y1 - p.y2)}
              fill={s.fillcolor || 'none'}
              stroke={stroke}
            />
          ) : (
            <line
              {...p}
              stroke={stroke}
              strokeWidth={(s.line?.width || 2) + (active ? 0.6 : 0)}
              strokeDasharray={
                s.line?.dash === 'dot' ? '2 4' : s.line?.dash && s.line.dash !== 'solid' ? '6 4' : undefined
              }
            />
          );
        return (
          <g key={i} data-drawing={s.name}>
            {drawing}
            {editable && sizes[s.name || 'tool-line'] && tool === 'pan' && (
              <line
                {...p}
                className="hit"
                stroke="transparent"
                strokeWidth={16}
                onPointerDown={(e) => begin(e, g.index)}
              />
            )}
            {s.name === 'tool-hline' && (
              <text x={width - 8} y={p.y1 - 6} textAnchor="end" fill={stroke}>
                {Number(s.y0).toFixed(2)}
              </text>
            )}
            {s.name === 'tool-vline' && (
              <text x={p.x1 + 5} y={height - 8} fill={stroke}>
                {String(s.x0).slice(0, 10)}
              </text>
            )}
          </g>
        );
      })}
      {doc.anns.map(
        (a, i) =>
          a.name !== 'tool-hline' &&
          a.name !== 'tool-vline' &&
          a.xref !== 'paper' &&
          a.yref !== 'paper' &&
          Number.isFinite(x(a.x)) &&
          Number.isFinite(y(a.y)) && (
            <text key={i} x={x(a.x)} y={y(a.y)} fill="var(--ink)">
              {String(a.text).replace(/<[^>]*>/g, '')}
            </text>
          ),
      )}
      {focused &&
        editable &&
        focused.items[0].editable !== false &&
        tool === 'pan' &&
        focused.items[0].xref !== 'paper' &&
        focused.items[0].yref !== 'paper' &&
        (() => {
          const p = points(focused.items[0]),
            w = focused.items[1] && points(focused.items[1]);
          return (
            <>
              {handle(p.x1, p.y1, 'start')}
              {handle(p.x2, p.y2, 'end')}
              {w && handle((w.x1 + w.x2) / 2, (w.y1 + w.y2) / 2, 'width')}
            </>
          );
        })()}
      {tool !== 'pan' && editable && (
        <rect
          width={width}
          height={height}
          className="target"
          fill="transparent"
          onPointerDown={(e) => begin(e)}
        />
      )}
    </svg>
  );
}
