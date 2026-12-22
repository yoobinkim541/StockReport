import type { Metadata } from 'next';

export const metadata: Metadata = { title: '개인정보처리방침 — Stock Report' };

const sections: [string, string[]][] = [
  [
    '저장하는 정보',
    [
      '이메일로 가입하면 이메일 주소를, Google로 로그인하면 Google 계정 고유번호를 저장합니다. Google 계정의 이메일과 이름은 저장하지 않습니다.',
      '관심종목·보유 종목·차트 그림의 동기화 사본은 브라우저가 사용자의 비밀번호나 동기화 코드로 암호화한 뒤에 받습니다. 운영자는 열쇠가 없어 내용을 읽을 수 없습니다.',
      '비밀번호는 받지 않습니다. 비밀번호에서 만든 로그인 확인 값의 해시, 로그인 세션의 해시, 동기화 코드의 해시만 저장합니다.',
      '접속 IP는 과도한 요청을 막는 데만 쓰며 서버 메모리에 잠시 둘 뿐 저장하지 않습니다.',
    ],
  ],
  ['쓰는 곳', ['로그인과 여러 기기 사이의 동기화에 씁니다. 광고에 쓰지 않고 다른 곳에 제공하지 않습니다.']],
  [
    '방문 통계',
    [
      '방문자 수·재방문·체류 시간을 세기 위해 브라우저에 무작위 방문자 ID를 저장하고 운영자의 통계 서버로 보냅니다. 이름·이메일·계정과 연결하지 않으며 개인을 식별하거나 광고에 쓰지 않습니다.',
    ],
  ],
  [
    '외부 서비스',
    [
      'Google 로그인을 확인할 때 Google의 토큰 확인 API를 호출합니다.',
      '사이트는 Cloudflare를 거쳐 제공됩니다.',
    ],
  ],
  [
    '보관과 삭제',
    [
      '앱의 계정·동기화 화면에서 계정 삭제를 누르면 계정과 동기화 사본이 즉시 지워집니다. 로그인 세션은 90일 뒤 만료됩니다.',
      '로그인하지 않으면 데이터는 사용자의 브라우저에만 있고, 같은 화면의 이 기기 데이터 전체 삭제로 지울 수 있습니다.',
      '비밀번호나 동기화 코드를 잃으면 운영자도 사본을 복구할 수 없습니다.',
    ],
  ],
  ['문의', ['yoobinkim2006@gmail.com']],
];

export default function Privacy() {
  return (
    <main className="shell" style={{ maxWidth: 760, paddingBlock: 56, lineHeight: 1.8 }}>
      <h1 style={{ fontSize: 28, marginBottom: 8 }}>개인정보처리방침</h1>
      <p style={{ opacity: 0.7 }}>Stock Report 앱(stock-app.ybkim.pe.kr) · 2026년 12월 15일 시행</p>
      {sections.map(([title, items]) => (
        <section key={title} style={{ marginTop: 32 }}>
          <h2 style={{ fontSize: 19, marginBottom: 8 }}>{title}</h2>
          <ul style={{ paddingLeft: 20 }}>
            {items.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </section>
      ))}
      <p style={{ marginTop: 40 }}>
        <a href="/">Stock Report 홈</a>
      </p>
    </main>
  );
}
