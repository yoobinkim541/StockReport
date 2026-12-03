import pytest

from reports.wiki_source_revision import article_is_eligible, full_body_source_class


def _article(provider, url, scope, content_kind, complete=True, text="A complete public message with an observation."):
    return {"evidence_id": "e1", "url": url, "text": text, "text_complete": complete,
            "content_kind": content_kind, "source_text_scope": scope, "provenance": provider}


@pytest.mark.parametrize(
    ("provider", "url", "scope", "content_kind"),
    [
        ("telegram:public_channel", "https://t.me/public_channel/42", "article_fulltext", "community_signal"),
        ("arca", "https://arca.live/b/stock/12345", "article_fulltext", "community_signal"),
        ("telegram:public_channel", "https://t.me/public_channel/43", "article_fulltext", "analysis"),
        ("arca", "https://arca.live/b/stock/12346", "authorized_article", "news"),
        ("arca", "https://arca.live/b/stock/12347", "authorized_article", "earnings"),
    ],
)
def test_full_public_community_bodies_are_eligible_as_community(provider, url, scope, content_kind):
    article = _article(provider, url, scope, content_kind)

    assert full_body_source_class(article) == "community"
    assert article_is_eligible(article)


@pytest.mark.parametrize("scope", ["series_notes", "extracted_text"])
def test_official_fred_series_notes_are_full_body_eligible(scope):
    article = _article("fred", "https://fred.stlouisfed.org/series/DFF", scope, "unknown")

    assert full_body_source_class(article) == "fred_series_notes"
    assert article_is_eligible(article)


@pytest.mark.parametrize(
    ("provider", "url", "scope", "content_kind", "complete"),
    [
        ("telegram:public_channel", "https://example.com/42", "article_fulltext", "community_signal", True),
        ("arca", "https://t.me/channel/42", "article_fulltext", "community_signal", True),
        ("fred", "https://example.com/series/DFF", "series_notes", "unknown", True),
        ("telegram:public_channel", "https://t.me/public_channel/42", "article_fulltext", "community_signal", False),
        ("fred", "https://fred.stlouisfed.org/series/DFF", "series_notes", "unknown", False),
    ],
)
def test_specialized_sources_require_matching_provider_url_and_complete_body(
    provider, url, scope, content_kind, complete
):
    """A provider-specific source never falls through to the editorial rule."""
    assert not article_is_eligible(_article(provider, url, scope, content_kind, complete))


def test_macro_snapshot_is_not_eligible_as_fred_series_notes():
    article = _article("fred", "https://fred.stlouisfed.org/series/DFF", "structured_snapshot", "macro_snapshot",
                       text="Latest value: 3.2")

    assert not article_is_eligible(article)


def test_sell_side_channel_post_is_its_own_class():
    def article(channel: str, url: str | None = None) -> dict:
        return _article(f"telegram:{channel}", url or f"https://t.me/{channel}/42", "public_message",
                        "broker_comment", text="키움증권은 엔비디아 목표주가를 올렸다.")

    assert full_body_source_class(article("kwusa")) == "sell_side"
    assert full_body_source_class(article("insidertracking")) == "community"
    assert full_body_source_class(article("kwusa", "https://t.me/other/42")) == ""
