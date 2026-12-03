from agent_console import wiki_contract


def test_schema_defines_the_source_and_maintenance_contract():
    text = wiki_contract.maintenance_schema()
    for rule in ("raw", "source_refs", "contradiction", "append-only", "draft", "index.md"):
        assert rule in text
    assert len(text) <= 8000
