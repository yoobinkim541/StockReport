'use client';

import { useEffect, useLayoutEffect, useRef, useState, type ComponentProps } from 'react';
import {
  createChart,
  CandlestickSeries,
  HistogramSeries,
  LineSeries,
  ColorType,
  CrosshairMode,
  PriceScaleMode,
  type UTCTimestamp,
} from 'lightweight-charts';
import { ready, useSeries, type Bar, type Series } from './series';
import Overlay, { type Plot } from './Overlay';

const date = (ms: number) => Math.floor(ms / 1000) as UTCTimestamp;
export function formatPrice(price: number, won: boolean) {
  return price.toLocaleString('ko-KR', {
    minimumFractionDigits: won ? 0 : 2,
    maximumFractionDigits: won ? 0 : 2,
  });
}

function study(bars: Bar[], period: number, rsi = false) {
  const out: { time: UTCTimestamp; value: number }[] = [];
  let sum = 0,
    up = 0,
    down = 0;
  for (let i = 0; i < bars.length; i++) {
    const close = bars[i][4];
    if (rsi) {
      if (!i) continue;
      const diff = close - bars[i - 1][4];
      const weight = i <= period ? 1 : (period - 1) / period;
      up = up * weight + Math.max(0, diff);
      down = down * weight + Math.max(0, -diff);
      if (i >= period)
        out.push({ time: date(bars[i][0]), value: up + down === 0 ? 50 : (100 * up) / (up + down) });
    } else {
      sum += close;
      if (i >= period) sum -= bars[i - period][4];
      if (i >= period - 1) out.push({ time: date(bars[i][0]), value: sum / period });
    }
  }
  return out;
}

export type Options = { light: boolean; volume: boolean; average: boolean; rsi: boolean; log: boolean };
type Props = {
  data: Series;
  older: () => void;
  options: Options;
  overlay?: Omit<ComponentProps<typeof Overlay>, 'plot'>;
  plotRef?: { current: Plot | null };
  compare?: Series;
  replay?: number;
  reset: number;
  zoom?: number;
};

export default function Canvas({
  data,
  older,
  options,
  overlay,
  plotRef,
  compare,
  replay,
  reset,
  zoom,
}: Props) {
  const root = useRef<HTMLDivElement>(null);
  const [plot, setPlot] = useState<Plot>();
  const [, paint] = useState(0);
  const tooltip = useRef<HTMLDivElement>(null);
  const { light, volume, average, rsi, log } = options;
  const { timezone, currency, interval, bars } = data;
  const won = currency === 'KRW';
  const [render, setRender] = useState<{
    update: (rows: Bar[], compare?: Series, replay?: number) => void;
  }>();
  const rangeKey = `terminal:range:${data.symbol}:${interval}`;
  const resetCount = useRef(reset);
  const initialized = useRef(false);
  useLayoutEffect(() => {
    const el = root.current!;
    const intraday = ['5m', '1h', '2h', '4h'].includes(interval);
    const formatter = new Intl.DateTimeFormat('ko-KR', {
      timeZone: timezone,
      month: '2-digit',
      day: '2-digit',
      ...(intraday ? { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' } : { year: 'numeric' }),
    });
    const label = (n: number) => formatter.format(n * 1000);
    const up = '#ed5864',
      down = '#4286f5',
      grid = light ? '#e9edf3' : '#252b36',
      text = light ? '#57657b' : '#97a3b6';
    const chart = createChart(el, {
      autoSize: true,
      layout: {
        background: { type: ColorType.Solid, color: 'transparent' },
        textColor: text,
        fontFamily: 'system-ui',
        attributionLogo: true,
      },
      crosshair: { mode: CrosshairMode.Normal },
      grid: { vertLines: { color: grid }, horzLines: { color: grid } },
      rightPriceScale: {
        borderColor: grid,
        mode: log ? PriceScaleMode.Logarithmic : PriceScaleMode.Normal,
        minimumWidth: 66,
      },
      timeScale: {
        borderColor: grid,
        timeVisible: intraday,
        secondsVisible: false,
        rightOffset: 5,
        minBarSpacing: 0.35,
        tickMarkFormatter: (t: unknown) => label(Number(t)),
      },
      localization: { locale: 'ko-KR', timeFormatter: (t: unknown) => label(Number(t)) },
    });
    const candles = chart.addSeries(CandlestickSeries, {
      upColor: up,
      downColor: down,
      borderVisible: false,
      wickUpColor: up,
      wickDownColor: down,
      priceFormat: { type: 'price', precision: won ? 0 : 2, minMove: won ? 1 : 0.01 },
    });
    const plot = { chart, candles, bars: [] as Bar[] };
    const lineOpts = {
      priceLineVisible: false,
      lastValueVisible: false,
      crosshairMarkerVisible: false,
      lineWidth: 1 as const,
    };
    const averages = average
      ? [20, 60, 120].map((period, i) => ({
          period,
          line: chart.addSeries(LineSeries, { ...lineOpts, color: ['#f4ac45', '#a785f5', '#37b9aa'][i] }),
        }))
      : [];
    const vol = volume
      ? chart.addSeries(
          HistogramSeries,
          { priceFormat: { type: 'volume' }, priceLineVisible: false, lastValueVisible: false },
          1,
        )
      : null;
    const relative = rsi
      ? chart.addSeries(LineSeries, { ...lineOpts, color: '#ac83f0' }, volume ? 2 : 1)
      : null;
    const benchmark = chart.addSeries(LineSeries, { ...lineOpts, lineWidth: 2, color: '#1bbba7' });
    chart.panes()[0].setStretchFactor(5);
    let raf = 0,
      first = true;
    function redraw() {
      if (!raf)
        raf = requestAnimationFrame(() => {
          raf = 0;
          paint((n) => n + 1);
        });
    }
    const resize = new ResizeObserver(redraw);
    resize.observe(el);
    chart.timeScale().subscribeVisibleLogicalRangeChange((range) => {
      redraw();
      if (range && range.from < 15 && plot.bars.length) older();
    });
    chart.subscribeCrosshairMove((e) => {
      if (!tooltip.current) return;
      const bar = e.seriesData.get(candles);
      tooltip.current.textContent =
        bar && 'open' in bar
          ? `${label(Number(bar.time))}   시 ${formatPrice(bar.open, won)}   고 ${formatPrice(bar.high, won)}   저 ${formatPrice(bar.low, won)}   종 ${formatPrice(bar.close, won)}`
          : '';
    });
    let disposed = false;
    if (resetCount.current !== reset) {
      sessionStorage.removeItem(rangeKey);
      resetCount.current = reset;
    }
    let replaying = false;
    const update = (all: Bar[], other?: Series, cursor?: number) => {
      if (disposed) return;
      const rows = cursor ? all.slice(0, cursor) : all;
      if (!rows.length) return;
      const range = chart.timeScale().getVisibleLogicalRange();
      const shift =
        plot.bars.length && rows[0][0] < plot.bars[0][0]
          ? rows.findIndex((b) => b[0] === plot.bars[0][0])
          : 0;
      plot.bars = rows;
      candles.setData(
        rows.map(([ms, open, high, low, close]) => ({ time: date(ms), open, high, low, close })),
      );
      vol?.setData(
        rows.flatMap(([ms, o, , , c, v]) =>
          v == null ? [] : [{ time: date(ms), value: v, color: c >= o ? '#ed586491' : '#4286f591' }],
        ),
      );
      for (const { period, line } of averages) line.setData(study(rows, period));
      relative?.setData(study(rows, 14, true));
      if (other?.bars.length) {
        // Daily bars start at each exchange's local midnight, not a common UTC instant.
        const session = (ms: number) => (intraday ? ms : Math.floor((ms + 43200000) / 86400000));
        const matching = new Map(other.bars.map((b) => [session(b[0]), b[4]]));
        let ratio = 0;
        benchmark.setData(
          rows.flatMap((b) => {
            const value = matching.get(session(b[0]));
            if (!value) return [];
            ratio ||= b[4] / value;
            return [{ time: date(b[0]), value: value * ratio }];
          }),
        );
      } else benchmark.setData([]);
      if (first || cursor || replaying) {
        const count = Math.max(30, Math.floor(el.clientWidth / 7));
        const saved = !cursor && plotRef ? sessionStorage.getItem(rangeKey) : null;
        const previous = saved && JSON.parse(saved);
        chart
          .timeScale()
          .setVisibleLogicalRange(
            previous && previous.last === rows.at(-1)?.[0] && previous.width === el.clientWidth
              ? { from: previous.from + rows.length, to: previous.to + rows.length }
              : { from: Math.max(0, rows.length - count), to: rows.length + 4 },
          );
      } else if (range && shift >= 0)
        chart.timeScale().setVisibleLogicalRange({ from: range.from + shift, to: range.to + shift });
      replaying = !!cursor;
      if (!initialized.current && plotRef) {
        initialized.current = true;
        requestAnimationFrame(ready);
      }
      first = false;
      redraw();
    };
    function rememberRange() {
      if (!plotRef || replaying || !plot.bars.length) return;
      const range = chart.timeScale().getVisibleLogicalRange();
      if (!range) return;
      sessionStorage.setItem(
        rangeKey,
        JSON.stringify({
          from: range.from - plot.bars.length,
          to: range.to - plot.bars.length,
          width: el.clientWidth,
          last: plot.bars.at(-1)?.[0],
        }),
      );
    }
    window.addEventListener('pagehide', rememberRange);
    setRender({ update });
    setPlot(plot);
    if (plotRef) plotRef.current = plot;
    return () => {
      window.removeEventListener('pagehide', rememberRange);
      rememberRange();
      disposed = true;
      resize.disconnect();
      cancelAnimationFrame(raf);
      chart.remove();
      if (plotRef) plotRef.current = null;
    };
  }, [light, volume, average, rsi, log, timezone, interval, won, plotRef, older, reset, rangeKey]);
  useLayoutEffect(() => {
    render?.update(bars, compare, replay);
  }, [bars, render, compare, replay]);
  useEffect(() => {
    if (zoom && plot) plot.chart.timeScale().fitContent();
  }, [zoom, plot]);
  return (
    <div
      className="price-plot"
      onPointerMove={(e) => {
        if (e.buttons === 1 && overlay) paint((n) => n + 1);
      }}
      onWheel={() => {
        if (overlay) requestAnimationFrame(() => paint((n) => n + 1));
      }}
    >
      <div className="price-canvas" ref={root} />
      {plot && overlay && <Overlay plot={plot} {...overlay} />}
      <div className="bar-values" ref={tooltip} />
    </div>
  );
}

export function Mini({ symbol, interval, options }: { symbol: string; interval: string; options: Options }) {
  const { series, error, older } = useSeries(symbol, interval);
  return (
    <section className="mini">
      <strong>
        {symbol} · {interval}
      </strong>
      {series ? (
        <Canvas data={series} older={older} options={options} reset={0} />
      ) : (
        <span>{error || '시세 조회 중'}</span>
      )}
    </section>
  );
}
