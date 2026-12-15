"""Read-only, bounded ontology neighbourhoods for the web reader."""

from starlette.responses import JSONResponse
from starlette.routing import Route

# The public terminal shows market knowledge only, never pages about the owner's accounts.
_PUBLIC_SURFACES = {"market", "wiki"}


def _visible(request, row):
    return not getattr(request.state, "public", False) or row.get("surface") in _PUBLIC_SURFACES


def graph(request):
    from agent_console import wiki

    query = request.query_params.get("q", "")[:120]
    pages = [row for row in wiki.list_pages(limit=10000, include_archived=False, shared=True) if _visible(request, row)]
    by_id = {row["id"]: row for row in pages}
    if request.query_params.get("mode") == "ontology":
        from agent_console import wiki_ontology

        ontology = wiki_ontology.load_ontology() or {}
        entities = ontology.get("entities") or {}
        selected = {
            key
            for key, entity in entities.items()
            if query.casefold() in f"{entity.get('name')} {entity.get('ticker')}".casefold()
        }
        nodes = {}
        for edge in ontology.get("relations", []):
            a, b = edge["from"], edge["to"]
            if a not in selected and b not in selected:
                continue
            for key in (a, b):
                if key in nodes:
                    continue
                entity = entities.get(key, {})
                evidence = list(dict.fromkeys(p for p, _ in entity.get("claims", []) if p in by_id))
                nodes[key] = {
                    "id": key,
                    "title": entity.get("name", key),
                    "kind": entity.get("type"),
                    "ticker": entity.get("ticker"),
                    "links": [],
                    "facts": [],
                    "sources": [{"id": p, "title": by_id[p]["title"]} for p in evidence[:12]],
                }
            nodes[a]["links"].append(b)
            phrase = wiki_ontology.relation_phrase(ontology, edge)
            nodes[a]["facts"].append(phrase)
            nodes[b]["facts"].append(phrase)
            if len(nodes) >= 48:
                break
        return JSONResponse({"nodes": list(nodes.values()), "total": len(entities), "matches": list(nodes)})
    roots = (
        [row for row in wiki.list_pages(query=query, limit=40, include_archived=False) if _visible(request, row)]
        if query
        else pages[:60]
    )
    focus = request.query_params.get("focus")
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
    return JSONResponse({"nodes": nodes, "total": len(by_id), "matches": [row["id"] for row in roots]})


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
