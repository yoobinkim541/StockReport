'use client';

import { useLayoutEffect, useRef, useState } from 'react';
import { ArrowDown, ArrowUpRight, BookOpen, ExternalLink } from 'lucide-react';
import { instruments, type Instrument } from './landing-data';
import { LandingScene } from './landing-scene';
import { LandingChart } from './landing-chart';
import { useTween } from './landing-motion';

const branch = (i: number) => `M0 50 C54 50 46 ${16.67 + 33.33 * i} 100 ${16.67 + 33.33 * i}`;

function Research({ stock }: { stock: Instrument }) {
  const [topic, setTopic] = useState(0);
  const selected = stock.topics[topic];
  return <div className="research panel">
    <div className="map" role="group" aria-label="AI 위키 관련 주제">
      <strong>{stock.ticker}</strong>
      <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
        {stock.topics.map(({ label }, i) => <path key={label} d={branch(i)} pathLength="1" className={i === topic ? 'selected' : ''} />)}
        <path key={topic} d={branch(topic)} pathLength="1" className="flow" />
      </svg>
      <div className="topics">
        {stock.topics.map(({ label }, i) => <button key={label} aria-pressed={i === topic} onClick={() => setTopic(i)}>{label}</button>)}
      </div>
    </div>
    <div className="document" aria-live="polite">
      <article key={selected.label}>
        <small><BookOpen size={16} />{stock.name} · {stock.period}</small>
        <h3>{selected.title}</h3>
        <p>{selected.text}</p>
        <a href={stock.source} target="_blank" rel="noopener noreferrer">실적 발표 원문 · {stock.report} <ExternalLink size={14} /></a>
      </article>
    </div>
  </div>;
}

function Exposure({ stock, weight, onWeight }: { stock: Instrument; weight: number; onWeight: (n: number) => void }) {
  const [move, setMove] = useState(-10);
  const [dragging, setDragging] = useState(false);
  const amount = weight === 0 ? 0 : 10_000_000 * weight * move / 10_000;
  // Ease keyboard steps; follow the thumb exactly while dragging.
  const shown = Math.round(useTween(amount, dragging) / 100) * 100;
  return <div className="panel exposure" onPointerDown={() => {
    setDragging(true);
    addEventListener('pointerup', () => setDragging(false), { once: true });
  }}>
    <div className="result">
      <div>가상 자산 1,000만 원의 평가손익</div>
      <output className={amount === 0 ? '' : amount > 0 ? 'up' : 'down'}>{shown > 0 && '+'}{shown.toLocaleString('ko-KR')}원</output>
    </div>
    <div className="allocation" aria-hidden="true"><div style={{ transform: `scaleX(${weight / 100})` }} /></div>
    <div className="allocation-label"><span>{stock.ticker} {weight}%</span><span>현금 {100 - weight}%</span></div>
    <label>종목 비중 <input type="range" min="0" max="100" value={weight} aria-valuetext={`${weight}%`} onChange={event => onWeight(event.currentTarget.valueAsNumber)} /><b>{weight}%</b></label>
    <label>주가 변동 <input type="range" min="-30" max="30" value={move} aria-valuetext={`${move}%`} onChange={event => setMove(event.currentTarget.valueAsNumber)} /><b>{move > 0 && '+'}{move}%</b></label>
    <small>현금 가치와 환율은 일정하며, 세금과 수수료는 제외합니다.</small>
  </div>;
}

export function LandingExperience() {
  const [selected, setSelected] = useState(0);
  const [weight, setWeight] = useState(30);
  const stock = instruments[selected];
  const selector = useRef<HTMLDivElement>(null);
  // Slide one highlight between the stock buttons instead of swapping backgrounds.
  useLayoutEffect(() => {
    const element = selector.current!;
    const place = () => {
      const button = element.querySelector<HTMLElement>('[aria-pressed=true]')!;
      element.style.setProperty('--pill-x', `${button.offsetLeft}px`);
      element.style.setProperty('--pill-w', `${button.offsetWidth}px`);
    };
    place();
    const observer = new ResizeObserver(place);
    observer.observe(element);
    return () => observer.disconnect();
  }, [selected]);
  return <>
    <section className="hero shell" aria-labelledby="intro" data-chapter="">
      <div className="intro">
        <h1 id="intro"><span className="line"><span>차트 너머,</span></span><span className="line"><span>투자의 근거<i>.</i></span></span></h1>
        <p>한국과 미국 주식의 흐름을 차트로 짚고,<br className="wide" /> AI 위키에서 기업 실적과 연결해 보세요.</p>
        <div className="actions">
          <a href="#platform" className="button-primary">직접 체험하기 <ArrowDown size={18} /></a>
          <a href="/bridge" data-app-link target="_blank" rel="noopener noreferrer" className="button-secondary">워크스페이스 열기 <ArrowUpRight size={18} /></a>
        </div>
      </div>
      <LandingScene stock={stock} weight={weight} />
    </section>
    <div className="demo" id="platform">
      <div className="shell">
        <div className="selector" role="group" aria-label="체험 종목 선택" ref={selector}>
          <i className="pill" aria-hidden="true" />
          <span>종목 선택</span>
          {instruments.map(({ name, ticker }, i) => <button key={ticker} aria-pressed={selected === i} onClick={() => setSelected(i)}>
            {name}<span>{ticker}</span>
          </button>)}
          <small>예시 데이터 · 로그인 없이 체험</small>
        </div>
        <section className="lesson" aria-labelledby="chart-title" data-chapter="platform" data-reveal>
          <div className="copy">
            <small>01 / 차트 분석</small>
            <h2 id="chart-title">어디서 흐름이<br />바뀌었을까?</h2>
            <p>{stock.name} 차트를 좌우로 훑어보세요. 첫 봉 대비 등락률이 바뀝니다. 이동평균선과 평행 채널을 켜고 끄며 추세를 비교해 보세요.</p>
            <a className="deep-link" href="/charts/fullview" target="_blank" rel="noopener noreferrer">차트 도구 열기 <ArrowUpRight size={16} /></a>
          </div>
          <LandingChart stock={stock} />
        </section>
        <section id="intelligence" className="lesson" aria-labelledby="wiki-title" data-chapter="intelligence" data-reveal>
          <div className="copy">
            <small>02 / AI 위키</small>
            <h2 id="wiki-title">실적을 이끈<br />사업은 무엇일까?</h2>
            <p>관계도에서 주제를 고르면 {stock.name}의 실적 발표를 정리한 문서가 열립니다. 숫자가 궁금하면 회사가 발표한 원문까지 따라가 보세요.</p>
            <a className="deep-link" href="/research" target="_blank" rel="noopener noreferrer">AI 리서치 열기 <ArrowUpRight size={16} /></a>
          </div>
          <Research key={stock.ticker} stock={stock} />
        </section>
        <section id="workflow" className="lesson" aria-labelledby="risk-title" data-chapter="workflow" data-reveal>
          <div className="copy">
            <small>03 / 포트폴리오</small>
            <h2 id="risk-title">내 계좌는 얼마나<br />움직일까?</h2>
            <p>{stock.name} 보유 비중과 주가 변동률을 바꿔 보세요. 같은 가격 변화도 종목에 얼마를 투자했는지에 따라 계좌에 미치는 영향이 달라집니다.</p>
            <a className="deep-link" href="/portfolio" target="_blank" rel="noopener noreferrer">포트폴리오 열기 <ArrowUpRight size={16} /></a>
          </div>
          <Exposure stock={stock} weight={weight} onWeight={setWeight} />
        </section>
      </div>
    </div>
  </>;
}
