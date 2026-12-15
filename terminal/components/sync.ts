import { useSyncExternalStore } from 'react';
import { clearDirty, dirtyKeys, personalData, replacePersonal } from './local';

// Sync keeps a copy on the server that only this browser can read. The key never leaves
// the device: it comes from the sync code, or from the password for accounts.
export type Link =
  | { mode: 'code'; code: string }
  | { mode: 'account'; email: string; session: string; key: string; terminal?: string };
export type Status = { state: 'off' | 'busy' | 'ok' | 'error'; message: string; at?: number };

const LINK = 'srsync:link',
  VERSION = 'srsync:version';
const enc = new TextEncoder();
function b64(bytes: ArrayBuffer | Uint8Array) {
  const view = new Uint8Array(bytes);
  let text = '';
  // Chunks keep large vaults under the engine's argument limit.
  for (let i = 0; i < view.length; i += 0x8000) text += String.fromCharCode(...view.subarray(i, i + 0x8000));
  return btoa(text);
}
const b64url = (bytes: ArrayBuffer) => b64(bytes).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
const unb64 = (text: string) => Uint8Array.from(atob(text), (c) => c.charCodeAt(0));
const sha = (text: string) => crypto.subtle.digest('SHA-256', enc.encode(text));
const hex = (bytes: ArrayBuffer) => [...new Uint8Array(bytes)].map((b) => b.toString(16).padStart(2, '0')).join('');

// Crockford base32 without look-alike letters; 26 symbols carry 130 bits.
const ALPHABET = '0123456789ABCDEFGHJKMNPQRSTVWXYZ';
export function newCode() {
  const bytes = crypto.getRandomValues(new Uint8Array(26));
  const chars = [...bytes].map((b) => ALPHABET[b % 32]).join('');
  return chars.match(/.{1,4}/g)!.join('-');
}
export function normalizeCode(text: string) {
  const chars = text.toUpperCase().replace(/[^0-9A-Z]/g, '').replace(/O/g, '0').replace(/[IL]/g, '1');
  return chars.length === 26 && [...chars].every((c) => ALPHABET.includes(c))
    ? chars.match(/.{1,4}/g)!.join('-')
    : null;
}

async function aesKey(raw: ArrayBuffer | Uint8Array) {
  return crypto.subtle.importKey('raw', raw as BufferSource, 'AES-GCM', false, ['encrypt', 'decrypt']);
}
async function codeAccess(code: string) {
  return {
    headers: { 'x-sync-id': hex(await sha('stock-report:id:' + code)), 'x-sync-token': b64url(await sha('stock-report:auth:' + code)) },
    key: await aesKey(await sha('stock-report:key:' + code)),
  };
}
/** Login proof and data key from a password; the server only ever sees the proof. */
async function passwordSecrets(password: string, salt: string) {
  const base = await crypto.subtle.importKey('raw', enc.encode(password), 'PBKDF2', false, ['deriveBits']);
  const master = await crypto.subtle.deriveBits(
    { name: 'PBKDF2', hash: 'SHA-256', salt: enc.encode('stock-report:v1:' + salt), iterations: 600000 },
    base,
    256,
  );
  const hkdf = await crypto.subtle.importKey('raw', master, 'HKDF', false, ['deriveBits']);
  const part = (info: string) =>
    crypto.subtle.deriveBits({ name: 'HKDF', hash: 'SHA-256', salt: new Uint8Array(), info: enc.encode(info) }, hkdf, 256);
  return { proof: b64url(await part('login')), key: b64(await part('data')) };
}

async function access(link: Link) {
  if (link.mode === 'code') return codeAccess(link.code);
  return { headers: { authorization: 'Bearer ' + link.session }, key: await aesKey(unb64(link.key)) };
}
async function seal(key: CryptoKey, data: Record<string, string>) {
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const body = await crypto.subtle.encrypt({ name: 'AES-GCM', iv }, key, enc.encode(JSON.stringify(data)));
  const out = new Uint8Array(12 + body.byteLength);
  out.set(iv);
  out.set(new Uint8Array(body), 12);
  return b64(out);
}
async function open(key: CryptoKey, text: string): Promise<Record<string, string>> {
  const bytes = unb64(text);
  const plain = await crypto.subtle.decrypt({ name: 'AES-GCM', iv: bytes.slice(0, 12) }, key, bytes.slice(12));
  return JSON.parse(new TextDecoder().decode(plain));
}

export function getLink(): Link | null {
  try {
    return JSON.parse(localStorage.getItem(LINK) || 'null');
  } catch {
    return null;
  }
}
let status: Status = { state: 'off', message: '' };
const listeners = new Set<() => void>();
function report(next: Status) {
  status = next;
  listeners.forEach((fn) => fn());
}
export function useSync() {
  return useSyncExternalStore(
    (fn) => {
      listeners.add(fn);
      return () => listeners.delete(fn);
    },
    () => status,
    () => status,
  );
}
class SyncError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}
async function call(path: string, init: RequestInit & { headers?: Record<string, string> }) {
  const r = await fetch(path, { ...init, headers: { 'content-type': 'application/json', ...init.headers } });
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw new SyncError(body.error || '동기화 서버에 연결하지 못했습니다.', r.status);
  return body;
}

let running: Promise<void> | null = null,
  again = false;
/** Pulls remote changes, overlays local edits, pushes the result. Safe to call often. */
export function syncNow(): Promise<void> {
  if (running) {
    again = true;
    return running;
  }
  running = (async () => {
    try {
      do {
        again = false;
        await once();
      } while (again);
    } finally {
      running = null;
    }
  })();
  return running;
}
async function once(retry = 2): Promise<void> {
  const link = getLink();
  if (!link) return report({ state: 'off', message: '' });
  report({ ...status, state: 'busy', message: '동기화 중…' });
  try {
    const { headers, key } = await access(link);
    const known = Number(localStorage.getItem(VERSION) || 0);
    const dirty = dirtyKeys();
    let remote: { version: number; data?: string } = { version: 0 };
    try {
      remote = await call('/api/v1/vault', { headers });
    } catch (e) {
      if (!(e instanceof SyncError && e.status === 404)) throw e;
      if (known > 0) {
        // Another device erased the synced copy; do not silently re-create it.
        await disconnect();
        return report({ state: 'error', message: '다른 기기에서 동기화 데이터를 지워 연결을 끊었습니다.' });
      }
    }
    let data = personalData();
    if (remote.version > known && remote.data) {
      const theirs = await open(key, remote.data);
      const local = data;
      data = { ...theirs };
      // Local edits since the last sync win over the copy from other devices.
      for (const k of dirty.includes('*') ? Object.keys(local) : dirty) {
        if (k === '*') continue;
        if (k in local) data[k] = local[k];
        else delete data[k];
      }
      replacePersonal(data);
      localStorage.setItem(VERSION, String(remote.version));
    }
    if (dirty.length || remote.version === 0) {
      try {
        const saved = await call('/api/v1/vault', {
          method: 'PUT',
          headers,
          body: JSON.stringify({ base: remote.version, data: await seal(key, data) }),
        });
        localStorage.setItem(VERSION, String(saved.version));
      } catch (e) {
        if (e instanceof SyncError && e.status === 409 && retry) return once(retry - 1);
        throw e;
      }
    }
    clearDirty(dirty);
    report({ state: 'ok', message: '동기화됨', at: Date.now() });
  } catch (e) {
    if (e instanceof SyncError && e.status === 401 && link.mode === 'account') {
      localStorage.removeItem(LINK);
      return report({ state: 'error', message: '로그인이 만료됐습니다. 다시 로그인하세요.' });
    }
    report({
      state: 'error',
      message: e instanceof DOMException ? '이 기기에서 데이터를 풀지 못했습니다. 코드나 비밀번호를 확인하세요.' : e instanceof Error ? e.message : '동기화 실패',
    });
  }
}

/** Connects this device. Existing local data is merged into the synced copy. */
async function connect(link: Link) {
  localStorage.setItem(LINK, JSON.stringify(link));
  localStorage.setItem(VERSION, '0');
  localStorage.setItem('srsync:dirty', JSON.stringify(['*']));
  await syncNow();
  if (status.state === 'error') throw Error(status.message);
}
export async function linkCode(code: string, create: boolean) {
  if (!create) {
    const { headers } = await codeAccess(code);
    const r = await fetch('/api/v1/vault', { headers });
    if (r.status === 404) throw Error('이 코드로 저장된 데이터가 없습니다. 코드를 확인하세요.');
    if (!r.ok) throw Error((await r.json().catch(() => ({}))).error || '연결하지 못했습니다.');
  }
  await connect({ mode: 'code', code });
}
export async function signIn(email: string, password: string, create: boolean) {
  const address = email.trim().toLowerCase();
  const { proof, key } = await passwordSecrets(password, address);
  const result = await call(`/api/v1/account/${create ? 'signup' : 'login'}`, {
    method: 'POST',
    body: JSON.stringify({ email: address, proof }),
  });
  await connect({ mode: 'account', email: result.email, session: result.session, key });
}

// Google only proves who the visitor is. The data key still comes from a password the
// visitor keeps, so the server cannot read Google accounts' data either.
const GOOGLE = 'srsync:google';
const random = () => b64url(crypto.getRandomValues(new Uint8Array(24)).buffer);
/** `terminal` is the owner's private terminal address, sent only for the owner's Google accounts. */
export type GoogleSession = { session: string; email: string; id: string; fresh: boolean; terminal?: string };

/** Sends the visitor to Google; Google returns to /account with an ID token in the fragment. */
export async function googleStart() {
  const { client_id } = await call('/api/v1/account/google', {});
  const nonce = random(),
    state = random();
  sessionStorage.setItem(GOOGLE, JSON.stringify({ nonce, state }));
  const query = new URLSearchParams({
    client_id,
    redirect_uri: location.origin + '/account',
    response_type: 'id_token',
    scope: 'openid email',
    nonce,
    state,
    prompt: 'select_account',
  });
  location.assign('https://accounts.google.com/o/oauth2/v2/auth?' + query);
}
/** Completes a Google return, if this page load is one. */
export async function googleFinish(): Promise<GoogleSession | null> {
  const params = new URLSearchParams(location.hash.slice(1));
  if (!params.has('id_token') && !params.has('error')) return null;
  history.replaceState(null, '', location.pathname + location.search);
  const sent = JSON.parse(sessionStorage.getItem(GOOGLE) || 'null');
  sessionStorage.removeItem(GOOGLE);
  if (params.has('error') || !sent || params.get('state') !== sent.state)
    throw Error('Google 로그인이 취소됐거나 만료됐습니다. 다시 시도하세요.');
  const result = await call('/api/v1/account/google', {
    method: 'POST',
    body: JSON.stringify({ credential: params.get('id_token'), nonce: sent.nonce }),
  });
  const r = await fetch('/api/v1/vault', { headers: { authorization: 'Bearer ' + result.session } });
  return { ...result, fresh: r.status === 404 };
}
/** Unlocks a Google account's data with its data password, then connects this device. */
export async function googleUnlock(google: GoogleSession, password: string) {
  const { key } = await passwordSecrets(password, google.id);
  if (!google.fresh) {
    const remote = await call('/api/v1/vault', { headers: { authorization: 'Bearer ' + google.session } });
    await open(await aesKey(unb64(key)), remote.data).catch(() => {
      throw Error('데이터 비밀번호가 맞지 않습니다.');
    });
  }
  await connect({ mode: 'account', email: google.email, session: google.session, key, terminal: google.terminal });
}

/** Stops syncing this device. The server copy stays unless `erase` removes it. */
export async function disconnect(erase = false) {
  const link = getLink();
  if (link && erase) {
    const { headers } = await access(link);
    await call(link.mode === 'code' ? '/api/v1/vault' : '/api/v1/account', { method: 'DELETE', headers });
  } else if (link?.mode === 'account') {
    await call('/api/v1/account/logout', { method: 'POST', headers: { authorization: 'Bearer ' + link.session } }).catch(
      () => {},
    );
  }
  localStorage.removeItem(LINK);
  localStorage.removeItem(VERSION);
  localStorage.removeItem('srsync:dirty');
  report({ state: 'off', message: '' });
}

let timer: number | undefined;
/** Starts background sync for the page: on load, on edits, on return to the tab. */
export function startSync() {
  const soon = () => {
    window.clearTimeout(timer);
    timer = window.setTimeout(() => getLink() && void syncNow(), 1500);
  };
  const visible = () => document.visibilityState === 'visible' && getLink() && void syncNow();
  window.addEventListener('sr:dirty', soon);
  document.addEventListener('visibilitychange', visible);
  window.addEventListener('online', visible);
  if (getLink()) void syncNow();
  return () => {
    window.removeEventListener('sr:dirty', soon);
    document.removeEventListener('visibilitychange', visible);
    window.removeEventListener('online', visible);
  };
}
