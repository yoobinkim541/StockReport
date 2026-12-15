"""Read-only, bounded ontology neighbourhoods for the web reader.

Modes of ``GET /api/v1/wiki``:
- ``ontology`` (default view): typed entity graph. ``q`` searches names/tickers/aliases, ``focus`` is an
  entity id (its 1-hop neighbourhood), ``symbol`` resolves a ticker to its entity; none → the best-connected hubs.
- ``entity``: one entity's relations grouped by relation type, with source documents (``id=``).
- ``docs``: the page link graph.

Everything is derived from cached snapshots; results are shared between visitors through TTL caches so a
burst of identical requests (or a slow search) costs one computation.
"""

import threading
from collections import defaultdict

from cachetools import TTLCache
from starlette.responses import JSONResponse
from starlette.routing import Route

# The public terminal shows market knowledge only, never pages about the owner's accounts.
_PUBLIC_SURFACES = {"market", "wiki"}
_OVERVIEW_NODES = 56
_NEIGHBOUR_NODES = 60
_MAX_SEEDS = 8
_MAX_EDGES = 240
_MAX_DOCS = 10

_LOCK = threading.Lock()
_BUILD = threading.Lock()
_PAGES: TTLCache = TTLCache(maxsize=2, ttl=60)
_VIEWS: TTLCache = TTLCache(maxsize=2, ttl=120)
_RESULTS: TTLCache = TTLCache(maxsize=512, ttl=300)


def cache_clear():
    with _LOCK:
        for cache in (_PAGES, _VIEWS, _RESULTS):
            cache.clear()


def _public(request):
    return bool(getattr(request.state, "public", False))


def _visible(request, row):
    return not _public(request) or row.get("surface") in _PUBLIC_SURFACES


def _shared(cache, key, build):
    with _LOCK:
        if key in cache:
            return cache[key]
    value = build()
    with _LOCK:
        cache[key] = value
    return value


def _pages(request):
    """(visible pages, by id): the list is the cached page objects, never modified here."""
    from agent_console import wiki

    def build():
        pages = [
            row for row in wiki.list_pages(limit=10000, include_archived=False, shared=True) if _visible(request, row)
        ]
        return pages, {row["id"]: row for row in pages}

    return _shared(_PAGES, _public(request), build)


def _view(request, by_id, ontology):
    """Visible entities/relations plus adjacency, built once per ontology version and audience.

    The public app only shows an entity or relation that is backed by at least one public page."""
    from agent_console import wiki_ontology as wo

    public = _public(request)

    def build():
        entities = ontology.get("entities") or {}
        edges = []
        for relation in ontology.get("relations") or []:
            a, b = relation.get("from"), relation.get("to")
            if a not in entities or b not in entities:
                continue
            docs = list(dict.fromkeys(p for p, _ in relation.get("evidence") or [] if p in by_id))
            if public and not docs:
                continue
            label, symmetric = wo.RELATION_TYPES.get(relation.get("type"), (str(relation.get("type")), False))
            edges.append(
                {
                    "id": relation.get("id") or f"{relation.get('type')}|{a}|{b}",
                    "from": a,
                    "to": b,
                    "type": relation.get("type"),
                    "label": label,
                    "sym": symmetric,
                    "state": relation.get("state"),
                    "modality": relation.get("modality"),
                    "sources": int(relation.get("source_count") or 0),
                    "note": (relation.get("notes") or [""])[0],
                    "docs": docs,
                }
            )
        edges.sort(key=lambda e: -e["sources"])
        nodes = {}
        for key, entity in entities.items():
            docs = list(dict.fromkeys(p for p, _ in entity.get("claims") or [] if p in by_id))
            if public and not docs:
                continue
            aliases = [str(a) for a in entity.get("aliases") or []]
            nodes[key] = {
                "id": key,
                "title": entity.get("name") or key,
                "kind": entity.get("type"),
                "ticker": entity.get("ticker"),
                "degree": 0,
                "claims": int(entity.get("claim_count") or 0),
                "docs": docs,
                "aliases": aliases,
                "search": " ".join(
                    [str(entity.get("name") or ""), str(entity.get("ticker") or ""), *aliases]
                ).casefold(),
            }
        # An edge to an entity the audience cannot see is dropped with it.
        edges = [e for e in edges if e["from"] in nodes and e["to"] in nodes]
        adjacent = defaultdict(list)
        for edge in edges:
            for key in (edge["from"], edge["to"]):
                nodes[key]["degree"] += 1
                adjacent[key].append(edge)
        return {"nodes": nodes, "edges": edges, "adjacent": adjacent, "ontology": ontology}

    key = (public, id(ontology), ontology.get("generated_at"))
    with _BUILD:
        return _shared(_VIEWS, key, build)


def _rank(node, q):
    """Exact ticker/name hits first, then prefix, then substring; busier entities win ties."""
    ticker = str(node.get("ticker") or "").casefold()
    name = str(node["title"]).casefold()
    tier = 0 if q in (ticker, name) else 1 if name.startswith(q) or ticker.startswith(q) else 2
    return (tier, -node["degree"])


def _graph_payload(view, q, focus, symbol):
    nodes, edges, adjacent = view["nodes"], view["edges"], view["adjacent"]
    q = q.strip().casefold()
    seeds = []
    anchored = False
    if focus and focus in nodes:
        seeds, anchored = [focus], True
    elif q:
        hits = [n for n in nodes.values() if q in n["search"] and n["degree"]]
        seeds = [n["id"] for n in sorted(hits, key=lambda n: _rank(n, q))[:_MAX_SEEDS]]
    elif symbol:
        ticker = symbol.casefold()
        hits = [n for n in nodes.values() if str(n.get("ticker") or "").casefold() == ticker and n["degree"]]
        seeds = [n["id"] for n in sorted(hits, key=lambda n: -n["degree"])[:1]]
        anchored = bool(seeds)
    if seeds:
        picked = dict.fromkeys(seeds)
        neighbours: dict[str, int] = {}
        for seed in seeds:
            for edge in adjacent.get(seed, ()):
                other = edge["to"] if edge["from"] == seed else edge["from"]
                if other not in picked:
                    neighbours[other] = neighbours.get(other, 0) + edge["sources"] + 1
        for key in sorted(neighbours, key=lambda k: (-neighbours[k], -nodes[k]["degree"]))[
            : _NEIGHBOUR_NODES - len(picked)
        ]:
            picked[key] = None
    elif q:
        picked = {}
    else:
        picked = dict.fromkeys(
            n["id"]
            for n in sorted(nodes.values(), key=lambda n: (-n["degree"], -n["claims"]))[:_OVERVIEW_NODES]
            if n["degree"]
        )
    chosen = [e for e in edges if e["from"] in picked and e["to"] in picked][:_MAX_EDGES]
    return {
        "ready": True,
        "nodes": [{k: nodes[key][k] for k in ("id", "title", "kind", "ticker", "degree", "claims")} for key in picked],
        "edges": [
            {k: e[k] for k in ("id", "from", "to", "type", "label", "sym", "state", "modality", "sources")}
            for e in chosen
        ],
        "total": len(nodes),
        "matches": seeds,
        "focus": seeds[0] if anchored else None,
    }


def _entity_payload(view, by_id, key):
    from agent_console import wiki_ontology as wo

    node = view["nodes"].get(key)
    if not node:
        return None
    ontology = view["ontology"]
    entity = (ontology.get("entities") or {}).get(key) or {}
    groups: dict[str, list] = {}
    for edge in view["adjacent"].get(key, ()):
        other = view["nodes"][edge["to"] if edge["from"] == key else edge["from"]]
        direction = "both" if edge["sym"] else "out" if edge["from"] == key else "in"
        groups.setdefault(edge["type"], []).append(
            {
                "id": edge["id"],
                "other": {"id": other["id"], "title": other["title"], "kind": other["kind"]},
                "dir": direction,
                "state": edge["state"],
                "modality": edge["modality"],
                "sources": edge["sources"],
                "note": edge["note"],
                "docs": [{"id": p, "title": by_id[p]["title"]} for p in edge["docs"][:3]],
            }
        )
    order = list(wo.RELATION_TYPES)
    co = []
    for left, right, count in ontology.get("co_mentions") or []:
        if key in (left, right):
            other = view["nodes"].get(right if left == key else left)
            if other:
                co.append({"id": other["id"], "title": other["title"], "kind": other["kind"], "count": count})
    return {
        "id": key,
        "title": node["title"],
        "kind": node["kind"],
        "ticker": node["ticker"],
        "aliases": node["aliases"][:6],
        "claims": node["claims"],
        "pages": int(entity.get("page_count") or 0),
        "sources": int(entity.get("source_count") or 0),
        "publishers": int(entity.get("publisher_count") or 0),
        "firstSeen": entity.get("first_seen") or None,
        "lastSeen": entity.get("last_seen") or None,
        "groups": [
            {"type": t, "label": wo.RELATION_TYPES.get(t, (t, False))[0], "items": groups[t]}
            for t in sorted(groups, key=lambda t: order.index(t) if t in order else len(order))
        ],
        "docs": [{"id": p, "title": by_id[p]["title"]} for p in node["docs"][:_MAX_DOCS]],
        "coMentions": co[:8],
    }


def _ontology_payload(request):
    from agent_console import wiki_ontology as wo

    params = request.query_params
    mode = params.get("mode")
    ontology = wo.load_ontology()
    empty = {"ready": False, "nodes": [], "edges": [], "total": 0, "matches": [], "focus": None}
    if not ontology:
        return empty if mode != "entity" else None
    _, by_id = _pages(request)
    view = _view(request, by_id, ontology)
    q, focus, symbol = params.get("q", "")[:120], params.get("focus", "")[:200], params.get("symbol", "")[:20]
    if mode == "entity":
        key = (_public(request), id(ontology), "entity", params.get("id", "")[:200])
        return _shared(_RESULTS, key, lambda: _entity_payload(view, by_id, params.get("id", "")[:200]))
    key = (_public(request), id(ontology), "ontology", q.strip().casefold(), focus, symbol.casefold())
    payload = _shared(_RESULTS, key, lambda: _graph_payload(view, q, focus, symbol))
    return {
        **payload,
        "kindLabels": wo.ENTITY_TYPES,
        "stateLabels": wo.RELATION_STATES,
        "asOf": ontology.get("generated_at"),
    }


def _docs_payload(request):
    from agent_console import wiki

    query = request.query_params.get("q", "")[:120]
    focus = request.query_params.get("focus")

    def build():
        pages, by_id = _pages(request)
        roots = (
            [row for row in wiki.list_pages(query=query, limit=40, include_archived=False) if _visible(request, row)]
            if query
            else pages[:60]
        )
        if focus in by_id:
            roots = [by_id[focus], *roots]
        picked = {}
        for row in roots:
            picked[row["id"]] = row
            for key in (row.get("links") or []) + (row.get("backlinks") or []):
                if key in by_id and len(picked) < 120:
                    picked[key] = by_id[key]
        nodes = [
            {
                "id": key,
                "title": row["title"],
                "kind": row.get("kind"),
                "summary": str(row.get("summary") or "")[:180],
                "links": [link for link in row.get("links") or [] if link in picked],
                "updated": row.get("updated_at"),
            }
            for key, row in picked.items()
        ]
        return {"nodes": nodes, "total": len(by_id), "matches": [row["id"] for row in roots]}

    return _shared(_RESULTS, (_public(request), "docs", query.strip().casefold(), focus), build)


def graph(request):
    mode = request.query_params.get("mode")
    if mode in ("ontology", "entity"):
        payload = _ontology_payload(request)
        if payload is None:
            return JSONResponse({"error": "개체가 없습니다."}, 404)
        return JSONResponse(payload)
    return JSONResponse(_docs_payload(request))


def article(request):
    from agent_console import wiki

    key = request.path_params["key"]
    page = wiki.get_page(key)
    if not page or page.get("status") == "archived" or not _visible(request, page):
        return JSONResponse({"error": "문서가 없습니다."}, 404)
    return JSONResponse(
        {
            "id": key,
            "title": page["title"],
            "summary": page.get("summary"),
            "body": wiki.semantic_snapshot(key)["body"],
            "updated": page.get("updated_at"),
        }
    )


routes = [Route("/api/v1/wiki", graph), Route("/api/v1/wiki/{key}", article)]
