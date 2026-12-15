import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from agent_console import wiki, wiki_ontology
from dashboard import web_wiki

PAGES = [
    {"id": "pub", "title": "공개 시황", "surface": "market", "links": []},
    {"id": "own", "title": "내 계좌 메모", "surface": "portfolio", "links": []},
]
ENTITIES = {
    "company:NVDA": {
        "id": "company:NVDA",
        "type": "company",
        "name": "엔비디아",
        "ticker": "NVDA",
        "aliases": ["nvidia"],
        "claim_count": 3,
        "claims": [["pub", "c1"]],
    },
    "sector:semi": {"id": "sector:semi", "type": "sector", "name": "반도체", "claims": [["pub", "c2"]]},
    "theme:secret": {"id": "theme:secret", "type": "theme", "name": "비공개 테마", "claims": [["own", "c3"]]},
    "person:ceo": {"id": "person:ceo", "type": "person", "name": "젠슨 황", "claims": [["pub", "c4"], ["own", "c5"]]},
}
RELATIONS = [
    {
        "id": "r1",
        "type": "belongs_to",
        "from": "company:NVDA",
        "to": "sector:semi",
        "evidence": [["pub", "c1"]],
        "source_count": 2,
        "state": "corroborated",
        "modality": "reported",
        "notes": ["반도체 대표 기업"],
    },
    {
        "id": "r2",
        "type": "exposed_to",
        "from": "company:NVDA",
        "to": "theme:secret",
        "evidence": [["own", "c3"]],
        "source_count": 1,
        "state": "asserted",
        "modality": "reported",
    },
    {
        "id": "r3",
        "type": "leads",
        "from": "person:ceo",
        "to": "company:NVDA",
        "evidence": [["pub", "c4"], ["own", "c5"]],
        "source_count": 1,
        "state": "asserted",
        "modality": "reported",
    },
]


@pytest.fixture
def make(monkeypatch):
    web_wiki.cache_clear()
    monkeypatch.setattr(wiki, "list_pages", lambda **kw: PAGES)
    monkeypatch.setattr(
        wiki_ontology,
        "load_ontology",
        lambda: {
            "generated_at": "t",
            "entities": ENTITIES,
            "relations": RELATIONS,
            "co_mentions": [["company:NVDA", "sector:semi", 3]],
        },
    )

    def build(public):
        async def mark(scope, receive, send):
            scope["state"] = {"public": public}
            await app(scope, receive, send)

        app = Starlette(routes=web_wiki.routes)
        return TestClient(mark)

    yield build
    web_wiki.cache_clear()


def ids(payload):
    return {n["id"] for n in payload["nodes"]}


def test_public_ontology_hides_entities_backed_only_by_owner_pages(make):
    public = make(True).get("/api/v1/wiki?mode=ontology").json()
    assert ids(public) == {"company:NVDA", "sector:semi", "person:ceo"}
    assert {e["id"] for e in public["edges"]} == {"r1", "r3"}
    assert public["total"] == 3 and public["ready"]
    assert make(True).get("/api/v1/wiki?mode=entity&id=theme:secret").status_code == 404
    owner = make(False).get("/api/v1/wiki?mode=ontology").json()
    assert "theme:secret" in ids(owner) and {e["id"] for e in owner["edges"]} == {"r1", "r2", "r3"}


def test_search_by_alias_ticker_and_symbol_focus(make):
    client = make(True)
    assert client.get("/api/v1/wiki?mode=ontology&q=NVIDIA").json()["matches"] == ["company:NVDA"]
    by_symbol = client.get("/api/v1/wiki?mode=ontology&symbol=nvda").json()
    assert by_symbol["focus"] == "company:NVDA" and ids(by_symbol) == {"company:NVDA", "sector:semi", "person:ceo"}
    # An unknown symbol falls back to the overview instead of an empty graph.
    other = client.get("/api/v1/wiki?mode=ontology&symbol=ZZZZ").json()
    assert other["focus"] is None and other["nodes"]
    assert client.get("/api/v1/wiki?mode=ontology&q=없는개체").json()["nodes"] == []


def test_entity_relations_are_grouped_with_public_documents_only(make):
    detail = make(True).get("/api/v1/wiki?mode=entity&id=company:NVDA").json()
    assert [g["type"] for g in detail["groups"]] == ["belongs_to", "leads"]
    belongs = detail["groups"][0]
    assert belongs["label"] == "소속" and belongs["items"][0]["other"]["title"] == "반도체"
    assert belongs["items"][0]["docs"] == [{"id": "pub", "title": "공개 시황"}]
    assert detail["groups"][1]["items"][0]["dir"] == "in"
    assert detail["docs"] == [{"id": "pub", "title": "공개 시황"}]
    assert [c["id"] for c in detail["coMentions"]] == ["sector:semi"]
