from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
from html import escape
from itertools import combinations
import math
import re
from typing import Any

import numpy as np
import plotly.graph_objects as go
import streamlit as st

from agent_console import wiki as core_wiki


STATUS_COLORS = {
    "draft": "#60a5fa",
    "reviewed": "#f59e0b",
    "stable": "#22c55e",
    "archived": "#94a3b8",
}

TRUST_COLORS = {
    "source-backed": "#22c55e",
    "unverified": "#f59e0b",
    "lint": "#ef4444",
    "archived": "#94a3b8",
}

THEME_COLORS = {
    "인사이트 (Insights)": "#facc15",                          # Yellow (cross-source judgments)
    "종합 위키 포털 (Overview Portals)": "#f59e0b",          # Amber/Gold (Portals/Hubs)
    "원문 지식 요약 (Compiled Source Summaries)": "#38bdf8",     # Sky Blue (Sources)
    "정치·지정학 (Politics & Geopolitics)": "#ef4444",          # Rose/Red
    "금리·통화정책 (Monetary Policy & Rates)": "#8b5cf6",        # Purple
    "거시경제·에너지 (Macro & Commodities)": "#10b981",         # Emerald Green
    "기술·반도체·AI (Tech & AI)": "#06b6d4",                   # Cyan
    "기업실적·산업동향 (Earnings & Industry)": "#ec4899",        # Pink
    "종목전략·플레이북 (Single Stock Strategies)": "#a855f7",    # Violet
    "기타 지식": "#64748b"                                      # Slate
}

SURFACE_COLORS = {
    "market": "#38bdf8",
    "portfolio": "#a78bfa",
    "ticker": "#ec4899",
    "paper": "#34d399",
    "lab": "#f59e0b",
    "wiki": "#06b6d4",
}

VALID_STATUSES = ("draft", "reviewed", "stable", "archived")
WIKI_SURFACE = "wiki"
WIKI_BODY_LIMIT = 12000
SURFACE_ORDER = ["market", "portfolio", "ticker", "paper", "lab", "wiki"]
MAX_INFERRED_GROUP = 80
MAX_INFERRED_NEIGHBORS = 8
LARGE_GRAPH_LAYOUT_THRESHOLD = 240
SURFACE_LABELS = {
    "all": "전체",
    "market": "시장",
    "portfolio": "포트폴리오",
    "ticker": "종목",
    "paper": "모의투자",
    "lab": "전략랩",
    "wiki": "위키",
}


@dataclass(frozen=True)
class WikiGraphNode:
    id: str
    title: str
    surface: str
    kind: str
    status: str
    summary: str
    tags: tuple[str, ...] = field(default_factory=tuple)
    source_refs: tuple[str, ...] = field(default_factory=tuple)
    degree: int = 0
    level: int = 0
    selected: bool = False


@dataclass(frozen=True)
class WikiGraphEdge:
    source: str
    target: str
    weight: int
    tags: int = 0
    refs: int = 0
    explicit: bool = False


def _clean(value: object, limit: int = 2000) -> str:
    text = str(value or "").replace("\x00", " ").strip()
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def _slugify(text: str) -> str:
    slug = re.sub(r"[^0-9a-zA-Z가-힣]+", "-", _clean(text, 120).lower())
    slug = re.sub(r"-+", "-", slug).strip("-")
    return slug or "wiki"


def _dedupe_texts(values: Iterable[object], *, limit: int = 12, item_limit: int = 60) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in values or []:
        text = _clean(raw, item_limit)
        if not text or text in seen:
            continue
        seen.add(text)
        out.append(text)
        if len(out) >= limit:
            break
    return out


def _tokens(text: str) -> set[str]:
    text = _clean(text, 600).lower()
    return {
        token
        for token in re.findall(r"[0-9a-zA-Z가-힣_.$+-]{2,}", text)
        if token not in {"그리고", "그러면", "어떻게", "지금", "the", "and", "for", "with", "about"}
    }


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _page_id(title: str, surface: str, kind: str) -> str:
    key = "|".join([_clean(title, 160), _clean(surface, 60).lower(), _clean(kind, 40).lower()])
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:20]


def _status_from_tags(tags: list[str]) -> str:
    for tag in tags:
        clean = _clean(tag, 60).lower()
        if clean in VALID_STATUSES:
            return clean
        if clean.startswith("status:"):
            candidate = clean.split(":", 1)[1].strip()
            if candidate in VALID_STATUSES:
                return candidate
    return "draft"


def _has_non_conversation_source_refs(refs: Iterable[object]) -> bool:
    return core_wiki.has_non_conversation_source_refs(refs)


def _verification_status(page: dict[str, Any]) -> str:
    return "source-backed" if _has_non_conversation_source_refs(page.get("source_refs") or []) else "unverified"


def trust_color_for_node(node: dict[str, Any]) -> str:
    if int(node.get("lint_issue_count") or 0) > 0:
        return TRUST_COLORS["lint"]
    if str(node.get("status") or "").lower() == "archived":
        return TRUST_COLORS["archived"]
    verification = _clean(node.get("verification_status") or "unverified", 40)
    return TRUST_COLORS.get(verification, TRUST_COLORS["unverified"])


def _surface_label(surface: str) -> str:
    clean = _clean(surface, 40).lower()
    return SURFACE_LABELS.get(clean, _clean(surface, 40) or "기타")


def _surface_color(surface: str) -> str:
    return SURFACE_COLORS.get(_clean(surface, 40).lower(), SURFACE_COLORS["wiki"])


def _ordered_surfaces(surfaces: list[str], focus_surface: str = "") -> list[str]:
    uniq = [surface for surface in surfaces if surface]
    if not uniq:
        return [WIKI_SURFACE]
    uniq = list(dict.fromkeys(uniq))
    focus = _clean(focus_surface, 40).lower()
    if focus and focus in uniq:
        ordered = [focus]
        ordered.extend([surface for surface in SURFACE_ORDER if surface in uniq and surface != focus])
        ordered.extend(sorted(surface for surface in uniq if surface not in ordered))
        return ordered
    ordered = [surface for surface in SURFACE_ORDER if surface in uniq]
    ordered.extend(sorted(surface for surface in uniq if surface not in ordered))
    return ordered


def _record_to_page(record: dict[str, Any]) -> dict[str, Any]:
    tags = _dedupe_texts(record.get("tags") or [], limit=20, item_limit=60)
    summary = _clean(record.get("summary") or "", 2400)
    decisions = _dedupe_texts(record.get("decisions") or [], limit=8, item_limit=280)
    open_questions = _dedupe_texts(record.get("openQuestions") or [], limit=8, item_limit=280)
    messages = record.get("messages") or []
    source = record.get("source") or {}
    body_parts = []
    body_text = _clean(record.get("body") or "", WIKI_BODY_LIMIT)
    if body_text:
        body_parts.append(body_text)
    elif summary:
        body_parts.append(summary)
    if decisions:
        body_parts.append("핵심 정리\n- " + "\n- ".join(decisions))
    if open_questions:
        body_parts.append("열린 질문\n- " + "\n- ".join(open_questions))
    if messages:
        msg_lines = []
        for msg in messages[:4]:
            role = _clean((msg or {}).get("role") or "", 32)
            text = _clean((msg or {}).get("text") or "", 260)
            if text:
                msg_lines.append(f"{role}: {text}")
        if msg_lines:
            body_parts.append("대화 발췌\n- " + "\n- ".join(msg_lines))
    return {
        "id": record.get("id") or _page_id(record.get("title") or "위키 페이지", record.get("surface") or WIKI_SURFACE, record.get("kind") or "note"),
        "title": _clean(record.get("title") or "위키 페이지", 160),
        "slug": _slugify(record.get("title") or "위키 페이지"),
        "summary": summary,
        "body": "\n\n".join(part for part in body_parts if part).strip(),
        "tags": tags,
        "status": _status_from_tags(tags),
        "surface": _clean(source.get("surface") or source.get("screen") or record.get("surface") or WIKI_SURFACE, 60).lower() or WIKI_SURFACE,
        "kind": _clean(record.get("kind") or "note", 40).lower() or "note",
        "confidence": float(record.get("confidence") or source.get("confidence") or 0.5),
        "created_at": record.get("createdAt") or "",
        "updated_at": record.get("updatedAt") or record.get("createdAt") or "",
        "source": source,
        "source_refs": _dedupe_texts(record.get("artifacts") or [], limit=12, item_limit=120),
        "links": _dedupe_texts(record.get("links") or [], limit=12, item_limit=80),
        "backlinks": _dedupe_texts(record.get("backlinks") or [], limit=12, item_limit=80),
        "decisions": decisions,
        "openQuestions": open_questions,
        "messages": messages,
        "snippet": summary[:260] if summary else "",
        "raw": record,
    }


def _normalize_page(page: dict[str, Any] | WikiGraphNode) -> dict[str, Any]:
    if isinstance(page, WikiGraphNode):
        return {
            "id": page.id,
            "title": page.title,
            "slug": _slugify(page.title),
            "summary": page.summary,
            "body": "",
            "tags": list(page.tags),
            "status": page.status,
            "verification_status": "source-backed" if _has_non_conversation_source_refs(page.source_refs) else "unverified",
            "trust_warnings": [],
            "lint_issue_count": 0,
            "surface": page.surface,
            "kind": page.kind,
            "confidence": 0.5,
            "created_at": "",
            "updated_at": "",
            "source": {},
            "source_refs": list(page.source_refs),
            "links": [],
            "backlinks": [],
            "decisions": [],
            "openQuestions": [],
            "messages": [],
            "snippet": page.summary[:260] if page.summary else "",
            "raw": {},
        }
    if not isinstance(page, dict):
        return _record_to_page({"title": page})
    if {"title", "summary", "body"}.intersection(page):
        tags = _dedupe_texts(page.get("tags") or [], limit=20, item_limit=60)
        source_refs = _dedupe_texts(page.get("source_refs") or [], limit=12, item_limit=120)
        normalized = {
            "id": page.get("id") or _page_id(page.get("title") or "위키 페이지", page.get("surface") or WIKI_SURFACE, page.get("kind") or "note"),
            "title": _clean(page.get("title") or "위키 페이지", 160),
            "slug": _slugify(page.get("title") or "위키 페이지"),
            "summary": _clean(page.get("summary") or "", 2400),
            "body": _clean(page.get("body") or "", WIKI_BODY_LIMIT),
            "tags": tags,
            "status": _clean(page.get("status") or _status_from_tags(tags), 40),
            "verification_status": _verification_status({**page, "source_refs": source_refs}),
            "trust_warnings": _dedupe_texts(page.get("trust_warnings") or [], limit=6, item_limit=180),
            "lint_issue_count": int(page.get("lint_issue_count") or 0),
            "surface": _clean(page.get("surface") or WIKI_SURFACE, 60).lower() or WIKI_SURFACE,
            "kind": _clean(page.get("kind") or "note", 40).lower() or "note",
            "confidence": float(page.get("confidence") or 0.5),
            "created_at": page.get("created_at") or page.get("createdAt") or "",
            "updated_at": page.get("updated_at") or page.get("updatedAt") or page.get("createdAt") or "",
            "source": dict(page.get("source") or {}),
            "source_refs": source_refs,
            "links": _dedupe_texts(page.get("links") or [], limit=12, item_limit=80),
            "backlinks": _dedupe_texts(page.get("backlinks") or [], limit=12, item_limit=80),
            "decisions": _dedupe_texts(page.get("decisions") or [], limit=8, item_limit=280),
            "openQuestions": _dedupe_texts(page.get("openQuestions") or [], limit=8, item_limit=280),
            "messages": list(page.get("messages") or []),
            "parent_page_id": _clean(page.get("parent_page_id") or "", 80),
            "snippet": _clean(page.get("summary") or page.get("body") or "", 260),
            "raw": dict(page),
        }
        return normalized
    return _record_to_page(dict(page))


def _normalize_pages(pages: Iterable[dict[str, Any] | WikiGraphNode]) -> list[dict[str, Any]]:
    return [_normalize_page(page) for page in pages or []]


def _matches_surface(page: dict[str, Any], surface: str) -> bool:
    return surface == "all" or page.get("surface") == surface.lower()


def _matches_status(page: dict[str, Any], status: str) -> bool:
    if status == "active":
        return str(page.get("status", "")).lower() != "archived"
    return status == "all" or str(page.get("status", "")).lower() == status.lower()


def _matches_query(page: dict[str, Any], query: str) -> bool:
    if not query:
        return True
    haystack = " ".join(
        [
            str(page.get("title") or ""),
            str(page.get("summary") or ""),
            str(page.get("body") or ""),
            " ".join(page.get("tags") or []),
            " ".join(page.get("decisions") or []),
            " ".join(page.get("openQuestions") or []),
            " ".join((msg or {}).get("text") or "" for msg in page.get("messages") or []),
        ]
    ).lower()
    return all(token in haystack for token in _tokens(query))


def _visible_pages(pages: list[dict[str, Any]], *, query: str = "", surface: str = "all", status: str = "all") -> list[dict[str, Any]]:
    visible = [page for page in pages if _matches_surface(page, surface) and _matches_status(page, status) and _matches_query(page, query)]
    visible.sort(key=lambda page: (page.get("updated_at") or page.get("created_at") or "", page.get("title") or ""), reverse=True)
    return visible


def _edge_similarity(left: dict[str, Any], right: dict[str, Any]) -> tuple[int, int, int]:
    left_tags = {str(tag).strip().lower() for tag in (left.get("tags") or []) if str(tag).strip()}
    right_tags = {str(tag).strip().lower() for tag in (right.get("tags") or []) if str(tag).strip()}
    left_refs = {str(ref).strip().lower() for ref in (left.get("source_refs") or []) if str(ref).strip()}
    right_refs = {str(ref).strip().lower() for ref in (right.get("source_refs") or []) if str(ref).strip()}
    tag_hits = len(left_tags & right_tags)
    ref_hits = len(left_refs & right_refs)
    same_surface = int((left.get("surface") or "").lower() == (right.get("surface") or "").lower())
    same_kind = int((left.get("kind") or "").lower() == (right.get("kind") or "").lower())
    score = tag_hits * 4 + ref_hits * 6 + same_surface + same_kind
    return score, tag_hits, ref_hits


def _build_adjacency(pages: list[dict[str, Any]]) -> tuple[dict[str, dict[str, WikiGraphEdge]], Counter[str]]:
    adjacency: dict[str, dict[str, WikiGraphEdge]] = defaultdict(dict)
    ref_counter: Counter[str] = Counter()
    page_ids = {str(page.get("id") or "") for page in pages if str(page.get("id") or "")}

    def add_edge(left_id: str, right_id: str, *, weight: int, tags: int = 0, refs: int = 0, explicit: bool = False) -> None:
        if not left_id or not right_id or left_id == right_id:
            return
        current = adjacency[left_id].get(right_id)
        if current:
            if (current.weight >= weight and current.tags >= tags and current.refs >= refs
                    and (current.explicit or not explicit)):
                return
            adjacency[left_id][right_id] = WikiGraphEdge(
                source=left_id,
                target=right_id,
                weight=max(current.weight, weight),
                tags=max(current.tags, tags),
                refs=max(current.refs, refs),
                explicit=current.explicit or explicit,
            )
            return
        adjacency[left_id][right_id] = WikiGraphEdge(
            source=left_id,
            target=right_id,
            weight=weight,
            tags=tags,
            refs=refs,
            explicit=explicit,
        )

    for page in pages:
        for ref in page.get("source_refs") or []:
            ref_counter[str(ref)] += 1

    # Explicit wiki links are the authoritative relation, like an Obsidian wikilink.
    for page in pages:
        page_id = str(page.get("id") or "")
        linked_ids = [*(page.get("links") or []), *(page.get("backlinks") or [])]
        parent_id = str(page.get("parent_page_id") or "")
        if parent_id and parent_id in page_ids:
            linked_ids.append(parent_id)
        for linked_id in linked_ids:
            target_id = str(linked_id or "")
            if target_id not in page_ids:
                continue
            add_edge(page_id, target_id, weight=12, explicit=True)
            add_edge(target_id, page_id, weight=12, explicit=True)

    # Inferred links use inverted indexes rather than an O(n^2) all-page scan.
    # Generic tags such as `wiki` can connect hundreds of pages and are skipped.
    tag_groups: dict[str, list[str]] = defaultdict(list)
    ref_groups: dict[str, list[str]] = defaultdict(list)
    for page in pages:
        page_id = str(page.get("id") or "")
        for tag in {str(tag).strip().lower() for tag in page.get("tags") or [] if str(tag).strip()}:
            tag_groups[tag].append(page_id)
        for ref in {str(ref).strip().lower() for ref in page.get("source_refs") or [] if str(ref).strip()}:
            ref_groups[ref].append(page_id)

    pair_scores: dict[tuple[str, str], list[int]] = {}
    for groups, index in ((tag_groups, 0), (ref_groups, 1)):
        for members in groups.values():
            if len(members) < 2 or len(members) > MAX_INFERRED_GROUP:
                continue
            for left_id, right_id in combinations(sorted(set(members)), 2):
                score = pair_scores.setdefault((left_id, right_id), [0, 0])
                score[index] += 1

    page_by_id = {str(page.get("id") or ""): page for page in pages}
    inferred_edges: dict[tuple[str, str], WikiGraphEdge] = {}
    for (left_id, right_id), (tag_hits, ref_hits) in pair_scores.items():
        left = page_by_id.get(left_id) or {}
        right = page_by_id.get(right_id) or {}
        score = tag_hits * 4 + ref_hits * 6
        inferred_edges[(left_id, right_id)] = WikiGraphEdge(
            source=left_id,
            target=right_id,
            weight=score + int((left.get("surface") or "").lower() == (right.get("surface") or "").lower()),
            tags=tag_hits,
            refs=ref_hits,
        )

    # Keep the strongest inferred neighborhood per page. Explicit links are never trimmed.
    selected_pairs: set[tuple[str, str]] = set()
    by_node: dict[str, list[tuple[str, WikiGraphEdge]]] = defaultdict(list)
    for pair, edge in inferred_edges.items():
        by_node[edge.source].append((edge.target, edge))
        by_node[edge.target].append((edge.source, edge))
    for node_id, candidates in by_node.items():
        ranked = sorted(candidates, key=lambda item: (item[1].weight, item[1].refs, item[1].tags, item[0]), reverse=True)
        for other_id, _edge in ranked[:MAX_INFERRED_NEIGHBORS]:
            selected_pairs.add(tuple(sorted((node_id, other_id))))

    for (left_id, right_id), edge in inferred_edges.items():
        pair = (left_id, right_id)
        if pair not in selected_pairs:
            continue
        add_edge(left_id, right_id, weight=edge.weight, tags=edge.tags, refs=edge.refs)
        add_edge(right_id, left_id, weight=edge.weight, tags=edge.tags, refs=edge.refs)

    return adjacency, ref_counter


def _rank_seed_pages(pages: list[dict[str, Any]], adjacency: dict[str, dict[str, WikiGraphEdge]], *, selected_id: str = "") -> list[str]:
    if selected_id and any(page.get("id") == selected_id for page in pages):
        return [selected_id]
    ranked = []
    for page in pages:
        pid = str(page.get("id") or "")
        if not pid:
            continue
        degree = len(adjacency.get(pid) or {})
        recency = str(page.get("updated_at") or page.get("created_at") or "")
        ranked.append((degree, recency, pid))
    ranked.sort(reverse=True)
    return [pid for _degree, _recency, pid in ranked[:1]]


def _expand_nodes(seed_ids: list[str], pages_by_id: dict[str, dict[str, Any]], adjacency: dict[str, dict[str, WikiGraphEdge]], depth: int, *, max_nodes: int) -> tuple[list[str], dict[str, int]]:
    depth = max(1, min(int(depth or 2), 4))
    visited: set[str] = set(seed_ids)
    level_map: dict[str, int] = {pid: 0 for pid in seed_ids}
    frontier = list(seed_ids)
    for level in range(1, depth + 1):
        next_frontier: list[str] = []
        for pid in frontier:
            neighbors = sorted((adjacency.get(pid) or {}).values(), key=lambda edge: edge.weight, reverse=True)
            for edge in neighbors[:6]:
                other = edge.target
                if other in visited or other not in pages_by_id:
                    continue
                visited.add(other)
                level_map[other] = level
                next_frontier.append(other)
                if len(visited) >= max_nodes:
                    break
            if len(visited) >= max_nodes:
                break
        frontier = next_frontier
        if len(visited) >= max_nodes or not frontier:
            break
    return list(visited), level_map


def _fill_by_degree(pages: list[dict[str, Any]], adjacency: dict[str, dict[str, WikiGraphEdge]], visited: set[str], *, max_nodes: int) -> list[str]:
    if len(visited) >= max_nodes:
        return list(visited)
    ranked = []
    for page in pages:
        pid = str(page.get("id") or "")
        if not pid or pid in visited:
            continue
        degree = len(adjacency.get(pid) or {})
        recency = str(page.get("updated_at") or page.get("created_at") or "")
        ranked.append((degree, recency, pid))
    ranked.sort(reverse=True)
    for _degree, _recency, pid in ranked:
        visited.add(pid)
        if len(visited) >= max_nodes:
            break
    return list(visited)


def _theme_cluster_centers(themes: list[str]) -> dict[str, np.ndarray]:
    from agent_console import wiki as core_wiki
    uniq = list(dict.fromkeys(themes))
    if not uniq:
        return {}
    if len(uniq) == 1:
        return {uniq[0]: np.array([0.0, 0.0], dtype=float)}
    
    # Overview Portals in center (0, 0) like Obsidian constellation
    centers: dict[str, np.ndarray] = {}
    center_hub = "종합 위키 포털 (Overview Portals)"
    outer_themes = [t for t in uniq if t != center_hub]
    if center_hub in uniq:
        centers[center_hub] = np.array([0.0, 0.0], dtype=float)
    
    ring = max(6.5, 4.5 + 0.8 * len(outer_themes))
    for idx, theme in enumerate(outer_themes):
        angle = (2.0 * math.pi * idx) / max(1, len(outer_themes))
        centers[theme] = np.array([math.cos(angle) * ring, math.sin(angle) * ring], dtype=float)
    return centers


def _layout_large_nodes(nodes: list[dict[str, Any]], *, focus_surface: str, selected_id: str) -> dict[str, tuple[float, float]]:
    """Place large corpora in deterministic surface clusters without dense force simulation."""
    positions: dict[str, tuple[float, float]] = {}
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for node in nodes:
        groups[str(node.get("surface") or WIKI_SURFACE).lower()].append(node)
    surfaces = _ordered_surfaces(list(groups), focus_surface)
    ring = max(3.4, 2.2 + 0.8 * len(surfaces))
    for surface_index, surface in enumerate(surfaces):
        group = sorted(groups.get(surface) or [], key=lambda node: (str(node.get("updated_at") or ""), str(node.get("id") or "")))
        count = len(group)
        columns = max(5, math.ceil(math.sqrt(count)))
        rows = max(1, math.ceil(count / columns))
        angle = 0.0 if surface_index == 0 else (2.0 * math.pi * surface_index) / max(1, len(surfaces) - 1)
        center_x = 0.0 if surface_index == 0 else math.cos(angle) * ring
        center_y = 0.0 if surface_index == 0 else math.sin(angle) * ring
        step = max(0.18, min(0.34, 5.5 / max(columns, rows)))
        for index, node in enumerate(group):
            col = index % columns
            row = index // columns
            x = center_x + (col - (columns - 1) / 2) * step
            y = center_y + (row - (rows - 1) / 2) * step
            positions[str(node.get("id") or "")] = (x, y)
    if selected_id in positions:
        positions[selected_id] = (0.0, 0.0)
    max_abs = max((abs(value) for point in positions.values() for value in point), default=1.0)
    scale = max(1.2, max_abs)
    return {node_id: (x / scale, y / scale) for node_id, (x, y) in positions.items()}


# 반발력은 노드 쌍마다 계산해 n² 로 는다. 2026-12-11 전체 위키(7,778 페이지) 그래프에서 배치
# 한 번이 로컬 32~52초였다. 이보다 크면 테마 성단 초기 배치를 그대로 쓴다.
_FORCE_LAYOUT_MAX_NODES = 800


def _layout_nodes(nodes: list[dict[str, Any]], edges: list[WikiGraphEdge], *, focus_surface: str, selected_id: str) -> dict[str, tuple[float, float]]:
    if not nodes:
        return {}
    from agent_console import wiki as core_wiki
    themes = [core_wiki._index_category(node) for node in nodes]
    centers = _theme_cluster_centers(themes)
    seed = sum(ord(ch) for ch in f"{focus_surface}|{selected_id}|{len(nodes)}")
    rng = np.random.default_rng(seed)
    ids = [str(node["id"]) for node in nodes]
    origin = np.zeros(2, dtype=float)
    anchors = np.array([centers.get(theme, origin) for theme in themes], dtype=float)
    positions = anchors + rng.normal(scale=0.45, size=(len(nodes), 2))
    selected = [idx for idx, node in enumerate(nodes) if str(node.get("id") or "") == selected_id]
    positions[selected] = 0.0

    def placed() -> dict[str, tuple[float, float]]:
        return {node_id: (float(positions[idx, 0]), float(positions[idx, 1])) for idx, node_id in enumerate(ids)}

    node_index = {node_id: idx for idx, node_id in enumerate(ids)}
    pairs = [
        (node_index[edge.source], node_index[edge.target], max(1, int(edge.weight)))
        for edge in edges
        if edge.source in node_index and edge.target in node_index
    ]
    if not pairs:
        return placed()
    if len(nodes) <= _FORCE_LAYOUT_MAX_NODES:
        source = np.array([pair[0] for pair in pairs], dtype=int)
        target = np.array([pair[1] for pair in pairs], dtype=int)
        damping = 1.0 / (1.0 + np.array([pair[2] for pair in pairs], dtype=float) * 0.18)
        k = math.sqrt(max(1.0, 12.0 / max(1, len(nodes))))
        for _ in range(70):
            delta = positions[:, None, :] - positions[None, :, :]
            dist = np.linalg.norm(delta, axis=2) + 1e-6
            rep = (k * k) / (dist * dist)
            np.fill_diagonal(rep, 0.0)
            disp = np.sum((delta / dist[:, :, None]) * rep[:, :, None], axis=1)

            diff = positions[source] - positions[target]
            length = np.linalg.norm(diff, axis=1) + 1e-6
            step = diff / length[:, None] * ((length * length / k) * damping)[:, None]
            np.subtract.at(disp, source, step)
            np.add.at(disp, target, step)

            # Stronger cluster coherence: pull firmly toward own theme center
            disp += (anchors - positions) * 0.08
            disp[selected] -= positions[selected] * 0.08

            positions += np.clip(disp, -1.4, 1.4) * 0.03

    max_abs = float(np.max(np.abs(positions))) or 1.0
    positions = positions / max(1.2, max_abs)
    return placed()


def _graph_corpus(pages: Iterable[dict[str, Any]], *, query: str, surface: str, status: str) -> tuple | None:
    """선택한 문서와 무관한 준비물: (보이는 문서, 그래프 대상, 인접 관계, 출처별 문서 수, id별 문서).

    문서가 없으면 None.
    """
    normalized = [_normalize_page(page) for page in pages or []]
    if not normalized:
        return None
    visible = _visible_pages(normalized, query=query, surface=surface, status=status)
    corpus = visible or normalized
    adjacency, ref_counter = _build_adjacency(corpus)
    pages_by_id = {str(page.get("id") or ""): page for page in corpus if str(page.get("id") or "")}
    return visible, corpus, dict(adjacency), ref_counter, pages_by_id


@st.cache_resource(ttl=600, max_entries=4, show_spinner=False)
def _cached_graph_corpus(_pages: Iterable[dict[str, Any]], fingerprint: tuple[int, str], *, query: str, surface: str, status: str):
    # 문서를 고를 때마다 선택만 바뀐다. 준비물까지 다시 만들면 서버에서 클릭마다 5초였고
    # (2026-12-11 py-spy) 그 대부분이 정규화와 인접 관계였다. 사본 없이 공유한다(읽기 전용).
    return _graph_corpus(_pages, query=query, surface=surface, status=status)


def build_wiki_graph_model(
    pages: Iterable[dict[str, Any]],
    *,
    selected_page_id: str = "",
    query: str = "",
    surface: str = "all",
    status: str = "all",
    depth: int = 2,
    max_nodes: int | None = None,
    layout: bool = True,
    fingerprint: tuple[int, str] | None = None,
) -> dict[str, Any]:
    """``layout=False`` 는 좌표 배치를 건너뛴다. 브라우저가 직접 배치하는 화면은 좌표를 읽지 않는다.

    ``fingerprint`` (``_corpus_fingerprint``) 를 주면 선택과 무관한 준비물을 그 키로 캐시해 다시 쓴다.
    """
    if fingerprint is None:
        prepared = _graph_corpus(pages, query=query, surface=surface, status=status)
    else:
        prepared = _cached_graph_corpus(pages, fingerprint, query=query, surface=surface, status=status)
    if prepared is None:
        return {
            "nodes": [],
            "edges": [],
            "groups": [],
            "selected": None,
            "selected_id": "",
            "visible": [],
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
    visible, corpus, adjacency, ref_counter, pages_by_id = prepared
    node_limit = len(corpus) if max_nodes is None or int(max_nodes) <= 0 else min(int(max_nodes), len(corpus))
    selected_id = str(selected_page_id or "").strip()
    if selected_id and selected_id not in pages_by_id:
        selected_id = ""
    seed_ids = _rank_seed_pages(corpus, adjacency, selected_id=selected_id)
    if not seed_ids and corpus:
        seed_ids = [str(corpus[0].get("id") or "")]
    node_ids, level_map = _expand_nodes(seed_ids, pages_by_id, adjacency, depth, max_nodes=node_limit)
    visited = set(node_ids)
    node_ids = _fill_by_degree(corpus, adjacency, visited, max_nodes=node_limit)
    nodes: list[dict[str, Any]] = []
    edges: dict[tuple[str, str], WikiGraphEdge] = {}
    for pid in node_ids:
        page = pages_by_id.get(pid)
        if not page:
            continue
        degree = len(adjacency.get(pid) or {})
        level = 0 if pid in seed_ids else level_map.get(pid, min(4, 1 + degree // 4))
        nodes.append(
            {
                "id": pid,
                "title": page.get("title") or pid,
                "surface": page.get("surface") or WIKI_SURFACE,
                "kind": page.get("kind") or "note",
                "status": page.get("status") or "draft",
                "verification_status": page.get("verification_status") or "unverified",
                "trust_warnings": tuple(page.get("trust_warnings") or ()),
                "lint_issue_count": int(page.get("lint_issue_count") or 0),
                "summary": page.get("summary") or "",
                "tags": tuple(page.get("tags") or ()),
                "source_refs": tuple(page.get("source_refs") or ()),
                "parent_page_id": str(page.get("parent_page_id") or ""),
                "group": page.get("surface") or WIKI_SURFACE,
                "surface_color": _surface_color(page.get("surface") or WIKI_SURFACE),
                "degree": degree,
                "level": level,
                "selected": pid == selected_id,
            }
        )
        nodes[-1]["color"] = trust_color_for_node(nodes[-1])
    node_id_set = {node["id"] for node in nodes}
    for node in nodes:
        for edge in adjacency.get(node["id"], {}).values():
            if edge.target not in node_id_set:
                continue
            a, b = sorted((edge.source, edge.target))
            if a == b:
                continue
            edges[(a, b)] = WikiGraphEdge(
                source=a,
                target=b,
                weight=edge.weight,
                tags=edge.tags,
                refs=edge.refs,
                explicit=edge.explicit,
            )
    ordered_edges = list(edges.values())
    focus_surface = surface if surface != "all" else ""
    positions = (
        _layout_nodes(nodes, ordered_edges, focus_surface=focus_surface, selected_id=selected_id) if layout else {}
    )
    from agent_console import wiki as core_wiki
    groups: list[dict[str, Any]] = []
    by_theme: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for node in nodes:
        theme = core_wiki._index_category(node)
        node["theme_color"] = THEME_COLORS.get(theme, "#94a3b8")
        by_theme[theme].append(node)
    for theme_name, theme_nodes in sorted(by_theme.items(), key=lambda x: -len(x[1])):
        coords = [positions.get(node["id"]) for node in theme_nodes if positions.get(node["id"]) is not None]
        centroid = (
            float(sum(pt[0] for pt in coords) / len(coords)) if coords else 0.0,
            float(sum(pt[1] for pt in coords) / len(coords)) if coords else 0.0,
        )
        color = THEME_COLORS.get(theme_name, "#94a3b8")
        # Short clean label for annotation
        short_label = theme_name.split(" (")[0]
        groups.append({
            "surface": theme_name,
            "label": short_label,
            "count": len(theme_nodes),
            "color": color,
            "centroid": centroid,
        })
    return {
        "nodes": nodes,
        "edges": ordered_edges,
        "positions": positions,
        "groups": groups,
        "selected": next((node for node in nodes if node["id"] == selected_id), None),
        "selected_id": selected_id,
        "visible": visible,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "ref_counter": ref_counter,
    }


def _wiki_label(kind: str, value: object) -> str:
    from dashboard.wiki_browser import (
        KIND_LABELS, STATUS_LABELS, SURFACE_LABELS, VERIFY_LABELS, option_label,
    )
    tables = {
        "surface": (SURFACE_LABELS, "wiki"),
        "kind": (KIND_LABELS, "note"),
        "status": (STATUS_LABELS, "draft"),
        "verify": (VERIFY_LABELS, "unverified"),
    }
    table, fallback = tables[kind]
    return option_label(table, str(value or fallback))


def _node_hover(node: dict[str, Any]) -> str:
    tags = " · ".join(list(node.get("tags") or [])[:5]) or "-"
    refs = len(node.get("source_refs") or [])
    summary = _clean(node.get("summary") or "", 180)
    return (
        f"<b>{_clean(node.get('title') or '', 80)}</b><br>"
        f"{_wiki_label('surface', node.get('surface'))} · {_wiki_label('kind', node.get('kind'))} · "
        f"{_wiki_label('status', node.get('status'))}<br>"
        f"확인 {_wiki_label('verify', node.get('verification_status'))} · "
        f"점검 {int(node.get('lint_issue_count') or 0)}<br>"
        f"연결 {int(node.get('degree') or 0)} · 출처 {refs}<br>"
        f"{summary}<br>"
        f"태그: {tags}"
    )


def _extract_selected_page_id(event: Any) -> str:
    if not event:
        return ""
    selection = None
    if isinstance(event, dict):
        selection = event.get("selection") or event.get("points") or event
    else:
        selection = getattr(event, "selection", None) or getattr(event, "points", None) or event
    points = []
    if isinstance(selection, dict):
        points = selection.get("points") or []
    elif isinstance(selection, Iterable):
        points = list(selection)
    for point in points:
        try:
            customdata = point.get("customdata") if isinstance(point, dict) else getattr(point, "customdata", None)
            if customdata:
                return str(customdata[0] if isinstance(customdata, (list, tuple)) else customdata)
        except Exception:
            continue
    return ""


_MAX_LABELED_NODES = 16


def _label_node_ids(nodes: list[dict[str, Any]], *, cap: int = _MAX_LABELED_NODES) -> set[str]:
    """조밀하게 연결된 큰 그래프에서 라벨이 다 겹쳐 읽을 수 없게 되는 걸 막는다.

    실측(2026-09-05): 위키 1740페이지·4947링크 그래프에서 'degree>=3' 기준을 쓰니
    거의 모든 노드가 상시 라벨을 달아 화면이 텍스트 뭉텅이가 됐다. 선택된 노드는
    항상 라벨을 붙이고, 나머지는 연결이 가장 많은(허브) 노드 상위 cap개만 붙인다 —
    작은 그래프에선 애초에 cap을 넘지 않아 기존 동작(전부 라벨)과 같다.
    """
    selected_ids = {node["id"] for node in nodes if node.get("selected")}
    candidates = sorted(
        (node for node in nodes if node["id"] not in selected_ids and node.get("degree", 0) >= 3),
        key=lambda node: node.get("degree", 0),
        reverse=True,
    )
    remaining = max(0, cap - len(selected_ids))
    return selected_ids | {node["id"] for node in candidates[:remaining]}


def _rest_node_opacity(degree: int) -> float:
    """라벨 없는(리프) 노드의 불투명도를 연결 수에 따라 점진적으로 준다.

    예전엔 라벨 없는 노드가 전부 고정 0.72라 1666개짜리 티커 덩어리가 평평한
    분홍 블록으로 뭉쳐 보였다(유빈님 2026-09-06: '더 예쁘게'). 연결이 적을수록
    옅게 가라앉히고 허브에 가까울수록 진해지게 해, 같은 덩어리 안에서도
    별자리 같은 밝기 차이(깊이감)가 생기게 한다.
    """
    return max(0.24, min(0.8, 0.24 + int(degree or 0) * 0.07))


def _declutter_labeled_positions(
    positions: dict[str, tuple[float, float]],
    label_ids: set[str],
    *,
    min_separation: float = 0.16,
    iterations: int = 40,
) -> dict[str, tuple[float, float]]:
    """라벨 붙는 허브 노드끼리 최소 간격을 확보하도록 서로 밀어낸다.

    실측(2026-09-06): 큰 그래프는 좌표 순서로 배치되는 격자 레이아웃을 쓰는데
    (_layout_large_nodes), 연결 밀도로 뽑힌 허브 노드가 우연히 인접 칸에 놓이면
    라벨끼리 겹친다. 라벨 없는 나머지 노드는 그대로 두고, 라벨이 붙는 소수
    (최대 16개)만 서로 반발시켜 텍스트 겹침을 줄인다 — 유빈님 확인 후 추가.
    """
    ids = [nid for nid in label_ids if nid in positions]
    if len(ids) < 2:
        return positions
    pts = np.array([positions[nid] for nid in ids], dtype=float)
    for _ in range(iterations):
        moved = False
        for i in range(len(ids)):
            for j in range(i + 1, len(ids)):
                diff = pts[i] - pts[j]
                dist = float(np.linalg.norm(diff))
                if dist < min_separation:
                    moved = True
                    if dist < 1e-6:
                        diff = np.array([0.01, 0.01 * (1 if i % 2 == 0 else -1)])
                        dist = float(np.linalg.norm(diff))
                    unit = diff / dist
                    push = (min_separation - dist) / 2.0
                    pts[i] += unit * push
                    pts[j] -= unit * push
        if not moved:
            break
    updated = dict(positions)
    for nid, pt in zip(ids, pts):
        updated[nid] = (float(pt[0]), float(pt[1]))
    return updated


def _build_figure(model: dict[str, Any]) -> go.Figure:
    nodes = model.get("nodes") or []
    positions = model.get("positions") or {}
    positions = _declutter_labeled_positions(positions, _label_node_ids(nodes))
    edges = model.get("edges") or []
    groups = model.get("groups") or []
    trace_type = go.Scattergl if len(nodes) >= 300 else go.Scatter
    fig = go.Figure()
    edge_paths: dict[str, tuple[list[float | None], list[float | None]]] = {
        "explicit": ([], []),
        "inferred": ([], []),
    }
    for edge in edges:
        left = positions.get(edge.source)
        right = positions.get(edge.target)
        if not left or not right:
            continue
        xs, ys = edge_paths["explicit" if edge.explicit else "inferred"]
        xs.extend([left[0], right[0], None])
        ys.extend([left[1], right[1], None])
    for relation, (xs, ys) in edge_paths.items():
        if not xs:
            continue
        fig.add_trace(
            trace_type(
                x=xs,
                y=ys,
                mode="lines",
                line={
                    "color": "rgba(34,211,238,0.48)" if relation == "explicit" else "rgba(148,163,184,0.18)",
                    "width": 1.6 if relation == "explicit" else 0.8,
                },
                hoverinfo="skip",
                showlegend=False,
            )
        )

    x_sel: list[float] = []
    y_sel: list[float] = []
    text_sel: list[str] = []
    custom_sel: list[list[str]] = []
    size_sel: list[float] = []
    color_sel: list[str] = []
    hover_sel: list[str] = []
    x_rest: list[float] = []
    y_rest: list[float] = []
    custom_rest: list[list[str]] = []
    size_rest: list[float] = []
    color_rest: list[str] = []
    hover_rest: list[str] = []
    opacity_rest: list[float] = []

    label_ids = _label_node_ids(nodes)
    for node in nodes:
        pos = positions.get(node["id"], (0.0, 0.0))
        size = 11 + min(12, node.get("degree", 0) * 1.8)
        if node.get("selected"):
            size += 8
        from agent_console import wiki as core_wiki
        theme_cat = core_wiki._index_category(node)
        fill_color = THEME_COLORS.get(theme_cat, "#38bdf8")
        hover = _node_hover(node)
        label = _clean(node.get("title") or "", 18)
        if node["id"] in label_ids:
            x_sel.append(pos[0])
            y_sel.append(pos[1])
            text_sel.append(label)
            custom_sel.append([node["id"]])
            size_sel.append(size)
            color_sel.append(fill_color)
            hover_sel.append(hover)
        else:
            x_rest.append(pos[0])
            y_rest.append(pos[1])
            custom_rest.append([node["id"]])
            size_rest.append(size)
            color_rest.append(fill_color)
            hover_rest.append(hover)
            opacity_rest.append(_rest_node_opacity(node.get("degree", 0)))

    if x_rest:
        fig.add_trace(
            trace_type(
                x=x_rest,
                y=y_rest,
                mode="markers",
                marker={
                    "size": size_rest,
                    "color": color_rest,
                    "line": {"width": 1.2, "color": "rgba(15,23,42,0.95)"},
                    # 연결이 적은 리프 노드는 옅게, 허브에 가까울수록 진하게 —
                    # 조밀한 덩어리에도 시각적 깊이(별자리 느낌)가 생기게 한다.
                    "opacity": opacity_rest,
                },
                customdata=custom_rest,
                hovertext=hover_rest,
                hovertemplate="%{hovertext}<extra></extra>",
                hoverinfo="text",
                showlegend=False,
            )
        )
    if x_sel:
        # 허브 노드 뒤에 크고 옅은 후광(halo) 레이어를 한 겹 깔아 은은하게 빛나는
        # 느낌을 준다 — 실제 노드보다 먼저 그려 밑에 깔리게 한다.
        fig.add_trace(
            trace_type(
                x=x_sel,
                y=y_sel,
                mode="markers",
                marker={
                    "size": [round(s * 2.4, 1) for s in size_sel],
                    "color": color_sel,
                    "opacity": 0.16,
                    "line": {"width": 0},
                },
                # 후광이 실제 노드와 정확히 같은 좌표에 겹치므로, 클릭이 후광
                # 쪽으로 잡혀도 같은 페이지로 풀리도록 customdata 를 동일하게 준다.
                customdata=custom_sel,
                hoverinfo="skip",
                showlegend=False,
            )
        )
        fig.add_trace(
            trace_type(
                x=x_sel,
                y=y_sel,
                mode="markers+text",
                text=text_sel,
                textposition="top center",
                textfont={"size": 12, "color": "#f1f5f9", "family": "Pretendard, -apple-system, sans-serif"},
                marker={
                    "size": size_sel,
                    "color": color_sel,
                    "line": {"width": 2.5, "color": "rgba(255,255,255,0.92)"},
                    "opacity": 0.98,
                },
                customdata=custom_sel,
                hovertext=hover_sel,
                hovertemplate="%{hovertext}<extra></extra>",
                hoverinfo="text",
                showlegend=False,
            )
        )

    annotations = []
    for group in groups:
        centroid = group.get("centroid") or (0.0, 0.0)
        count = int(group.get("count") or 0)
        if count <= 0:
            continue
        annotations.append(
            dict(
                x=float(centroid[0]),
                y=float(centroid[1]),
                text=f"<b>{group.get('label', group.get('surface', '기타'))}</b><br>{count}개",
                showarrow=False,
                font={"size": 12, "color": "rgba(241,245,249,0.96)", "family": "Pretendard, -apple-system, sans-serif"},
                bgcolor="rgba(15,23,42,0.62)",
                bordercolor=group.get("color") or "rgba(148,163,184,0.4)",
                borderwidth=1.4,
                borderpad=6,
            )
        )

    fig.update_layout(
        height=720,
        margin={"l": 8, "r": 8, "t": 10, "b": 10},
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        xaxis={"visible": False},
        yaxis={"visible": False, "scaleanchor": "x", "scaleratio": 1},
        dragmode="pan",
        hovermode="closest",
        annotations=annotations,
        showlegend=False,
    )
    return fig


def _status_color(status: object) -> str:
    return STATUS_COLORS.get(str(status or "draft").lower(), STATUS_COLORS["draft"])


def _corpus_fingerprint(pages: list[dict[str, Any]]) -> tuple[int, str]:
    """전체 위키 페이지 리스트를 값으로 통째로 해싱하는 대신 개수·최신 갱신
    시각만으로 가벼운 캐시 키를 만든다.

    실측(2026-09-06): 1810개 노드짜리 그래프가 편집 토글처럼 그래프와 무관한
    상호작용(매 rerun)마다 인접행렬·레이아웃을 처음부터 다시 계산해 수 초씩
    걸렸다. st.cache_data 기본 해셔에 페이지 리스트 전체를 그대로 넘기면 그
    해싱 자체도(각 페이지 본문 포함) 가볍지 않으므로, 개수+최신
    updated_at(생성/수정/병합/아카이브 시 항상 갱신됨)만으로 변경 여부를 판단한다.
    """
    latest = ""
    for page in pages:
        updated = str(page.get("updated_at") or page.get("created_at") or "")
        if updated > latest:
            latest = updated
    return (len(pages), latest)


@st.cache_resource(ttl=600, max_entries=4, show_spinner=False)
def _cached_graph_model(
    _pages: list[dict[str, Any]],
    fingerprint: tuple[int, str],
    *,
    selected_page_id: str,
    query: str,
    surface: str,
    status: str,
    depth: int,
    max_nodes: int | None,
    layout: bool = True,
) -> dict[str, Any]:
    # fingerprint 는 캐시 키에만 쓰인다 — _pages(밑줄 접두) 는 해싱하지 않고 캐시 미스일 때만
    # 실제로 읽는다. 모델은 사본 없이 공유한다(읽기 전용): st.cache_data 로 매번 복원하면
    # 3천여 노드·3만 연결에서 서버 기준 rerun 마다 1.4초였다.
    return build_wiki_graph_model(
        _pages,
        selected_page_id=selected_page_id,
        query=query,
        surface=surface,
        status=status,
        depth=depth,
        max_nodes=max_nodes,
        layout=layout,
        fingerprint=fingerprint,
    )


@st.cache_resource(ttl=600, max_entries=4, show_spinner=False)
def _cached_network_html(
    _model: dict[str, Any], fingerprint: tuple[int, str], *, query: str, surface: str, status: str, depth: int
) -> str:
    """선택 없는 전체 그래프 문서. 키는 그 모델을 정하는 값들이고 ``_model`` 은 캐시 미스일 때만 읽는다."""
    return build_obsidian_network_html(_model)


def build_obsidian_network_html(model: dict[str, Any], selected_id: str = "") -> str:
    import json
    nodes = model.get("nodes") or []
    edges = model.get("edges") or []
    # 노드·연결마다 같은 글꼴·색 설정과 툴팁 틀을 되풀이해 실으면 3,512 노드·30,794 연결에서 문서 하나가
    # 9.56MB 였고 문서를 고를 때마다 통째로 다시 보냈다(2026-12-11 실측). 값만 싣고 브라우저에서 편다.
    index = {n["id"]: position for position, n in enumerate(nodes)}
    # _wiki_label 은 호출마다 import 문을 다시 거친다. 값 종류는 몇 개뿐이라 한 번씩만 부른다
    # (3,532 노드에서 서버 py-spy 1.65초, 2026-12-11).
    labels: dict[tuple[str, str], str] = {}

    def label_for(kind: str, value: object) -> str:
        key = (kind, str(value or ""))
        if key not in labels:
            labels[key] = _wiki_label(kind, value)
        return labels[key]

    compact_nodes = []
    for n in nodes:
        title = str(n.get("title"))
        label = n.get("title", n["id"])[:24]
        node = {
            "id": n["id"],
            "t": title,
            "s": label_for("surface", n.get("surface")),
            "st": label_for("status", n.get("status")),
            "d": int(n.get("degree", 0)),
            "c": n.get("theme_color") or n.get("surface_color") or "#38bdf8",
        }
        if label != title:
            node["l"] = label
        compact_nodes.append(node)
    compact_edges = [
        [index.get(e.source, e.source), index.get(e.target, e.target), 1 if e.explicit else 0]
        for e in edges
    ]

    def script_json(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")

    return f'''<!DOCTYPE html>
<html>
<head>
  <meta charset="utf-8">
  <script type="text/javascript" src="https://unpkg.com/vis-network/standalone/umd/vis-network.min.js"></script>
  <style type="text/css">
    html, body {{
      margin: 0; padding: 0; width: 100%; height: 100%; overflow: hidden;
      background-color: #191f28;
    }}
    #network {{
      width: 100%; height: 100%; background: transparent;
    }}
    .hint {{
      position: absolute; bottom: 12px; left: 16px; padding: 4px 8px; border-radius: 8px;
      font: 12px/1.5 Pretendard, sans-serif; pointer-events: none; z-index: 10;
    }}
  </style>
</head>
<body>
<div class="hint">노드 선택으로 문서 읽기 · 드래그로 이동 · 휠로 확대</div>
<div id="network"></div>
<script type="text/javascript">
  const INITIAL_SELECTED = {script_json(selected_id)};
  // 선택은 바깥 화면의 표식에서 읽는다. 문서 자체가 선택과 무관해야 선택이 바뀌어도 그래프를 다시 배치하지 않는다.
  function selectedInPage() {{
    try {{
      const marker = window.parent.document.querySelector("[data-wiki-mesh-selected]");
      if (marker) return marker.getAttribute("data-wiki-mesh-selected") || "";
    }} catch (e) {{}}
    return INITIAL_SELECTED;
  }}
  let shown = selectedInPage();
  const NODES = {script_json(compact_nodes)};
  const dense = NODES.length > {_FORCE_LAYOUT_MAX_NODES};
  const selectionStyle = (n, selected) => ({{
    color: {{
      background: n.c,
      border: selected ? "#ffffff" : "rgba(255,255,255,0.45)",
      highlight: {{background: "#f59e0b", border: "#ffffff"}}
    }},
    size: (dense ? 5 + Math.min(11, n.d * .35) : 14 + Math.min(22, n.d * 1.6)) + (selected ? 10 : 0),
    borderWidth: selected ? 3.0 : 1.4
  }});
  const EDGES = {script_json(compact_edges)};
  const endpoint = (ref) => (typeof ref === "number" ? NODES[ref].id : ref);
  // Divide the overview into theme areas proportional to document counts.
  // A stable order keeps the same node in place when the reader changes.
  function placeThemes(groups, x, y, w, h) {{
    if (groups.length === 1) {{
      const cluster = groups[0];
      cluster.sort((a,b) => b.d - a.d || a.id.localeCompare(b.id));
      cluster.forEach((item,i) => {{
        const radius = .46 * Math.sqrt(i / cluster.length);
        const angle = i * Math.PI * (3 - Math.sqrt(5));
        item.x = x + w * (.5 + radius * Math.cos(angle));
        item.y = y + h * (.5 + radius * Math.sin(angle));
      }});
      return;
    }}
    const total = groups.reduce((sum,g) => sum + g.length, 0);
    let cut = 1, count = groups[0].length;
    while (cut < groups.length - 1 && count + groups[cut].length/2 < total/2) {{
      count += groups[cut++].length;
    }}
    const split = count/total;
    const dx = w >= h ? w * split : 0, dy = w < h ? h * split : 0;
    placeThemes(groups.slice(0,cut), x, y, dx || w, dy || h);
    placeThemes(groups.slice(cut), x+dx, y+dy, w-dx, h-dy);
  }}
  if (dense) {{
    const themes = new Map();
    for (const n of NODES) {{
      if (!themes.has(n.c)) themes.set(n.c, []);
      themes.get(n.c).push(n);
    }}
    const width = Math.sqrt(NODES.length) * 84;
    placeThemes([...themes.values()].sort((a,b) => b.length-a.length), 0, 0, width, width*.56);
  }}
  const nodes = new vis.DataSet(NODES.map((n) => Object.assign({{
    id: n.id, x:n.x, y:n.y,
    label: n.l === undefined ? n.t : n.l,
    title: [n.t, n.s, n.st, '연결 ' + n.d + '개'].join(' · ').replaceAll('&', '&amp;').replaceAll('<', '&lt;'),
    font: {{
      color: "#f8fafc", size: 12, face: "Pretendard, -apple-system, sans-serif",
      strokeWidth: 2, strokeColor: "#191f28"
    }}
  }}, selectionStyle(n, n.id === shown))));
  const edges = new vis.DataSet(EDGES.map((e) => ({{
    from: endpoint(e[0]),
    to: endpoint(e[1]),
    color: {{color: e[2] ? "rgba(56,189,248,.36)" : (dense ? "rgba(148,163,184,.04)" : "rgba(148,163,184,.2)"), highlight: "#3182f6"}},
    width: e[2] ? 1.8 : 0.8
  }})));
  const container = document.getElementById('network');
  function pageChrome() {{
    let bg = "#191f28", fg = "#f9fafb";
    try {{
      const app = window.parent.document.querySelector(".stApp");
      if (app) {{
        const cs = window.parent.getComputedStyle(app);
        if (cs.backgroundColor && cs.backgroundColor !== "rgba(0, 0, 0, 0)") bg = cs.backgroundColor;
        if (cs.color) fg = cs.color;
      }}
      const fe = window.frameElement;
      if (fe) {{
        fe.style.setProperty("border", "0", "important");
        fe.style.setProperty("background", "transparent", "important");
        fe.style.setProperty("box-shadow", "none", "important");
        const host = fe.closest('[data-testid="stCustomComponentV1"]') || fe.parentElement;
        if (host) {{
          host.style.setProperty("background", "transparent", "important");
          host.style.setProperty("border", "0", "important");
          host.style.setProperty("box-shadow", "none", "important");
        }}
      }}
    }} catch (e) {{}}
    document.documentElement.style.background = bg;
    document.body.style.background = bg;
    return {{bg: bg, fg: fg}};
  }}
  const chrome = pageChrome();
  Object.assign(document.querySelector('.hint').style, {{background:chrome.bg, color:chrome.fg}});
  nodes.update(nodes.get().map((n) => ({{
    id: n.id,
    font: Object.assign({{}}, n.font, {{color: chrome.fg, strokeColor: chrome.bg}})
  }})));
  // At overview scale, tens of thousands of overlapping edges hide the nodes.
  let focus = shown, allLinks = !dense;
  const visibleEdges = dense ? new vis.DataView(edges, {{
    filter: edge => allLinks || edge.from === focus || edge.to === focus
  }}) : edges;
  const data = {{ nodes: nodes, edges: visibleEdges }};
  const options = {{
    nodes: {{
      shape: 'dot',
      scaling: {{ min: 10, max: 38 }}
    }},
    edges: {{
      smooth: dense ? false : {{ type: 'continuous', roundness: 0.18 }}
    }},
    physics: {{
      solver: 'forceAtlas2Based',
      forceAtlas2Based: {{
        gravitationalConstant: -75,
        centralGravity: 0.0025,
        springLength: 120,
        springConstant: 0.038,
        damping: 0.90,
        avoidOverlap: 0.65
      }},
      enabled: !dense,
      stabilization: {{ iterations: 160, updateInterval: 50, fit: true }}
    }},
    interaction: {{
      hover: true,
      dragNodes: true,
      zoomView: true,
      dragView: true,
      tooltipDelay: 100
    }}
  }};
  container.style.visibility = "hidden";
  const network = new vis.Network(container, data, options);
  const read = detail => parent.dispatchEvent(new CustomEvent('wiki:read', {{detail}}));
  function updateLinks(id) {{
    if (!dense) return;
    const expanded = network.getScale() >= .5;
    if (expanded === allLinks && (expanded || id === focus)) return;
    allLinks = expanded;
    focus = id;
    visibleEdges.refresh();
  }}
  network.on('zoom', () => updateLinks(network.getSelectedNodes()[0] || shown));
  network.on('click', params => {{
    updateLinks(params.nodes[0] || shown);
    if (params.nodes.length) read('page:' + params.nodes[0]);
  }});
  document.addEventListener('keydown', e => {{ if (e.key === 'Escape') read('close'); }});
  // At the overview scale vis hides all labels. Keep just the active one readable.
  network.on('afterDrawing', ctx => {{
    const id = network.getSelectedNodes()[0] || shown;
    if (!id || !nodes.get(id) || network.getScale() >= .7) return;
    const point = network.getPosition(id);
    const position = network.canvasToDOM(point);
    const label = nodes.get(id).label;
    const scale = network.getScale();
    ctx.save();
    ctx.translate(point.x, point.y);
    ctx.scale(1/scale,1/scale);
    ctx.font = '500 13px Pretendard, sans-serif';
    const width = ctx.measureText(label).width + 16;
    const x = Math.max(4-position.x, Math.min(-width/2, container.clientWidth-position.x-width-4));
    const y = position.y > 56 ? -44 : 16;
    ctx.fillStyle = chrome.fg;
    ctx.beginPath(); ctx.arc(0,0,6,0,Math.PI*2); ctx.fill();
    ctx.fillStyle = '#3182f6';
    ctx.beginPath(); ctx.arc(0,0,4,0,Math.PI*2); ctx.fill();
    ctx.fillStyle = chrome.bg;
    ctx.beginPath(); ctx.roundRect(x,y,width,28,8); ctx.fill();
    ctx.strokeStyle = '#3182f6'; ctx.lineWidth = 1; ctx.stroke();
    ctx.fillStyle = chrome.fg; ctx.fillText(label,x+8,y+19);
    ctx.restore();
  }});
  const PAD = 36;
  function clampNode(id) {{
    const pos = network.getPositions([id])[id];
    if (!pos) return;
    const dom = network.canvasToDOM(pos);
    const w = container.clientWidth, h = container.clientHeight;
    const x = Math.min(w - PAD, Math.max(PAD, dom.x));
    const y = Math.min(h - PAD, Math.max(PAD, dom.y));
    if (Math.abs(x - dom.x) > 0.5 || Math.abs(y - dom.y) > 0.5) {{
      const back = network.DOMtoCanvas({{x: x, y: y}});
      nodes.update({{id: id, x: back.x, y: back.y}});
    }}
  }}
  let settled = false;
  function settleInside() {{
    if (settled) return;
    settled = true;
    network.fit({{animation: false}});
    network.setOptions({{physics: {{enabled: false}}}});
    if (!dense) Object.keys(network.getPositions()).forEach(clampNode);
    container.style.visibility = "visible";
  }}
  if (dense) {{
    document.querySelector('.hint').textContent = '선택한 문서의 연결만 표시 · 확대하면 모든 연결 표시';
    settleInside();
  }} else {{
    network.once("stabilizationIterationsDone", settleInside);
    setTimeout(settleInside, 2200);
  }}
  network.on("dragEnd", (params) => {{
    (params.nodes || []).forEach(clampNode);
  }});
  const fitToken = () => parent.document.querySelector('[data-wiki-fit]')?.dataset.wikiFit;
  let lastFit = fitToken();
  function syncSelection() {{
    if (fitToken() !== lastFit) {{
      lastFit = fitToken();
      network.fit({{animation:false}});
      updateLinks(network.getSelectedNodes()[0] || shown);
    }}
    const next = selectedInPage();
    if (next === shown) return;
    network.unselectAll();
    const restyle = NODES.filter((n) => n.id === shown || n.id === next);
    shown = next;
    nodes.update(restyle.map((n) => Object.assign({{id: n.id}}, selectionStyle(n, n.id === shown))));
    updateLinks(shown);
  }}
  // Streamlit은 속성만 바꾸거나 마크다운 요소를 통째로 교체할 수 있다.
  if (window.parent !== window) {{
    const observer = new MutationObserver(syncSelection);
    observer.observe(window.parent.document.body, {{
      subtree: true, childList: true, attributeFilter: ["data-wiki-mesh-selected", "data-wiki-fit"]
    }});
    window.addEventListener("pagehide", () => observer.disconnect(), {{once: true}});
    syncSelection();
  }}
</script>
</body>
</html>'''


def mesh_stats_caption(node_count: int, link_count: int, group_count: int, surface: str, status: str) -> str:
    """그래프 상태줄. 필터 키는 화면 문구로 바꾸되 저장값은 건드리지 않는다."""
    return (
        f"노드 {int(node_count)} · 연결 {int(link_count)} · 묶음 {int(group_count)} · "
        f"화면 {_surface_label(surface)} · 상태 {_wiki_label('status', status)}"
    )


def _warm_network(pages: list[dict], fingerprint: tuple[int, str]) -> None:
    """새 스냅샷을 공개하기 전에 기본 드래그 화면의 두 읽기 전용 캐시를 채운다."""
    options = dict(query="", surface="all", status="active", depth=2)
    model = _cached_graph_model(
        pages, fingerprint, selected_page_id="", **options, max_nodes=None, layout=False,
    )
    _cached_network_html(model, fingerprint, **options)


def _select_plotly_node(key: str) -> None:
    chosen = _extract_selected_page_id(st.session_state.get(key))
    if chosen:
        st.session_state["agent_wiki_selected_page_id"] = chosen
        st.session_state["wiki_editor_mode"] = "read"
        st.session_state["_wiki_reading"] = ("page", chosen)


def render_wiki_mesh(
    pages: Iterable[dict[str, Any]],
    *,
    selected_page_id: str = "",
    query: str = "",
    surface: str = "all",
    status: str = "all",
    depth: int = 2,
    max_nodes: int | None = None,
    key: str = "agent_wiki_mesh",
    fingerprint: tuple[int, str] | None = None,
) -> str:
    import streamlit as st

    toggle_key = f"{key}_drag_drop_toggle"
    with st.container(key="wiki_graph_tools", horizontal=True, vertical_alignment="center", gap="medium"):
        st.markdown("##### 문서 그래프", width="content")
        graph_depth = st.selectbox("깊이", [1, 2, 3, 4], index=max(0, min(3, int(depth or 2) - 1)), key=f"{key}_depth",
                                   format_func=lambda n: f"깊이 {n}", label_visibility="collapsed", width=112)
        interactive_mode = st.toggle("노드 이동", value=True, key=toggle_key)
        if interactive_mode and st.button("화면 맞춤", icon=":material/fit_screen:", key=f"{key}_fit"):
            st.session_state[f"{key}_fit_token"] = st.session_state.get(f"{key}_fit_token", 0) + 1

    # 드래그 화면은 vis-network 가 브라우저에서 노드를 배치한다. 좌표는 Plotly 화면만 쓴다.
    # 노드를 전부 싣는 드래그 화면은 선택 없는 모델 하나를 쓰고 선택 표시는 브라우저가 위 표식을 읽어 바꾼다.
    # 선택마다 문서가 달라지면 iframe 이 새로 만들어져 3,512 노드 재배치로 브라우저가 5.4초 멈췄다(2026-12-11 실측).
    pages_list = pages if isinstance(pages, list) else list(pages)
    if fingerprint is None:
        fingerprint = _corpus_fingerprint(pages_list)
    selection_free = interactive_mode and (max_nodes is None or int(max_nodes) <= 0)
    model = _cached_graph_model(
        pages_list,
        fingerprint,
        selected_page_id="" if selection_free else selected_page_id,
        query=query,
        surface=surface,
        status=status,
        depth=graph_depth,
        max_nodes=max_nodes,
        layout=not interactive_mode,
    )
    nodes = model.get("nodes") or []
    if not nodes:
        st.info("조건에 맞는 관계 그래프가 없습니다.")
        return ""

    groups = model.get("groups") or []
    legend = "".join(
        f'<span><i style="background:{group["color"]}"></i>{escape(group["label"])} {group["count"]:,}</span>'
        for group in groups[:6]
    )
    summary = mesh_stats_caption(len(nodes), len(model.get("edges") or []), len(groups), surface, status)
    st.markdown(
        f'<div class="wk-tally" data-wiki-mesh-selected="{escape(str(selected_page_id), quote=True)}" '
        f'data-wiki-fit="{st.session_state.get(f"{key}_fit_token", 0)}" title="{escape(summary)}">'
        f'<b>문서 {len(nodes):,} · 연결 {len(model.get("edges") or []):,}</b>{legend}</div>',
        unsafe_allow_html=True,
    )
    if interactive_mode:
        import streamlit.components.v1 as components

        if selection_free:
            html_content = _cached_network_html(
                model, fingerprint, query=query, surface=surface, status=status, depth=graph_depth
            )
        else:
            html_content = build_obsidian_network_html(model, selected_id=selected_page_id)
        components.html(html_content, height=480, scrolling=False)
        return selected_page_id or (model.get("selected_id") or "")

    fig = _build_figure({**model, "selected_id": selected_page_id})
    st.plotly_chart(
        fig,
        key=key,
        on_select=lambda: _select_plotly_node(key),
        selection_mode="points",
        width="stretch",
        config={"displayModeBar": True, "scrollZoom": True},
    )
    return selected_page_id or model.get("selected_id") or ""
