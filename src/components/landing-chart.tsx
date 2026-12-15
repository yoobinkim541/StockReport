'use client';

import { useState, useMemo } from 'react';
import { Maximize2 } from 'lucide-react';
import { price, type Instrument } from './landing-data';
import { useTween } from './landing-motion';

const periods = [
  { label: '1일', bars: 16 }, { label: '1주', bars: 36 }, { label: '1개월', bars: 64 },
];
const width = 720;

function plot(stock: Instrument, period: number) {
  const values = stock.prices.slice(-periods[period].bars);
  const min = Math.min(...values);
  const scale = 184 / (Math.max(...values) - min);
  const y = (price: number) => 228 - (price - min) * scale;
  const step = width / values.length;
  const x = (i: number) => (i + .5) * step;
  const slope = (y(values.at(-1)!) - y(values[0])) / (values.length - 1);
  const intercepts = values.map((value, i) => y(value) - slope * i);
  const top = Math.min(...intercepts);
  const bottom = Math.max(...intercepts);
  const height = slope * (values.length - 1);
  const channel = `M${x(0)} ${top} l${width - step} ${height} v${bottom - top} l${step - width} ${-height} Z`;
  let average = '';
  let total = 0;
  const candles = values.map((close, i) => {
    total += close - (values[i - 5] ?? 0);
    if (i >= 4) average += `${i === 4 ? 'M' : 'L'}${x(i)} ${y(total / 5)}`;
    const previous = values[i - 1] ?? close;
    const openY = y(previous);
    const closeY = y(close);
    const high = Math.min(openY, closeY);
    const low = Math.max(openY, closeY);
    return <g key={i} className={close >= previous ? 'up' : 'down'} style={{ '--i': i } as React.CSSProperties}>
      <path d={`M${x(i)} ${high - 4 - (i * 7) % 12} V${low + 4 + i % 8}`} stroke="currentColor" />
      <rect x={x(i) - step * .32} y={high} width={step * .64} height={Math.max(2, low - high)} fill="currentColor" />
    </g>;
  });
  return { values, x, y, candles, average, channel };
}

export function LandingChart({ stock }: { stock: Instrument }) {
  const [period, setPeriod] = useState(2);
  const [cursor, setCursor] = useState<number | null>(null);
  const [showAverage, setShowAverage] = useState(true);
  const [showChannel, setShowChannel] = useState(true);
  const { values, x, y, candles, average, channel } = useMemo(() => plot(stock, period), [stock, period]);
  const last = values.length - 1;
  const index = cursor ?? last;
  const current = values[index];
  const change = (current / values[0] - 1) * 100;
  const description = `${index + 1}번째 봉, ${price(current, stock)}`;
  // Scrubbing follows the cursor exactly; releasing it or changing the period eases back.
  const easedPrice = useTween(current, cursor !== null, stock.ticker);
  const easedChange = useTween(change, cursor !== null, stock.ticker);
  const shownPrice = stock.currency === 'KRW' ? Math.round(easedPrice) : easedPrice;
  return <div className="chart panel">
    <div className="panel-head">
      <div className="quote"><strong>{price(shownPrice, stock)}</strong>
        <span className={change >= 0 ? 'up' : 'down'}>{easedChange > 0.005 && '+'}{easedChange.toFixed(2)}%</span>
      </div>
      <div className="periods" role="group" aria-label="조회 기간">
        {periods.map(({ label }, i) => <button key={label} aria-pressed={period === i} onClick={() => { setCursor(null); setPeriod(i); }}>{label}</button>)}
      </div>
      <a href="/charts/fullview" className="expand" aria-label="차트 풀뷰 열기 (새 탭)" target="_blank" rel="noopener noreferrer"><Maximize2 size={16} /></a>
    </div>
    <div className="plot" onPointerMove={event => {
      if (event.pointerType !== 'mouse') return;
      const bounds = event.currentTarget.getBoundingClientRect();
      setCursor(Math.max(0, Math.min(last, Math.floor((event.clientX - bounds.left) / bounds.width * values.length))));
    }}>
      <svg viewBox="0 0 720 268" preserveAspectRatio="none" aria-hidden="true">
        <path className="grid" d="M0 44H720 M0 104H720 M0 164H720 M0 224H720 M120 0V268 M240 0V268 M360 0V268 M480 0V268 M600 0V268" />
        {showChannel && <path className="channel" key={`channel-${period}`} d={channel} pathLength="1" />}
        <g className="candles" key={`${stock.ticker}-${period}`}>{candles}</g>
        {showAverage && <path className="average" key={period} d={average} pathLength="1" />}
        <path className="crosshair" d={`M0 ${y(current)} H720 M${x(index)} 0V268`} />
      </svg>
      <input type="range" aria-label="차트 봉 탐색" min={0} max={last} value={index} aria-valuetext={description} onChange={event => setCursor(event.currentTarget.valueAsNumber)} />
    </div>
    <div className="chart-foot">
      <button aria-pressed={showAverage} onClick={() => setShowAverage(!showAverage)}>이동평균 5</button>
      <button aria-pressed={showChannel} onClick={() => setShowChannel(!showChannel)}>평행 채널</button>
      <span>{index + 1} / {values.length}봉</span>
    </div>
  </div>;
}
