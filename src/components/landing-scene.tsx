'use client';

import { memo, useEffect, useRef, useState } from 'react';
import { ArrowDownRight, Pause, Play } from 'lucide-react';
import { chapters, price, type Instrument } from './landing-data';

const strands = 45;
const samples = 64;
const wave = (t: number) => Math.sin(t * Math.PI);

// Each strand keeps the same number and order of vertices across all three scenes.
// The browser interpolates the SVG paths, so there is no JS frame loop.
function contours(scene: number, prices: number[]) {
  const low = Math.min(...prices);
  const span = Math.max(...prices) - low;
  return Array.from({ length: strands }, (_, row) => {
    const depth = row / (strands - 1);
    const branch = Math.floor(row / 15) - 1;
    const layer = (row % 15) / 14;
    const point = (t: number, i: number) => {
      if (scene === 0) {
        const value = (prices[i] - low) / span;
        const x = 20 + t * 684 + depth * (44 - t * 80);
        const y = 322 - value * 254 + depth * (60 + value * 148) + wave(depth) * (wave(t * 5) * 42 - 32 * wave(t * 2));
        return [x, y];
      }
      if (scene === 1) {
        const bend = t * t * (3 - 2 * t);
        return [96 + 512 * t, 224 + branch * 148 * bend + wave(t) * (wave(2 * t + layer) * 52 + branch * 32)];
      }
      const angle = 2 * Math.PI * t;
      const r = 156 + 34 * wave(depth * 2) + wave(angle / Math.PI * 3 + depth * 2) * 16;
      return [384 + Math.cos(angle) * r + (depth - .5) * 76, 222 + Math.sin(angle) * r * .94];
    };
    let d = '';
    for (let i = 0; i < samples; i++) {
      const [x, y] = point(i / (samples - 1), i);
      d += `${i ? 'L' : 'M'}${Math.round(x)} ${Math.round(y)}`;
    }
    return d;
  });
}

const Sculpture = memo(function Sculpture({ scene, stock, weight }: { scene: number; stock: Instrument; weight: number }) {
  const lines = contours(scene, stock.prices);
  const close = stock.prices.at(-1)!;
  const low = Math.min(...stock.prices);
  const y = 322 - (close - low) / (Math.max(...stock.prices) - low) * 254;
  return <svg className="sculpture" viewBox="0 0 768 448" aria-hidden="true">
    <g className="strands" fill="none" strokeLinejoin="round">
      {lines.map((d, index) => <path key={index} d={d} pathLength="1" strokeWidth={index === 0 ? 2.6 : 1}
        strokeOpacity={scene === 0 ? .94 - index * .019 : .34 + .36 * wave(index / strands)} />)}
    </g>
    <g key={`${scene}-${stock.ticker}`} className="annotations">
      {scene === 0 && <>
        <path d={`M704 ${y} V392 M20 392 H704`} stroke="currentColor" strokeDasharray="2 5" opacity=".45" />
        <circle cx="704" cy={y} r="7" className="ping" />
        <circle cx="704" cy={y} r="7" className="pin" />
        <text x="704" y="48" textAnchor="end" className="figure">{price(close, stock)}</text>
        <text x="20" y="426">{stock.ticker} · {stock.market}</text><text x="704" y="426" textAnchor="end">예시 시세</text>
      </>}
      {scene === 1 && <>
        <circle cx="96" cy="224" r="9" className="pin" />
        <text x="96" y="190" className="figure" textAnchor="middle">{stock.ticker}</text>
        {stock.topics.map((topic, index) => <g key={topic.label} transform={`translate(608 ${76 + 148 * index})`}>
          <circle r="6" className="pin" /><text x="22" y="8" className="node-label">{topic.label}</text>
        </g>)}
      </>}
      {scene === 2 && <g textAnchor="middle"><text x="384" y="200">{stock.ticker} 보유 비중</text>
        <text x="384" y="262" className="weight">{weight}%</text>
        <circle cx="384" cy="222" r="99" fill="none" stroke="currentColor" opacity=".22" />
        <circle cx="384" cy="222" r="99" transform="rotate(-90 384 222)" fill="none" pathLength="100" stroke="var(--lime)" strokeWidth="4" strokeDasharray={`${weight} 100`} />
      </g>}
    </g>
  </svg>;
});

export function LandingScene({ stock, weight }: { stock: Instrument; weight: number }) {
  const stage = useRef<HTMLDivElement>(null);
  const [scene, setScene] = useState(0);
  const [visible, setVisible] = useState(false);
  const [playing, setPlaying] = useState(false);

  useEffect(() => {
    const preference = matchMedia('(prefers-reduced-motion: reduce)');
    const sync = () => setPlaying(!preference.matches);
    sync();
    preference.addEventListener('change', sync);
    const observer = new IntersectionObserver(([entry]) => setVisible(entry.isIntersecting));
    observer.observe(stage.current!);
    return () => {
      observer.disconnect();
      preference.removeEventListener('change', sync);
    };
  }, []);

  const chapter = chapters[scene];
  const frame = useRef(0);
  // Tilt toward a mouse pointer through CSS variables; no re-render per move.
  const tilt = (x: number, y: number) => {
    cancelAnimationFrame(frame.current);
    frame.current = requestAnimationFrame(() => {
      stage.current!.style.setProperty('--tx', x.toFixed(3));
      stage.current!.style.setProperty('--ty', y.toFixed(3));
    });
  };
  return <div className="story" ref={stage} data-playing={visible && playing}>
    <a className="stage" href={`#${chapter.id}`} aria-label={`${stock.name} ${chapter.label} 체험으로 이동`}
      onPointerMove={event => {
        if (event.pointerType !== 'mouse') return;
        const bounds = event.currentTarget.getBoundingClientRect();
        tilt((event.clientX - bounds.left) / bounds.width - .5, (event.clientY - bounds.top) / bounds.height - .5);
      }}
      onPointerLeave={() => tilt(0, 0)}>
      <Sculpture scene={scene} stock={stock} weight={weight} />
      <ArrowDownRight className="stage-arrow" size={24} />
    </a>
    <div className="chapters" role="group" aria-label="서비스 소개 장면">
      {chapters.map(({ id, label }, index) => <button key={id} aria-pressed={scene === index}
        onClick={() => { setPlaying(false); setScene(index); }}>
        {scene === index && <span className="progress" onAnimationEnd={() => {
          if (scene === chapters.length - 1) setPlaying(false);
          setScene((scene + 1) % chapters.length);
        }} />}
        <span className="chapter-number">0{index + 1}</span>{label}
      </button>)}
      <button className="play" onClick={() => setPlaying(!playing)} aria-label={playing ? '모션 일시정지' : '모션 재생'}>
        {playing ? <Pause size={18} /> : <Play size={18} />}
      </button>
    </div>
  </div>;
}
