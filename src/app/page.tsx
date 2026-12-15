import { ArrowUp, ArrowUpRight } from 'lucide-react';
import { LandingExperience } from '../components/landing-experience';
import { chapters } from '../components/landing-data';
import { LandingMotion } from '../components/landing-motion';

function Brand() {
  return <a href="#main" className="brand" aria-label="Stock Report 홈">
    <span className="brand-mark" aria-hidden="true"><i /><i /><i /></span>
    <strong>Stock <span>Report</span></strong>
  </a>;
}

export default function HomePage() {
  return <>
    <LandingMotion />
    <a href="#main" className="skip-link">본문으로 이동</a>
    <header>
      <div className="shell masthead">
        <Brand />
        <nav aria-label="서비스 체험">{chapters.map(({ id, label }) => <a href={`#${id}`} key={id}>{label}</a>)}</nav>
        <a className="app-link" href="/bridge" data-app-link target="_blank" rel="noopener noreferrer">앱 열기 <ArrowUpRight size={16} /></a>
      </div>
    </header>
    <main id="main">
      <LandingExperience />
      <section className="shell invitation" data-reveal>
        <div>
          <h2>내 관심 종목으로 이어가세요.</h2>
          <p>워크스페이스에 관심종목과 보유 종목을 담고 차트에 추세선을 그려 두세요. 로그인하면 다른 기기에서도 이어집니다.</p>
        </div>
        <a className="button-primary" href="/bridge" data-app-link target="_blank" rel="noopener noreferrer">워크스페이스 열기 <ArrowUpRight size={18} /></a>
      </section>
    </main>
    <footer className="shell">
      <Brand />
      <p>체험용 시세와 계좌는 가상이며 실제 주문은 실행되지 않습니다.<br />투자 판단과 책임은 사용자에게 있습니다. 관심종목·보유·차트 그림은 내 브라우저에 저장되고, 로그인하면 암호화한 사본만 서버에 올라갑니다. <a href="/privacy">개인정보처리방침</a></p>
      <a href="#main" aria-label="맨 위로"><ArrowUp size={20} /></a>
    </footer>
  </>;
}
