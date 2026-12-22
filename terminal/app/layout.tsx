import type { Metadata, Viewport } from 'next';
import { PUBLIC, brand } from '../components/mode';
import './terminal.css';
import './market.css';
import './analysis.css';

export const metadata: Metadata = PUBLIC
  ? {
      title: 'Stock Report · 차트와 AI 위키',
      description: '가입 없이 쓰는 주식 차트, 관심종목, 포트폴리오, AI 위키. 내 데이터는 이 기기에만 저장됩니다.',
    }
  : { title: brand, robots: { index: false, follow: false } };
export const viewport: Viewport = { width: 'device-width', initialScale: 1, viewportFit: 'cover' };

export default function Layout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="ko">
      {PUBLIC && (
        <head>
          {/* 방문 통계(ybkim-hub): 방문자 수·재방문·체류 시간만 집계한다. 소유자 화면(비공개 빌드)에는 넣지 않는다. */}
          <script defer src="https://hub.ybkim.pe.kr/t.js" data-site="stock" />
        </head>
      )}
      <body>{children}</body>
    </html>
  );
}
