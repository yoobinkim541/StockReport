// The private terminal ships as static assets on the Access host, never to Vercel.
export default {
  output: 'export',
  basePath: '/web',
  reactStrictMode: true,
  devIndicators: false,
};
