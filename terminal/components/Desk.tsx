'use client';
import { useEffect, useState } from 'react';
import { RefreshCw, Send, Star, X } from 'lucide-react';
import Book, { TickerBook } from './Book';
import { PUBLIC, screenHref } from './mode';

type Row = { symbol?: string; cells: (number | string | null)[] };
type View = {
  stats?: Record<string, number | null>;
  tables?: { title: string; columns: string[]; rows: Row[] }[];
  note?: string;
  messages?: { role: string; text: string }[];
  canEdit?: boolean;
};
const names: Record<string, string> = {
  home: '자산과 시장',
  portfolio: '포트폴리오',
  watchlist: '관심종목',
  market: '시장·캘린더',
  'kr-etf': '국내 ETF',
  paper: '모의투자',
  agent: 'AI 콘솔',
  research: '리서치',
  ticker: '종목 분석',
};
const format = new Intl.NumberFormat('ko-KR', { maximumFractionDigits: 4 });
export default function Desk({ screen, symbol }: { screen: string; symbol: string }) {
  if (PUBLIC && ['home', 'portfolio', 'watchlist'].includes(screen)) return <Book screen={screen} />;
  return <ServerDesk screen={screen} symbol={symbol} />;
}
function ServerDesk({ screen, symbol }: { screen: string; symbol: string }) {
  const [market, setMarket] = useState('kr'),
    [serial, setSerial] = useState(0);
  const [data, setData] = useState<View>();
  const [error, setError] = useState(''),
    [busy, setBusy] = useState(false),
    [pending, setPending] = useState('');
  const endpoint = `/api/v1/desk/${screen}?${new URLSearchParams({ symbol, market })}`;
  useEffect(() => {
    const ctrl = new AbortController();
    setBusy(true);
    setError('');
    fetch(endpoint, { signal: ctrl.signal })
      .then(async (r) => {
        if (!r.ok)
          throw Error(
            r.status === 429
              ? '요청이 많습니다. 잠시 후 새로고침해 주세요.'
              : r.status === 401
                ? '세션이 만료됐습니다. 새로고침해 주세요.'
                : '자료를 불러오지 못했습니다.',
          );
        const result: View = await r.json();
        if (!ctrl.signal.aborted) setData(result);
      })
      .catch((e) => {
        if (!ctrl.signal.aborted) setError(e.message);
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setBusy(false);
      });
    return () => ctrl.abort();
  }, [endpoint, serial]);
  async function act(payload: Record<string, unknown>) {
    if (busy) return;
    setBusy(true);
    setError('');
    try {
      const r = await fetch(endpoint, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const result = await r.json();
      if (!r.ok) throw Error(result.error || '처리하지 못했습니다.');
      if (screen === 'agent') {
        setData({
          canEdit: data?.canEdit,
          messages: [
            { role: 'assistant', text: result.answer },
            { role: 'user', text: pending },
            ...(data?.messages || []),
          ],
        });
        setPending('');
      } else setSerial((n) => n + 1);
    } catch (e) {
      setError(e instanceof Error ? e.message : '요청 실패');
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="desk">
      <div className="desk-heading">
        <h1>{names[screen]}</h1>
        <button disabled={busy} title="새로고침" onClick={() => setSerial((n) => n + 1)}>
          <RefreshCw size={16} />
        </button>
        {screen === 'ticker' && (
          <>
            <a href={screenHref('chart', { symbol })}>차트 풀뷰</a>
            <a href={screenHref('wiki', { symbol })}>관련 위키</a>
          </>
        )}
        {screen === 'paper' &&
          ['kr', 'us'].map((key) => (
            <button
              key={key}
              disabled={busy}
              aria-pressed={key === market}
              onClick={() => {
                setData(undefined);
                setMarket(key);
              }}
            >
              {key === 'kr' ? '한국' : '미국'}
            </button>
          ))}
        {screen === 'research' && data?.canEdit && (
          <button disabled={busy} onClick={() => act({})}>
            스크리너 실행
          </button>
        )}
      </div>
      {screen === 'kr-etf' && (
        <div className="etf-links">
          {[
            ['069500.KS', 'KODEX 200'],
            ['360750.KS', 'TIGER 미국S&P500'],
            ['133690.KS', 'TIGER 미국나스닥100'],
          ].map(([ticker, label]) => (
            <a key={ticker} href={screenHref('kr-etf', { symbol: ticker })}>
              {label}
            </a>
          ))}
        </div>
      )}
      {screen === 'watchlist' && data?.canEdit && (
        <form
          className="action-row"
          onSubmit={(e) => {
            e.preventDefault();
            const fields = new FormData(e.currentTarget);
            void act({ action: 'add', symbol: fields.get('symbol'), folder: fields.get('folder') });
          }}
        >
          <input aria-label="종목" name="symbol" placeholder="종목명 또는 코드" required />
          <input name="folder" aria-label="폴더" placeholder="폴더" />
          <button disabled={busy}>
            <Star size={15} />
            추가
          </button>
        </form>
      )}
      {!PUBLIC && data && !data.canEdit && ['agent', 'research', 'watchlist'].includes(screen) && (
        <p>
          읽기 전용 · 변경은 <a href={`/${screen}?legacy=1`}>기존 화면</a>에서 할 수 있습니다.
        </p>
      )}
      {screen === 'agent' && data?.canEdit && (
        <form
          className="action-row"
          onSubmit={(e) => {
            e.preventDefault();
            void act({ question: pending });
          }}
        >
          <textarea
            value={pending}
            maxLength={4000}
            onChange={(e) => setPending(e.target.value)}
            placeholder="시장과 내 포트폴리오에 대해 물어보세요."
            required
          />
          <button disabled={busy || !pending.trim()}>
            <Send size={16} />
            보내기
          </button>
        </form>
      )}
      {busy && (
        <p role="status">
          {screen === 'agent' && pending ? '자료를 확인하고 답변을 작성하고 있습니다.' : '불러오는 중…'}
        </p>
      )}
      {error && <p role="alert">{error}</p>}
      {data?.note && <p>{data.note}</p>}
      {data?.stats && (
        <div className="figures">
          {Object.entries(data.stats).map(([title, v]) => (
            <div key={title}>
              <span>{title}</span>
              <strong>{v == null ? '—' : format.format(v)}</strong>
            </div>
          ))}
        </div>
      )}
      {PUBLIC && screen === 'ticker' && <TickerBook symbol={symbol} />}
      {data?.tables?.map((table) => (
        <section className="desk-table" key={table.title}>
          <h2>{table.title}</h2>
          {table.rows.length === 0 ? (
            <p>표시할 내역이 없습니다.</p>
          ) : (
            <div className="table-scroll">
              <table>
                <thead>
                  <tr>
                    {table.columns.map((col) => (
                      <th key={col}>{col}</th>
                    ))}
                    {screen === 'watchlist' && data.canEdit && <th>관리</th>}
                  </tr>
                </thead>
                <tbody>
                  {table.rows.map((row, index) => (
                    <tr key={index}>
                      {row.cells.map((cell, i) => {
                        const change =
                          typeof cell === 'number' && /손익|수익률|등락|괴리/.test(table.columns[i]);
                        const text = typeof cell === 'number' ? format.format(cell) : cell || '—';
                        return (
                          <td
                            key={i}
                            style={{
                              color: change ? (Number(cell) < 0 ? 'var(--down)' : 'var(--up)') : undefined,
                            }}
                          >
                            {row.symbol && i === 0 ? (
                              <a href={screenHref('ticker', { symbol: row.symbol })}>
                                {text} <small>{row.symbol}</small>
                              </a>
                            ) : (
                              text
                            )}
                          </td>
                        );
                      })}
                      {screen === 'watchlist' && data.canEdit && (
                        <td>
                          <button
                            title="관심종목 삭제"
                            disabled={busy}
                            onClick={() => {
                              if (confirm(`${row.symbol}을 관심종목에서 삭제할까요?`))
                                void act({ symbol: row.symbol, action: 'remove', confirmed: true });
                            }}
                          >
                            <X size={14} />
                          </button>
                        </td>
                      )}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      ))}
      {data?.messages?.map((m, i) => (
        <article className="conversation" key={i}>
          <b>{m.role === 'user' ? '나' : 'AI 콘솔'}</b>
          <div>{m.text}</div>
        </article>
      ))}
    </section>
  );
}
