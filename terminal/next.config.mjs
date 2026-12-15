// The private terminal ships as static assets on the Access host, never to Vercel.
// TERMINAL_MODE=public builds the multi-user app into out-public for its own host.
const pub = process.env.TERMINAL_MODE === 'public';
export default {
  output: 'export',
  basePath: pub ? '' : '/web',
  ...(pub ? { distDir: 'out-public' } : {}),
  env: { NEXT_PUBLIC_TERMINAL_MODE: pub ? 'public' : 'private' },
  reactStrictMode: true,
  devIndicators: false,
};
