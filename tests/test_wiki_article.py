"""위키백과식 문서 변환 — 합성 페이지로만 검증한다(실데이터 없음)."""
import re

from dashboard import wiki_article

TELEGRAM_A = "https://t.me/channel_a/101"
TELEGRAM_B = "https://t.me/channel_b/202"


def _article(page, pages=(), **kwargs):
    pages = list(pages) or [page]
    return wiki_article.build_article(page, pages=pages, **kwargs)


def test_same_url_keeps_one_footnote_number_across_ingest_entries():
    page = {
        "id": "topic", "title": "HBM 수요", "kind": "concept",
        "body": (f"### 2026-11-17 | 첫 판단\nA사는 수요가 견조하다고 밝혔다. [S1]({TELEGRAM_A})\n\n"
                 f"### 2026-11-20 | 두 번째\nB사는 공급이 늘었다고 전했다. [S1]({TELEGRAM_B})\n\n"
                 f"### 2026-11-22 | 세 번째\nA사는 가격이 올랐다고 밝혔다. [S1]({TELEGRAM_A})"),
        "source_refs": [TELEGRAM_A, TELEGRAM_B],
    }
    article = _article(page)
    html = wiki_article.render_article(article)

    assert [ref["url"] for ref in article["references"]] == [TELEGRAM_A, TELEGRAM_B]
    assert html.count('href="#wk-ref-1"') == 2 and html.count('href="#wk-ref-2"') == 1
    assert "[S1]" not in html
    assert '<li id="wk-ref-1">' in html


def test_dated_entries_sorted_grouped_and_near_duplicates_collapsed():
    sentence = "유안타증권은 2027년 HBM 수요 증가세가 지속된다고 밝혔다."
    page = {
        "id": "topic", "title": "전망", "kind": "concept",
        "body": (f"### 2026-12-02 | 최신\n신한투자증권은 반등을 전했다. [S1]({TELEGRAM_B})\n\n"
                 f"### 2026-11-20 | 공급\n대신증권은 공급 증가를 전했다. [S1]({TELEGRAM_B})\n\n"
                 f"### 2026-11-17 | 판단\n{sentence} [S1]({TELEGRAM_A})\n\n"
                 f"### 2026-11-25 게시 | 판단 재편입\n{sentence[:-1]}고 덧붙였다. [S1]({TELEGRAM_A})"),
    }
    article = _article(page)
    days = [section["title"] for section in article["sections"] if section["level"] == 3]
    everything = article["lead"] + "".join(section["markdown"] for section in article["sections"])

    # 최신 기록이 리드로 올라가고, 나머지는 날짜순 — 재편입된 같은 문장은 긴 쪽 문장·이른 날짜로 하나만 남는다.
    assert "신한투자증권은 반등을 전했다" in article["lead"]
    assert days == ["2026년 11월 17일", "2026년 11월 20일"]
    assert everything.count("2027년 HBM") == 1 and "덧붙였다" in everything
    assert any(section["title"] == "경과" for section in article["sections"])


def test_wikilinks_become_internal_links_and_merged_pages_redirect():
    target = {"id": "target", "title": "연준 통화정책", "status": "draft"}
    merged = {"id": "old", "title": "FOMC", "status": "archived", "merged_into": "target"}
    page = {"id": "page", "title": "금리", "body": "[[old|FOMC]] 결정과 [[missing|없는 문서]]를 본다."}
    article = _article(page, [page, target, merged])

    assert 'href="?wiki=target"' in article["lead"] and ">FOMC</a>" in article["lead"]
    assert "없는 문서" in article["lead"] and "missing" not in article["lead"]


def test_source_text_cannot_inject_html_math_or_strikethrough():
    page = {"id": "p", "title": "주의", "body": "<script>alert(1)</script> $5 에서 27~28년 [링크](javascript:alert(1))"}
    lead = _article(page)["lead"]

    assert "<script>" not in lead and "&lt;script>" in lead
    assert "\\$5" in lead and "27\\~28년" in lead
    assert "javascript:" not in lead and "링크" in lead


def test_footnote_reads_publisher_title_and_date_from_archive_path():
    page = {
        "id": "p", "title": "시황", "body": f"코스피가 올랐다. [S1]({TELEGRAM_A})",
        "source_refs": [TELEGRAM_A,
                        "/home/u/reports/raw/telegram:channel_a/2026/11/25/20261125-000512-국내주식-마감시황-0d94f6de06d7.html"],
    }
    reference = _article(page)["references"][0]

    assert reference["title"] == "국내주식 마감시황"
    assert reference["date"] == "2026-11-25"
    assert reference["publisher"].endswith("텔레그램")


def test_insight_lead_and_evidence_groups_become_page_footnotes():
    evidence = {"id": "note-1", "title": "삼성증권 메모", "status": "draft"}
    page = {
        "id": "insight-x", "title": "브로드컴 인사이트", "kind": "insight", "confidence": 0.8,
        "body": ("## 핵심 판단\n대체수요와 고객 조정이 충돌한다.\n\n"
                 "## 근거를 이은 판단\n1. ASIC 확산 기대가 있다. (근거: [[note-1|삼성증권 메모]])"),
        "source_knowledge": {"insight": {"entity_id": "company:AVGO", "horizon": "weeks",
                                         "direction": "bullish", "generated_at": "2026-12-02T01:00:00+00:00"}},
    }
    article = _article(page, [page, evidence])
    infobox = dict(article["infobox"])

    assert article["lead"] == "대체수요와 고객 조정이 충돌한다."
    assert [section["title"] for section in article["sections"]] == ["근거를 이은 판단"]
    assert "(근거:" not in article["sections"][0]["markdown"]
    assert article["references"] == [{"n": 1, "kind": "page", "id": "note-1", "title": "삼성증권 메모"}]
    assert infobox["전망 방향"] == "상승" and infobox["전망 기간"] == "몇 주" and infobox["신뢰도"] == "80%"


def test_source_digest_lines_go_to_infobox_and_translated_sections():
    page = {
        "id": "inst", "title": "기관투자자 스냅샷: X", "kind": "source_digest",
        "body": ("Source: 13f\nCategory: hedge_fund\nPrimary sources: 13f\nHoldings count: 10\n"
                 "Cash ratio: None (unavailable)\n\nTop holdings:\n- AAA: 40%\n\nNew positions:\n- None"),
    }
    article = _article(page)
    infobox = dict(article["infobox"])

    assert infobox["자료"] == "13F 공시" and infobox["분류"] == "헤지펀드" and infobox["현금 비중"] == "공개 안 됨"
    assert "1차 자료" not in infobox and "Primary sources" not in infobox
    assert [(section["title"], section["markdown"]) for section in article["sections"]] == [
        ("주요 보유 종목", "- AAA: 40%"), ("신규 편입", "- 없음")]
    assert article["lead"].startswith("13F 공시 기준")


def test_ontology_entities_relations_and_categories_from_page_evidence():
    page = {"id": "p", "title": "공급 계약", "body": "A가 B에 공급한다.", "tags": ["category:반도체"],
            "backlinks": ["hub"]}
    hub = {"id": "hub", "title": "반도체 개요 2", "kind": "overview", "links": ["p"]}
    insight = {"id": "insight-b", "title": "B 인사이트", "kind": "insight", "tags": ["entity:company:b"],
               "source_knowledge": {"insight": {"entity_id": "company:B"}}}
    ontology = {
        "generated_at": "test-1",
        "entities": {
            "company:A": {"type": "company", "name": "에이", "claims": [["p", "c1"]]},
            "company:B": {"type": "company", "name": "비", "claims": [["p", "c1"]]},
        },
        "relations": [{"id": "r1", "type": "supplies", "from": "company:A", "to": "company:B",
                       "evidence": [["p", "c1"]], "source_count": 1, "publisher_count": 1, "state": "asserted"}],
    }
    article = _article(page, [page, hub, insight], ontology=ontology)
    relation_section = next(section for section in article["sections"] if section["title"] == "온톨로지 관계")

    assert "에이 → " in relation_section["markdown"] and 'href="?wiki=insight-b"' in relation_section["markdown"]
    assert "관련 개체" in dict(article["infobox"])
    assert [name for _hub, name in article["categories"]] == ["반도체"]
    assert all(item["kind"] != "overview" for item in article["see_also"])


def test_pipeline_limitations_hidden_and_known_english_notes_translated():
    page = {"id": "p", "title": "메모", "body": "본문.", "source_knowledge": {"limitations": [
        "Sell-side research mixes reported facts with the broker's own view; forecasts are opinion.",
        "1 of 5 extracted claims failed the source-grounding checks and were left out (anchor_invalid 1).",
        "수치는 잠정치다",
    ]}}
    notes = next(section for section in _article(page)["sections"] if section["title"] == "유의 사항")["markdown"]

    assert "증권사 리서치" in notes and "수치는 잠정치다" in notes
    assert "source-grounding" not in notes and "Sell-side" not in notes


def test_provenance_page_lists_bare_urls_as_footnotes_and_links_parent():
    parent = {"id": "topic", "title": "HBM"}
    page = {"id": "prov-1", "title": "HBM provenance [0001]", "parent_page_id": "topic",
            "body": f"{TELEGRAM_A}\n/home/u/reports/text/telegram:channel_a/2026/11/25/x.txt\n{TELEGRAM_B}"}
    article = _article(page, [page, parent])
    html = wiki_article.render_article(article)

    assert article["title"] == "HBM 출처 기록 [0001]"
    assert 'href="?wiki=topic"' in article["lead"]
    assert [ref["url"] for ref in article["references"]] == [TELEGRAM_A, TELEGRAM_B]
    assert "/home/" not in html


def test_rendered_html_blocks_contain_no_blank_lines():
    page = {"id": "p", "title": "T", "kind": "concept", "tags": ["ticker:nvda"],
            "body": f"### 2026-11-17 | a\n첫째. [S1]({TELEGRAM_A})\n\n### 2026-11-18 | b\n둘째. [S1]({TELEGRAM_B})"}
    html = wiki_article.render_article(_article(page))

    for block in html.split("\n\n"):
        if block.lstrip().startswith("<div") or block.lstrip().startswith("<ol"):
            assert "\n\n" not in block
    assert 'href="?tk=NVDA"' in html
