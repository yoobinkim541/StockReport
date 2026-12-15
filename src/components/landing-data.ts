// Synthetic paths shared by the illustration and the chart. Never fetch private quotes on the public page.
export const instruments = [
  {
    name: '엔비디아', ticker: 'NVDA', market: 'NASDAQ', currency: 'USD',
    prices: [92, 95, 94, 100, 98, 94, 96, 91, 88, 91, 89, 96, 101, 99, 104, 108, 107, 114, 111, 112, 106, 108, 102, 98, 101, 99, 105, 110, 108, 114, 117, 114, 120, 127, 125, 130, 136, 130, 132, 127, 122, 124, 121, 118, 126, 125, 130, 129, 134, 139, 136, 141, 146, 144, 153, 151, 156, 150, 148, 144, 146, 142, 147, 149.82],
    report: '2024.05.22', period: '2025 회계연도 1분기',
    source: 'https://nvidianews.nvidia.com/news/nvidia-announces-financial-results-for-first-quarter-fiscal-2025',
    topics: [
      { label: '데이터센터', title: '매출의 87%가 데이터센터에서', text: '전체 매출 260억 달러 가운데 데이터센터가 226억 달러를 차지했습니다. 전 분기보다 23% 늘어난 금액입니다.' },
      { label: '게임', title: '비교 시점에 따라 다른 성장률', text: '게임 부문 매출은 26억 달러였습니다. 전년 동기보다 18% 늘었지만 직전 분기에 비해서는 8% 줄었습니다.' },
      { label: '주식 분할', title: '한 주가 열 주로 나뉘면', text: '엔비디아는 10대 1 주식 분할을 발표했습니다. 주식 수가 10배가 되고 한 주의 기준 가격은 10분의 1이 됩니다. 분할 자체로 보유 가치는 바뀌지 않습니다.' },
    ],
  },
  {
    name: '삼성전자', ticker: '005930', market: 'KRX', currency: 'KRW',
    prices: [709, 714, 724, 721, 730, 724, 729, 738, 746, 738, 742, 731, 736, 729, 715, 717, 707, 710, 704, 694, 702, 699, 709, 717, 713, 721, 727, 725, 732, 738, 734, 748, 755, 751, 757, 752, 762, 758, 765, 764, 777, 780, 774, 762, 767, 758, 749, 745, 754, 752, 759, 768, 766, 775, 783, 792, 786, 799, 794, 787, 789, 780, 784, 792].map(value => value * 100),
    report: '2024.04.30', period: '2024년 1분기',
    source: 'https://news.samsung.com/kr/삼성전자-2024년-1분기-실적-발표',
    topics: [
      { label: '메모리', title: '메모리 사업의 흑자 전환', text: '삼성전자는 고대역폭 메모리(HBM)와 DDR5 등 고부가 제품 수요에 대응하며 메모리 사업이 흑자로 돌아섰다고 밝혔습니다.' },
      { label: '스마트폰', title: '갤럭시 S24와 모바일 실적', text: '스마트폰 시장은 전 분기보다 작아졌지만 갤럭시 S24 시리즈 판매 호조로 모바일 사업의 매출과 영업이익은 모두 늘었습니다.' },
      { label: '연구개발', title: '한 분기에 7조 8,200억 원', text: '삼성전자는 분기 기준 역대 최대 연구개발비를 기록했습니다. 같은 분기 전사 매출은 71조 9,200억 원, 영업이익은 6조 6,100억 원이었습니다.' },
    ],
  },
];

export type Instrument = (typeof instruments)[number];
export function price(value: number, stock: Instrument) {
  return stock.currency === 'USD' ? `$${value.toFixed(2)}` : `${value.toLocaleString('ko-KR')}원`;
}

export const chapters = [
  { id: 'platform', label: '차트 분석' },
  { id: 'intelligence', label: 'AI 위키' },
  { id: 'workflow', label: '포트폴리오' },
];
