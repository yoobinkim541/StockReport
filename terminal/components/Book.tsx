'use client';
import { useEffect, useMemo, useRef, useState } from 'react';
import { Download, Pencil, Star, Upload, X } from 'lucide-react';
import {
  type Quote,
  addWatch,
  exportBackup,
  importBackup,
  isKorean,
  isSymbol,
  removeHolding,
  removeWatch,
  setHolding,
  useBook,
} from './local';
import { screenHref } from './mode';

const number = new Intl.NumberFormat('ko-KR', { maximumFractionDigits: 2 });
const show = (v: number | null | undefined, digits?: number) =>
  v == null || !Number.isFinite(v)
    ? '—'
    : digits === undefined
      ? number.format(v)
      : v.toLocaleString('ko-KR', { maximumFractionDigits: digits });
const tone = (v: number | null | undefined) =>
  v == null || !Number.isFinite(v) ? undefined : { color: v < 0 ? 'var(--down)' : 'var(--up)' };
const FX = 'KRW=X';

function failure(e: unknown) {
  return e instanceof DOMException && e.name === 'QuotaExceededError'
    ? '브라우저 저장 공간이 부족합니다.'
    : e instanceof Error
      ? e.message
      : '저장하지 못했습니다.';
}

/** Quotes for the visitor's own symbols, refreshed while the tab is visible. */
export function useQuotes(symbols: string[]) {
  const key = [...new Set(symbols)].sort().join(',');
  const [quotes, setQuotes] = useState<Record<string, Quote>>({});
  const [error, setError] = useState('');
  useEffect(() => {
    if (!key) return;
    const ctrl = new AbortController();
    let timer: number;
    async function load() {
      if (!document.hidden) {
        try {
          const list = key.split(',');
          const parts = await Promise.all(
            Array.from({ length: Math.ceil(list.length / 50) }, async (_, i) => {
              const r = await fetch('/api/v1/quotes?symbols=' + list.slice(i * 50, i * 50 + 50).join(','), {
                signal: ctrl.signal,
              });
              if (!r.ok) throw Error(r.status === 429 ? '요청이 많습니다. 잠시 후 갱신합니다.' : '시세를 불러오지 못했습니다.');
              return (await r.json()).quotes as Record<string, Quote>;
            }),
          );
          if (!ctrl.signal.aborted) {
            setQuotes(Object.assign({}, ...parts));
            setError('');
          }
        } catch (e) {
          if (!ctrl.signal.aborted) setError(e instanceof Error ? e.message : '시세 오류');
        }
      }
      if (!ctrl.signal.aborted) timer = window.setTimeout(load, 60000);
    }
    void load();
    return () => {
      ctrl.abort();
      window.clearTimeout(timer);
    };
  }, [key]);
  return { quotes, error };
}

async function resolve(text: string) {
  const query = text.trim();
  const r = await fetch('/api/v1/search?q=' + encodeURIComponent(query));
  if (!r.ok) throw Error('종목을 찾지 못했습니다.');
  const found = await r.json();
  const symbol: string = found.symbol || found.matches?.[0]?.[0] || query.toUpperCase();
  if (!isSymbol(symbol)) throw Error('종목명 또는 코드를 확인하세요.');
  return symbol;
}

function usePositions() {
  const { holdings } = useBook();
  const symbols = useMemo(() => [...holdings.map((h) => h.symbol), FX], [holdings]);
  const { quotes, error } = useQuotes(holdings.length ? symbols : []);
  const fx = quotes[FX]?.price ?? null;
  const rows = holdings.map((h) => {
    const q = quotes[h.symbol];
    const price = q?.price ?? null;
    const value = price == null ? null : price * h.shares;
    const cost = h.avg * h.shares;
    const krw = (v: number | null) => (v == null ? null : isKorean(h.symbol) ? v : fx == null ? null : v * fx);
    return { ...h, q, price, value, pnl: value == null ? null : value - cost, cost, krw: krw(value), krwCost: krw(cost) };
  });
  const total = rows.every((r) => r.krw != null) ? rows.reduce((s, r) => s + r.krw!, 0) : null;
  const cost = rows.every((r) => r.krwCost != null) ? rows.reduce((s, r) => s + r.krwCost!, 0) : null;
  return { rows, total, cost, fx, error };
}

function Summary({ positions }: { positions: ReturnType<typeof usePositions> }) {
  const { total, cost, fx } = positions;
  const pnl = total == null || cost == null ? null : total - cost;
  return (
    <div className="figures">
      <div>
        <span>평가액 ₩</span>
        <strong>{show(total, 0)}</strong>
      </div>
      <div>
        <span>평가손익 ₩</span>
        <strong style={tone(pnl)}>{show(pnl, 0)}</strong>
      </div>
      <div>
        <span>수익률 %</span>
        <strong style={tone(pnl)}>{show(pnl != null && cost ? (pnl / cost) * 100 : null)}</strong>
      </div>
      <div>
        <span>원/달러</span>
        <strong>{show(fx)}</strong>
      </div>
    </div>
  );
}

function HoldingForm({ symbol }: { symbol?: string }) {
  const { holdings } = useBook();
  const [error, setError] = useState('');
  const form = useRef<HTMLFormElement>(null);
  const current = holdings.find((h) => h.symbol === symbol);
  return (
    <form
      ref={form}
      className="action-row"
      onSubmit={async (e) => {
        e.preventDefault();
        const fields = new FormData(e.currentTarget);
        const shares = Number(fields.get('shares')),
          avg = Number(fields.get('avg'));
        try {
          if (!(shares > 0) || !(avg >= 0)) throw Error('수량과 평균단가를 확인하세요.');
          setHolding({ symbol: symbol || (await resolve(String(fields.get('symbol')))), shares, avg });
          setError('');
          if (!symbol) form.current?.reset();
        } catch (err) {
          setError(failure(err));
        }
      }}
    >
      {!symbol && <input aria-label="종목" name="symbol" placeholder="종목명 또는 코드" required />}
      <input
        key={'s' + current?.shares}
        aria-label="수량"
        name="shares"
        type="number"
        min="0"
        step="any"
        placeholder="수량"
        defaultValue={current?.shares}
        required
      />
      <input
        key={'a' + current?.avg}
        aria-label="평균단가"
        name="avg"
        type="number"
        min="0"
        step="any"
        placeholder="평균단가"
        defaultValue={current?.avg}
        required
      />
      <button>{current ? '보유 수정' : '보유 추가'}</button>
      {current && (
        <button type="button" onClick={() => confirm(`${current.symbol} 보유 기록을 지울까요?`) && removeHolding(current.symbol)}>
          보유 삭제
        </button>
      )}
      {error && <p role="alert">{error}</p>}
    </form>
  );
}

function Holdings({ positions, edit }: { positions: ReturnType<typeof usePositions>; edit: boolean }) {
  const { rows, total } = positions;
  if (!rows.length)
    return <p>보유 종목을 추가하면 이 기기에서 평가액과 손익을 계산합니다. 서버에는 보내지 않습니다.</p>;
  return (
    <section className="desk-table">
      <h2>보유 종목</h2>
      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              {['종목', '수량', '평균단가', '현재가', '일간 %', '평가액', '평가손익', '수익률 %', '비중 %'].map((c) => (
                <th key={c}>{c}</th>
              ))}
              {edit && <th>관리</th>}
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.symbol}>
                <td>
                  <a href={screenHref('ticker', { symbol: r.symbol })}>
                    {r.q?.name || r.symbol} <small>{r.symbol}</small>
                  </a>
                </td>
                <td>{show(r.shares, 4)}</td>
                <td>{show(r.avg)}</td>
                <td>{show(r.price)}</td>
                <td style={tone(r.q?.change)}>{show(r.q?.change)}</td>
                <td>{show(r.value)}</td>
                <td style={tone(r.pnl)}>{show(r.pnl)}</td>
                <td style={tone(r.pnl)}>{show(r.pnl != null && r.cost ? (r.pnl / r.cost) * 100 : null)}</td>
                <td>{show(r.krw != null && total ? (r.krw / total) * 100 : null)}</td>
                {edit && (
                  <td>
                    <a title="수정" href={screenHref('ticker', { symbol: r.symbol })}>
                      <Pencil size={14} />
                    </a>
                    <button
                      title="보유 삭제"
                      onClick={() => confirm(`${r.symbol} 보유 기록을 지울까요?`) && removeHolding(r.symbol)}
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
    </section>
  );
}

function Watchlist() {
  const { watchlist } = useBook();
  const { quotes, error } = useQuotes(watchlist.map((w) => w.symbol));
  const [problem, setProblem] = useState('');
  const folders = [...new Set(watchlist.map((w) => w.folder))];
  return (
    <>
      <form
        className="action-row"
        onSubmit={async (e) => {
          e.preventDefault();
          const target = e.currentTarget;
          const fields = new FormData(target);
          try {
            addWatch(await resolve(String(fields.get('symbol'))), String(fields.get('folder') || ''));
            setProblem('');
            target.reset();
          } catch (err) {
            setProblem(failure(err));
          }
        }}
      >
        <input aria-label="종목" name="symbol" placeholder="종목명 또는 코드" required />
        <input name="folder" aria-label="폴더" placeholder="폴더" list="watch-folders" />
        <datalist id="watch-folders">
          {folders.map((f) => (
            <option key={f} value={f} />
          ))}
        </datalist>
        <button>
          <Star size={15} />
          추가
        </button>
      </form>
      {(problem || error) && <p role="alert">{problem || error}</p>}
      {!watchlist.length && <p>관심종목을 추가하면 이 기기에 저장됩니다.</p>}
      {folders.map((folder) => (
        <section className="desk-table" key={folder}>
          <h2>{folder}</h2>
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  {['종목', '현재가', '일간 %', '기준', '추가일', '관리'].map((c) => (
                    <th key={c}>{c}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {watchlist
                  .filter((w) => w.folder === folder)
                  .map((w) => {
                    const q = quotes[w.symbol];
                    return (
                      <tr key={w.symbol}>
                        <td>
                          <a href={screenHref('ticker', { symbol: w.symbol })}>
                            {q?.name || w.symbol} <small>{w.symbol}</small>
                          </a>
                        </td>
                        <td>{show(q?.price)}</td>
                        <td style={tone(q?.change)}>{show(q?.change)}</td>
                        <td>{q?.asOf || '—'}</td>
                        <td>{w.added}</td>
                        <td>
                          <button
                            title="관심종목 삭제"
                            onClick={() => confirm(`${w.symbol}을 관심종목에서 삭제할까요?`) && removeWatch(w.symbol)}
                          >
                            <X size={14} />
                          </button>
                        </td>
                      </tr>
                    );
                  })}
              </tbody>
            </table>
          </div>
        </section>
      ))}
    </>
  );
}

export function Backup() {
  const [message, setMessage] = useState('');
  const file = useRef<HTMLInputElement>(null);
  return (
    <div className="action-row backup">
      <button
        onClick={() => {
          const url = URL.createObjectURL(new Blob([exportBackup()], { type: 'application/json' }));
          const a = document.createElement('a');
          a.href = url;
          a.download = `stock-report-${new Date().toISOString().slice(0, 10)}.json`;
          a.click();
          URL.revokeObjectURL(url);
          setMessage('백업 파일을 내려받았습니다.');
        }}
      >
        <Download size={15} /> 백업 내보내기
      </button>
      <button onClick={() => file.current?.click()}>
        <Upload size={15} /> 백업 불러오기
      </button>
      <input
        ref={file}
        hidden
        type="file"
        accept="application/json,.json"
        onChange={async (e) => {
          const picked = e.target.files?.[0];
          e.target.value = '';
          if (!picked || !confirm('이 기기의 관심종목·보유·차트 그림을 백업 내용으로 바꿀까요?')) return;
          try {
            setMessage(`${importBackup(await picked.text())}개 항목을 불러왔습니다.`);
          } catch (err) {
            setMessage(err instanceof SyntaxError ? '백업 파일을 읽을 수 없습니다.' : failure(err));
          }
        }}
      />
      {message && <p role="status">{message}</p>}
    </div>
  );
}

const titles: Record<string, string> = { home: '내 자산', portfolio: '포트폴리오', watchlist: '관심종목' };

/** Home, portfolio and watchlist built from this browser's data plus public quotes. */
export default function Book({ screen }: { screen: string }) {
  const positions = usePositions();
  return (
    <section className="desk">
      <div className="desk-heading">
        <h1>{titles[screen]}</h1>
      </div>
      <p>
        관심종목·보유 종목·차트 그림은 이 브라우저에 저장됩니다. 로그인하면 이 브라우저에서 암호화한 사본만 서버에
        올라가 다른 기기와 맞춰집니다. <a href={screenHref('account')}>계정·동기화</a>
      </p>
      {positions.error && <p role="alert">{positions.error}</p>}
      {screen === 'watchlist' ? (
        <Watchlist />
      ) : (
        <>
          <Summary positions={positions} />
          {screen === 'portfolio' && <HoldingForm />}
          <Holdings positions={positions} edit={screen === 'portfolio'} />
          {screen === 'home' && (
            <p>
              <a href={screenHref('portfolio')}>보유 종목 관리</a> · <a href={screenHref('watchlist')}>관심종목</a> ·{' '}
              <a href={screenHref('market')}>시장·캘린더</a> · <a href={screenHref('account')}>로그인·동기화·백업</a>
            </p>
          )}
        </>
      )}
    </section>
  );
}

/** The visitor's own controls on a ticker page. */
export function TickerBook({ symbol }: { symbol: string }) {
  const { watchlist } = useBook();
  const watched = watchlist.some((w) => w.symbol === symbol);
  const [error, setError] = useState('');
  return (
    <section className="desk-table">
      <h2>내 기록 · 이 기기에 저장</h2>
      <div className="action-row">
        <button
          aria-pressed={watched}
          onClick={() => {
            try {
              if (watched) removeWatch(symbol);
              else addWatch(symbol, '기본');
              setError('');
            } catch (err) {
              setError(failure(err));
            }
          }}
        >
          <Star size={15} fill={watched ? 'currentColor' : 'none'} /> {watched ? '관심종목 해제' : '관심종목 추가'}
        </button>
      </div>
      <HoldingForm symbol={symbol} />
      {error && <p role="alert">{error}</p>}
    </section>
  );
}
