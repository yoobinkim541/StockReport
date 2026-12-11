from __future__ import annotations


def _wiki_row(page_id: str, *, surface: str = "market") -> dict:
    return {
        "id": page_id,
        "title": page_id,
        "summary": "요약",
        "body": "본문",
        "tags": ["wiki"],
        "source": {"surface": surface, "screen": surface},
        "createdAt": "2026-08-31T00:00:00+00:00",
        "updatedAt": "2026-08-31T00:00:00+00:00",
    }


def test_all_wiki_pages_reuses_cached_storage_snapshot(monkeypatch):
    from agent_console import wiki

    rows = [_wiki_row("page-1"), _wiki_row("page-2", surface="portfolio")]
    calls = 0

    def all_records():
        nonlocal calls
        calls += 1
        return rows

    wiki._CACHE.clear()
    monkeypatch.setattr(wiki.shared_memory, "all_records", all_records)

    first = wiki._all_wiki_pages()
    second = wiki._all_wiki_pages()

    assert calls == 1
    assert [page["id"] for page in first] == ["page-1", "page-2"]
    assert [page["id"] for page in second] == ["page-1", "page-2"]


def test_list_pages_empty_query_avoids_full_fallback_ranking(monkeypatch):
    from agent_console import wiki

    rows = [_wiki_row("market-page"), _wiki_row("portfolio-page", surface="portfolio")]
    wiki._CACHE.clear()
    monkeypatch.setattr(wiki, "_wiki_records", lambda: rows)
    monkeypatch.setattr(
        wiki,
        "_fallback_ranked_pages",
        lambda **_: (_ for _ in ()).throw(AssertionError("empty query must use the page snapshot")),
    )
    monkeypatch.setattr(
        wiki,
        "_qmd_ranked_pages",
        lambda **_: (_ for _ in ()).throw(AssertionError("empty query must not invoke qmd")),
    )

    pages = wiki.list_pages(query="", surface="portfolio", status="all", limit=10)

    assert [page["id"] for page in pages] == ["portfolio-page"]


def test_stats_reuses_normalized_page_snapshot(monkeypatch):
    from agent_console import wiki

    wiki._CACHE.clear()
    monkeypatch.setattr(
        wiki,
        "_all_wiki_pages",
        lambda: [{
            "id": "page-1",
            "title": "페이지 1",
            "status": "stable",
            "kind": "risk",
            "surface": "market",
            "updated_at": "2026-08-31T00:00:00+00:00",
        }],
    )
    monkeypatch.setattr(wiki, "_wiki_records", lambda: (_ for _ in ()).throw(AssertionError("stats should use page snapshot")))

    result = wiki.stats()

    assert result["total"] == 1
    assert result["status_counts"] == {"stable": 1}
    assert result["kind_counts"] == {"risk": 1}


def test_listed_pages_can_be_modified_without_changing_later_listings(monkeypatch):
    from agent_console import wiki

    wiki._CACHE.clear()
    monkeypatch.setattr(wiki.shared_memory, "all_records", lambda: [_wiki_row("page-1")])

    listed = wiki.list_pages(limit=10)
    listed[0]["title"] = "changed"
    listed[0]["tags"].append("changed")

    again = wiki.list_pages(limit=10)
    assert again[0]["title"] == "page-1"
    assert "changed" not in again[0]["tags"]


def test_searched_pages_can_be_modified_without_changing_later_searches(monkeypatch):
    from agent_console import wiki

    wiki._CACHE.clear()
    monkeypatch.setattr(wiki.shared_memory, "all_records", lambda: [_wiki_row("page-1")])

    found = wiki.list_pages(query="page-1", limit=10)
    assert [page["id"] for page in found] == ["page-1"]
    for value in found[0].values():
        if isinstance(value, list):
            value.append("changed")
        elif isinstance(value, dict):
            value["changed"] = "changed"
    found[0]["title"] = "changed"

    again = wiki.list_pages(query="page-1", limit=10)
    assert [page["id"] for page in again] == ["page-1"]
    assert "changed" not in repr(again)
    assert "changed" not in repr(wiki.list_pages(limit=10))


def test_search_index_follows_edits_and_reindexes_only_changed_records(monkeypatch):
    from agent_console import wiki_index

    def row(page_id: str, title: str, body: str, stamp: str = "2026-08-31T00:00:00+00:00") -> dict:
        return {**_wiki_row(page_id), "title": title, "body": body, "updatedAt": stamp}

    def found(query: str, records: list[dict]) -> list[str]:
        return sorted(hit["id"] for hit in wiki_index.search_pages(query, records=records, limit=10))

    chips = row("chips", "반도체 수출", "메모리 가격 반등")
    before = [chips, row("rates", "금리 전망", "국채금리 하락"), row("fx", "환율", "달러 강세")]
    assert found("하락", before) == ["rates"]
    assert found("달러", before) == ["fx"]

    rebuilt: list[str] = []
    build_rows = wiki_index._build_rows
    monkeypatch.setattr(wiki_index, "_build_rows",
                        lambda records: (rebuilt.extend(rec["id"] for rec in records), build_rows(records))[1])
    after = [
        chips,
        row("rates", "금리 전망", "원유 공급 차질", "2026-09-01T00:00:00+00:00"),
        row("oil", "원유 재고", "재고 감소"),
        row("chips", "반도체 수출", "같은 id 의 두 번째 기록은 파운드리 이야기"),
    ]
    queries = ("원유", "하락", "달러", "반도체", "파운드리")
    incremental = {query: found(query, after) for query in queries}

    assert incremental == {"원유": ["oil", "rates"], "하락": [], "달러": [], "반도체": ["chips", "chips"],
                           "파운드리": ["chips"]}
    assert sorted(rebuilt) == ["chips", "oil", "rates"]  # 바뀌지 않은 첫 chips 기록은 다시 만들지 않는다

    assert wiki_index.sync_index(after, force=True) is True
    assert {query: found(query, after) for query in queries} == incremental


def test_cache_drops_snapshots_of_superseded_storage():
    """오래 도는 대시보드에서 저장소가 바뀔 때마다 전체 스냅샷이 하나씩 쌓이면 안 된다."""
    from agent_console import wiki

    signature = ["v1"]

    @wiki._cached("superseded_probe", sig_fn=lambda: signature[0])
    def snapshot(name):
        return [signature[0], name]

    try:
        assert snapshot("a") == ["v1", "a"]
        assert snapshot("b") == ["v1", "b"]
        signature[0] = "v2"
        assert snapshot("a") == ["v2", "a"]
        kept = [value for key, (_, value) in wiki._CACHE.items() if key.startswith("superseded_probe:")]
        assert kept == [["v2", "a"]]
    finally:
        for key in [key for key in wiki._CACHE if key.startswith("superseded_probe:")]:
            wiki._CACHE.pop(key, None)
