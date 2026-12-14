import type { Metadata, Viewport } from 'next';
import './terminal.css';

export const metadata: Metadata = { title: '퀀트 터미널', robots: { index: false, follow: false } };
export const viewport: Viewport = { width: 'device-width', initialScale: 1, viewportFit: 'cover' };

export default function Layout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="ko">
      <body>{children}</body>
    </html>
  );
}
