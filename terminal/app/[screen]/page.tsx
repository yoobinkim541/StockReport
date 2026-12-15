import Terminal from '../../components/Terminal';
import { PUBLIC } from '../../components/mode';

const shared = ['chart', 'ticker', 'wiki', 'home', 'portfolio', 'watchlist', 'market', 'kr-etf', 'research'];

export function generateStaticParams() {
  return (PUBLIC ? [...shared, 'account'] : [...shared, 'agent', 'paper']).map((screen) => ({ screen }));
}

export default async function Page({ params }: { params: Promise<{ screen: string }> }) {
  return <Terminal screen={(await params).screen} />;
}
