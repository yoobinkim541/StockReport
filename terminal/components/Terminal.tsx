'use client';

import { useEffect, useState } from 'react';
import dynamic from 'next/dynamic';
import { Activity, Search, Menu, Moon, Sun, ArrowUpRight, UserRound } from 'lucide-react';
import { intervals, markStart } from './series';
import { PUBLIC, brand, screenHref } from './mode';
import { getLink, startSync, useSync } from './sync';

const Chart = dynamic(() => import('./Chart'), { ssr: false });
const Wiki = dynamic(() => import('./Wiki'), { ssr: false });
const Desk = dynamic(() => import('./Desk'), { ssr: false });
const Account = dynamic(() => import('./Account'), { ssr: false });
const MarketBoard = dynamic(() => import('./Market'), { ssr: false });
const Heatmap = dynamic(() => import('./Market').then((m) => m.Heatmap), { ssr: false });
const Analysis = dynamic(() => import('./Analysis'), { ssr: false });
const all: Record<string, string> = {
  home: '홈',
  portfolio: '포트폴리오',
  watchlist: '관심종목',
  ticker: '종목 분석',
  chart: '차트 풀뷰',
  'kr-etf': '국내 ETF',
  market: '시장·캘린더',
  paper: '모의투자',
  research: '리서치',
  agent: 'AI 콘솔',
  wiki: 'AI 위키',
};
const screens = PUBLIC
  ? {
      ...Object.fromEntries(Object.entries(all).filter(([key]) => key !== 'paper' && key !== 'agent')),
      account: '계정·동기화',
    }
  : all;

type Location = { symbol: string; interval: string };
function getLocation(): Location {
  const params = new URLSearchParams(window.location.search);
  const interval = params.get('interval') || '1d';
  return {
    symbol: params.get('symbol')?.trim().toUpperCase() || 'AAPL',
    interval: Object.hasOwn(intervals, interval) ? interval : '1d',
  };
}

export default function Terminal({ screen }: { screen: string }) {
  const [where, setWhere] = useState<Location>();
  const [light, setLight] = useState(false);
  const [menu, setMenu] = useState(false);
  const [search, setSearch] = useState('');
  const [matches, setMatches] = useState<[string, string][]>([]);
  const [error, setError] = useState('');
  const sync = useSync();
  useEffect(() => (PUBLIC ? startSync() : undefined), []);
  useEffect(() => {
    const pop = () => setWhere(getLocation());
    pop();
    setLight(document.cookie.split('; ').includes('tn_theme=light'));
    window.addEventListener('popstate', pop);
    return () => window.removeEventListener('popstate', pop);
  }, []);
  useEffect(() => {
    setError('');
    setMatches([]);
    if (!search.trim()) return;
    const ctrl = new AbortController();
    const timer = setTimeout(async () => {
      try {
        const r = await fetch('/api/v1/search?q=' + encodeURIComponent(search), { signal: ctrl.signal });
        if (!r.ok) throw Error();
        const result = await r.json();
        const list: [string, string][] = result.matches;
        if (result.symbol && list[0]?.[0] !== result.symbol) list.unshift([result.symbol, search]);
        if (!ctrl.signal.aborted) {
          setMatches(list);
          if (!list.length) setError('종목을 찾지 못했습니다.');
        }
      } catch {
        if (!ctrl.signal.aborted)
          setError(PUBLIC ? '검색 실패 · 잠시 후 다시 시도하세요.' : '검색 실패 · 새로고침 후 로그인하세요.');
      }
    }, 100);
    return () => {
      ctrl.abort();
      clearTimeout(timer);
    };
  }, [search]);
  if (!where) return <div className="boot">{brand}</div>;
  const { symbol, interval } = where;
  const href = (key: string, next = where) => screenHref(key, next);
  function navigate(next: Location) {
    setSearch('');
    setMenu(false);
    if (!['chart', 'ticker', 'wiki', 'kr-etf'].includes(screen)) {
      window.location.assign(href('ticker', next));
      return;
    }
    markStart();
    window.history.pushState(null, '', href(screen, next));
    setWhere(next);
  }
  const chart = (
    <Chart
      symbol={symbol}
      interval={interval}
      change={(tf) => navigate({ symbol, interval: tf })}
      light={light}
    />
  );
  return (
    <div
      className={'terminal' + (light ? ' daylight' : '')}
      onKeyDown={(e) => {
        if (e.key === 'Escape') {
          setMenu(false);
          setSearch('');
        }
      }}
    >
      <header className="topbar">
        <button
          className="menu-key"
          aria-expanded={menu}
          onClick={() => setMenu(!menu)}
          aria-label="화면 선택"
        >
          <Menu size={19} />
          <b>{screens[screen]}</b>
        </button>
        <a className="wordmark" href={href('home')}>
          <Activity size={20} /> {brand}
        </a>
        <nav>
          {['watchlist', 'ticker', 'chart', 'wiki'].map((key) => (
            <a key={key} aria-current={screen === key ? 'page' : undefined} href={href(key)}>
              {screens[key]}
            </a>
          ))}
        </nav>
        <form
          className="finder"
          onSubmit={(e) => {
            e.preventDefault();
            const code = matches[0]?.[0];
            if (code) navigate({ symbol: code, interval });
            else if (/^[A-Za-z0-9.^=-]+$/.test(search.trim()))
              navigate({ symbol: search.trim().toUpperCase(), interval });
          }}
        >
          <Search size={16} />
          <input
            value={search}
            aria-label="종목 전환"
            autoComplete="off"
            placeholder="종목명 또는 코드"
            onChange={(e) => {
              setMatches([]);
              setSearch(e.target.value);
            }}
          />
          {search && (
            <div className="choices">
              {error ||
                matches.map(([s, n], i) => (
                  <button type="button" key={s + i} onClick={() => navigate({ symbol: s, interval })}>
                    <b>{s}</b>
                    {n}
                  </button>
                ))}
            </div>
          )}
        </form>
        <button
          title={light ? '다크 모드' : '라이트 모드'}
          onClick={() => {
            document.cookie = `tn_theme=${light ? 'dark' : 'light'}; path=/; max-age=31536000; SameSite=Lax`;
            setLight(!light);
          }}
        >
          {light ? <Moon size={17} /> : <Sun size={17} />}
        </button>
        {PUBLIC ? (
          <a
            className="old-ui"
            href={href('account')}
            aria-current={screen === 'account' ? 'page' : undefined}
            title={sync.state === 'error' ? sync.message : '계정·동기화'}
          >
            <UserRound size={15} />
            {(() => {
              const link = getLink();
              return link?.mode === 'account' ? link.email.split('@')[0] : link ? '동기화' : '로그인';
            })()}
          </a>
        ) : (
          <a className="old-ui" href={`/${screen === 'home' ? '' : screen}?legacy=1`} title="기존 화면 열기">
            기존 화면 <ArrowUpRight size={14} />
          </a>
        )}
        {menu && (
          <>
            <button className="veil" aria-label="메뉴 닫기" onClick={() => setMenu(false)} />
            <div className="choices menu">
              {Object.entries(screens).map(([key, label]) => (
                <a key={key} href={href(key)} aria-current={screen === key ? 'page' : undefined}>
                  {label}
                </a>
              ))}
            </div>
          </>
        )}
      </header>
      <main className={'workspace ' + screen}>
        {screen === 'chart' ? (
          chart
        ) : screen === 'wiki' ? (
          <Wiki key={symbol} symbol={symbol} />
        ) : screen === 'account' ? (
          <Account />
        ) : screen === 'ticker' ? (
          <div className="analysis-scroll">
            <div className="ticker-chart">{chart}</div>
            <Analysis key={symbol} symbol={symbol} />
            <Desk key={symbol} {...{ screen, symbol }} />
          </div>
        ) : screen === 'home' || screen === 'market' ? (
          <div className="analysis-scroll">
            {screen === 'home' && <MarketBoard />}
            <Heatmap />
            <Desk key={symbol} {...{ screen, symbol }} />
          </div>
        ) : (
          <Desk key={symbol} {...{ screen, symbol }} />
        )}
      </main>
    </div>
  );
}
