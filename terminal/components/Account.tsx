'use client';
import { useEffect, useState } from 'react';
import { ArrowUpRight, Copy, KeyRound, LogOut, RefreshCw, Trash2, UserPlus } from 'lucide-react';
import { Backup } from './Book';
import { wipeDevice } from './local';
import {
  disconnect,
  getLink,
  googleFinish,
  googleStart,
  googleUnlock,
  linkCode,
  newCode,
  normalizeCode,
  signIn,
  syncNow,
  useSync,
  type GoogleSession,
} from './sync';

function failure(e: unknown) {
  return e instanceof Error ? e.message : '처리하지 못했습니다.';
}

function Linked() {
  const status = useSync();
  const link = getLink()!;
  const [shown, setShown] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  async function run(task: () => Promise<void>) {
    setBusy(true);
    setError('');
    try {
      await task();
    } catch (e) {
      setError(failure(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="desk-table">
      <h2>{link.mode === 'account' ? `로그인: ${link.email}` : '동기화 코드로 연결됨'}</h2>
      {link.mode === 'account' && link.terminal && <OwnerTerminal url={link.terminal} />}
      <p role="status">
        {status.message || '대기 중'}
        {status.at ? ` · ${new Date(status.at).toLocaleTimeString('ko-KR')}` : ''}
      </p>
      {link.mode === 'code' && (
        <div className="action-row">
          <code className="sync-code">{shown ? link.code : '••••-••••-••••-••••-••••-••••-••'}</code>
          <button onClick={() => setShown(!shown)}>{shown ? '숨기기' : '코드 보기'}</button>
          <button onClick={() => navigator.clipboard.writeText(link.code).then(() => setError('코드를 복사했습니다.'))}>
            <Copy size={15} /> 복사
          </button>
        </div>
      )}
      <div className="action-row">
        <button disabled={busy} onClick={() => run(syncNow)}>
          <RefreshCw size={15} /> 지금 동기화
        </button>
        <button disabled={busy} onClick={() => run(() => disconnect())}>
          <LogOut size={15} /> {link.mode === 'account' ? '로그아웃' : '이 기기 연결 끊기'}
        </button>
        <button
          disabled={busy}
          onClick={() =>
            confirm(
              link.mode === 'account'
                ? '계정과 서버의 동기화 사본을 지울까요? 이 기기 데이터는 남습니다.'
                : '서버의 동기화 사본을 지울까요? 다른 기기도 연결이 끊기고, 이 기기 데이터는 남습니다.',
            ) && run(() => disconnect(true))
          }
        >
          <Trash2 size={15} /> {link.mode === 'account' ? '계정 삭제' : '서버 사본 삭제'}
        </button>
      </div>
      {error && <p role="alert">{error}</p>}
    </section>
  );
}

/** The owner's portfolio lives only in the private terminal; this app links to it. */
function OwnerTerminal({ url }: { url: string }) {
  return (
    <div className="owner-terminal">
      <p>소유자 계정입니다. 실제 보유·거래·잔고는 이 공개 앱에 올리지 않고 비공개 터미널에서만 보여 줍니다.</p>
      <div className="action-row">
        <a className="button-link" href={`${url}/web/home`}>
          내 터미널 열기 <ArrowUpRight size={15} />
        </a>
        <a className="button-link" href={`${url}/`}>
          기존 화면 열기 <ArrowUpRight size={15} />
        </a>
      </div>
    </div>
  );
}

function GoogleUnlock({ google, done }: { google: GoogleSession; done: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  return (
    <section className="desk-table">
      <h2>Google 계정: {google.email}</h2>
      {google.terminal && <OwnerTerminal url={google.terminal} />}
      <p>
        {google.fresh
          ? '데이터 비밀번호를 정하세요. 관심종목·보유 종목·차트 그림은 이 비밀번호로 이 브라우저에서 암호화된 뒤 서버에 올라가므로, Google도 이 서버도 읽지 못합니다. 다른 기기에서 처음 로그인할 때 한 번 입력합니다.'
          : '이 계정의 데이터 비밀번호를 입력하세요. 이 기기에서 한 번만 입력하면 됩니다.'}{' '}
        <b>데이터 비밀번호를 잊으면 동기화 사본은 복구할 수 없습니다.</b>
      </p>
      <form
        className="action-row"
        onSubmit={async (e) => {
          e.preventDefault();
          const fields = new FormData(e.currentTarget);
          const password = String(fields.get('password'));
          if (google.fresh && password !== fields.get('again')) return setError('비밀번호가 서로 다릅니다.');
          setBusy(true);
          setError('');
          try {
            await googleUnlock(google, password);
            done();
          } catch (err) {
            setError(failure(err));
          } finally {
            setBusy(false);
          }
        }}
      >
        <input
          name="password"
          type="password"
          aria-label="데이터 비밀번호"
          placeholder="데이터 비밀번호 10자 이상"
          minLength={10}
          autoComplete={google.fresh ? 'new-password' : 'current-password'}
          required
        />
        {google.fresh && (
          <input
            name="again"
            type="password"
            aria-label="데이터 비밀번호 확인"
            placeholder="데이터 비밀번호 확인"
            autoComplete="new-password"
            required
          />
        )}
        <button disabled={busy}>
          <KeyRound size={15} /> {busy ? '확인 중…' : google.fresh ? '정하고 시작' : '열기'}
        </button>
        <button type="button" disabled={busy} onClick={done}>
          취소
        </button>
      </form>
      {error && <p role="alert">{error}</p>}
    </section>
  );
}

function SignIn() {
  const [create, setCreate] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  return (
    <section className="desk-table">
      <h2>{create ? '회원가입' : '로그인'}</h2>
      <div className="action-row">
        <button
          disabled={busy}
          onClick={() => {
            setBusy(true);
            googleStart().catch((e) => {
              setError(failure(e));
              setBusy(false);
            });
          }}
        >
          Google로 계속하기
        </button>
      </div>
      <p>또는 이메일과 비밀번호로:</p>
      <p>
        이메일로 가입하면 여러 기기에서 같은 데이터를 씁니다. 데이터는 비밀번호로 이 브라우저에서 암호화한 뒤 올라가므로
        서버도 읽지 못합니다. 그래서 <b>비밀번호를 잊으면 동기화 사본은 복구할 수 없습니다.</b> 확인 메일은 보내지 않습니다.
      </p>
      <form
        className="action-row"
        onSubmit={async (e) => {
          e.preventDefault();
          const fields = new FormData(e.currentTarget);
          const password = String(fields.get('password'));
          if (create && password !== fields.get('again')) return setError('비밀번호가 서로 다릅니다.');
          setBusy(true);
          setError('');
          try {
            await signIn(String(fields.get('email')), password, create);
          } catch (err) {
            setError(failure(err));
          } finally {
            setBusy(false);
          }
        }}
      >
        <input name="email" type="email" aria-label="이메일" placeholder="이메일" autoComplete="email" required />
        <input
          name="password"
          type="password"
          aria-label="비밀번호"
          placeholder="비밀번호 10자 이상"
          minLength={10}
          autoComplete={create ? 'new-password' : 'current-password'}
          required
        />
        {create && (
          <input
            name="again"
            type="password"
            aria-label="비밀번호 확인"
            placeholder="비밀번호 확인"
            autoComplete="new-password"
            required
          />
        )}
        <button disabled={busy}>
          {create ? <UserPlus size={15} /> : <KeyRound size={15} />} {busy ? '확인 중…' : create ? '가입' : '로그인'}
        </button>
      </form>
      <p>
        <button className="link" type="button" onClick={() => setCreate(!create)}>
          {create ? '이미 계정이 있습니다 · 로그인' : '계정이 없습니다 · 회원가입'}
        </button>
      </p>
      {error && <p role="alert">{error}</p>}
    </section>
  );
}

function Code() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  async function run(code: string, create: boolean) {
    setBusy(true);
    setError('');
    try {
      await linkCode(code, create);
    } catch (e) {
      setError(failure(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="desk-table">
      <h2>가입 없이 동기화 코드</h2>
      <p>코드가 곧 열쇠입니다. 코드를 아는 사람은 데이터를 볼 수 있고, 잃어버리면 찾을 수 없습니다.</p>
      <div className="action-row">
        <button disabled={busy} onClick={() => run(newCode(), true)}>
          새 코드 만들기
        </button>
      </div>
      <form
        className="action-row"
        onSubmit={(e) => {
          e.preventDefault();
          const code = normalizeCode(String(new FormData(e.currentTarget).get('code')));
          if (!code) setError('코드 26자리를 확인하세요.');
          else void run(code, false);
        }}
      >
        <input name="code" aria-label="동기화 코드" placeholder="다른 기기의 동기화 코드" autoComplete="off" required />
        <button disabled={busy}>연결</button>
      </form>
      {error && <p role="alert">{error}</p>}
    </section>
  );
}

export default function Account() {
  const status = useSync();
  const linked = !!getLink();
  const [google, setGoogle] = useState<GoogleSession | null>(null);
  const [returned, setReturned] = useState('');
  useEffect(() => {
    googleFinish().then(setGoogle, (e) => setReturned(failure(e)));
  }, []);
  return (
    <section className="desk">
      <div className="desk-heading">
        <h1>계정·동기화</h1>
      </div>
      <p>
        로그인하지 않아도 관심종목·보유 종목·차트 그림은 이 브라우저에 저장됩니다. 다른 기기에서도 쓰려면 로그인하거나
        동기화 코드를 연결하세요.
      </p>
      {linked ? (
        <Linked />
      ) : google ? (
        <GoogleUnlock google={google} done={() => setGoogle(null)} />
      ) : (
        <>
          {status.state === 'error' && <p role="alert">{status.message}</p>}
          {returned && <p role="alert">{returned}</p>}
          <SignIn />
          <Code />
        </>
      )}
      <section className="desk-table">
        <h2>이 기기 데이터</h2>
        <Backup />
        <div className="action-row">
          <button
            className="danger"
            onClick={async () => {
              if (!confirm('이 기기의 관심종목·보유 종목·차트 그림·동기화 연결을 모두 지울까요? 되돌릴 수 없습니다.')) return;
              await disconnect().catch(() => {});
              wipeDevice();
            }}
          >
            <Trash2 size={15} /> 이 기기 데이터 전체 삭제
          </button>
        </div>
        <p>서버의 동기화 사본은 남습니다. 함께 지우려면 위의 계정 삭제나 서버 사본 삭제를 쓰세요.</p>
      </section>
      <p>
        <a href="https://stock.ybkim.pe.kr/privacy" target="_blank" rel="noopener noreferrer">
          개인정보처리방침
        </a>
      </p>
    </section>
  );
}
