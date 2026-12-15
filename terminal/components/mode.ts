// One code base, two builds: the owner's terminal behind login under /web, and the
// public app where every visitor's watchlist, holdings and drawings stay on their device.
export const PUBLIC = process.env.NEXT_PUBLIC_TERMINAL_MODE === 'public';
export const base = PUBLIC ? '' : '/web';
export const brand = PUBLIC ? 'Stock Report' : '퀀트 터미널';
export function screenHref(screen: string, params?: Record<string, string>) {
  return `${base}/${screen}${params ? '?' + new URLSearchParams(params) : ''}`;
}
