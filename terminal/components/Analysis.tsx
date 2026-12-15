'use client';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { AlertTriangle, RefreshCw } from 'lucide-react';

type Tone = 'up' | 'down' | 'warn' | null;
type Stat = { label: string; value: string; tone?: Tone; hint?: string };
type Cell = string | number | null;
type Table = { title?: string; columns: string[]; rows: Cell[][] };
type Level = { label: string; price: number; kind: 'support' | 'resistance' | 'value' };
type Gauge = { label: string; value: number; min: number; max: number; zones?: { to: number; label: string }[] };
type Section = {
  id: string;
  title: string;
  note?: string;
  stats?: Stat[];
  tables?: Table[];
  levels?: Level[];
  gauge?: Gauge;
};
type Report = { symbol: string; name: string; kind: string; asOf: string; sections: Section[] };

const TIMEOUT_MS = 45_000;
const KIND_LABEL: Record<Level['kind'], string> = { support: '지지', resistance: '저항', value: '기준' };

function progress(sec: number) {
  if (sec < 3) return '분석 데이터를 불러오는 중입니다…';
  if (sec < 8) return '기술·재무 지표를 계산하고 있습니다…';
  if (sec < 20) return '처음 조회하는 종목은 10초 이상 걸릴 수 있습니다…';
  return '응답이 늦어지고 있습니다. 잠시만 더 기다려 주세요…';
}

function fmtPrice(p: number) {
  return p.toLocaleString('ko-KR', { maximumFractionDigits: Math.abs(p) >= 1000 ? 0 : 2 });
}

function fmtCell(c: Cell) {
  if (c === null || c === undefined || c === '') return '–';
  return typeof c === 'number' ? c.toLocaleString('ko-KR', { maximumFractionDigits: 4 }) : c;
}

const NUMERIC = /^[+\-−]?\(?[\d,]+(\.\d+)?\)?\s*(%|x|배|원|억|조|만|[A-Za-z]{0,3})?$/;
const BLANK = /^(–|-)?$/;

function cellTone(c: Cell): Tone {
  if (typeof c === 'number') return c < 0 ? 'down' : null;
  if (typeof c !== 'string') return null;
  const t = c.trim();
  if (/^\+\d/.test(t)) return 'up';
  if (/^[-−]\d/.test(t)) return 'down';
  return null;
}

function Skeleton({ seconds }: { seconds: number }) {
  return (
    <div className="an-wrap" aria-busy="true">
      <div className="an-loading" role="status">
        <span className="an-spinner" aria-hidden />
        {progress(seconds)}
        {seconds >= 1 && <small>{seconds}초</small>}
      </div>
      <div className="an-nav an-skel-nav" aria-hidden>
        {[56, 72, 64, 80, 60].map((w, i) => (
          <i key={i} className="an-skel" style={{ width: w }} />
        ))}
      </div>
      {[0, 1].map((s) => (
        <div key={s} className="an-section" aria-hidden>
          <i className="an-skel an-skel-title" />
          <div className="an-stats">
            {Array.from({ length: 6 }, (_, i) => (
              <i key={i} className="an-skel an-skel-card" />
            ))}
          </div>
        </div>
      ))}
    </div>
  );
}

function Stats({ stats }: { stats: Stat[] }) {
  return (
    <div className="an-stats">
      {stats.map((s, i) => (
        <div key={i} className={'an-card' + (s.tone ? ' tone-' + s.tone : '')} title={s.hint}>
          <span className="an-label">{s.label}</span>
          <b className="an-value">{s.value}</b>
          {s.hint && <small className="an-hint">{s.hint}</small>}
        </div>
      ))}
    </div>
  );
}

function BulletTable({ table }: { table: Table }) {
  return (
    <div className="an-table-block">
      {table.title && <h4>{table.title}</h4>}
      <ul className="an-bullets">
        {table.rows.map((r, i) => (
          <li key={i}>{fmtCell(r[0] ?? null)}</li>
        ))}
      </ul>
    </div>
  );
}

function DataTable({ table }: { table: Table }) {
  const numeric = useMemo(
    () =>
      table.columns.map(
        (_, c) =>
          c > 0 &&
          table.rows.every((r) => {
            const v = r[c] ?? null;
            return v === null || typeof v === 'number' || BLANK.test(v) || NUMERIC.test(v.trim());
          }),
      ),
    [table],
  );
  return (
    <div className="an-table-block">
      {table.title && <h4>{table.title}</h4>}
      <div className="an-table-scroll">
        <table className="an-table">
          <thead>
            <tr>
              {table.columns.map((c, i) => (
                <th key={i} className={numeric[i] ? 'num' : undefined}>
                  {c}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {table.rows.map((row, r) => (
              <tr key={r}>
                {table.columns.map((_, c) => {
                  const cell = row[c] ?? null;
                  const tone = numeric[c] ? cellTone(cell) : null;
                  return (
                    <td key={c} className={(numeric[c] ? 'num' : '') + (tone ? ' tone-' + tone : '')}>
                      {fmtCell(cell)}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function Ladder({ levels }: { levels: Level[] }) {
  const items = useMemo(() => {
    const sorted = [...levels].sort((a, b) => a.price - b.price);
    const lo = sorted[0].price;
    const hi = sorted[sorted.length - 1].price;
    const span = hi - lo || Math.abs(hi) * 0.02 || 1;
    const min = lo - span * 0.08;
    const width = span * 1.16;
    // Two label lanes; in priority order (support/resistance first, then input order)
    // a label that fits neither lane is dropped (the list below still shows it).
    const laneXs: number[][] = [[], []];
    const lane = new Map<Level, number>();
    const priority = [...sorted].sort((a, b) => +(a.kind === 'value') - +(b.kind === 'value'));
    for (const l of priority) {
      const x = ((l.price - min) / width) * 100;
      const i = laneXs.findIndex((xs) => xs.every((o) => Math.abs(x - o) > 16));
      if (i >= 0) {
        laneXs[i].push(x);
        lane.set(l, i);
      }
    }
    const placed = sorted.map((l) => ({ ...l, x: ((l.price - min) / width) * 100, lane: lane.get(l) ?? -1 }));
    return { placed, lanes: laneXs.filter((xs) => xs.length).length };
  }, [levels]);
  const desc = [...items.placed].reverse();
  return (
    <div className="an-levels">
      <div className="an-ladder" style={{ height: 44 + items.lanes * 34 }}>
        <div className="an-track" />
        {items.placed.map((l, i) => (
          <div
            key={i}
            className={'an-mark ' + l.kind}
            style={{ left: l.x + '%', ['--lane' as string]: l.lane }}
            title={`${l.label} ${fmtPrice(l.price)}`}
          >
            <i className="an-dot" />
            {l.lane >= 0 && (
              <>
                <span className="an-stem" style={{ height: 8 + l.lane * 34 }} />
                <span className={'an-tag' + (l.x < 14 ? ' l' : l.x > 86 ? ' r' : '')} style={{ top: 28 + l.lane * 34 }}>
                  {l.label}
                  <b>{fmtPrice(l.price)}</b>
                </span>
              </>
            )}
          </div>
        ))}
      </div>
      <ul className="an-level-list">
        {desc.map((l, i) => (
          <li key={i} className={l.kind}>
            <em>{KIND_LABEL[l.kind]}</em>
            <span>{l.label}</span>
            <b>{fmtPrice(l.price)}</b>
          </li>
        ))}
      </ul>
    </div>
  );
}

function GaugeMeter({ gauge }: { gauge: Gauge }) {
  const { min, max } = gauge;
  const range = max - min || 1;
  const pos = (v: number) => Math.max(0, Math.min(100, ((v - min) / range) * 100));
  const zones = useMemo(() => {
    const raw = gauge.zones?.length ? [...gauge.zones].sort((a, b) => a.to - b.to) : [{ to: max, label: '' }];
    let from = min;
    return raw.map((z, i, arr) => {
      const to = Math.min(Math.max(z.to, from), max);
      const out = { label: z.label, from, to, mix: arr.length > 1 ? (i / (arr.length - 1)) * 100 : 50 };
      from = to;
      return out;
    });
  }, [gauge.zones, min, max]);
  const at = pos(gauge.value);
  const active = zones.findIndex((z, i) => gauge.value <= z.to || i === zones.length - 1);
  return (
    <div className="an-gauge">
      <div className="an-gauge-head">
        <span>{gauge.label}</span>
        <b>{gauge.value.toLocaleString('ko-KR', { maximumFractionDigits: 2 })}</b>
        {zones[active]?.label && <em>{zones[active].label}</em>}
      </div>
      <div className="an-meter" role="meter" aria-valuemin={min} aria-valuemax={max} aria-valuenow={gauge.value}>
        {zones.map((z, i) => (
          <i
            key={i}
            className={i === active ? 'on' : undefined}
            style={{
              left: pos(z.from) + '%',
              width: pos(z.to) - pos(z.from) + '%',
              background: `color-mix(in srgb, var(--up) ${z.mix}%, var(--down))`,
            }}
          />
        ))}
        <span className="an-needle" style={{ left: at + '%' }} />
      </div>
      <div className="an-zones">
        {zones.map(
          (z, i) =>
            z.label && (
              <span
                key={i}
                className={i === active ? 'on' : undefined}
                style={{ left: (pos(z.from) + pos(z.to)) / 2 + '%' }}
              >
                {z.label}
              </span>
            ),
        )}
      </div>
      <div className="an-bounds">
        <span>{min}</span>
        <span>{max}</span>
      </div>
    </div>
  );
}

function SectionView({ section }: { section: Section }) {
  return (
    <section id={'an-' + section.id} className="an-section">
      <h3>{section.title}</h3>
      {section.note && <p className="an-note">{section.note}</p>}
      {section.gauge && <GaugeMeter gauge={section.gauge} />}
      {!!section.stats?.length && <Stats stats={section.stats} />}
      {!!section.levels?.length && <Ladder levels={section.levels} />}
      {section.tables?.map((t, i) =>
        t.columns.length === 1 ? <BulletTable key={i} table={t} /> : <DataTable key={i} table={t} />,
      )}
    </section>
  );
}

export default function Analysis({ symbol }: { symbol: string }) {
  const [report, setReport] = useState<Report>();
  const [error, setError] = useState('');
  const [seconds, setSeconds] = useState(0);
  const [attempt, setAttempt] = useState(0);
  const [active, setActive] = useState('');
  const navRef = useRef<HTMLElement>(null);

  useEffect(() => {
    const ctrl = new AbortController();
    let timedOut = false;
    const timer = setTimeout(() => {
      timedOut = true;
      ctrl.abort();
    }, TIMEOUT_MS);
    const tick = setInterval(() => setSeconds((s) => s + 1), 1000);
    setReport(undefined);
    setError('');
    setSeconds(0);
    fetch('/api/v1/analysis/' + encodeURIComponent(symbol), { signal: ctrl.signal })
      .then(async (r) => {
        if (!r.ok) throw new Error(r.status === 404 ? '이 종목은 분석 정보가 없습니다.' : `분석을 불러오지 못했습니다 (${r.status}).`);
        return (await r.json()) as Report;
      })
      .then(setReport)
      .catch((e: Error) => {
        if (e.name === 'AbortError') {
          if (timedOut) setError('응답 시간이 초과되었습니다.');
          return;
        }
        setError(e.message || '분석을 불러오지 못했습니다.');
      })
      .finally(() => {
        clearTimeout(timer);
        clearInterval(tick);
      });
    return () => {
      clearTimeout(timer);
      clearInterval(tick);
      ctrl.abort();
    };
  }, [symbol, attempt]);

  const sections = useMemo(
    () => report?.sections.filter((s) => s.gauge || s.stats?.length || s.levels?.length || s.tables?.length) ?? [],
    [report],
  );

  useEffect(() => {
    if (!sections.length) return;
    setActive(sections[0].id);
    const seen = new Map<string, boolean>();
    const io = new IntersectionObserver(
      (entries) => {
        for (const e of entries) seen.set(e.target.id.slice(3), e.isIntersecting);
        const first = sections.find((s) => seen.get(s.id));
        if (first) setActive(first.id);
      },
      { rootMargin: '-52px 0px -65% 0px' },
    );
    for (const s of sections) {
      const el = document.getElementById('an-' + s.id);
      if (el) io.observe(el);
    }
    return () => io.disconnect();
  }, [sections]);

  useEffect(() => {
    const nav = navRef.current;
    const chip = nav?.querySelector<HTMLElement>('.on');
    if (nav && chip) nav.scrollTo({ left: chip.offsetLeft - nav.clientWidth / 2 + chip.offsetWidth / 2, behavior: 'smooth' });
  }, [active]);

  const jump = useCallback((id: string) => {
    setActive(id);
    document.getElementById('an-' + id)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }, []);

  if (error)
    return (
      <div className="an-wrap">
        <div className="an-error" role="alert">
          <AlertTriangle size={18} />
          <span>{error}</span>
          <button type="button" onClick={() => setAttempt((n) => n + 1)}>
            <RefreshCw size={14} /> 다시 시도
          </button>
        </div>
      </div>
    );
  if (!report) return <Skeleton seconds={seconds} />;
  if (!sections.length) return null;

  return (
    <div className="an-wrap">
      <nav className="an-nav" ref={navRef} aria-label="분석 섹션">
        {sections.map((s) => (
          <button
            key={s.id}
            type="button"
            className={s.id === active ? 'on' : undefined}
            aria-current={s.id === active ? 'true' : undefined}
            onClick={() => jump(s.id)}
          >
            {s.title}
          </button>
        ))}
      </nav>
      {sections.map((s) => (
        <SectionView key={s.id} section={s} />
      ))}
      <p className="an-foot">
        {report.name} · 기준 {report.asOf.replace('T', ' ').slice(0, 16)} · 참고용 정보이며 투자 권유가 아닙니다.
      </p>
    </div>
  );
}
