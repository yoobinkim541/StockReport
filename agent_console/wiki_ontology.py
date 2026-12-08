"""위키 온톨로지 — claim 에서 뽑은 타입 있는 개체·관계 그래프.

페이지 저장소(events.jsonl)는 건드리지 않는 파생 산출물이다. 원본은 각 페이지의
``source_knowledge.claims`` 이고, 여기서 만든 것은 모두 다시 만들 수 있다.

- 개체(entity): ``config/wiki-ontology.json`` 시드 + 종목 사전(``ticker_names``) + LLM 이 제안해
  claim 원문에 실제로 나오는 것이 확인된 이름. 타입은 ``ENTITY_TYPES`` 로 닫혀 있다.
- 관계(relation): ``RELATION_TYPES`` 어휘만. 두 개체가 인용한 claim 원문에 함께 나와야 받아들인다
  (모델이 지어낸 연결 차단).
- 중립성: 추출한 모델과 다른 검토자가 반대편에서 각 관계를 따진다 (``build_review_request``). 판정은 닫힌
  어휘로만 받고 반영 규칙은 코드에 있다 — 기각은 claim 이 그 관계를 말하지 않을 때만, 전망·평가는 지우지 않고
  ``modality=view`` 로 낮추며, 반대 근거 claim 이 붙으면 contested. 같은 발행자의 글 여러 건은 한 목소리로 세고
  (``reports.source_publishers``), 서로 다른 발행자 2곳 이상이 말해야 corroborated 다.
- 산출물: ``<artifacts>/ontology/{extractions.json,ontology.json,ontology.md}``.

이 모듈은 LLM 을 부르지 않는다. 호출·예산·스케줄은 ``reports.wiki_ontology_insights`` 가 맡는다.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
import unicodedata
from collections import Counter, defaultdict
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

from reports.source_publishers import ROLES as PERSPECTIVES
from reports.source_publishers import publisher as _publisher

SCHEMA_VERSION = 2
INSIGHT_KIND = "insight"
ENTITY_TAG_PREFIX = "entity:"

ENTITY_TYPES: dict[str, str] = {
    "company": "기업",
    "asset": "자산·지수",
    "indicator": "경제지표",
    "institution": "기관",
    "person": "인물",
    "region": "국가·지역",
    "sector": "산업",
    "theme": "테마",
    "event": "이벤트",
}

# (라벨, 대칭 여부). 방향은 from → to.
RELATION_TYPES: dict[str, tuple[str, bool]] = {
    "belongs_to": ("소속", False),          # 기업·자산 → 산업·테마·지역
    "supplies": ("공급", False),            # 공급자 → 수요자
    "competes_with": ("경쟁", True),
    "partners_with": ("협력·계약", True),
    "owns": ("보유·투자", False),            # 보유자 → 대상
    "leads": ("이끎", False),               # 인물 → 기관·기업·국가
    "regulates": ("규제·정책 대상", False),   # 기관·국가 → 대상
    "positive_for": ("호재·상승 요인", False),  # 원인 → 영향받는 쪽
    "negative_for": ("악재·하락 요인", False),
    "exposed_to": ("노출", False),          # 기업·산업·자산 → 테마·이벤트·지표
    "conflicts_with": ("갈등·대립", True),
}
RELATION_STATES = {
    "asserted": "단일 발행자",
    "corroborated": "복수 발행자 일치",
    "contested": "엇갈림",
    "superseded": "시점 대체",
}
RELATION_MODALITIES = {"reported": "보도·서술", "view": "견해·전망"}
# 서로 반대 극성인 관계 쌍. 같은 두 개체에 둘 다 있으면 최근 근거로 시점 대체·엇갈림을 가린다.
_OPPOSITE = {"positive_for": "negative_for", "negative_for": "positive_for",
             "partners_with": "conflicts_with", "conflicts_with": "partners_with"}
SUPERSESSION_DAYS = 30
# 최근 SUPERSESSION_DAYS 창 안에서 한쪽 근거가 이 배수 이상 많고 더 최신이면 반대쪽은 시점 대체로 본다.
SUPERSESSION_DOMINANCE = 3
RECENCY_HALF_LIFE_DAYS = 30.0
CONTEXT_TWO_HOP_MAX = 2
_ANY_TYPE = frozenset(ENTITY_TYPES)
# 관계 타입별 (from 타입, to 타입) 허용 집합 — RELATION_TYPES 주석의 뜻을 닫는다. 대칭 관계는 양쪽이 같은 집합.
# 인물은 positive_for/negative_for 의 원인이 될 수 있고 기관·기업에 소속될 수 있지만, 테마에 '소속'되지는 않는다.
# supplies 의 대상은 수요자다 — 제품(자산)·테마를 대상으로 쓴 추출은 뜻이 어긋나 버린다.
RELATION_DOMAINS: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    "belongs_to": (frozenset({"company", "asset", "institution", "sector", "person"}),
                   frozenset({"sector", "theme", "region", "institution", "asset", "company"})),
    "supplies": (frozenset({"company", "region", "sector", "institution"}),
                 frozenset({"company", "region", "sector", "institution"})),
    "competes_with": (frozenset({"company", "asset", "region", "sector", "institution"}),) * 2,
    "partners_with": (frozenset({"company", "institution", "region", "person"}),) * 2,
    "owns": (frozenset({"company", "institution", "person", "region", "asset"}), frozenset({"company", "asset"})),
    "leads": (frozenset({"person"}), frozenset({"company", "institution", "region"})),
    "regulates": (frozenset({"institution", "region", "person"}),
                  frozenset({"company", "sector", "asset", "theme", "region", "institution", "indicator"})),
    "positive_for": (_ANY_TYPE, _ANY_TYPE - {"event"}),
    "negative_for": (_ANY_TYPE, _ANY_TYPE - {"event"}),
    "exposed_to": (frozenset({"company", "sector", "asset", "region", "institution"}),
                   frozenset({"theme", "event", "indicator", "asset", "region", "sector", "company"})),
    "conflicts_with": (frozenset({"region", "institution", "person", "company"}),) * 2,
}
# 검토자가 고를 수 있는 판정과 사유. reject 는 _REJECT_REASONS 중 하나가 있어야 반영된다.
REVIEW_VERDICTS = ("keep", "view", "reject")
REVIEW_REASONS: dict[str, str] = {
    "not_stated": "claim 이 그 관계를 말하지 않음",
    "reversed": "방향이 반대",
    "listed_only": "함께 나열됐을 뿐",
    "trivial": "시장·정책·산업 의미 없음",
    "forecast": "전망·목표·예상",
    "opinion": "평가·추천·홍보성 서술",
    "conditional": "조건부",
    "contradicted": "반대 근거 claim 있음",
}
_REJECT_REASONS = frozenset({"not_stated", "reversed", "listed_only", "trivial"})
_VIEW_REASONS = frozenset({"forecast", "opinion", "conditional"})
UNKNOWN_PUBLISHER = "unknown"
UNKNOWN_MODEL = "unknown"
# 인용 claim 이 모두 이런 어투면 검토자 판정과 무관하게 견해로 적는다. '예상치·전망치' 같은 컨센서스 명사는 뺀다.
_VIEW_WORDING = re.compile(
    r"전망(?!치)|예상(?!치)|예측|추정(?!치)|목표|가능성|우려|것으로\s?보|수\s?있|관측|권고|추천|유망|선호"
    r"|\b(?:forecast\w*|expect(?:s|ed|ing)?|estimat(?:e|es|ed)|targets?|could|might|likely|outlook|guidance"
    r"|recommend\w*|prefer\w*)\b", re.IGNORECASE)

MAX_ALIASES = 12
MAX_EVIDENCE_PER_RELATION = 24
MAX_CO_MENTIONS = 600
MAX_REJECTED_LISTED = 300
_CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "wiki-ontology.json"
_HANGUL = re.compile(r"[가-힣]")
# 두 글자 한글 별칭(이란·인도·금리…) 뒤에 붙어도 같은 개체로 보는 조사·접미.
_SHORT_SUFFIXES = ("으로", "에서", "에게", "이나", "은", "는", "이", "가", "을", "를", "의", "에", "도", "만", "과", "와",
                   "로", "께", "산", "발", "측", "군", "계", "주", "향", "내", "간", "제", "권")
# 모델이 고유명사로 착각하는 일반어. 학습 개체의 이름·별칭이 될 수 없다(시드 개체는 손으로 고른 것이라 제외).
# 실측: 학습 개체 company:우리 가 "우리 포트폴리오…" 질문마다 걸렸다.
GENERIC_NAMES = frozenset({
    "우리", "저희", "이번", "올해", "내년", "작년", "지난해", "오늘", "최근", "현재", "당시", "이날", "해당", "관련", "전체",
    "일부", "시장", "증시", "정부", "당국", "국내", "해외", "국가", "세계", "글로벌", "업계", "당사", "회사", "기업",
    "투자자", "채널", "출처", "메시지",
})


def is_generic_name(value: object) -> bool:
    return normalize(value) in GENERIC_NAMES


def relation_domain_ok(relation_type: str, from_type: str, to_type: str) -> bool:
    sources, targets = RELATION_DOMAINS[relation_type]
    return from_type in sources and to_type in targets


def resolve_relation(relation: dict, lexicon: Lexicon) -> tuple[str, str] | None:
    """캐시 관계의 양끝을 지금 사전의 정식 개체로 바꾼다. 모르는 타입·개체이거나 자기 자신을 가리키면 None.

    옛 추출이 만든 중복·일반어 개체는 ``seed_lexicon`` 이 정식 개체로 합치거나(merged) 버렸다(None).
    종목 개체(``company:META``)는 claim 매칭 전이라도 찾는다 — 매칭 순서에 따라 관계가 붙었다 빠지지 않게.
    """
    def end(value: object) -> str | None:
        entity_id = lexicon.merged.get(value, value)
        if entity_id in lexicon.entities:
            return entity_id
        return lexicon.ticker_id(entity_id) if isinstance(entity_id, str) else None

    source, target = end(relation.get("from")), end(relation.get("to"))
    if relation.get("type") not in RELATION_TYPES or not source or not target or source == target:
        return None
    return source, target


def out_of_domain(relation: dict, lexicon: Lexicon) -> bool:
    """양끝은 풀리지만 관계 타입의 개체 타입 규칙(``RELATION_DOMAINS``)을 어기는 캐시 관계."""
    ends = resolve_relation(relation, lexicon)
    return ends is not None and not relation_domain_ok(
        relation["type"], lexicon.entities[ends[0]]["type"], lexicon.entities[ends[1]]["type"])


def _ticker_for_name(value: object) -> str | None:
    """이름이 곧 종목인지: 티커 표기('Meta'→META, 'CRWV') 또는 종목 사전의 정확한 이름·별칭('코어위브')."""
    import ticker_names

    text = " ".join(str(value or "").split())
    if re.fullmatch(r"[A-Za-z][A-Za-z.\-]{0,5}", text) and text.upper() in ticker_names._ALL_TICKERS:
        return text.upper()
    return ticker_names._INDEX.get(ticker_names._norm(text))


def normalize(value: object) -> str:
    return " ".join(unicodedata.normalize("NFKC", str(value or "")).casefold().split())


def slug(value: object) -> str:
    text = re.sub(r"[^0-9a-z가-힣]+", "-", normalize(value)).strip("-")
    return text[:48] or hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:12]


def _usable_alias(alias: str) -> bool:
    return len(alias) >= 2 and not alias.isdigit()


def _hangul_hit_ok(text: str, start: int, end: int, alias: str) -> bool:
    """한글 별칭 경계. 두 글자 별칭은 앞이 한글이면 버리고('인플레이션이란'), 뒤는 조사·접미만 허용('인도량' 제외)."""
    if len(alias) > 2:
        return True
    if start > 0 and "가" <= text[start - 1] <= "힣":
        return False
    tail_end = end
    while tail_end < len(text) and "가" <= text[tail_end] <= "힣":
        tail_end += 1
    tail = text[end:tail_end]
    return not tail or (len(tail) <= 3 and tail.startswith(_SHORT_SUFFIXES))


class Lexicon:
    """개체 사전. ``match`` 는 텍스트에 나온 개체 id 를 등장 순서로 돌려준다."""

    def __init__(self, entities: Iterable[dict] = (), *, etf_tickers: Iterable[str] = (), use_tickers: bool = True):
        self.entities: dict[str, dict] = {}
        self._alias_owner: dict[str, str] = {}
        self._ticker_owner: dict[str, str] = {}
        self._etf = {str(t).upper() for t in etf_tickers}
        self._use_tickers = use_tickers
        self._latin: re.Pattern | None = None
        self._hangul: re.Pattern | None = None
        # 학습 개체 id → 정식 개체 id (None 은 일반어라 버린 개체). compile 이 옛 추출 결과를 여기로 옮긴다.
        self.merged: dict[str, str | None] = {}
        for entity in entities:
            self.add(entity)

    def add(self, entity: dict, *, learned: bool = False) -> str | None:
        entity_id = str(entity.get("id") or "")
        entity_type = str(entity.get("type") or "")
        name = " ".join(str(entity.get("name") or "").split())
        if not entity_id or entity_type not in ENTITY_TYPES or not name or (learned and is_generic_name(name)):
            return None
        if entity_id in self.entities:
            return entity_id
        aliases = []
        for raw in [name, *(entity.get("aliases") or [])]:
            alias = normalize(raw)
            if (_usable_alias(alias) and alias not in aliases and self._alias_owner.get(alias, entity_id) == entity_id
                    and not (learned and alias in GENERIC_NAMES)):
                aliases.append(alias)
        tickers = [str(ticker).upper() for ticker in entity.get("tickers") or [entity.get("ticker")] if ticker]
        self.entities[entity_id] = {"id": entity_id, "type": entity_type, "name": name,
                                    "aliases": aliases[:MAX_ALIASES + 1], **({"ticker": tickers[0]} if tickers else {})}
        for alias in aliases[:MAX_ALIASES + 1]:
            self._alias_owner[alias] = entity_id
        for ticker in tickers:
            self._ticker_owner[ticker] = entity_id
        self._latin = self._hangul = None
        return entity_id

    def attach_aliases(self, entity_id: str, names: Iterable[object]) -> None:
        """정식 개체에 흡수한 학습 개체의 이름·별칭을 붙인다. 다른 개체가 가진 별칭과 일반어는 건너뛴다."""
        entity = self.entities[entity_id]
        for raw in names:
            alias = normalize(raw)
            if (not _usable_alias(alias) or alias in GENERIC_NAMES or alias in self._alias_owner
                    or len(entity["aliases"]) > MAX_ALIASES):
                continue
            entity["aliases"].append(alias)
            self._alias_owner[alias] = entity_id
            self._latin = self._hangul = None

    def canonical(self, entity: dict) -> str | None:
        """학습·제안 개체가 가리키는 기존 개체 id. 이름 → 같은 타입의 별칭 → 종목 사전 순(대소문자 무시). 없으면 None.

        별칭은 모델이 느슨하게 붙이기도 해서('AI 반도체' 테마에 '엔비디아') 타입이 같을 때만 합친다."""
        own = str(entity.get("id") or "")
        names = [entity.get("name"), *(entity.get("aliases") or [])]
        for index, raw in enumerate(names):
            owner = self._alias_owner.get(normalize(raw))
            if owner and owner != own and (index == 0 or self.entities[owner]["type"] == entity.get("type")):
                return owner
        if self._use_tickers and entity.get("type") in {"company", "asset"}:
            for raw in names:
                ticker = _ticker_for_name(raw)
                if ticker:
                    found = self._ticker_entity(ticker)
                    return found if found != own else None
        return None

    def _compile(self) -> None:
        latin = sorted((a for a in self._alias_owner if not _HANGUL.search(a)), key=len, reverse=True)
        hangul = sorted((a for a in self._alias_owner if _HANGUL.search(a)), key=len, reverse=True)
        self._latin = re.compile(r"(?<![0-9a-z])(?:" + "|".join(map(re.escape, latin)) + r")(?![0-9a-z])") if latin else None
        self._hangul = re.compile("|".join(map(re.escape, hangul))) if hangul else None

    def _ticker_entity(self, ticker: str) -> str:
        owner = self._ticker_owner.get(ticker)
        if owner:
            return owner
        import ticker_names

        is_asset = ticker in self._etf or ticker_names.is_macro(ticker) or ticker in getattr(ticker_names, "_KR_ETF", ())
        entity_id = f"{'asset' if is_asset else 'company'}:{ticker}"
        if entity_id not in self.entities:
            name = ticker_names.KR.get(ticker) or (ticker_names.KO.get(ticker) or (None,))[0] or ticker_names.EN.get(ticker) or ticker
            self.entities[entity_id] = {"id": entity_id, "type": "asset" if is_asset else "company",
                                        "name": str(name), "aliases": [], "ticker": ticker}
        return entity_id

    def match(self, text: object) -> list[str]:
        raw = unicodedata.normalize("NFKC", str(text or ""))
        if not raw.strip():
            return []
        if self._latin is None and self._hangul is None:
            self._compile()
        folded = raw.casefold()
        hits: list[tuple[int, str]] = []
        spans: list[tuple[int, int]] = []
        if self._latin is not None:
            for m in self._latin.finditer(folded):
                hits.append((m.start(), self._alias_owner[m.group(0)]))
                spans.append(m.span())
        if self._hangul is not None:
            for m in self._hangul.finditer(folded):
                if _hangul_hit_ok(folded, m.start(), m.end(), m.group(0)):
                    hits.append((m.start(), self._alias_owner[m.group(0)]))
                    spans.append(m.span())
        if self._use_tickers:
            import ticker_names

            # 사전 별칭이 이미 차지한 글자는 종목으로 다시 읽지 않는다: 'S&P500'(asset:sp500 ↔ SPY), 'ESS'(테마 ↔ 리츠).
            for start, end, ticker in ticker_names.mention_spans(raw, limit=12):
                if not any(start < stop and end > begin for begin, stop in spans):
                    hits.append((start, self._ticker_entity(ticker)))
        return list(dict.fromkeys(entity_id for _, entity_id in sorted(hits, key=lambda item: item[0])))

    def ticker_id(self, text: str) -> str | None:
        """``company:META``·``asset:SPY`` 처럼 종목 사전에 있는 티커 id 를 사전 개체로. 아니면 None.

        종목 개체는 claim 에서 처음 매칭될 때 만들어지므로, 매칭 전에도 id 로 찾을 수 있게 한다.
        """
        if not self._use_tickers or ":" not in text or text.split(":", 1)[0] not in {"company", "asset"}:
            return None
        import ticker_names

        ticker = text.split(":", 1)[1].upper()
        return self._ticker_entity(ticker) if ticker in ticker_names._ALL_TICKERS else None

    def resolve(self, value: object) -> str | None:
        """LLM 이 쓴 id·이름을 사전의 개체 id 로. 모르면 None."""
        text = str(value or "").strip()
        if text in self.entities:
            return text
        owner = self._alias_owner.get(normalize(text)) or self.ticker_id(text)
        if owner:
            return owner
        hits = self.match(text)
        return hits[0] if len(hits) == 1 else None


@lru_cache(maxsize=1)
def _seed_config() -> dict:
    return json.loads(_CONFIG_PATH.read_text(encoding="utf-8"))


def seed_lexicon(learned: Iterable[dict] = ()) -> Lexicon:
    """시드 + 학습 개체. 시드·종목 사전의 개체를 가리키는 학습 개체는 정식 개체로 합치고 ``lexicon.merged`` 에 적는다."""
    config = _seed_config()
    lexicon = Lexicon(config.get("entities", []), etf_tickers=config.get("etf_tickers", []))
    for entity in learned:
        entity_id = str(entity.get("id") or "")
        target = lexicon.canonical(entity)
        if target:
            lexicon.attach_aliases(target, [entity.get("name"), *(entity.get("aliases") or [])])
            lexicon.merged[entity_id] = target
        elif lexicon.add(entity, learned=True) is None:
            lexicon.merged[entity_id] = None
    return lexicon


# ── 페이지·claim ────────────────────────────────────────────────────────

def knowledge_pages(pages: Iterable[dict]) -> list[dict]:
    """온톨로지 원본이 되는 활성 페이지 (claim 이 있고 인사이트·허브가 아닌 것)."""
    return [page for page in pages or [] if isinstance(page, dict) and page.get("status") != "archived"
            and page.get("kind") not in {INSIGHT_KIND, "overview", "source_index"} and page_claims(page)]


def page_claims(page: dict) -> list[dict]:
    knowledge = page.get("source_knowledge")
    if not isinstance(knowledge, dict):
        knowledge = (page.get("raw") or {}).get("source_knowledge") if isinstance(page.get("raw"), dict) else None
    claims = knowledge.get("claims") if isinstance(knowledge, dict) else None
    return [claim for claim in claims or []
            if isinstance(claim, dict) and claim.get("claim_id") and str(claim.get("text") or "").strip()]


def claim_key(claim: dict) -> str:
    """claim id 와 문장의 지문. 같은 id 의 문장이 바뀌면 다른 claim 으로 본다."""
    return hashlib.sha256(f"{claim['claim_id']}\x1f{claim['text']}".encode("utf-8")).hexdigest()[:16]


def page_input_hash(page: dict) -> str:
    rows = sorted(f"{claim['claim_id']}\x1f{claim['text']}" for claim in page_claims(page))
    return hashlib.sha256("\x1e".join(rows).encode("utf-8")).hexdigest()


def covered_claim_keys(record: dict, page: dict) -> set[str]:
    """추출 캐시가 이미 읽은 claim 의 ``claim_key``.

    claim 장부는 합치기만 하므로(``wiki._merge_claim_ledgers``) 페이지가 바뀌어도 대개 claim 이 붙을 뿐이다.
    ``claim_keys`` 가 없는 옛 기록은 입력 해시가 지금 claim 과 같을 때만 전부 읽은 것으로 본다.
    """
    if isinstance(record.get("claim_keys"), list):
        return {str(key) for key in record["claim_keys"]}
    if record.get("input_hash") and record["input_hash"] == page_input_hash(page):
        return {claim_key(claim) for claim in page_claims(page)}
    return set()


def pending_claims(record: dict, page: dict) -> list[dict]:
    """페이지 claim 중 아직 추출하지 않은 것 — 새로 붙었거나 문장이 바뀐 claim."""
    covered = covered_claim_keys(record, page)
    return [claim for claim in page_claims(page) if claim_key(claim) not in covered]


def is_extracted(record: dict, page: dict) -> bool:
    return not pending_claims(record, page)


def _iso_day(*values: object) -> str:
    for value in values:
        match = re.match(r"(\d{4}-\d{2}-\d{2})", str(value or ""))
        if match:
            return match.group(1)
    return ""


# ── LLM 추출 검증 ───────────────────────────────────────────────────────

def _claim_blocks(pages: list[dict], lexicon: Lexicon) -> tuple[str, dict[str, dict], dict[str, dict]]:
    """프롬프트의 claim 블록, ``c1..cN`` → claim 매핑, claim 에 나온 기존 개체."""
    keymap: dict[str, dict] = {}
    known: dict[str, dict] = {}
    blocks = []
    for page in pages:
        lines = [f"## {str(page.get('title') or '')[:120]}"]
        for claim in page_claims(page):
            key = f"c{len(keymap) + 1}"
            keymap[key] = {"page_id": str(page.get("id")), "claim_id": str(claim["claim_id"]), "text": str(claim["text"])}
            for entity_id in lexicon.match(claim["text"]):
                known[entity_id] = lexicon.entities[entity_id]
            lines.append(f"- [{key}] {' '.join(str(claim['text']).split())[:600]}")
        blocks.append("\n".join(lines))
    return "\n".join(blocks), keymap, known


def _entity_rows(entities: Iterable[dict]) -> str:
    return "\n".join(f"- {e['id']} | {ENTITY_TYPES[e['type']]} | {e['name']}" for e in entities) or "- (없음)"


def _domain_text(types: frozenset[str]) -> str:
    if types == _ANY_TYPE:
        return "any"
    if len(_ANY_TYPE - types) <= 2:
        return "any but " + "|".join(name for name in ENTITY_TYPES if name not in types)
    return "|".join(name for name in ENTITY_TYPES if name in types)


def _relation_type_rows() -> str:
    """관계 타입과 허용 개체 타입. 도메인 밖 관계는 검증에서 버리므로 모델에게 미리 보여 준다."""
    rows = []
    for name, (label, symmetric) in RELATION_TYPES.items():
        sources, targets = RELATION_DOMAINS[name]
        ends = (f"either side: {_domain_text(sources)}" if symmetric
                else f"from: {_domain_text(sources)}; to: {_domain_text(targets)}")
        rows.append(f"- {name}: {label}{' (대칭)' if symmetric else ' (from → to)'} [{ends}]")
    return "\n".join(rows)


def build_extraction_request(pages: list[dict], lexicon: Lexicon) -> tuple[str, dict[str, dict]]:
    """한 번의 LLM 호출에 넣을 프롬프트와 ``c1..cN`` → claim 매핑."""
    claims, keymap, known = _claim_blocks(pages, lexicon)
    known_rows = _entity_rows(known.values())
    relation_rows = _relation_type_rows()
    prompt = f"""You extract a typed knowledge graph from investment-wiki claims. Return ONE JSON object only.

<entity_types>
{chr(10).join(f"- {name}: {label}" for name, label in ENTITY_TYPES.items())}
</entity_types>
<relation_types>
{relation_rows}
</relation_types>
<known_entities>
{known_rows}
</known_entities>
<claims>
{claims}
</claims>

Rules:
- Use a known entity id when the claim names that entity. Declare a new entity only for a specific named
  company, person, institution, country/region, asset, indicator, sector, theme or event that appears
  verbatim in a claim. Never declare generic words (시장, 투자자, 정부, 기업, 채널, 출처, 메시지).
- "name" and every alias must be copied verbatim from the claims. At most 3 aliases.
- A relation needs both entities named in the claims it cites, and the claim text must state that relation.
  Do not infer relations from background knowledge. Cite 1-4 claim keys.
- positive_for / negative_for: "from" is the cause, "to" is what gains or loses (price, earnings, supply, odds).
- Skip trivia with no market, policy, industry or company meaning (a city being in a state, an agency
  being in its country, who attended an event). Being listed together is not a relation: an earnings
  calendar, a top-N ranking or a watchlist relates nothing. An empty "relations" list is valid.
- "note" is one short Korean phrase (max 60 chars) quoting how the claims state the relation.
- "modality": "view" when the claims present the relation as someone's forecast, target, expectation, evaluation
  or recommendation; "reported" when they report it as something that happened or exists.

JSON schema:
{{"entities": [{{"name": "...", "type": "<entity type>", "aliases": ["..."]}}],
  "relations": [{{"type": "<relation type>", "from": "<known id or new entity name>", "to": "<...>",
                 "claims": ["c1"], "note": "...", "modality": "reported|view"}}]}}"""
    return prompt, keymap


def build_review_request(pages: list[dict], relations: list[dict], lexicon: Lexicon, *, additions: bool = True
                         ) -> tuple[str, dict[str, dict], dict[str, dict]]:
    """반대편 검토자에게 보낼 프롬프트, claim 매핑, ``r1..rN`` → 검토 대상 관계.

    검토자는 추출 모델의 설명(note)을 보지 않는다 — 제안된 관계와 claim 원문만으로 판단한다.
    ``additions=False`` 는 검토자가 더한 관계를 되검토하는 단계로, 판정만 받고 새 관계는 받지 않는다.
    """
    claims, keymap, known = _claim_blocks(pages, lexicon)
    key_of = {(row["page_id"], row["claim_id"]): key for key, row in keymap.items()}
    relmap: dict[str, dict] = {}
    rows = []
    for relation in relations:
        keys = [key_of[pair] for item in relation.get("evidence") or []
                if (pair := (item.get("page_id"), item.get("claim_id"))) in key_of]
        ends = resolve_relation(relation, lexicon)  # 그래프와 같은 규칙 — 합쳐진 개체는 정식 id 로 묻는다
        if not keys or ends is None:
            continue
        relation_key = f"r{len(relmap) + 1}"
        relmap[relation_key] = relation
        for entity_id in ends:
            known[entity_id] = lexicon.entities[entity_id]
        rows.append(f"- {relation_key}: {relation['type']} | {ends[0]} → {ends[1]} | cites {', '.join(keys)}")
    reason_rows = "\n".join(f"- {name}: {label}" for name, label in REVIEW_REASONS.items())
    missed_rule = """- "missed": relations the claims state that the proposer omitted — first of all the ones that run against the
  proposed relations (the losing side of a positive_for, a stated risk, a competing party). Same grounding as the
  proposer: both entities named in the cited claims, 1-4 claim keys, entity ids from <entities> or exact names
  from the claims. An empty list is valid.""" if additions else """- Additions are closed at this stage: return "entities": [] and "missed": []."""
    prompt = f"""You are the opposing reviewer of a knowledge graph built from investment-wiki claims. Another model
proposed the relations below. Argue the other side: look for every ground on which a proposed relation should NOT
enter the graph as fact, and for what the proposer left out. Return ONE JSON object only.

<relation_types>
{_relation_type_rows()}
</relation_types>
<entities>
{_entity_rows(known.values())}
</entities>
<claims>
{claims}
</claims>
<proposed_relations>
{chr(10).join(rows)}
</proposed_relations>
<reason_codes>
{reason_rows}
</reason_codes>

Rules:
- Judge from the claim text only. No background knowledge, and no benefit of the doubt for the proposer.
- "reject": the cited claims do not state the relation (not_stated), state the opposite direction (reversed), only
  list the two entities together (listed_only), or the relation has no market, policy or industry meaning (trivial).
- "view": the claims do state it, but as a forecast, target or expectation (forecast), as an evaluation,
  recommendation or one-sided promotional framing (opinion), or only under a condition (conditional). A broker's or
  commentator's outlook is a view even when it is worded confidently.
- "keep": the claims report it as something that happened or exists and you found no ground above.
- When ANOTHER claim in <claims> points the opposite way or disputes the relation, add reason "contradicted" and put
  those claim keys in "counter". Never list the relation's own cited claims there.
{missed_rule}
- Give exactly one review per proposed relation.

JSON schema:
{{"reviews": [{{"id": "r1", "verdict": "keep|view|reject", "reasons": ["<reason code>"], "counter": ["c2"]}}],
  "entities": [{{"name": "...", "type": "<entity type>", "aliases": ["..."]}}],
  "missed": [{{"type": "<relation type>", "from": "<id or name>", "to": "<...>", "claims": ["c1"], "note": "...",
              "modality": "reported|view"}}]}}"""
    return prompt, keymap, relmap


def validate_review(payload: object, relmap: dict[str, dict], keymap: dict[str, dict], lexicon: Lexicon) -> dict:
    """검토 응답을 닫힌 규칙으로 걸러 ``{"reviews": {r키: 판정}, "missed": 추출 결과, "rejected": 사유별 수}``.

    - reject 는 claim 이 관계를 말하지 않는다는 사유가 있을 때만 받는다. 전망·평가라는 이유만이면 view 로 낮춘다.
    - contradicted 는 그 관계가 인용하지 않은 다른 claim 을 반대 근거로 댈 때만 받는다.
    - 검토자가 빠졌다고 제안한 관계는 추출과 같은 근거 검증(``validate_extraction``)을 통과해야 한다.
    """
    rejected: Counter[str] = Counter()
    if not isinstance(payload, dict) or not isinstance(payload.get("reviews"), list):
        return {"reviews": {}, "missed": {"entities": [], "relations": [], "rejected": {}},
                "rejected": {"payload_invalid": 1}}
    key_of = {(row["page_id"], row["claim_id"]): key for key, row in keymap.items()}
    reviews: dict[str, dict] = {}
    for item in payload["reviews"]:
        relation = relmap.get(item.get("id")) if isinstance(item, dict) else None
        if relation is None or item.get("verdict") not in REVIEW_VERDICTS or item["id"] in reviews:
            rejected["review_invalid"] += 1
            continue
        verdict = item["verdict"]
        reasons = list(dict.fromkeys(reason for reason in item.get("reasons") or []
                                     if isinstance(reason, str) and reason in REVIEW_REASONS))
        own = {key_of.get((row.get("page_id"), row.get("claim_id"))) for row in relation.get("evidence") or []}
        counter = list(dict.fromkeys(key for key in item.get("counter") or []
                                     if isinstance(key, str) and key in keymap and key not in own))[:4]
        if "contradicted" in reasons and not counter:
            reasons.remove("contradicted")
            rejected["counter_unsupported"] += 1
        if "contradicted" not in reasons:
            counter = []
        if verdict == "reject" and not _REJECT_REASONS.intersection(reasons):
            if not _VIEW_REASONS.intersection(reasons):
                rejected["reject_unfounded"] += 1
                continue
            verdict = "view"
            rejected["reject_downgraded"] += 1
        if verdict == "keep" and _VIEW_REASONS.intersection(reasons):
            verdict = "view"
        reviews[item["id"]] = {
            "verdict": verdict, "reasons": reasons[:4],
            "counter": [{"page_id": keymap[key]["page_id"], "claim_id": keymap[key]["claim_id"]} for key in counter],
        }
    missed = validate_extraction({"entities": payload.get("entities"), "relations": payload.get("missed") or []},
                                 keymap, lexicon)
    proposed = {(relation["type"], *ends) for relation in relmap.values()
                if (ends := resolve_relation(relation, lexicon))}
    missed["relations"] = [relation for relation in missed["relations"]
                           if (relation["type"], relation["from"], relation["to"]) not in proposed]
    used = {relation[side] for relation in missed["relations"] for side in ("from", "to")}
    missed["entities"] = [entity for entity in missed["entities"] if entity["id"] in used]
    return {"reviews": reviews, "missed": missed, "rejected": dict(rejected)}


def validate_extraction(payload: object, keymap: dict[str, dict], lexicon: Lexicon) -> dict:
    """LLM 응답에서 근거가 확인되는 개체·관계만 남긴다. 개별 항목만 버리고 사유를 센다."""
    rejected: Counter[str] = Counter()
    if not isinstance(payload, dict):
        return {"entities": [], "relations": [], "rejected": {"payload_invalid": 1}}
    corpus = normalize(" \n ".join(row["text"] for row in keymap.values()))
    local = Lexicon(lexicon.entities.values(), etf_tickers=lexicon._etf, use_tickers=lexicon._use_tickers)
    new_entities: dict[str, dict] = {}
    for item in payload.get("entities") if isinstance(payload.get("entities"), list) else []:
        if not isinstance(item, dict):
            rejected["entity_invalid"] += 1
            continue
        name = " ".join(str(item.get("name") or "").split())
        entity_type = str(item.get("type") or "")
        if entity_type not in ENTITY_TYPES or not 2 <= len(name) <= 60 or name.isdigit():
            rejected["entity_invalid"] += 1
            continue
        if local.resolve(name):
            continue  # 이미 아는 개체
        if is_generic_name(name):
            rejected["entity_generic"] += 1
            continue
        if normalize(name) not in corpus:
            rejected["entity_not_in_claims"] += 1
            continue
        aliases = [" ".join(str(alias).split()) for alias in item.get("aliases") or [] if isinstance(alias, str)]
        aliases = [alias for alias in aliases if 2 <= len(alias) <= 60 and normalize(alias) in corpus][:3]
        entity = {"id": f"{entity_type}:{slug(name)}", "type": entity_type, "name": name, "aliases": aliases}
        target = local.canonical(entity)
        if target:
            # 'Meta'·'앤스로픽'·'코어위브' 처럼 이미 있는 개체의 다른 표기 — 새 개체를 만들지 않고 이름만 붙인다.
            local.attach_aliases(target, [name, *aliases])
            continue
        if local.add(entity, learned=True):
            new_entities[entity["id"]] = entity
    relations = []
    seen: set[tuple] = set()
    for item in payload.get("relations") if isinstance(payload.get("relations"), list) else []:
        if not isinstance(item, dict) or item.get("type") not in RELATION_TYPES:
            rejected["relation_type_invalid"] += 1
            continue
        keys = [key for key in item.get("claims") or [] if isinstance(key, str) and key in keymap][:4]
        source, target = local.resolve(item.get("from")), local.resolve(item.get("to"))
        if not keys or not source or not target or source == target:
            rejected["relation_unresolved"] += 1
            continue
        if not relation_domain_ok(item["type"], local.entities[source]["type"], local.entities[target]["type"]):
            rejected["relation_domain_invalid"] += 1
            continue
        mentioned = {entity_id for key in keys for entity_id in local.match(keymap[key]["text"])}
        if source not in mentioned or target not in mentioned:
            rejected["relation_not_grounded"] += 1
            continue
        if RELATION_TYPES[item["type"]][1] and source > target:
            source, target = target, source
        identity = (item["type"], source, target, tuple(sorted(keys)))
        if identity in seen:
            continue
        seen.add(identity)
        relations.append({
            "type": item["type"], "from": source, "to": target,
            "evidence": [{"page_id": keymap[key]["page_id"], "claim_id": keymap[key]["claim_id"]} for key in keys],
            "note": " ".join(str(item.get("note") or "").split())[:80],
            **({"modality": item["modality"]} if item.get("modality") in RELATION_MODALITIES else {}),
        })
    used = {relation[side] for relation in relations for side in ("from", "to")}
    return {"entities": [entity for entity_id, entity in new_entities.items() if entity_id in used],
            "relations": relations, "rejected": dict(rejected)}


# ── 컴파일 ──────────────────────────────────────────────────────────────

def relation_id(relation_type: str, source: str, target: str) -> str:
    return hashlib.sha256(f"{relation_type}|{source}|{target}".encode("utf-8")).hexdigest()[:16]


def learned_entities(extractions: dict) -> list[dict]:
    rows: dict[str, dict] = {}
    for record in (extractions.get("pages") or {}).values():
        for entity in record.get("entities") or []:
            if isinstance(entity, dict) and entity.get("id"):
                rows.setdefault(entity["id"], entity)
    return list(rows.values())


def _unreviewed(record: dict, *, reviewer: bool) -> bool:
    return any((relation.get("origin") == "reviewer") is reviewer and "review" not in relation
               for relation in record.get("relations") or [])


def review_stale(record: dict) -> bool:
    """검토 기록이 지금 추출을 덮지 못한다 — 입력이 바뀌었거나 검토 뒤에 다시 추출했다(``extracted_at`` > ``reviewed_at``).

    claim 을 다시 읽기만 하면 입력 해시가 그대로라 해시만으로는 새 관계를 놓친다.
    """
    review = record.get("review") or {}
    return (review.get("input_hash") != record.get("input_hash")
            or str(review.get("reviewed_at") or "") < str(record.get("extracted_at") or ""))


def needs_review(record: dict, page: dict) -> bool:
    """추출은 끝났는데 반대 검토를 아직 받지 않은 추출 모델 제안이 있는 페이지.

    검토를 받고도 판정이 빠진 관계가 남으면 한 번 더 묻고(``review.retried``) 거기서 멈춘다.
    """
    return ((review_stale(record) or not (record.get("review") or {}).get("retried"))
            and _unreviewed(record, reviewer=False) and is_extracted(record, page))


def needs_cross_review(record: dict, page: dict) -> bool:
    """반대 검토는 끝났는데, 검토자가 더한 관계를 다른 쪽이 아직 되검토하지 않은 페이지."""
    review = record.get("review") or {}
    return (review.get("input_hash") == record.get("input_hash") and "cross" not in review
            and _unreviewed(record, reviewer=True) and is_extracted(record, page))


def compile_ontology(pages: Iterable[dict], extractions: dict | None = None, *, generated_at: str,
                     lexicon: Lexicon | None = None, source_providers: dict[str, str] | None = None) -> dict:
    """활성 페이지의 claim 과 추출 캐시로 전체 그래프를 만든다. 순수 함수.

    ``source_providers`` 는 source revision id → 수집 출처 이름(``telegram:kwusa``). 발행자를 모르는 revision 은
    모두 ``unknown`` 한 곳으로 묶는다 — 누가 말했는지 모르는 글끼리는 서로 독립이라고 세지 않는다.
    """
    extractions = extractions or {"pages": {}}
    lexicon = lexicon or seed_lexicon(learned_entities(extractions))
    source_providers = source_providers or {}
    sources = knowledge_pages(pages)
    claim_index: dict[tuple[str, str], dict] = {}
    stats: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"claims": [], "pages": set(), "revisions": set(), "publishers": set(), "days": []})
    co_mentions: Counter[tuple[str, str]] = Counter()
    publishers: dict[str, dict] = {}
    review_stats: Counter[str] = Counter()
    # 검토까지 끝난 페이지를 어느 제공자가 추출·검토·되검토했는지. 한 모델이 혼자 다 했으면 여기서 드러난다.
    models: dict[str, Counter[str]] = {"extractor": Counter(), "reviewer": Counter(), "cross": Counter()}
    extracted_pages = 0
    for page in sources:
        page_id = str(page.get("id"))
        seen_day = _iso_day(page.get("updated_at"), page.get("created_at"))
        record = (extractions.get("pages") or {}).get(page_id) or {}
        extracted = is_extracted(record, page)
        extracted_pages += extracted
        if needs_review(record, page):
            review_stats["pages_pending"] += 1
        elif extracted and (record.get("review") or {}).get("input_hash") == record["input_hash"]:
            review_stats["pages_reviewed"] += 1
            models["extractor"][record.get("extractor") or UNKNOWN_MODEL] += 1
            models["reviewer"][record["review"].get("reviewer") or UNKNOWN_MODEL] += 1
            if "cross" in record["review"]:
                models["cross"][record["review"]["cross"].get("reviewer") or UNKNOWN_MODEL] += 1
        if needs_cross_review(record, page):
            review_stats["pages_cross_pending"] += 1
        for claim in page_claims(page):
            claim_id = str(claim["claim_id"])
            revision = str(claim.get("source_revision_id") or page_id)
            day = _iso_day(claim.get("as_of")) or seen_day
            mentions = lexicon.match(claim["text"])
            provider = source_providers.get(revision)
            who = _publisher(provider) if provider else {"id": UNKNOWN_PUBLISHER, "name": "발행자 미상", "role": "other"}
            publishers.setdefault(who["id"], {**who, "claims": 0})["claims"] += 1
            claim_index[(page_id, claim_id)] = {"revision": revision, "day": day, "mentions": mentions,
                                                "competing": bool(claim.get("competing_claim_ids")),
                                                "publisher": who["id"], "role": who["role"],
                                                "view": _VIEW_WORDING.search(str(claim["text"])) is not None}
            for entity_id in mentions:
                row = stats[entity_id]
                row["claims"].append([page_id, claim_id])
                row["pages"].add(page_id)
                row["revisions"].add(revision)
                row["publishers"].add(who["id"])
                if day:
                    row["days"].append(day)
            for index, left in enumerate(mentions):
                for right in mentions[index + 1:]:
                    co_mentions[tuple(sorted((left, right)))] += 1

    merged: dict[tuple[str, str, str], dict] = {}
    dropped: list[dict] = []
    for page_id, record in (extractions.get("pages") or {}).items():
        for relation in record.get("relations") or []:
            ends = resolve_relation(relation, lexicon)
            if ends is None:
                continue
            relation_type, (source, target) = relation["type"], ends
            if not relation_domain_ok(relation_type, lexicon.entities[source]["type"], lexicon.entities[target]["type"]):
                review_stats["domain_dropped"] += 1
                continue
            if RELATION_TYPES[relation_type][1] and source > target:
                source, target = target, source
            evidence = [item for item in relation.get("evidence") or []
                        if (item.get("page_id"), item.get("claim_id")) in claim_index]
            if not evidence:
                continue  # 근거 claim 이 사라진 관계는 버린다
            review = relation.get("review") if isinstance(relation.get("review"), dict) else {}
            # 검토자가 더한 관계도 다른 쪽의 되검토를 받는다. 그 전까지는 "added"(되검토 대기)로 센다.
            added = relation.get("origin") == "reviewer"
            verdict = review.get("verdict") or ("added" if added else "unreviewed")
            if added:
                review_stats["added"] += 1
                review_stats["added_rejected"] += verdict == "reject"
                review_stats["added_unchecked"] += verdict == "added"
            else:
                review_stats[verdict] += 1
            if verdict == "reject":
                # 반대편이 claim 에 없는 관계라고 판정 — 그래프에는 넣지 않고, 사람이 되짚어 볼 수 있게 목록으로 남긴다.
                dropped.append({"type": relation_type, "from": source, "to": target,
                                "reasons": list(review.get("reasons") or []), "note": str(relation.get("note") or ""),
                                "evidence": [[item["page_id"], item["claim_id"]] for item in evidence],
                                **({"origin": "reviewer"} if added else {})})
                continue
            row = merged.setdefault((relation_type, source, target),
                                    {"evidence": [], "notes": [], "counter": [], "reported": 0, "verdicts": Counter(),
                                     "reasons": []})
            for item in evidence:
                pair = [item["page_id"], item["claim_id"]]
                if pair not in row["evidence"]:
                    row["evidence"].append(pair)
            if relation.get("note") and relation["note"] not in row["notes"]:
                row["notes"].append(relation["note"])
            # 한 번의 진술이 견해인지: 추출 모델·검토자 중 한쪽이라도 견해라 했거나, 인용 claim 이 모두 전망·평가 어투.
            is_view = (relation.get("modality") == "view" or verdict == "view"
                       or all(claim_index[(item["page_id"], item["claim_id"])]["view"] for item in evidence))
            row["reported"] += not is_view
            row["verdicts"][verdict] += 1
            row["reasons"] += [reason for reason in review.get("reasons") or [] if reason not in row["reasons"]]
            for item in review.get("counter") or []:
                pair = [item.get("page_id"), item.get("claim_id")]
                if tuple(pair) in claim_index and pair not in row["counter"] and pair not in row["evidence"]:
                    row["counter"].append(pair)

    relation_days: dict[tuple[str, str, str], list[date]] = {
        key: [day for pid, cid in row["evidence"] if (day := _parse_day(claim_index[(pid, cid)]["day"])) is not None]
        for key, row in merged.items()}

    relations = []
    for (relation_type, source, target), row in merged.items():
        facts = [claim_index[(page_id, claim_id)] for page_id, claim_id in row["evidence"]]
        revisions = {fact["revision"] for fact in facts}
        voices = sorted({fact["publisher"] for fact in facts})
        opposite = _OPPOSITE.get(relation_type)
        opp_key = (opposite, source, target) if opposite else None
        superseded_by = ""
        supersedes = ""
        opposite_contested = False
        if opp_key is not None and opp_key in merged:
            polarity = _polarity_state(relation_days[(relation_type, source, target)], relation_days[opp_key])
            opposite_contested = polarity == "contested"
            if polarity == "supersedes":
                supersedes = relation_id(opposite, source, target)
            elif polarity == "superseded":
                superseded_by = relation_id(opposite, source, target)
        contested = any(fact["competing"] for fact in facts) or bool(row["counter"]) or opposite_contested
        if superseded_by and not contested:
            state = "superseded"
        elif contested:
            state = "contested"
        elif len(voices) >= 2:
            state = "corroborated"
        else:
            state = "asserted"
        relations.append({
            "id": relation_id(relation_type, source, target), "type": relation_type, "from": source, "to": target,
            "evidence": row["evidence"][:MAX_EVIDENCE_PER_RELATION], "source_count": len(revisions),
            "publisher_count": len(voices), "publishers": voices,
            "perspectives": sorted({fact["role"] for fact in facts}),
            "state": state,
            "modality": "reported" if row["reported"] else "view",
            "review": {**dict(row["verdicts"]), **({"reasons": row["reasons"][:4]} if row["reasons"] else {})},
            **({"counter": row["counter"][:8]} if row["counter"] else {}),
            **({"superseded_by": superseded_by} if superseded_by else {}),
            **({"supersedes": supersedes} if supersedes else {}),
            "last_seen": max((fact["day"] for fact in facts), default=""), "notes": row["notes"][:3],
        })
    relations.sort(key=lambda item: (-item["source_count"], item["type"], item["from"], item["to"]))
    degree: Counter[str] = Counter()
    for relation in relations:
        degree[relation["from"]] += 1
        degree[relation["to"]] += 1

    entities = {}
    for entity_id in sorted(set(stats) | set(degree), key=lambda key: (-len(stats[key]["claims"]), key)):
        row, entity = stats[entity_id], lexicon.entities[entity_id]
        entities[entity_id] = {
            "id": entity_id, "type": entity["type"], "name": entity["name"],
            "aliases": [alias for alias in entity.get("aliases") or [] if alias != normalize(entity["name"])],
            **({"ticker": entity["ticker"]} if entity.get("ticker") else {}),
            "claim_count": len(row["claims"]), "page_count": len(row["pages"]), "source_count": len(row["revisions"]),
            "publisher_count": len(row["publishers"]), "relation_count": degree[entity_id],
            "first_seen": min(row["days"], default=""), "last_seen": max(row["days"], default=""),
            "claims": row["claims"],
        }
    pairs = [[left, right, count] for (left, right), count in co_mentions.most_common(MAX_CO_MENTIONS) if count >= 2]
    return {
        "schema_version": SCHEMA_VERSION, "generated_at": generated_at,
        "stats": {
            "pages": len(sources), "claims": len(claim_index), "extracted_pages": int(extracted_pages),
            "entities": len(entities), "relations": len(relations),
            "entity_types": dict(Counter(entity["type"] for entity in entities.values())),
            "relation_types": dict(Counter(relation["type"] for relation in relations)),
            "relation_states": dict(Counter(relation["state"] for relation in relations)),
            "relation_modalities": dict(Counter(relation["modality"] for relation in relations)),
            "review": {key: count for key, count in review_stats.items() if count},
            "models": {role: dict(counts) for role, counts in models.items() if counts},
            "perspectives": dict(Counter(fact["role"] for fact in claim_index.values())),
        },
        "publishers": dict(sorted(publishers.items(), key=lambda item: -item[1]["claims"])),
        "rejected": dropped[:MAX_REJECTED_LISTED],
        "entities": entities, "relations": relations, "co_mentions": pairs,
        # 정식 개체로 합친 옛 학습 개체 id → 정식 id. 옛 id 로 쓴 인사이트 페이지를 이어받는 데 쓴다.
        "merged_entities": {old: new for old, new in sorted(lexicon.merged.items()) if new},
    }


# ── 저장·조회 ───────────────────────────────────────────────────────────

def ontology_dir() -> Path:
    from agent_console import wiki

    return wiki.wiki_artifacts_dir() / "ontology"


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def load_extractions(root: Path | None = None) -> dict:
    path = (root or ontology_dir()) / "extractions.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"schema_version": SCHEMA_VERSION, "pages": {}}
    return data if isinstance(data, dict) and isinstance(data.get("pages"), dict) else {"schema_version": SCHEMA_VERSION, "pages": {}}


def save_extractions(extractions: dict, root: Path | None = None) -> None:
    _write_atomic((root or ontology_dir()) / "extractions.json", json.dumps(extractions, ensure_ascii=False))


def save_ontology(ontology: dict, root: Path | None = None) -> Path:
    root = root or ontology_dir()
    _write_atomic(root / "ontology.json", json.dumps(ontology, ensure_ascii=False))
    _write_atomic(root / "ontology.md", render_markdown(ontology))
    return root


_LOADED: dict[str, tuple[tuple[int, int], dict, Lexicon]] = {}


def load_ontology(root: Path | None = None) -> dict | None:
    loaded = _load(root)
    return loaded[0] if loaded else None


def _load(root: Path | None = None) -> tuple[dict, Lexicon] | None:
    path = (root or ontology_dir()) / "ontology.json"
    try:
        stat = path.stat()
    except OSError:
        return None
    # 원자적 교체는 매번 새 inode 를 만든다 — 같은 틱 안에 두 번 저장돼도 구분된다.
    version = (stat.st_mtime_ns, stat.st_ino)
    cached = _LOADED.get(str(path))
    if cached and cached[0] == version:
        return cached[1], cached[2]
    try:
        ontology = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(ontology, dict) or not isinstance(ontology.get("entities"), dict):
        return None
    lexicon = Lexicon(ontology["entities"].values(), etf_tickers=_seed_config().get("etf_tickers", []))
    _LOADED[str(path)] = (version, ontology, lexicon)
    return ontology, lexicon


def entity_relations(ontology: dict, entity_id: str) -> list[dict]:
    return [relation for relation in ontology.get("relations") or []
            if entity_id in (relation.get("from"), relation.get("to"))]


def relation_phrase(ontology: dict, relation: dict) -> str:
    entities = ontology.get("entities") or {}
    label, symmetric = RELATION_TYPES.get(relation.get("type"), (str(relation.get("type")), False))
    left = (entities.get(relation.get("from")) or {}).get("name") or relation.get("from")
    right = (entities.get(relation.get("to")) or {}).get("name") or relation.get("to")
    return f"{left} {'↔' if symmetric else '→'} {right} [{label}]"


def relation_label(relation: dict) -> str:
    """관계 한 줄 요약: 상태 · (견해) · 발행자 수 · 출처 수. 발행자 정보가 없는 옛 산출물도 읽는다."""
    parts = [RELATION_STATES.get(relation.get("state"), str(relation.get("state")))]
    if relation.get("modality") == "view":
        parts.append(RELATION_MODALITIES["view"])
    if relation.get("publisher_count"):
        parts.append(f"발행자 {relation['publisher_count']}곳")
    parts.append(f"출처 {relation.get('source_count', 0)}개")
    return " · ".join(parts)


def find_entities(text: object, *, limit: int = 3, root: Path | None = None) -> list[dict]:
    """질문·문장에 나온 개체를 온톨로지에서 찾는다 (근거가 많은 순)."""
    loaded = _load(root)
    if not loaded or not str(text or "").strip():
        return []
    ontology, lexicon = loaded
    hits = [ontology["entities"][entity_id] for entity_id in lexicon.match(text) if entity_id in ontology["entities"]]
    hits.sort(key=lambda entity: (-entity.get("relation_count", 0), -entity.get("source_count", 0)))
    return hits[:max(0, limit)]


def insight_entity_id(page: dict) -> str:
    """인사이트가 다루는 개체 id. 태그는 저장하면서 소문자가 되므로 (`company:NVDA` → `company:nvda`) 메타를 먼저 본다."""
    knowledge = page.get("source_knowledge")
    meta = knowledge.get("insight") if isinstance(knowledge, dict) else None
    if isinstance(meta, dict) and meta.get("entity_id"):
        return str(meta["entity_id"])
    for tag in page.get("tags") or []:
        if str(tag).startswith(ENTITY_TAG_PREFIX):
            return str(tag)[len(ENTITY_TAG_PREFIX):]
    return ""


# 2026-11-18 운영 그래프 관계 480건 중 427건이 발행자 1곳·출처 1개였다. 프롬프트에는 여러 출처가 받친 관계를 먼저
# 넣고, 출처 1개 관계는 개체마다 이만큼만 채운다.
CONTEXT_RELATIONS = 4
CONTEXT_SINGLE_SOURCE_RELATIONS = 2


def _parse_day(value: object) -> date | None:
    text = str(value or "").strip()[:10]
    if len(text) != 10:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _polarity_state(mine: list[date], theirs: list[date]) -> str:
    """같은 두 개체의 반대 극성 관계 사이 판정: ``supersedes`` | ``superseded`` | ``contested``.

    기준은 두 쪽 근거 중 가장 최근 날이고, 그 전 SUPERSESSION_DAYS 창 안의 근거 수를 센다. 반대쪽이 창 안에 하나도
    없거나, 이쪽이 SUPERSESSION_DOMINANCE 배 이상 많고 마지막 근거도 더 최신이면 이쪽이 대체한다.
    날짜를 모르는 쪽이 있으면 순서를 알 수 없으니 엇갈림이다.
    """
    if not mine or not theirs:
        return "contested"
    since = max(max(mine), max(theirs)) - timedelta(days=SUPERSESSION_DAYS)
    recent_mine = sum(day >= since for day in mine)
    recent_theirs = sum(day >= since for day in theirs)
    if not recent_theirs or (recent_mine >= SUPERSESSION_DOMINANCE * recent_theirs and max(mine) >= max(theirs)):
        return "supersedes"
    if not recent_mine or (recent_theirs >= SUPERSESSION_DOMINANCE * recent_mine and max(theirs) >= max(mine)):
        return "superseded"
    return "contested"


def _recency_decay(last_seen: object, ref_day: date | None, *, half_life: float = RECENCY_HALF_LIFE_DAYS) -> float:
    """오래될수록 지수 감쇠(half_life일당 0.5). 기준일이 있을 때 날짜 미상 관계는 1반감기(0.5)로 보수 처리한다."""
    if ref_day is None:
        return 1.0
    seen = _parse_day(last_seen)
    if seen is None:
        return 0.5
    age_days = max(0, (ref_day - seen).days)
    return math.pow(0.5, age_days / max(1.0, float(half_life)))


def _is_superseded(relation: dict) -> bool:
    return relation.get("state") == "superseded" or bool(relation.get("superseded_by"))


def _ontology_ref_day(ontology: dict, as_of: object = None) -> date | None:
    explicit = _parse_day(as_of)
    if explicit is not None:
        return explicit
    gen = _parse_day(ontology.get("generated_at"))
    if gen is not None:
        return gen
    days = [_parse_day(r.get("last_seen")) for r in ontology.get("relations") or []]
    valid = [d for d in days if d is not None]
    return max(valid) if valid else None


def _single_source(relation: dict) -> bool:
    return (relation.get("publisher_count") or 0) <= 1 and (relation.get("source_count") or 0) <= 1


def _relation_rank_score(relation: dict, ref_day: date | None) -> tuple:
    """관계 우선순위: 활성(비대체) → 복수발행자(corroborated) → 감쇠 발행자·출처 점수 → 보도 우선."""
    decay = _recency_decay(relation.get("last_seen"), ref_day)
    pub_score = float(relation.get("publisher_count") or 0) * decay
    src_score = float(relation.get("source_count") or 0) * decay
    return (
        _is_superseded(relation),
        relation.get("state") != "corroborated",
        -round(pub_score, 6),
        -round(src_score, 6),
        relation.get("modality") == "view",
    )


def context_relations(ontology: dict, entity_id: str, *, as_of: object = None) -> tuple[list[dict], int]:
    """프롬프트에 넣을 관계와 빠진 출처 1개 관계 수. 시간 감쇠(반감기 30일) 적용."""
    ref_day = _ontology_ref_day(ontology, as_of=as_of)
    ranked = sorted(entity_relations(ontology, entity_id), key=lambda r: _relation_rank_score(r, ref_day))
    active = [r for r in ranked if not _is_superseded(r)]
    pool = active if active else ranked
    backed = [relation for relation in pool if not _single_source(relation)][:CONTEXT_RELATIONS]
    single = [relation for relation in pool if _single_source(relation)]
    shown = single[:min(CONTEXT_SINGLE_SOURCE_RELATIONS, CONTEXT_RELATIONS - len(backed))]
    return backed + shown, len(single) - len(shown)


_ALLOWED_TWO_HOP_DIRS = frozenset({
    ("out", "out"),
    ("out", "sym"),
    ("sym", "out"),
    ("sym", "sym"),
    ("in", "in"),
    ("in", "sym"),
    ("sym", "in"),
})


def two_hop_chains(
    ontology: dict,
    entity_id: str,
    *,
    exclude_targets: set[str] | None = None,
    max_chains: int = CONTEXT_TWO_HOP_MAX,
    as_of: object = None,
) -> list[tuple[dict, dict, str, str]]:
    """복수 발행자 일치(corroborated) 엣지만 방향 일관성 있게 따라가는 2-hop 연쇄 경로 [(r1, r2, mid_id, dest_id)].

    하류(A → M → D)와 상류(D → M → A), 대칭(↔) 조합만 허용하며, 충돌기(A → M ← D)와
    공통원인 분기(A ← M → D)는 인과 연쇄로 착각하지 않도록 제외한다.
    """
    if max_chains <= 0:
        return []
    ref_day = _ontology_ref_day(ontology, as_of=as_of)
    corroborated = [
        r for r in ontology.get("relations") or []
        if r.get("state") == "corroborated" and not _is_superseded(r)
    ]
    if not corroborated:
        return []
    adj: dict[str, list[tuple[dict, str, str]]] = defaultdict(list)
    for rel in corroborated:
        src, dst = str(rel.get("from") or ""), str(rel.get("to") or "")
        if not src or not dst or src == dst:
            continue
        _label, symmetric = RELATION_TYPES.get(rel.get("type", ""), (str(rel.get("type") or ""), False))
        if symmetric:
            adj[src].append((rel, dst, "sym"))
            adj[dst].append((rel, src, "sym"))
        else:
            adj[src].append((rel, dst, "out"))
            adj[dst].append((rel, src, "in"))

    blocked = {entity_id, *(exclude_targets or ())}
    direct_neighbors = {nbr for _rel, nbr, _d in adj.get(entity_id, ())}
    candidates: list[tuple[tuple[float, float, float], tuple[str, str, str, str], tuple[dict, dict, str, str]]] = []
    for r1, mid, d1 in adj.get(entity_id, ()):
        if mid == entity_id:
            continue
        w1 = float(r1.get("publisher_count") or 1) * _recency_decay(r1.get("last_seen"), ref_day)
        r1_id = str(r1.get("id") or "")
        for r2, dest, d2 in adj.get(mid, ()):
            if (d1, d2) not in _ALLOWED_TWO_HOP_DIRS:
                continue
            if dest in blocked or dest == mid or dest in direct_neighbors:
                continue
            r2_id = str(r2.get("id") or "")
            if r1_id and r1_id == r2_id:
                continue
            w2 = float(r2.get("publisher_count") or 1) * _recency_decay(r2.get("last_seen"), ref_day)
            geo = math.sqrt(max(0.0, w1 * w2))
            bottleneck = min(w1, w2)
            score = (round(geo, 6), round(bottleneck, 6), round(w1 + w2, 6))
            candidates.append((score, (dest, mid, r1_id, r2_id), (r1, r2, mid, dest)))

    # 모든 후보 경로를 먼저 점수 내림차순으로 정렬한 뒤 dest 중복을 제거해
    # 오래된 경로가 최신·고신뢰 경로를 가리는 현상을 막는다.
    candidates.sort(key=lambda item: (-item[0][0], -item[0][1], -item[0][2], item[1]))
    seen_dest: set[str] = set()
    out: list[tuple[dict, dict, str, str]] = []
    for _score, _tie, chain in candidates:
        dest = chain[3]
        if dest in seen_dest:
            continue
        seen_dest.add(dest)
        out.append(chain)
        if len(out) >= max_chains:
            break
    return out


def _format_two_hop_chain(ontology: dict, entity_id: str, r1: dict, r2: dict, mid: str, dest: str) -> str:
    """2-hop 연쇄를 실제 방향(from → to / ↔) 그대로 표기해 인과 역전을 막는다."""
    l1, sym1 = RELATION_TYPES.get(r1.get("type", ""), (str(r1.get("type") or ""), False))
    l2, sym2 = RELATION_TYPES.get(r2.get("type", ""), (str(r2.get("type") or ""), False))
    a1 = "↔" if sym1 else "→"
    a2 = "↔" if sym2 else "→"
    is_upstream = (not sym1 and r1.get("to") == entity_id) or (sym1 and not sym2 and r2.get("to") == mid)
    if is_upstream:
        return (
            f"{_entity_display(ontology, dest)} {a2} {_entity_display(ontology, mid)} [{l2}] "
            f"{a1} {_entity_display(ontology, entity_id)} [{l1}]"
        )
    return (
        f"{_entity_display(ontology, entity_id)} {a1} {_entity_display(ontology, mid)} [{l1}] "
        f"{a2} {_entity_display(ontology, dest)} [{l2}]"
    )


def _entity_display(ontology: dict, entity_id: str) -> str:
    ent = (ontology.get("entities") or {}).get(entity_id)
    if isinstance(ent, dict) and ent.get("name"):
        return str(ent["name"])
    return entity_id.split(":", 1)[-1]


def context_section(query: object, *, insights: Iterable[dict] = (), limit: int = 3, root: Path | None = None) -> str:
    """LLM 프롬프트에 넣을 온톨로지 블록. 질문에 나온 개체의 1-hop 관계 + corroborated 2-hop 연쇄 + 인사이트."""
    entities = find_entities(query, limit=limit, root=root)
    if not entities:
        return ""
    ontology = load_ontology(root) or {}
    by_entity = {insight_entity_id(page).casefold(): page for page in insights or [] if page.get("status") != "archived"}
    matched_ids = {str(e.get("id") or "") for e in entities}
    lines = ["[위키 온톨로지]"]
    single_shown = False
    for entity in entities:
        lines.append(f"- {entity['name']} ({ENTITY_TYPES.get(entity['type'], entity['type'])} · {entity['id']}): "
                     f"claim {entity.get('claim_count', 0)}건 · 출처 {entity.get('source_count', 0)}개")
        relations, omitted = context_relations(ontology, entity["id"])
        for relation in relations:
            single_shown = single_shown or _single_source(relation)
            lines.append(f"  · {relation_phrase(ontology, relation)} — {relation_label(relation)}")
        for r1, r2, mid, dest in two_hop_chains(ontology, entity["id"], exclude_targets=matched_ids):
            lines.append(
                f"  · 연쇄(2-hop, 복수 발행자): {_format_two_hop_chain(ontology, entity['id'], r1, r2, mid, dest)}"
            )
        if omitted:
            lines.append(f"  · 출처 1개 관계 {omitted}건 생략")
        insight = by_entity.get(entity["id"].casefold())
        if insight:
            thesis = " ".join(str(insight.get("summary") or "").split())[:300]
            lines.append(f"  · 인사이트(모델 추론, 미검증): {thesis} [[{insight.get('id')}]]")
    if single_shown:
        lines.insert(1, "- 읽는 법: 출처 1개 관계는 한 자료의 서술이다. 가설로만 쓰고 사실로 단정하지 않는다.")
    return "\n".join(lines) if len(lines) > 1 else ""


def models_label(stats: dict) -> str:
    """검토가 끝난 페이지를 맡은 제공자: ``추출 codex 61 → 검토 hermes 61 → 되검토 codex 40``."""
    models = stats.get("models") or {}
    parts = [f"{label} " + "·".join(f"{'기록 없음' if name == UNKNOWN_MODEL else name} {count}"
                                    for name, count in sorted(models[role].items(), key=lambda item: -item[1]))
             for role, label in (("extractor", "추출"), ("reviewer", "검토"), ("cross", "되검토")) if models.get(role)]
    return " → ".join(parts)


def _neutrality_lines(ontology: dict) -> list[str]:
    """누가 말한 것인지와 반대 검토 결과. 한 발행자에 쏠린 그래프를 쏠린 그대로 보여 준다."""
    stats = ontology.get("stats") or {}
    publishers = ontology.get("publishers") or {}
    if not publishers:
        return []
    total = sum(row.get("claims", 0) for row in publishers.values()) or 1
    review = stats.get("review") or {}
    lines = ["## 출처 구성과 검토", "",
             "- 발행자: " + ", ".join(
                 f"{row.get('name', key)}({PERSPECTIVES.get(row.get('role'), row.get('role'))}) "
                 f"{row.get('claims', 0)}건 {row.get('claims', 0) / total:.0%}"
                 for key, row in list(publishers.items())[:12]),
             (f"- 반대 검토: 완료 {review.get('pages_reviewed', 0)}개 페이지 · 대기 {review.get('pages_pending', 0)}개 — "
              f"유지 {review.get('keep', 0)} · 견해로 낮춤 {review.get('view', 0)} · 기각 {review.get('reject', 0)} · "
              f"검토자가 추가 {review.get('added', 0)}"
              f"(되검토에서 기각 {review.get('added_rejected', 0)} · 되검토 대기 {review.get('added_unchecked', 0)})"
              f" · 미검토 {review.get('unreviewed', 0)}")]
    if stats.get("models"):
        lines.append(f"- 맡은 모델 (검토가 끝난 페이지 수): {models_label(stats)}. 제안한 모델은 자기 제안을 판정하지 않는다.")
    return [*lines, ""]


def render_markdown(ontology: dict) -> str:
    stats = ontology.get("stats") or {}
    entities = ontology.get("entities") or {}
    lines = [
        "# LLM Wiki Ontology", "", f"Generated: {ontology.get('generated_at', '')}", "",
        f"- 원본: 활성 페이지 {stats.get('pages', 0)}개 · claim {stats.get('claims', 0)}건 "
        f"(관계 추출 완료 {stats.get('extracted_pages', 0)}개 페이지)",
        f"- 개체 {stats.get('entities', 0)}개 · 관계 {stats.get('relations', 0)}개", "",
        *_neutrality_lines(ontology),
        "## 스키마", "",
        "개체 타입: " + ", ".join(f"`{name}` {label}" for name, label in ENTITY_TYPES.items()), "",
        "관계 타입: " + ", ".join(f"`{name}` {label}" for name, (label, _) in RELATION_TYPES.items()), "",
        "관계 상태: " + ", ".join(f"`{name}` {label}" for name, label in RELATION_STATES.items()), "",
        "서술 방식: " + ", ".join(f"`{name}` {label}" for name, label in RELATION_MODALITIES.items()), "",
    ]
    relations = ontology.get("relations") or []
    if relations:
        lines += ["## 관계", ""]
        for relation in relations[:400]:
            note = f" — {relation['notes'][0]}" if relation.get("notes") else ""
            lines.append(f"- {relation_phrase(ontology, relation)} · {relation_label(relation)}"
                         f" · 근거 claim {len(relation.get('evidence') or [])}건{note}")
        lines.append("")
    rejected = ontology.get("rejected") or []
    if rejected:
        lines += ["## 검토에서 기각된 관계", "",
                  "한쪽 모델이 제안했지만 반대편 모델이 claim 에 없다고 본 관계다. 그래프와 인사이트에는 쓰지 않는다.", ""]
        for relation in rejected[:120]:
            reasons = ", ".join(REVIEW_REASONS.get(reason, reason) for reason in relation.get("reasons") or [])
            who = "검토자" if relation.get("origin") == "reviewer" else "추출 모델"
            note = f" — {who} 설명: {relation['note']}" if relation.get("note") else f" — {who} 제안"
            lines.append(f"- {relation_phrase(ontology, relation)} · {reasons}{note}")
        lines.append("")
    for entity_type, label in ENTITY_TYPES.items():
        rows = [entity for entity in entities.values() if entity["type"] == entity_type]
        if not rows:
            continue
        lines += [f"## {label} ({entity_type})", ""]
        for entity in rows[:150]:
            lines.append(f"- **{entity['name']}** `{entity['id']}` — claim {entity['claim_count']}건 · 출처 {entity['source_count']}개"
                         f" · 관계 {entity['relation_count']}개 · 최근 {entity.get('last_seen') or '날짜 없음'}")
        lines.append("")
    return "\n".join(lines).strip() + "\n"
