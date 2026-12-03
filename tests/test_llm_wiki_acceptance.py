"""Behavioral acceptance of the text-first LLM wiki pattern, not fact certification."""
import hashlib
import json
from pathlib import Path

import pytest

from agent_console import wiki, wiki_contract


@pytest.fixture(autouse=True)
def isolated_wiki(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENT_CONSOLE_SHARED_MEMORY_DIR", str(tmp_path / "memory"))
    monkeypatch.setenv("AGENT_CONSOLE_QMD_DOCS_DIR", str(tmp_path / "markdown"))
    monkeypatch.setenv("AGENT_CONSOLE_QMD_ENABLED", "0")
    monkeypatch.setattr(wiki, "_debounced_rebuild", lambda: None)
    wiki._CACHE.clear()
    yield
    wiki._CACHE.clear()


def test_supported_answer_can_be_filed_and_retrieved_with_citations():
    saved = wiki.capture_from_chat("How to validate capacity?", "Check realized orders, not capacity alone.",
        surface="market", kind="playbook", source_refs=["https://example.com/source"])
    section = wiki.build_context_section(query="validate capacity", surface="market")
    assert "Check realized orders" in section
    assert "https://example.com/source" in section
    assert wiki.get_page(saved["id"])["status"] == "draft"


def test_markdown_index_schema_and_history_survive_rebuild():
    first = wiki.upsert_page({"id": "topic-one", "title": "First knowledge", "body": "A reusable claim.",
        "kind": "concept", "status": "draft", "surface": "market"})
    wiki.rebuild_artifacts()
    out = wiki.wiki_artifacts_dir()
    history = (out / "log.md").read_text()
    wiki.upsert_page({**first, "body": "A dated clarification, with old claim retained."})
    wiki.rebuild_artifacts()
    assert (out / "log.md").read_text().startswith(history)
    assert "First knowledge" in (out / "index.md").read_text()
    assert "raw" in (out / "schema.md").read_text()


def test_lint_retains_missing_source_and_cross_reference_signals():
    pages = [{"id": "a", "title": "Claim", "kind": "concept", "status": "stable",
        "body": "An unsupported promoted claim", "source_refs": [], "tags": []},
        {"id": "b", "title": "Other", "kind": "concept", "status": "draft",
         "body": "Different perspective", "source_refs": [], "tags": []}]
    codes = {issue["code"] for issue in wiki.lint_pages(pages)["issues"]}
    assert "source_missing_for_promoted" in codes
    assert "orphan_page" in codes
