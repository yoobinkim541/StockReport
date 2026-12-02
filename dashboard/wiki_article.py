"""AI 위키 문서를 위키백과처럼 읽히는 문서 모델로 바꾼다.

저장된 본문은 출처 대조(claim 검증)와 묶여 있어 고쳐 쓰지 않는다. 읽기 화면에서만 다음을 만든다.

- 리드 문단, 정보상자, 목차, 날짜별 경과(중복 기록은 하나로), 유의 사항, 각주, 같이 보기, 분류.
- 본문의 ``[S1](url)`` 은 문서 전체에서 같은 URL 이 같은 번호를 쓰는 각주가 된다(편입 단위마다 S1 이 다시 시작한다).
- ``[[문서 id|제목]]`` 과 인사이트의 ``(근거: [[…]])`` 는 문서 링크·각주가 된다. 문서 링크는 ``?wiki=<id>``,
  종목은 ``?tk=<티커>`` — 대시보드의 HTML 카드가 쓰는 링크 규약(app.py 의 ``tk`` 처리)과 같다.
- 출처 문장은 외부 글(텔레그램·유튜브 전사)이라 HTML 로 해석되지 않게 ``<``·``&`` 를 이스케이프하고, Streamlit
  마크다운이 수식·취소선으로 읽는 ``$``·``~`` 도 이스케이프한다.

Streamlit 없이 동작한다. 그리는 쪽은 ``dashboard/wiki_browser.py``.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from html import escape
import re
from typing import Any
from urllib.parse import quote, urlsplit

from agent_console import wiki_ontology
from agent_console.wiki import REPORT_CITATION_MARKER
from reports.source_publishers import publisher as source_publisher
import ticker_names

LEAD_SENTENCES = 2
LEAD_MAX_CHARS = 420
MAX_NOTES = 5
MAX_SEE_ALSO = 8
MAX_INFOBOX_ENTITIES = 6
MAX_RELATIONS = 8
DUPLICATE_RATIO = 0.9

_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_DATED = re.compile(r"^(\d{4}-\d{2}-\d{2})(\s*게시)?\s*\|\s*(.*)$")
_SUMMARY_HEADINGS = {"source-derived summary", "summary", "요약", "개요"}
_LEAD_HEADINGS = {"핵심 판단", "개요", "요약"}
_CITATION_LINE = re.compile(rf"^\s*>\s*\*\*{re.escape(REPORT_CITATION_MARKER)}\*\*\s*:?\s*(.*)$")
# 편입 기록이 본문에 남긴 수집 파일 경로 — 독자에게는 의미가 없다.
_PATH_LINE = re.compile(r"^\s*(?:/home/|/srv/|/tmp/|[\w.-]+/)?\S*/(?:raw|text)/\S+\s*$")
_UNCLOSED_LINK = re.compile(r"(\[[^\[\]\n]+\]\(https?://[^()\s]+)[ \t]*$", re.M)
_BARE_URL = re.compile(r"^\s*(?:[-*]\s+)?https?://\S+\s*$")
_ARCHIVE_PATH = re.compile(
    r"/(?:raw|text)/(?P<root>[^/]+)/(?P<y>\d{4})/(?P<m>\d{2})/(?P<d>\d{2})/(?P<name>[^/]+?)(?:\.[A-Za-z0-9]{1,5})?$")
_ARCHIVE_NAME = re.compile(r"^\d{8}-\d{6}-(?P<slug>.+?)(?:-[0-9a-f]{12})?$")
_INLINE = re.compile(
    r"(?P<group>\s*\((?:근거|출처)\s*:\s*(?P<group_body>(?:\[\[[^\[\]\n]+\]\]\s*,?\s*)+)\))"
    r"|\[\[(?P<wiki>[^\[\]\n]+)\]\]"
    r"|\[(?P<label>[^\[\]\n]+)\]\((?P<url>[^()\s]*(?:\([^()\s]*\)[^()\s]*)*)\)"
)
_WIKILINK = re.compile(r"\[\[([^\[\]\n]+)\]\]")
_CITE_ONLY_LABEL = re.compile(r"^(?:S?\d+|출처|원문|source|link)$", re.IGNORECASE)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=\S)")
_KEY_VALUE = re.compile(r"^(?P<key>[A-Z][A-Za-z0-9 /()%-]{1,40}):\s*(?P<value>.*)$")
_PLAIN = re.compile(r"[^0-9a-z가-힣]+")

HORIZON_LABELS = {"days": "며칠", "weeks": "몇 주", "months": "몇 달"}
DIRECTION_LABELS = {"bullish": "상승", "bearish": "하락", "neutral": "중립"}
# 출처 요약(기관 13F 등) 문서의 영문 항목 이름. None 은 수집기 내부 항목이라 정보상자에서 뺀다.
DIGEST_KEYS: dict[str, str | None] = {
    "source": "자료", "category": "분류", "freshness": "신선도", "primary sources": None,
    "metric capabilities": None, "holdings count": "보유 종목 수", "portfolio concentration": "상위 집중도",
    "cash ratio": "현금 비중", "options exposure": "옵션 노출", "top holdings": "주요 보유 종목",
    "new positions": "신규 편입", "exited positions": "전량 매도", "increased positions": "비중 확대",
    "decreased positions": "비중 축소", "notes": "참고",
}
DIGEST_VALUES = {
    "13f": "13F 공시", "fresh": "최신", "stale": "오래됨", "hedge_fund": "헤지펀드", "asset_manager": "자산운용사",
    "holding_company": "지주회사", "foundation": "재단", "none": "없음", "none (unavailable)": "공개 안 됨",
}
_DIGEST_NOTES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^Latest 13F filing date:\s*(\S+)", re.I), r"최신 13F 제출일: \1"),
    (re.compile(r"^13F data is delayed", re.I), "13F 는 지연 공시이며 현금과 파생상품 노출 전부를 공개하지 않는다."),
    (re.compile(r"^Return proxy", re.I),
     "수익률 근사치는 직전·최신 13F 에 모두 있는 종목의 가중 가격 수익률이다. 신규 매수·전량 매도·현금·공매도·"
     "분기 중 매매는 빠져 있어 감사된 수익률이 아니다."),
)
# 편입기가 남기는 영문 한계 문장 → 독자용 유의 사항. 파이프라인 내부 기록(검증 탈락 건수 등)은 None 으로 뺀다.
_LIMITATION_RULES: tuple[tuple[re.Pattern[str], str | None], ...] = (
    (re.compile(r"^Sell-side research mixes", re.I),
     "증권사 리서치는 보도된 사실과 증권사 자체 견해가 섞여 있다. 전망·투자의견·목표가는 증권사의 의견이다."),
    (re.compile(r"^Community attribution is unverified", re.I),
     "커뮤니티 채널의 귀속은 검증되지 않았다. 사실이 아니라 작성자가 전한 주장으로 읽어야 한다."),
    (re.compile(r"^YouTube creator commentary", re.I),
     "유튜브 방송 내용은 방송인 개인의 분석이며 자동 자막 오류가 있을 수 있다."),
    (re.compile(r"extracted claims failed the source-grounding checks", re.I), None),
    (re.compile(r"^Compiled by source span", re.I), None),
)


@dataclass
class _Block:
    level: int
    heading: str
    lines: list[str] = field(default_factory=list)
    date: str = ""
    published: bool = False

    @property
    def text(self) -> str:
        return "\n".join(self.lines).strip()


@dataclass
class _Context:
    by_id: dict[str, dict]
    by_title: dict[str, list[dict]]
    source_meta: dict[str, dict]
    references: list[dict] = field(default_factory=list)
    _numbers: dict[tuple[str, str], int] = field(default_factory=dict)

    def cite(self, key: tuple[str, str], item: dict) -> int:
        number = self._numbers.get(key)
        if number is None:
            number = len(self.references) + 1
            self._numbers[key] = number
            self.references.append({"n": number, **item})
        return number

    def cite_url(self, url: str) -> int:
        meta = self.source_meta.get(url) or {}
        return self.cite(("url", url), {"kind": "url", "url": url, "publisher": publisher_label(url),
                                        "title": meta.get("title", ""), "date": meta.get("date", "")})


# ── 텍스트 도구 ───────────────────────────────────────────────────────────────
def escape_text(text: str) -> str:
    """출처 문장을 마크다운으로 그대로 두되 HTML·수식·취소선으로 해석되지 않게 한다."""
    return (str(text).replace("&", "&amp;").replace("<", "&lt;")
            .replace("$", "\\$").replace("~", "\\~").replace("](", "]\\("))


def _escape_markdown_label(text: str) -> str:
    return re.sub(r"([\\`*_\[\]])", r"\\\1", escape_text(text))


def _plain(text: str) -> str:
    text = re.sub(r"\[\[([^\[\]\n|]+\|)?([^\[\]\n]+)\]\]", r"\2", str(text or ""))
    text = re.sub(r"\[([^\[\]\n]*)\]\([^()\s]*\)", "", text)
    return _PLAIN.sub("", text.casefold())


def korean_date(day: str) -> str:
    match = re.match(r"^(\d{4})-(\d{2})-(\d{2})", str(day or ""))
    if not match:
        return str(day or "")
    year, month, dom = match.groups()
    return f"{year}년 {int(month)}월 {int(dom)}일"


def _iso_day(value: object) -> str:
    match = re.match(r"^(\d{4}-\d{2}-\d{2})", str(value or "").strip())
    return match.group(1) if match else ""


def _first_sentences(text: str, *, count: int = LEAD_SENTENCES, max_chars: int = LEAD_MAX_CHARS) -> str:
    text = " ".join(str(text or "").split())
    if text.endswith("…"):
        # 요약 필드는 길이 제한으로 잘려 끝 문장이 미완성이다.
        head, sep, _tail = text[:-1].rpartition(". ")
        text = head + "." if sep else text
    sentences = _SENTENCE_END.split(text)
    out = ""
    for sentence in sentences[:count]:
        candidate = f"{out} {sentence}".strip()
        if out and len(candidate) > max_chars:
            break
        out = candidate
    return out


def _sup(number: int) -> str:
    return f'<sup class="wk-cite"><a href="#wk-ref-{number}">[{number}]</a></sup>'


def _page_href(page_id: str) -> str:
    return f"?wiki={quote(str(page_id), safe='')}"


def page_link(page: dict, label: str | None = None) -> str:
    text = escape(str(label or page.get("title") or "문서"))
    return f'<a class="wk-link" href="{_page_href(page.get("id") or "")}" target="_self">{text}</a>'


def ticker_link(ticker: str, label: str) -> str:
    if ticker_names.normalize_input(ticker):
        return f'<a class="wk-link" href="?tk={quote(ticker, safe="")}" target="_self">{escape(label)}</a>'
    return escape(label)


# ── 출처 ──────────────────────────────────────────────────────────────────────
def _platform_root(url: str) -> str:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().removeprefix("www.").removeprefix("m.")
    segments = [segment for segment in parts.path.split("/") if segment]
    if host in {"t.me", "telegram.me"} and segments:
        channel = segments[1] if segments[0] == "s" and len(segments) > 1 else segments[0]
        return f"telegram:{channel.lower()}"
    if host in {"youtube.com", "youtu.be"}:
        return "youtube"
    return host


def source_meta(source_refs: Iterable[object]) -> dict[str, dict]:
    """URL 뒤에 붙는 보관 파일 경로에서 원문 제목·날짜를 읽는다 (``…/raw/telegram:채널/2026/11/25/<시각>-<제목>-<해시>.html``)."""
    meta: dict[str, dict] = {}
    last_url = ""
    for ref in source_refs or []:
        ref = str(ref or "").strip()
        if ref.startswith(("http://", "https://")):
            last_url = ref
            continue
        match = _ARCHIVE_PATH.search(ref)
        if not match or not last_url or last_url in meta:
            continue
        root = match.group("root").lower()
        platform = _platform_root(last_url)
        if platform.startswith("telegram:") and root not in {platform, "broker_report:" + platform.split(":", 1)[1]}:
            continue
        if platform == "youtube" and not root.startswith("youtube"):
            continue
        name = _ARCHIVE_NAME.match(match.group("name"))
        title = " ".join((name.group("slug") if name else match.group("name")).replace("-", " ").split())
        if len(title) > 72:
            title = title[:71].rstrip() + "…"
        meta[last_url] = {"title": title, "date": f"{match.group('y')}-{match.group('m')}-{match.group('d')}"}
    return meta


def publisher_label(url: str) -> str:
    platform = _platform_root(url)
    if platform.startswith("telegram:"):
        return f"{source_publisher(platform)['name']} 텔레그램"
    if platform == "youtube":
        return "YouTube"
    return platform or "외부 출처"


# ── 인라인 변환 ───────────────────────────────────────────────────────────────
def _resolve_page(ctx: _Context, token: str) -> tuple[dict | None, str]:
    token = token.strip()
    if "|" in token:
        page_id, label = (part.strip() for part in token.split("|", 1))
        page = ctx.by_id.get(page_id)
    else:
        page = ctx.by_id.get(token)
        if page is None:
            matches = ctx.by_title.get(token) or []
            page = matches[0] if len(matches) == 1 else None
        label = str((page or {}).get("title") or token)
    hops = 0
    # 병합돼 보관된 문서는 병합 대상 문서로 보낸다.
    while page is not None and page.get("status") == "archived" and page.get("merged_into") in ctx.by_id and hops < 5:
        page = ctx.by_id[page["merged_into"]]
        hops += 1
    return page, label


def inline(text: str, ctx: _Context) -> str:
    # 원문 자르기로 닫는 괄호를 잃은 출처 링크("[S1](https://t.me/…" 줄 끝)도 각주로 읽는다.
    text = _UNCLOSED_LINK.sub(r"\1)", str(text or ""))
    out: list[str] = []
    position = 0
    for match in _INLINE.finditer(text):
        out.append(escape_text(text[position:match.start()]))
        position = match.end()
        if match.group("group"):
            numbers = []
            for token in _WIKILINK.findall(match.group("group_body")):
                page, label = _resolve_page(ctx, token)
                if page is not None:
                    numbers.append(ctx.cite(("page", str(page["id"])), {
                        "kind": "page", "id": str(page["id"]), "title": str(page.get("title") or label)}))
            out.append("".join(_sup(number) for number in dict.fromkeys(numbers)))
        elif match.group("wiki") is not None:
            page, label = _resolve_page(ctx, match.group("wiki"))
            out.append(page_link(page, label) if page is not None else escape_text(label))
        else:
            label, url = match.group("label"), match.group("url")
            if not url.startswith(("http://", "https://")):
                out.append(escape_text(label))
                continue
            number = ctx.cite_url(url)
            if _CITE_ONLY_LABEL.match(label.strip()):
                out[-1] = out[-1].rstrip()  # "판단했다 [S1](url)." → "판단했다[1]."
                out.append(_sup(number))
            else:
                out.append(escape_text(label) + _sup(number))
    out.append(escape_text(text[position:]))
    return "".join(out)


# ── 본문 구조 ─────────────────────────────────────────────────────────────────
def _clean_body(body: str) -> tuple[str, str, list[str]]:
    """리포트 인용 요약 줄·수집 파일 경로 줄·URL 만 있는 줄을 걷어낸다. URL 줄은 각주로 옮긴다."""
    kept: list[str] = []
    citation = ""
    bare_urls: list[str] = []
    for line in str(body or "").replace("\r\n", "\n").split("\n"):
        match = _CITATION_LINE.match(line)
        if match:
            citation = citation or match.group(1).strip()
            continue
        if _PATH_LINE.match(line):
            continue
        if _BARE_URL.match(line):
            bare_urls.append(line.strip().lstrip("-* ").strip())
            continue
        kept.append(re.sub(r"\s+—\s*$", "", line))  # 설명 없는 목록 항목의 꼬리 대시
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip(), citation, bare_urls


def _split_blocks(body: str) -> tuple[str, list[_Block]]:
    preamble: list[str] = []
    blocks: list[_Block] = []
    current: _Block | None = None
    for line in body.split("\n"):
        match = _HEADING.match(line)
        if match:
            heading = match.group(2).strip()
            current = _Block(level=len(match.group(1)), heading=heading)
            dated = _DATED.match(heading)
            if dated:
                current.date, current.published, current.heading = dated.group(1), bool(dated.group(2)), dated.group(3).strip()
            if current.heading.casefold() in _SUMMARY_HEADINGS and (current.date or current.level >= 3):
                current.heading = ""
            blocks.append(current)
            continue
        (current.lines if current is not None else preamble).append(line)
    return "\n".join(preamble).strip(), blocks


def _is_entry(block: _Block) -> bool:
    return bool(block.date) or (block.heading == "" and block.level >= 3)


def _dedupe_entries(entries: list[_Block]) -> list[_Block]:
    """같은 출처 문장이 편입마다 다시 쌓인 기록을 하나로 — 더 긴 문장과 가장 이른 날짜를 남긴다."""
    kept: list[tuple[str, _Block]] = []
    for entry in entries:
        plain = _plain(entry.text)
        if not plain:
            continue
        for index, (other_plain, other) in enumerate(kept):
            if (plain == other_plain or plain in other_plain or other_plain in plain
                    or SequenceMatcher(None, plain, other_plain).ratio() >= DUPLICATE_RATIO):
                longer, longer_plain = (entry, plain) if len(plain) > len(other_plain) else (other, other_plain)
                earliest = min((other, entry), key=lambda block: (block.date or "9999", block.published))
                kept[index] = (longer_plain, _Block(level=longer.level, heading=longer.heading, lines=longer.lines,
                                                    date=earliest.date, published=earliest.published))
                break
        else:
            kept.append((plain, entry))
    return [entry for _plain_text, entry in kept]


def _entry_paragraph(entry: _Block, ctx: _Context) -> str:
    text = inline(entry.text, ctx)
    if entry.heading:
        return f"**{_escape_markdown_label(entry.heading)}** — {text}"
    return text


def _digest_value(value: str) -> str:
    value = value.strip()
    return DIGEST_VALUES.get(value.casefold(), re.sub(r"\s*\(available\)$", "", value))


def _digest_note(item: str) -> str:
    for pattern, replacement in _DIGEST_NOTES:
        match = pattern.search(item)
        if match:
            return match.expand(replacement)
    return item


def _digest_parts(body: str) -> tuple[list[tuple[str, str]], list[tuple[str, list[str]]], str]:
    """``Key: value`` 줄과 ``Label:`` 아래 목록을 정보상자·절로 나눈다 (출처 요약 문서)."""
    rows: list[tuple[str, str]] = []
    lists: list[tuple[str, list[str]]] = []
    rest: list[str] = []
    current: list[str] | None = None
    for line in body.split("\n"):
        stripped = line.strip()
        match = _KEY_VALUE.match(stripped)
        label = DIGEST_KEYS.get(match.group("key").casefold(), match.group("key")) if match else None
        if match and not match.group("value"):
            current = []
            if label:
                lists.append((label, current))
            continue
        if stripped.startswith("- ") and current is not None:
            current.append(_digest_note(_digest_value(stripped[2:])))
            continue
        current = None
        if match:
            if label:
                rows.append((label, _digest_value(match.group("value"))))
            continue
        if stripped:
            rest.append(line)
    return rows, [(label, items) for label, items in lists if items], "\n".join(rest).strip()


def _digest_lead(rows: list[tuple[str, str]]) -> str:
    values = dict(rows)
    lead = f"{values['자료']} 기준 보유 현황 요약이다." if values.get("자료") else "출처 자료의 요약이다."
    figures = [f"{label} {values[label]}" for label in ("보유 종목 수", "상위 집중도") if values.get(label)]
    if figures:
        lead += " " + ", ".join(figures) + "."
    return escape_text(lead)


def _limitation_notes(page: dict) -> list[str]:
    knowledge = page.get("source_knowledge") if isinstance(page.get("source_knowledge"), dict) else {}
    notes: list[str] = []
    for raw in knowledge.get("limitations") or []:
        text = " ".join(str(raw or "").split())
        if not text:
            continue
        for pattern, replacement in _LIMITATION_RULES:
            if pattern.search(text):
                text = replacement or ""
                break
        if text and text not in notes:
            notes.append(text)
    return notes


# ── 온톨로지 ──────────────────────────────────────────────────────────────────
_ONTOLOGY_INDEX: dict[str, Any] = {}


def _ontology_index(ontology: dict) -> dict[str, Any]:
    key = (ontology.get("generated_at"), len(ontology.get("entities") or {}), len(ontology.get("relations") or []))
    if _ONTOLOGY_INDEX.get("key") == key:
        return _ONTOLOGY_INDEX
    entities_by_page: dict[str, Counter] = {}
    for entity_id, entity in (ontology.get("entities") or {}).items():
        for pair in entity.get("claims") or []:
            if isinstance(pair, (list, tuple)) and pair:
                entities_by_page.setdefault(str(pair[0]), Counter())[entity_id] += 1
    relations_by_page: dict[str, list[dict]] = {}
    for relation in ontology.get("relations") or []:
        for page_id in {str(pair[0]) for pair in relation.get("evidence") or [] if isinstance(pair, (list, tuple)) and pair}:
            relations_by_page.setdefault(page_id, []).append(relation)
    _ONTOLOGY_INDEX.clear()
    _ONTOLOGY_INDEX.update(key=key, entities_by_page=entities_by_page, relations_by_page=relations_by_page)
    return _ONTOLOGY_INDEX


def _entity_label(ontology: dict, entity_id: str, insights: dict[str, dict]) -> str:
    entity = (ontology.get("entities") or {}).get(entity_id) or {}
    name = str(entity.get("name") or entity_id.split(":", 1)[-1])
    insight = insights.get(entity_id.casefold())
    return page_link(insight, name) if insight else escape(name)


def _relation_line(ontology: dict, relation: dict, insights: dict[str, dict]) -> str:
    label, symmetric = wiki_ontology.RELATION_TYPES.get(relation.get("type"), (str(relation.get("type")), False))
    left = _entity_label(ontology, str(relation.get("from") or ""), insights)
    right = _entity_label(ontology, str(relation.get("to") or ""), insights)
    arrow = "↔" if symmetric else "→"
    return f"{left} {arrow} {right} — {escape(label)} <span class=\"wk-muted\">({escape(wiki_ontology.relation_label(relation))})</span>"


# ── 문서 모델 ─────────────────────────────────────────────────────────────────
def _section(title: str, markdown: str, *, level: int = 2) -> dict:
    return {"title": title, "markdown": markdown.strip(), "level": level}


def _category_name(hub: dict) -> str:
    for tag in hub.get("tags") or []:
        if str(tag).startswith("category:"):
            return str(tag).split(":", 1)[1].strip()
    return re.sub(r"\s*개요\s*\d*$", "", str(hub.get("title") or "")).strip() or "분류"


def build_article(page: dict, *, pages: Iterable[dict], ontology: dict | None = None,
                  related: Iterable[dict] = (), labels: dict[str, str] | None = None) -> dict:
    """위키 페이지 하나 → 위키백과식 문서 모델 (렌더러와 테스트가 같이 쓴다)."""
    labels = labels or {}
    by_id = {str(item.get("id")): item for item in pages or [] if item.get("id")}
    by_title: dict[str, list[dict]] = {}
    for item in by_id.values():
        title = str(item.get("title") or "").strip()
        if title:
            by_title.setdefault(title, []).append(item)
    page_id = str(page.get("id") or "")
    kind = str(page.get("kind") or "note")
    source_refs = [str(ref) for ref in page.get("source_refs") or []]
    ctx = _Context(by_id=by_id, by_title=by_title, source_meta=source_meta(source_refs))
    insight_meta = ((page.get("source_knowledge") or {}).get("insight")
                    if isinstance(page.get("source_knowledge"), dict) else None) or {}

    body, citation_summary, bare_urls = _clean_body(page.get("body") or "")
    digest_rows: list[tuple[str, str]] = []
    digest_lists: list[tuple[str, list[str]]] = []
    if kind == "source_digest" or len(_KEY_VALUE.findall(body.split("\n\n", 1)[0])) >= 3:
        digest_rows, digest_lists, body = _digest_parts(body)
    preamble, blocks = _split_blocks(body)

    # h2 가 없는 본문의 h3 는 편입기가 claim 마다 붙인 소제목이다 — 절이 아니라 기록으로 본다.
    has_h2 = any(block.level <= 2 for block in blocks)
    is_entry = [_is_entry(block) or (not has_h2 and block.level >= 3) for block in blocks]
    entries = _dedupe_entries([block for block, flag in zip(blocks, is_entry) if flag])
    sections_raw = [block for block, flag in zip(blocks, is_entry) if not flag]

    # 리드: 인사이트의 핵심 판단 → 본문 첫머리 → 날짜 없는 요약 기록 → 요약 필드 → 최신 기록 첫 문장.
    title = re.sub(r"\bprovenance\b", "출처 기록", str(page.get("title") or "위키 문서"))
    lead = ""
    lead_block = next((block for block in sections_raw if block.heading in _LEAD_HEADINGS), None)
    if kind == "overview":
        lead = (escape_text(_first_sentences(page.get("summary") or ""))
                or f"{escape_text(title)}에 묶인 문서 목록이다.")
    elif lead_block is not None:
        lead = inline(lead_block.text, ctx)
        sections_raw = [block for block in sections_raw if block is not lead_block]
    elif digest_rows:
        lead = _digest_lead(digest_rows)
    elif preamble:
        lead = inline(preamble, ctx)
        preamble = ""
    else:
        summary_entry = next((entry for entry in entries if not entry.date and not entry.heading), None)
        if summary_entry is None and len(entries) == 1:
            summary_entry = entries[0]
        if summary_entry is not None:
            lead = inline(summary_entry.text, ctx)
            entries = [entry for entry in entries if entry is not summary_entry]
        elif str(page.get("summary") or "").strip():
            summary = re.sub(r"(?:^|\s)#{1,6}\s+", " ", str(page["summary"]))
            # 요약 필드는 대개 첫 기록 문장을 이어 붙인 것이다. 그 기록을 각주째 리드로 옮겨 본문과 겹치지 않게 한다.
            summary_plain = _plain(summary)
            absorbed = [entry for entry in entries if _plain(entry.text) and _plain(entry.text) in summary_plain]
            absorbed = absorbed[:LEAD_SENTENCES]
            if absorbed:
                lead = " ".join(inline(entry.text, ctx) for entry in absorbed)
                entries = [entry for entry in entries if not any(entry is taken for taken in absorbed)]
            else:
                lead = inline(_first_sentences(summary), ctx)
        elif citation_summary:
            lead = escape_text(citation_summary)
        elif entries:
            latest = max(entries, key=lambda entry: entry.date)  # 날짜 없는 기록만 있으면 첫 기록
            excerpt = _first_sentences(latest.text)
            lead = inline(excerpt, ctx)
            if _plain(excerpt) == _plain(latest.text):
                entries = [entry for entry in entries if entry is not latest]
        elif bare_urls or page.get("parent_page_id") in by_id:
            # 출처 기록(prov-*) 문서: 본문이 URL·수집 경로뿐이다.
            parent = by_id.get(str(page.get("parent_page_id") or ""))
            lead = (page_link(parent) + " 문서의 " if parent else "") + "출처 기록이다."
            if bare_urls:
                lead += f" 원문 {len(dict.fromkeys(bare_urls))}건은 아래 각주에 있다."
    escaped_title = escape_text(title)
    if lead.startswith(escaped_title):
        lead = f"**{_escape_markdown_label(title)}**{lead[len(escaped_title):]}"

    sections: list[dict] = []
    if preamble:
        sections.append(_section("문서 목록" if kind == "overview" else "개요", inline(preamble, ctx)))
    if entries:
        dated = sorted((entry for entry in entries if entry.date), key=lambda entry: entry.date)
        undated = [entry for entry in entries if not entry.date]
        days = {(entry.date, entry.published) for entry in dated}
        if len(days) <= 1:
            paragraphs = [_entry_paragraph(entry, ctx) for entry in [*undated, *dated]]
            sections.append(_section("주요 내용", "\n\n".join(paragraphs)))
        else:
            parts = [_entry_paragraph(entry, ctx) for entry in undated]
            sections.append(_section("경과", "\n\n".join(parts)))
            current_day: tuple[str, bool] | None = None
            for entry in dated:
                day = (entry.date, entry.published)
                if day != current_day:
                    current_day = day
                    heading = korean_date(entry.date) + (" (게시일)" if entry.published else "")
                    sections.append(_section(heading, "", level=3))
                sections[-1]["markdown"] = (sections[-1]["markdown"] + "\n\n" + _entry_paragraph(entry, ctx)).strip()
    for block in sections_raw:
        sections.append(_section(block.heading or "기타", inline(block.text, ctx), level=2 if block.level <= 2 else 3))
    for label, items in digest_lists:
        sections.append(_section(label, "\n".join(f"- {inline(item, ctx)}" for item in items)))
    decisions = [str(item) for item in page.get("decisions") or [] if str(item).strip()]
    if decisions and not any(_plain(item) in _plain(body) for item in decisions):
        sections.append(_section("핵심 정리", "\n".join(f"- {inline(item, ctx)}" for item in decisions)))
    for url in bare_urls:
        ctx.cite_url(url)

    # 온톨로지: 이 문서가 근거가 된 개체·관계.
    insights = {wiki_ontology.insight_entity_id(item).casefold(): item for item in by_id.values()
                if item.get("kind") == wiki_ontology.INSIGHT_KIND and item.get("status") != "archived"}
    entity_counts: Counter = Counter()
    page_relations: list[dict] = []
    if ontology:
        index = _ontology_index(ontology)
        entity_counts = index["entities_by_page"].get(page_id, Counter())
        page_relations = index["relations_by_page"].get(page_id, [])
    if page_relations:
        state_rank = {"corroborated": 0, "contested": 1, "asserted": 2, "superseded": 3}
        ranked = sorted(page_relations, key=lambda relation: (state_rank.get(relation.get("state"), 4),
                                                              -int(relation.get("source_count") or 0)))
        sections.append(_section("온톨로지 관계", "\n".join(
            f"- {_relation_line(ontology or {}, relation, insights)}" for relation in ranked[:MAX_RELATIONS])))
    notes = _limitation_notes(page)
    if notes:
        lines = [f"- {escape_text(note)}" for note in notes[:MAX_NOTES]]
        if len(notes) > MAX_NOTES:
            lines.append(f"- 그 밖의 출처별 한계 {len(notes) - MAX_NOTES}건은 아래 ‘검증 정보’에 있다.")
        sections.append(_section("유의 사항", "\n".join(lines)))

    infobox = _infobox(page, kind=kind, labels=labels, entries=entries, digest_rows=digest_rows,
                       insight_meta=insight_meta, ontology=ontology, entity_counts=entity_counts,
                       insights=insights, ctx=ctx, source_refs=source_refs)

    linked_ids = [str(item) for item in [*(page.get("links") or []), *(page.get("backlinks") or [])]]
    neighbours = [by_id[item] for item in dict.fromkeys(linked_ids) if item in by_id and item != page_id]
    hubs = [item for item in neighbours if item.get("kind") == "overview"]
    see_also: list[dict] = []
    for item in [*neighbours, *related]:
        resolved, _label = _resolve_page(ctx, str(item.get("id") or ""))
        if (resolved is None or resolved.get("kind") == "overview" or resolved.get("status") == "archived"
                or str(resolved.get("id")) == page_id or any(seen["id"] == resolved["id"] for seen in see_also)):
            continue
        see_also.append(resolved)
        if len(see_also) >= MAX_SEE_ALSO:
            break
    categories: list[tuple[dict | None, str]] = [(hub, _category_name(hub)) for hub in hubs]
    for tag in page.get("tags") or []:
        if str(tag).startswith("category:"):
            name = str(tag).split(":", 1)[1].strip()
            if name and all(name != existing for _hub, existing in categories):
                categories.append((None, name))

    return {
        "id": page_id,
        "title": title,
        "tagline": " · ".join(part for part in (labels.get("surface"), labels.get("kind"), labels.get("status"),
                                                labels.get("verification")) if part),
        "updated": _iso_day(page.get("updated_at")),
        "lead": lead,
        "infobox": infobox,
        "sections": sections,
        "references": ctx.references,
        "see_also": see_also,
        "categories": categories,
    }


def _infobox(page: dict, *, kind: str, labels: dict[str, str], entries: list[_Block],
             digest_rows: list[tuple[str, str]], insight_meta: dict, ontology: dict | None,
             entity_counts: Counter, insights: dict[str, dict], ctx: _Context, source_refs: list[str]) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    if labels.get("kind"):
        rows.append(("종류", escape(labels["kind"])))
    entities = (ontology or {}).get("entities") or {}
    if insight_meta:
        entity_id = str(insight_meta.get("entity_id") or "")
        entity = entities.get(entity_id) or {}
        if entity_id:
            type_label = wiki_ontology.ENTITY_TYPES.get(entity.get("type") or entity_id.split(":", 1)[0], "")
            name = escape(str(entity.get("name") or entity_id.split(":", 1)[-1]))
            rows.append(("대상", name + (f' <span class="wk-muted">({escape(type_label)})</span>' if type_label else "")))
        if insight_meta.get("direction") in DIRECTION_LABELS:
            rows.append(("전망 방향", DIRECTION_LABELS[insight_meta["direction"]]))
        if insight_meta.get("horizon") in HORIZON_LABELS:
            rows.append(("전망 기간", HORIZON_LABELS[insight_meta["horizon"]]))
        confidence = insight_meta.get("confidence", page.get("confidence"))
        if isinstance(confidence, (int, float)) and 0 <= confidence <= 1:
            rows.append(("신뢰도", f"{confidence:.0%}"))
        evidence = insight_meta.get("evidence") or insight_meta.get("cited") or []
        if evidence:
            rows.append(("근거 기록", f"{len(evidence)}건"))
        if _iso_day(insight_meta.get("generated_at")):
            rows.append(("작성", korean_date(_iso_day(insight_meta["generated_at"]))))
    rows.extend((label, escape(value)) for label, value in digest_rows)

    tickers: dict[str, str] = {}
    for tag in page.get("tags") or []:
        if str(tag).lower().startswith("ticker:"):
            symbol = str(tag).split(":", 1)[1].strip().upper()
            if symbol:
                tickers.setdefault(symbol, ticker_names.label(symbol))
    named_entities: list[str] = []
    for entity_id, _count in entity_counts.most_common():
        entity = entities.get(entity_id) or {}
        if entity.get("ticker"):
            symbol = str(entity["ticker"]).upper()
            tickers.setdefault(symbol, f"{entity.get('name') or symbol} ({symbol})")
        elif len(named_entities) < MAX_INFOBOX_ENTITIES:
            named_entities.append(_entity_label(ontology or {}, entity_id, insights))
    if tickers:
        rows.append(("관련 종목", ", ".join(ticker_link(symbol, label) for symbol, label in list(tickers.items())[:8])))
    if named_entities:
        rows.append(("관련 개체", ", ".join(named_entities)))

    claims = (page.get("source_knowledge") or {}).get("claims") if isinstance(page.get("source_knowledge"), dict) else []
    days = sorted({day for day in [*(entry.date for entry in entries), *(_iso_day(claim.get("as_of"))
                                                                        for claim in claims or [] if isinstance(claim, dict))]
                   if day})
    if days:
        rows.append(("기간", korean_date(days[0]) if days[0] == days[-1]
                     else f"{korean_date(days[0])} ~ {korean_date(days[-1])}"))
    publishers = {publisher_label(ref) for ref in source_refs if ref.startswith(("http://", "https://"))}
    if publishers:
        rows.append(("출처", f"{len(publishers)}곳 · " + ", ".join(escape(name) for name in sorted(publishers)[:4])
                     + (" 외" if len(publishers) > 4 else "")))
    if claims:
        rows.append(("기록", f"{len(claims)}건"))
    if labels.get("verification"):
        rows.append(("검증", escape(labels["verification"]) + (f" · {escape(labels['status'])}" if labels.get("status") else "")))
    if _iso_day(page.get("updated_at")):
        rows.append(("최종 수정", korean_date(_iso_day(page["updated_at"]))))
    return rows


# ── 렌더링 ────────────────────────────────────────────────────────────────────
ARTICLE_CSS = """<style>
.wk-title{font-size:1.6rem;font-weight:700;line-height:1.25;margin:0 0 2px;letter-spacing:-0.01em}
.wk-tagline{color:var(--tn-muted);font-size:.82rem;margin:0 0 10px;padding-bottom:8px;border-bottom:1px solid var(--tn-border)}
.wk-infobox{float:right;clear:right;width:min(280px,44%);margin:2px 0 12px 18px;background:var(--tn-panel2);border-radius:12px;padding:10px 12px;font-size:.84rem;line-height:1.45}
.wk-infobox .wk-ib-title{font-weight:700;text-align:center;margin-bottom:6px}
.wk-infobox table{width:100%;border-collapse:collapse;margin:0}
.wk-infobox th{color:var(--tn-muted);font-weight:500;text-align:left;vertical-align:top;padding:3px 8px 3px 0;white-space:nowrap;border:0}
.wk-infobox td{padding:3px 0;vertical-align:top;border:0;word-break:keep-all}
.wk-toc{display:inline-block;background:var(--tn-panel2);border-radius:12px;padding:8px 16px 8px 12px;margin:6px 0 10px;font-size:.86rem}
.wk-toc ol{margin:4px 0 0 0;padding-left:20px}
.wk-h2{font-size:1.18rem;font-weight:700;margin:22px 0 8px;padding-bottom:4px;border-bottom:1px solid var(--tn-border)}
.wk-h3{font-size:1rem;font-weight:700;margin:14px 0 6px}
.wk-cite{font-size:.72em;line-height:0}
.wk-cite a,.wk-link{color:var(--tn-accent,#3182f6);text-decoration:none}
.wk-cite a:hover,.wk-link:hover{text-decoration:underline}
.wk-refs{font-size:.84rem;padding-left:22px}
.wk-refs li{margin:2px 0}
.wk-muted{color:var(--tn-muted)}
.wk-cats{clear:both;margin-top:18px;padding:8px 12px;border-radius:10px;background:var(--tn-panel2);font-size:.84rem}
@media (max-width:900px){.wk-infobox{float:none;width:auto;margin:6px 0 12px}}
</style>"""


def _reference_html(reference: dict) -> str:
    if reference["kind"] == "page":
        body = page_link({"id": reference["id"], "title": reference["title"]}) + ' <span class="wk-muted">AI 위키 문서</span>'
    else:
        parts = [escape(reference.get("publisher") or "외부 출처")]
        if reference.get("title"):
            parts.append(f"「{escape(reference['title'])}」")
        if reference.get("date"):
            parts.append(escape(korean_date(reference["date"])))
        body = ". ".join(parts) + (f'. <a class="wk-link" href="{escape(reference["url"], quote=True)}" '
                                   'target="_blank" rel="noopener noreferrer">원문</a>')
    return f'<li id="wk-ref-{reference["n"]}">{body}</li>'


def render_article(article: dict) -> str:
    """``st.markdown(..., unsafe_allow_html=True)`` 한 번으로 그릴 문서. HTML 덩어리 안에는 빈 줄을 두지 않는다
    (CommonMark 의 HTML 블록은 빈 줄에서 끝나고, 그 뒤 문단은 다시 마크다운으로 읽힌다)."""
    out = [f'<div class="wk-title">{escape(article["title"])}</div>']
    tagline = [part for part in (article.get("tagline"), f"최종 수정 {korean_date(article['updated'])}"
                                 if article.get("updated") else "") if part]
    out.append(f'<div class="wk-tagline">AI 위키{" · " + escape(" · ".join(tagline)) if tagline else ""}</div>')
    out.append("")
    if article["infobox"]:
        rows = "".join(f"<tr><th>{escape(label)}</th><td>{value}</td></tr>" for label, value in article["infobox"])
        out.append(f'<div class="wk-infobox"><div class="wk-ib-title">{escape(article["title"])}</div>'
                   f"<table>{rows}</table></div>")
        out.append("")
    if article["lead"]:
        out.extend([article["lead"], ""])
    top = [section for section in article["sections"] if section["level"] == 2]
    if len(top) >= 3:
        items = "".join(f'<li><a class="wk-link" href="#wk-s{index}">{escape(section["title"])}</a></li>'
                        for index, section in enumerate(top, 1))
        out.extend([f'<div class="wk-toc"><b>목차</b><ol>{items}</ol></div>', ""])
    number = 0
    for section in article["sections"]:
        if section["level"] == 2:
            number += 1
            out.append(f'<div class="wk-h2" id="wk-s{number}">{escape(section["title"])}</div>')
        else:
            out.append(f'<div class="wk-h3">{escape(section["title"])}</div>')
        out.append("")
        if section["markdown"]:
            out.extend([section["markdown"], ""])
    if article["references"]:
        out.append('<div class="wk-h2">각주</div>')
        out.append("")
        out.append('<ol class="wk-refs">' + "".join(_reference_html(ref) for ref in article["references"]) + "</ol>")
        out.append("")
    if article["see_also"]:
        out.append('<div class="wk-h2">같이 보기</div>')
        out.append("")
        out.extend(f"- {page_link(item)}" for item in article["see_also"])
        out.append("")
    if article["categories"]:
        names = [page_link(hub, name) if hub else escape(name) for hub, name in article["categories"]]
        out.append(f'<div class="wk-cats">분류: {" · ".join(names)}</div>')
    return "\n".join(out).strip() + "\n"
