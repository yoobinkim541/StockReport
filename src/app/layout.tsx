import type { Metadata } from 'next';
import localFont from 'next/font/local';
import './globals.css';

const landingFont = localFont({
  src: '../../public/fonts/stock-report-sans.woff2',
  display: 'swap',
  weight: '45 920',
  variable: '--font-landing',
});

const title = 'Stock Report — 주식 차트와 AI 위키';
const description = '엔비디아와 삼성전자의 예시 차트를 살펴보고, AI 위키에서 실적 발표 원문을 읽고, 보유 비중에 따라 손익이 어떻게 달라지는지 확인하세요.';

export const metadata: Metadata = {
  title,
  description,
  openGraph: {
    title,
    description,
    locale: 'ko_KR',
    type: 'website',
  },
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="ko" className={landingFont.variable}>
      <body>{children}</body>
    </html>
  );
}
