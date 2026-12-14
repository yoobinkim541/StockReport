import Terminal from '../../components/Terminal';

export function generateStaticParams() {
  return [
    'chart',
    'ticker',
    'wiki',
    'home',
    'portfolio',
    'watchlist',
    'market',
    'kr-etf',
    'research',
    'agent',
    'paper',
  ].map((screen) => ({ screen }));
}

export default async function Page({ params }: { params: Promise<{ screen: string }> }) {
  return <Terminal screen={(await params).screen} />;
}
