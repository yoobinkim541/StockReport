from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from concurrent.futures import Future, ThreadPoolExecutor
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import logging
import pickle
import re
from threading import Lock
from time import monotonic
from typing import Any

import streamlit as st

from agent_console import wiki as core_wiki
from agent_console.shared_memory import normalize_artifact_refs
from dashboard import ui_actions, wiki_article

WIKI_SURFACE = "wiki"
VALID_STATUSES = ("draft", "reviewed", "stable", "archived")
WIKI_BODY_LIMIT = 12000
SURFACE_LABELS = {
    "all": "전체",
    "market": "시장",
    "portfolio": "포트폴리오",
    "ticker": "종목",
    "paper": "모의투자",
    "lab": "전략랩",
    "wiki": "위키",
}
KIND_LABELS = {
    "all": "전체",
    "note": "메모",
    "playbook": "실행 지침",
    "decision": "결정",
    "risk": "리스크",
    "concept": "개념",
    "source_digest": "출처 요약",
    "insight": "인사이트",
    "overview": "분류",
}
STATUS_LABELS = {
    "all": "전체",
    "draft": "초안",
    "reviewed": "검토됨",
    "stable": "확정",
    "archived": "보관",
}
VERIFY_LABELS = {
    "source-backed": "출처 확인",
    "unverified": "미확인",
    "conversation": "대화",
}
# surface / kind 선택 목록의 단일 진실원. 첫 항목 "all" 은 필터 전용이라
# 편집 UI 는 [1:] 를 쓴다. dashboard/pages/ai_wiki.py 가 여기서 가져간다.
SURFACE_OPTIONS = ["all", "market", "portfolio", "ticker", "paper", "lab", "wiki"]
KIND_OPTIONS = ["all", "note", "playbook", "decision", "risk", "concept", "source_digest", "insight"]
DOCUMENT_BROWSER_PAGE_SIZE = 18


@dataclass(frozen=True)
class WikiPage:
    id: str
    title: str
    summary: str = ""
    body: str = ""
    tags: tuple[str, ...] = field(default_factory=tuple)
    status: str = "draft"
    surface: str = WIKI_SURFACE
    kind: str = "note"
    confidence: float = 0.5
    created_at: str = ""
    updated_at: str = ""
    source_refs: tuple[str, ...] = field(default_factory=tuple)
    source: dict[str, Any] = field(default_factory=dict)
    evidence_ids: tuple[str, ...] = field(default_factory=tuple)
    conflicting_evidence_ids: tuple[str, ...] = field(default_factory=tuple)
    merge_history: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    merged_into: str = ""
    merge_event_id: str = ""
    source_knowledge: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        source_refs = normalize_artifact_refs(self.source_refs)
        return {
            "id": self.id,
            "title": self.title,
            "summary": self.summary,
            "body": self.body,
            "tags": list(self.tags),
            "status": self.status,
            "surface": self.surface,
            "kind": self.kind,
            "confidence": self.confidence,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "source_refs": source_refs,
            "source": dict(self.source),
            "verification_status": "source-backed" if _has_non_conversation_source_refs(source_refs) else "unverified",
            "evidence_ids": list(self.evidence_ids),
            "conflicting_evidence_ids": list(self.conflicting_evidence_ids),
            "merge_history": [dict(item) for item in self.merge_history],
            "merged_into": self.merged_into,
            "merge_event_id": self.merge_event_id,
            "source_knowledge": _public_source_knowledge(self.source_knowledge),
        }


def _clean(value: object, limit: int = 2200) -> str:
    text = str(value or "").replace("\x00", " ").strip()
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def _slugify(text: str) -> str:
    slug = re.sub(r"[^0-9a-zA-Z가-힣]+", "-", _clean(text, 120).lower())
    slug = re.sub(r"-+", "-", slug).strip("-")
    return slug or "wiki"


def _dedupe_texts(values: Iterable[object], *, limit: int = 12, item_limit: int = 80) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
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
    text = _clean(text, 800).lower()
    return {
        token
        for token in re.findall(r"[0-9a-zA-Z가-힣_.$+-]{2,}", text)
        if token not in {"그리고", "그러면", "어떻게", "지금", "the", "and", "for", "with", "about"}
    }


_QUERY_ALIASES = {
    "손실": {"손실", "손실한도", "리스크", "risk", "leverage", "레버리지"},
    "손실한도": {"손실", "손실한도", "리스크", "risk", "leverage", "레버리지"},
    "리스크": {"손실", "손실한도", "리스크", "risk", "위험"},
    "레버리지": {"레버리지", "leverage", "tqqq", "손실한도", "risk"},
}


def _expanded_query_tokens(text: str) -> set[str]:
    out: set[str] = set()
    for token in _tokens(text):
        out.update(_QUERY_ALIASES.get(token, {token}))
    return out


def _has_non_conversation_source_refs(refs: Iterable[object]) -> bool:
    return core_wiki.has_non_conversation_source_refs(refs)


def option_label(table: dict[str, str], value: str) -> str:
    key = str(value or "").strip().lower()
    return table.get(key, value or "기타")



def display_source_ref(value: object) -> str:
    """사용자에게 보이는 원문 단서. URL은 유지하고 저장 키는 가린다."""
    text = str(value or "").strip()
    if not text:
        return "출처"
    lowered = text.lower()
    if lowered.startswith(("http://", "https://")):
        return text
    if lowered.startswith("conversation:"):
        return "대화"
    if lowered.startswith("wiki:"):
        return "위키"
    if lowered.startswith(("/", "./")) or "\\" in text:
        return "파일"
    key = lowered.split(":", 1)[-1].split(":", 1)[0] if lowered.startswith("source:") else lowered.split(":", 1)[0]
    from dashboard import views
    label = views.NEWS_SOURCE_LABEL.get(key)
    if label:
        return label
    if any("\uac00" <= ch <= "\ud7a3" for ch in text):
        return text
    return "출처"


_MERGE_ACTION = {"merge": "병합", "delete": "삭제", "split": "분할"}


def merge_action_label(value: object) -> str:
    key = str(value or "merge").strip().lower()
    mapped = _MERGE_ACTION.get(key)
    if mapped:
        return mapped
    text = str(value or "").strip()
    if not text or text.isascii():
        return "병합"
    return text


def page_display_name(page_id: object, *, lookup=None) -> str:
    """저장된 페이지 id 대신 제목을 보여 준다. 없으면 다른 문서."""
    text = str(page_id or "").strip()
    if not text:
        return "다른 문서"
    if any("\uac00" <= ch <= "\ud7a3" for ch in text):
        return text
    finder = core_wiki.get_page if lookup is None else lookup
    try:
        page = finder(text)
    except Exception:
        page = None
    title = str((page or {}).get("title") or "").strip() if isinstance(page, dict) else ""
    return title or "다른 문서"


def merge_event_caption(event: dict | None, *, lookup=None) -> str:
    event = event or {}
    when = str(event.get("occurred_at") or "").strip()
    action = merge_action_label(event.get("action"))
    titles = [str(item).strip() for item in (event.get("source_titles") or []) if str(item).strip()]
    if not titles:
        titles = [
            page_display_name(item, lookup=lookup)
            for item in (event.get("source_ids") or [])
            if str(item).strip()
        ]
    detail = " · ".join(part for part in (when, action) if part)
    if titles:
        detail += f" · 원본: {', '.join(titles)}"
    return detail or "병합"


def _surface_label(surface: str) -> str:
    return option_label(SURFACE_LABELS, surface)


def _group_visible_pages(pages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for page in pages:
        surface = str(page.get("surface") or "wiki").lower()
        groups.setdefault(surface, []).append(page)
    ordered_surfaces = [surface for surface in ["market", "portfolio", "ticker", "paper", "lab", "wiki"] if surface in groups]
    ordered_surfaces.extend(sorted(surface for surface in groups if surface not in ordered_surfaces))
    return [
        {
            "surface": surface,
            "label": _surface_label(surface),
            "count": len(groups[surface]),
            "pages": groups[surface],
        }
        for surface in ordered_surfaces
    ]


def paginate_browser_items(
    items: Iterable[Any],
    *,
    page: int = 1,
    page_size: int = DOCUMENT_BROWSER_PAGE_SIZE,
) -> dict[str, Any]:
    """문서 목록을 페이지 단위로 슬라이스한다(범위 밖 page 번호는 [1, total_pages]로 클램프)."""
    seq = list(items or [])
    try:
        size = max(1, int(page_size))
    except (TypeError, ValueError, OverflowError):
        size = DOCUMENT_BROWSER_PAGE_SIZE
    total_items = len(seq)
    total_pages = max(1, (total_items + size - 1) // size)
    try:
        cur_page = int(page)
    except (TypeError, ValueError, OverflowError):
        cur_page = 1
    cur_page = max(1, min(total_pages, cur_page))
    start = (cur_page - 1) * size
    end = min(total_items, start + size)
    return {
        "items": seq[start:end],
        "page": cur_page,
        "page_size": size,
        "total_items": total_items,
        "total_pages": total_pages,
        "start": start,
        "end": end,
    }


def limit_browser_groups(groups: Iterable[dict[str, Any]], *, limit: int = DOCUMENT_BROWSER_PAGE_SIZE) -> list[dict[str, Any]]:
    """문서 브라우저 카드 수만 제한하고 전체 페이지/그래프 모델은 보존한다."""
    remaining = max(0, int(limit or 0))
    limited: list[dict[str, Any]] = []
    for group in groups or []:
        if remaining <= 0:
            break
        pages = list(group.get("pages") or [])
        visible = pages[:remaining]
        if not visible:
            continue
        limited.append({**group, "pages": visible})
        remaining -= len(visible)
    return limited


_MARKDOWN_EMPHASIS_RE = re.compile(r"([*_`])")


def safe_markdown_bold(text: str) -> str:
    """임의 텍스트를 안전하게 마크다운 굵게(**...**)로 감싼다.

    실측(2026-09-06): 대화 승격 제목이 원본 답변의 **강조** 구문을 그대로 물고
    들어온 경우가 있었다 — 카드가 제목을 다시 `**{title}**`로 감싸면 중첩
    마크다운이 깨져 별표가 글자 그대로 노출됐다. 감싸기 전에 강조 특수문자를
    이스케이프해 항상 온전한 굵은 글씨 하나로 렌더링되게 한다.
    """
    escaped = _MARKDOWN_EMPHASIS_RE.sub(r"\\\1", str(text or ""))
    return f"**{escaped}**"


def _tree_item_label(page: dict[str, Any]) -> str:
    status_dot = {"draft": "○", "reviewed": "◐", "stable": "●", "archived": "▢"}.get(
        str(page.get("status") or "draft"), "○"
    )
    return f"{status_dot} {_clean(page.get('title') or '위키', 60)}"


def _edit_page(page: dict) -> None:
    st.session_state.pop("_wiki_reading", None)
    # 편집 동안 다른 세션이 목록을 갱신해도 저장·삭제 대상이 다른 문서로 바뀌면 안 된다.
    st.session_state["_wiki_edit_page"] = page
    st.session_state["wiki_editor_mode"] = "edit"


def _open_page(page_id: str) -> None:
    st.session_state.pop("_wiki_reading", None)
    st.session_state["agent_wiki_selected_page_id"] = page_id
    st.session_state["wiki_editor_mode"] = "read"


def _render_tree_item(page: dict[str, Any], *, selected_page_id: str = "") -> None:
    """Obsidian 탐색기처럼 제목을 누르면 바로 열리는 한 줄짜리 트리 항목.

    유빈님 요청(2026-09-06): 위키 문서 보는 UI를 Obsidian 같은 노트 앱 스타일로
    (좌측 파일 트리 + 가운데 문서 + 우측 백링크). 기존 카드형(제목·캡션·태그·
    불러오기/삭제 버튼)은 한 문서당 세로 공간을 많이 써 트리처럼 훑어보기
    어려웠다 — 한 줄 버튼으로 압축하고, 삭제는 문서를 연 뒤 편집 모드에서
    하도록 옮긴다(우발적 삭제 방지 겸 실제 파일 탐색기 동작에 더 가까움).
    """
    import streamlit as st

    page_id = str(page.get("id") or "")
    is_selected = page_id != "" and page_id == selected_page_id
    st.button(
        _tree_item_label(page),
        key=f"wiki_tree_{page_id}",
        width="stretch",
        type="primary" if is_selected else "secondary",
        on_click=_open_page,
        args=(page_id,),
    )


def _verification_status(page: dict[str, Any]) -> str:
    return "source-backed" if _has_non_conversation_source_refs(page.get("source_refs") or []) else "unverified"


_SOURCE_KNOWLEDGE_FIELDS = ("claims", "limitations", "relations", "integrations")


def _public_source_knowledge(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    return {key: deepcopy(value[key]) for key in _SOURCE_KNOWLEDGE_FIELDS if key in value}


def _trust_warnings(page: dict[str, Any]) -> list[str]:
    warnings = _dedupe_texts(page.get("trust_warnings") or [], limit=6, item_limit=180)
    if warnings:
        return warnings
    if _verification_status(page) == "unverified":
        return ["원문 출처 없음: 대화 기반 초안으로만 참고합니다."]
    return []


def promotion_guardrail(status: str, source_refs: Iterable[object]) -> dict[str, Any]:
    status = _clean(status or "draft", 40).lower() or "draft"
    if status in {"reviewed", "stable"} and not _has_non_conversation_source_refs(source_refs):
        return {
            "allowed": False,
            "downgraded_to": "draft",
            "message": "검토됨/확정으로 올리려면 대화 기록이 아닌 출처가 필요합니다.",
        }
    return {"allowed": True, "downgraded_to": status, "message": ""}


def build_wiki_health_model(pages: Iterable[dict[str, Any] | WikiPage], *, search_health: dict[str, Any] | None = None, lint: dict[str, Any] | None = None) -> dict[str, Any]:
    normalized = _normalize_pages(pages)
    source_backed = sum(1 for page in normalized if page.get("verification_status") == "source-backed")
    unverified = sum(1 for page in normalized if page.get("verification_status") != "source-backed")
    open_questions = sum(len(page.get("openQuestions") or []) for page in normalized)
    surface_counts = Counter(page.get("surface") or WIKI_SURFACE for page in normalized)
    kind_counts = Counter(page.get("kind") or "note" for page in normalized)
    total = len(normalized)
    lint = dict(lint or {})
    lint_issues = lint.get("issues") or []
    lint_codes = Counter(str(issue.get("code") or "") for issue in lint_issues if isinstance(issue, dict))
    recommendations: list[dict[str, str]] = []
    if total and surface_counts:
        dominant_surface, dominant_count = surface_counts.most_common(1)[0]
        if dominant_count / max(1, total) >= 0.6 and total >= 5:
            recommendations.append({
                "category": "balance",
                "title": f"{_surface_label(dominant_surface)} 편중 완화",
                "detail": f"{_surface_label(dominant_surface)} 문서가 {dominant_count}/{total}개로 많습니다. 시장·포트폴리오·종목 쪽으로 문서를 나눠 보세요.",
            })
    if total and kind_counts.get("source_digest", 0) >= max(4, int(total * 0.4)):
        recommendations.append({
            "category": "curation",
            "title": "출처 요약 정리",
            "detail": "요약만 있는 문서가 많습니다. 실행 지침·리스크·결정·개념 카드로 더 자주 올려 다시 쓰이게 하세요.",
        })
    if unverified > source_backed:
        recommendations.append({
            "category": "trust",
            "title": "원문 출처 보강",
            "detail": "대화만으로 만든 초안이 더 많습니다. 검토됨/확정 문서에는 출처를 붙이고, 판단이 섞인 메모는 원문·뉴스와 맞춰 보세요.",
        })
    if int(lint_codes.get("orphan_page", 0)) > 0:
        recommendations.append({
            "category": "connectivity",
            "title": "고립 문서 연결",
            "detail": f"고립 문서 {int(lint_codes.get('orphan_page', 0))}건이 있습니다. 같은 화면이나 주제로 서로 링크를 넣으면 연결이 살아납니다.",
        })
    if int(lint_codes.get("missing_cross_ref", 0)) > 0:
        recommendations.append({
            "category": "connectivity",
            "title": "중복 출처 교차 연결",
            "detail": f"같은 태그·출처를 가진 문서 {int(lint_codes.get('missing_cross_ref', 0))}건이 연결되어 있지 않습니다. 병합하거나 서로 링크하세요.",
        })
    if int(lint_codes.get("zero_usage", 0)) > 0:
        recommendations.append({
            "category": "hygiene",
            "title": "미사용 문서 정리",
            "detail": f"30일 이상 쓰이지 않은 문서 {int(lint_codes.get('zero_usage', 0))}건이 있습니다. 보관하거나 나누고 합칠 후보를 보세요.",
        })
    if not recommendations and total:
        recommendations.append({
            "category": "healthy",
            "title": "위키 구조 양호",
            "detail": "화면 구분과 본문 읽기 흐름이 안정적입니다. 다음은 출처가 붙은 문서와 판단 카드를 조금 더 쌓는 것입니다.",
        })
    search_health = dict(search_health or {})
    qmd = dict(search_health.get("qmd") or {})
    return {
        "page_count": total,
        "provider": search_health.get("provider") or "fallback",
        "qmd_installed": bool(qmd.get("installed")),
        "qmd_file_count": int(qmd.get("file_count") or 0),
        "fallback_available": bool(search_health.get("fallback_available", True)),
        "source_backed_count": source_backed,
        "unverified_count": unverified,
        "open_question_count": open_questions,
        # 점검 수치는 손볼 것만 센다 — info(열린 질문·고립 문서 등)는 상태 표시일 뿐이다.
        "lint_issue_count": sum(1 for issue in lint_issues
                                if isinstance(issue, dict) and issue.get("severity") != "info")
        if lint_issues else int(lint.get("issue_count") or 0),
        "surface_counts": dict(surface_counts),
        "kind_counts": dict(kind_counts),
        "recommendations": recommendations,
    }


def build_selected_evidence_model(page: dict[str, Any] | WikiPage | None, *, context_section: str = "") -> dict[str, Any]:
    if not page:
        return {"ok": False}
    normalized = _normalize_page(page)
    return {
        "ok": True,
        "title": normalized.get("title") or "위키 페이지",
        "summary": normalized.get("summary") or normalized.get("body") or "",
        "judgment": normalized.get("summary") or normalized.get("body") or "",
        "body": normalized.get("body") or "",
        "evidence": list(normalized.get("source_refs") or []),
        "verification_status": normalized.get("verification_status") or "unverified",
        "warnings": list(normalized.get("trust_warnings") or []),
        "open_questions": list(normalized.get("openQuestions") or []),
        "evidence_ids": list(normalized.get("evidence_ids") or []),
        "conflicting_evidence_ids": list(normalized.get("conflicting_evidence_ids") or []),
        "report_citation": normalized.get("report_citation") or "",
        "wiki_schema_version": core_wiki._safe_count(normalized.get("wiki_schema_version"), 1, 10),
        "parent_page_id": normalized.get("parent_page_id") or "",
        "merge_history": [dict(item) for item in normalized.get("merge_history") or []],
        "source_knowledge": _public_source_knowledge(normalized.get("source_knowledge")),
        "merged_into": normalized.get("merged_into") or "",
        "merge_event_id": normalized.get("merge_event_id") or "",
        "prompt_preview": context_section,
        "tags": list(normalized.get("tags") or []),
    }


_CLAIM_STATE_LABELS = {"draft": "초안", "reviewed": "검토됨", "stable": "확정", "contested": "이견", "superseded": "대체됨"}
_CLAIM_RELATION_LABELS = {"support": "뒷받침", "qualify": "단서", "supersede": "대체", "compete": "상충"}
_INTEGRATION_ROLE_LABELS = {"support": "뒷받침", "conflict": "상충", "qualify": "단서"}
_RELATION_STATE_LABELS = {"unresolved": "미해결", "resolved": "해결됨"}


def render_verification_details(evidence: dict[str, Any], *, st_module: Any = st) -> None:
    """문서 아래 접힌 '검증 정보' — 출처별 기록(claim)·한계·기록 간 관계·편입 이력·원문 경로.

    본문은 wiki_article 이 위키백과식으로 그린다. 여기는 기록 단위로 대조하려는 사람을 위한 감사 자료다."""
    knowledge = evidence.get("source_knowledge") or {}
    claims = [claim for claim in knowledge.get("claims") or [] if isinstance(claim, dict)]
    limitations = knowledge.get("limitations") or []
    relations = knowledge.get("relations") or []
    integrations = knowledge.get("integrations") or []
    refs = [ref for ref in evidence.get("evidence") or [] if ref]
    render_source_note_links(evidence, st_module=st_module)
    if not any((claims, limitations, relations, integrations, refs)):
        return
    with st_module.expander(f"검증 정보 · 기록 {len(claims)}건 · 원문 {len(refs)}건", expanded=False):
        if claims:
            st_module.markdown("**출처별 기록**")
        for claim in claims:
            st_module.markdown(f"- {wiki_article.escape_text(claim.get('text') or '')}")
            state = str(claim.get("knowledge_state") or "")
            revision = str(claim.get("source_revision_id") or "")
            st_module.caption(" · ".join(part for part in (
                f"기준일 {claim['as_of']}" if claim.get("as_of") else "",
                f"범위 {claim['scope']}" if claim.get("scope") else "",
                f"상태 {_CLAIM_STATE_LABELS.get(state, state)}" if state else "",
                f"원문 리비전 {revision[:12]}" if revision else "",
            ) if part))
        if limitations:
            st_module.markdown("**출처별 한계**")
            for limitation in limitations:
                st_module.markdown(f"- {wiki_article.escape_text(limitation)}")
        if relations:
            st_module.markdown("**기록 간 관계**")
        for relation in relations:
            if not isinstance(relation, dict):
                st_module.markdown(f"- {wiki_article.escape_text(relation)}")
                continue
            kind = str(relation.get("type") or "")
            dates = " → ".join(str(relation.get(key) or "?") for key in ("from_as_of", "to_as_of"))
            detail = str(relation.get("scope_explanation") or "")
            st_module.markdown(f"- {_CLAIM_RELATION_LABELS.get(kind, kind or '관계')} · {dates}"
                               + (f" · {wiki_article.escape_text(detail)}" if detail else ""))
        if integrations:
            st_module.markdown("**편입 이력**")
        for integration in integrations:
            if not isinstance(integration, dict):
                st_module.markdown(f"- {wiki_article.escape_text(integration)}")
                continue
            role = str(integration.get("role") or "")
            revision = str(integration.get("revision_id") or "")
            detail = str(integration.get("text") or integration.get("description") or "")
            st_module.markdown(f"- {_INTEGRATION_ROLE_LABELS.get(role, role or '편입')}"
                               + (f" · 원문 리비전 {revision[:12]}" if revision else "")
                               + (f" · {wiki_article.escape_text(detail)}" if detail else ""))
            state = str(integration.get("relation_state") or "")
            if state:
                st_module.caption(f"관계 상태: {_RELATION_STATE_LABELS.get(state, state)}")
            if integration.get("relation_note"):
                st_module.caption(str(integration["relation_note"]))
        if refs:
            st_module.markdown("**원문 경로**")
            for ref in refs[:12]:
                st_module.caption(display_source_ref(ref))


def _source_note_reader(generation_id: str | None = None):
    from agent_console.wiki_publication import pin_generation
    from agent_console.wiki_publication_config import publication_root

    return pin_generation(root=publication_root(core_wiki.wiki_artifacts_dir()), generation_id=generation_id)


def render_source_note_links(evidence: dict, *, reader=None, st_module: Any = st) -> None:
    """Emit only citations whose paired assets are present in one pinned reader."""
    import json
    from agent_console.wiki_publication_config import enabled
    from reports.wiki_source_note_viewer import frozen_source_note_citation, valid_note_id

    knowledge = evidence.get("source_knowledge") or {}
    if not isinstance(knowledge, dict) or not isinstance(knowledge.get("claims", []), list):
        return
    revisions = {claim["source_revision_id"] for claim in knowledge.get("claims", [])
                 if isinstance(claim, dict) and valid_note_id(claim.get("source_revision_id"))}
    if not revisions or (reader is None and not enabled()):
        return
    try:
        reader = reader if reader is not None else _source_note_reader()
        snapshot = json.loads(reader.read("snapshot.json"))
        for note_id in sorted(snapshot.get("source_note_assets", {})):
            citation = frozen_source_note_citation(note_id, reader=reader)
            if citation.get("revision_id") in revisions and citation["availability"] == "historical":
                st_module.markdown(f"[Source {citation['revision_id']}]({citation['viewer_url']})")
    except (OSError, ValueError, KeyError, TypeError, UnicodeError):
        st_module.warning("Source note unavailable")


def render_source_note_query(query_params, *, reader=None, journal=None, now=None, st_module: Any = st) -> bool:
    """Handle citation navigation before reading editorial pages or chat context."""
    from agent_console.wiki_publication_config import enabled
    from reports.wiki_source_journal import Journal
    from reports.wiki_source_note_viewer import (
        frozen_source_note_citation, source_note_citation, valid_note_id,
    )

    if "source_note" not in query_params:
        return False

    def single(key):
        values = query_params.get_all(key) if hasattr(query_params, "get_all") else [query_params.get(key)]
        return values[0] if len(values) == 1 else None

    note_id, generation_id = single("source_note"), single("generation")
    citation = {"availability": "unavailable"}
    if valid_note_id(note_id) and ("generation" not in query_params or valid_note_id(generation_id)):
        try:
            if reader is not None or "generation" in query_params or enabled():
                reader = reader if reader is not None else _source_note_reader(generation_id)
                if generation_id is None or generation_id == reader.generation_id:
                    citation = frozen_source_note_citation(note_id, reader=reader)
            else:
                citation = source_note_citation(note_id, journal=journal if journal is not None else Journal(),
                                                now=now if now is not None else datetime.now(timezone.utc))
        except (OSError, ValueError, KeyError, TypeError, UnicodeError):
            pass
    status = citation["availability"]
    if status not in {"available", "historical"}:
        st_module.warning(f"Source note {status}")
        return True
    st_module.text(citation["title"] or "Source note")
    st_module.caption(f"Source note {status}" + ("; current eligibility not checked" if status == "historical" else ""))
    st_module.text(f"Source revision: {citation['revision_id']}")
    st_module.text(f"Published: {citation['published_at'] or 'unknown'}; collected: {citation['collected_at'] or 'unknown'}")
    st_module.link_button("Original source", citation["canonical_url"])
    # Pass exact pinned text to a non-executing code widget, including any HTML,
    # Markdown links, images or code-fence breakouts inside the source.
    markdown = citation["markdown_bytes"].decode("utf-8") if status == "historical" else citation["markdown"]
    st_module.code(markdown, language="markdown", wrap_lines=True)
    return True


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


def _surface_from_record(record: dict[str, Any]) -> str:
    source = record.get("source") or {}
    surface = _clean(source.get("surface") or source.get("screen") or "", 60).lower()
    if surface:
        return surface
    for tag in record.get("tags") or []:
        clean = _clean(tag, 60).lower()
        if clean.startswith("surface:"):
            return clean.split(":", 1)[1].strip() or WIKI_SURFACE
    return WIKI_SURFACE


def _kind_from_record(record: dict[str, Any]) -> str:
    artifacts = record.get("artifacts") or []
    for item in artifacts:
        clean = _clean(item, 80).lower()
        if clean.startswith("kind:"):
            candidate = clean.split(":", 1)[1].strip()
            if candidate:
                return candidate
    return _clean(record.get("kind") or "note", 40).lower() or "note"


def _is_wiki_record(record: dict[str, Any]) -> bool:
    tags = [_clean(tag, 60).lower() for tag in (record.get("tags") or [])]
    if "wiki" in tags:
        return True
    source = record.get("source") or {}
    surface = _clean(source.get("surface") or source.get("screen") or "", 60).lower()
    return surface == WIKI_SURFACE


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
        "surface": _surface_from_record(record),
        "kind": _kind_from_record(record),
        "confidence": float(record.get("confidence") or source.get("confidence") or 0.5),
        "created_at": record.get("createdAt") or "",
        "updated_at": record.get("updatedAt") or record.get("createdAt") or "",
        "source": source,
        "source_refs": normalize_artifact_refs(record.get("artifacts") or []),
        "evidence_ids": _dedupe_texts(record.get("evidence_ids") or [], limit=100, item_limit=120),
        "conflicting_evidence_ids": _dedupe_texts(record.get("conflicting_evidence_ids") or [], limit=100, item_limit=120),
        "merge_history": core_wiki._normalize_merge_history(record.get("merge_history")),
        "merged_into": _clean(record.get("merged_into") or "", 80),
        "merge_event_id": _clean(record.get("merge_event_id") or "", 100),
        "source_knowledge": _public_source_knowledge(record.get("source_knowledge")),
        "decisions": decisions,
        "openQuestions": open_questions,
        "messages": messages,
        "snippet": summary[:260] if summary else "",
        "raw": record,
    }


def _normalize_page(page: dict[str, Any] | WikiPage) -> dict[str, Any]:
    if isinstance(page, WikiPage):
        return page.as_dict()
    if not isinstance(page, dict):
        return _record_to_page({"title": page})
    if {"title", "summary", "body", "verification_status", "source_refs", "openQuestions"}.intersection(page):
        tags = _dedupe_texts(page.get("tags") or [], limit=20, item_limit=60)
        source_refs = normalize_artifact_refs(page.get("source_refs") or [])
        normalized = {
            "id": page.get("id") or _page_id(page.get("title") or "위키 페이지", page.get("surface") or WIKI_SURFACE, page.get("kind") or "note"),
            "title": _clean(page.get("title") or "위키 페이지", 160),
            "slug": _slugify(page.get("title") or "위키 페이지"),
            "summary": _clean(page.get("summary") or "", 2400),
            "body": _clean(page.get("body") or "", WIKI_BODY_LIMIT),
            "tags": tags,
            "status": _clean(page.get("status") or _status_from_tags(tags), 40),
            "verification_status": _verification_status({**page, "source_refs": source_refs}),
            "trust_warnings": _trust_warnings({**page, "source_refs": source_refs}),
            "surface": _clean(page.get("surface") or WIKI_SURFACE, 60).lower() or WIKI_SURFACE,
            "kind": _clean(page.get("kind") or "note", 40).lower() or "note",
            "confidence": float(page.get("confidence") or 0.5),
            "created_at": page.get("created_at") or page.get("createdAt") or "",
            "updated_at": page.get("updated_at") or page.get("updatedAt") or page.get("createdAt") or "",
            "source": dict(page.get("source") or {}),
            "source_refs": source_refs,
            "evidence_ids": _dedupe_texts(page.get("evidence_ids") or [], limit=100, item_limit=120),
            "conflicting_evidence_ids": _dedupe_texts(page.get("conflicting_evidence_ids") or [], limit=100, item_limit=120),
            "merge_history": core_wiki._normalize_merge_history(page.get("merge_history")),
            "merged_into": _clean(page.get("merged_into") or "", 80),
            "merge_event_id": _clean(page.get("merge_event_id") or "", 100),
            "source_knowledge": _public_source_knowledge(page.get("source_knowledge")),
            "decisions": _dedupe_texts(page.get("decisions") or [], limit=8, item_limit=280),
            "openQuestions": _dedupe_texts(page.get("openQuestions") or [], limit=8, item_limit=280),
            "messages": list(page.get("messages") or []),
            "report_citation": _clean(page.get("report_citation") or core_wiki._extract_report_citation(page.get("body")), 600),
            "wiki_schema_version": core_wiki._safe_count(page.get("wiki_schema_version"), 1, 10),
            "parent_page_id": _clean(page.get("parent_page_id") or "", 80),
            "snippet": _clean(page.get("summary") or page.get("body") or "", 260),
            "raw": dict(page),
        }
        return normalized
    return _record_to_page(dict(page))


class NormalizedPages(list):
    """`_normalize_pages` 가 돌려주는 목록. 다시 넘기면 한 번 더 정규화하지 않는다."""


def _normalize_pages(pages: Iterable[dict[str, Any] | WikiPage]) -> list[dict[str, Any]]:
    if isinstance(pages, NormalizedPages):
        return pages
    return NormalizedPages(_normalize_page(page) for page in pages or [])


def _matches_surface(page: dict[str, Any], surface: str) -> bool:
    if surface == "all":
        return True
    target = surface.lower()
    if page.get("surface") == target:
        return True
    return target in {str(tag).lower() for tag in page.get("tags") or []}


def _matches_status(page: dict[str, Any], status: str) -> bool:
    if status == "active":
        return str(page.get("status") or "").lower() != "archived"
    return status == "all" or page.get("status") == status.lower()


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
    return all(any(alias in haystack for alias in _QUERY_ALIASES.get(token, {token})) for token in _tokens(query))


def _visible_pages(pages: list[dict[str, Any]], *, query: str = "", surface: str = "all", status: str = "all") -> list[dict[str, Any]]:
    visible = [page for page in pages if _matches_surface(page, surface) and _matches_status(page, status) and _matches_query(page, query)]
    target = surface.lower()
    visible.sort(
        key=lambda page: (
            1 if surface != "all" and page.get("surface") == target else 0,
            page.get("updated_at") or page.get("created_at") or "",
            page.get("title") or "",
        ),
        reverse=True,
    )
    return visible


def _source_weight(page: dict[str, Any], counter: Counter[str]) -> int:
    weight = 0
    for ref in page.get("source_refs") or []:
        weight += counter.get(str(ref), 0)
    return weight


def _related_score(selected: dict[str, Any], candidate: dict[str, Any], *, counter: Counter[str]) -> tuple[int, int, str]:
    selected_tags = {str(tag).lower() for tag in selected.get("tags") or []}
    candidate_tags = {str(tag).lower() for tag in candidate.get("tags") or []}
    source_hits = len(set(selected.get("source_refs") or []) & set(candidate.get("source_refs") or []))
    tag_hits = len(selected_tags & candidate_tags)
    source_weight = _source_weight(candidate, counter)
    recency = str(candidate.get("updated_at") or candidate.get("created_at") or "")
    return (tag_hits * 4 + source_hits * 6 + source_weight, tag_hits + source_hits, recency)


def related_pages(selected_page: dict[str, Any] | WikiPage | None, pages: Iterable[dict[str, Any] | WikiPage], *, limit: int = 6) -> list[dict[str, Any]]:
    if not selected_page:
        return []
    selected = _normalize_page(selected_page)
    corpus = _normalize_pages(pages)
    return _related_pages_normalized(selected, corpus, limit=limit)


def _related_pages_normalized(selected: dict[str, Any], corpus: list[dict[str, Any]], *, limit: int = 6) -> list[dict[str, Any]]:
    if not corpus:
        return []
    counter = Counter()
    for page in corpus:
        for ref in page.get("source_refs") or []:
            counter[str(ref)] += 1
    scored: list[tuple[tuple[int, int, str], dict[str, Any]]] = []
    for page in corpus:
        if page.get("id") == selected.get("id"):
            continue
        score = _related_score(selected, page, counter=counter)
        if score[0] <= 0:
            continue
        scored.append((score, page))
    scored.sort(key=lambda item: (item[0][0], item[0][1], item[0][2], item[1].get("updated_at") or ""), reverse=True)
    return [page for _score, page in scored[: max(1, int(limit or 6))]]


def select_page_id(pages: Iterable[dict[str, Any] | WikiPage], *, selected_page_id: str = "", query: str = "", surface: str = "all", status: str = "all") -> str | None:
    normalized = _normalize_pages(pages)
    return _select_page_id_normalized(normalized, selected_page_id=selected_page_id, query=query, surface=surface, status=status)


def _select_page_id_normalized(normalized: list[dict[str, Any]], *, selected_page_id: str = "", query: str = "", surface: str = "all", status: str = "all") -> str | None:
    selected_page_id = str(selected_page_id or "").strip()
    if selected_page_id and any(page.get("id") == selected_page_id for page in normalized):
        return selected_page_id
    visible = _visible_pages(normalized, query=query, surface=surface, status=status)
    if not visible:
        return None
    return str(visible[0].get("id")) if visible else None

def build_merge_log(pages: Iterable[dict[str, Any] | WikiPage], *, limit: int = 30) -> list[dict[str, Any]]:
    """전체 위키에서 최근 병합 이력을 시간순(최신 우선)으로 모은다.

    병합 시 타깃 페이지는 소스들의 과거 이력까지 누적해서 들고, 각 소스 페이지도
    자기 관점의 merge_history를 따로 들기 때문에(agent_console.wiki._merge_pages)
    같은 event_id 가 여러 페이지에 걸쳐 중복 등장한다 — event_id 로 한 번만 센다.
    """
    normalized = _normalize_pages(pages)
    by_id = {str(page.get("id") or ""): page for page in normalized if page.get("id")}
    events: dict[str, dict[str, Any]] = {}
    for page in normalized:
        for event in page.get("merge_history") or []:
            event_id = str(event.get("event_id") or "")
            if not event_id or event_id in events:
                continue
            target_id = str(event.get("target_id") or "")
            target_page = by_id.get(target_id)
            events[event_id] = {
                "event_id": event_id,
                "occurred_at": str(event.get("occurred_at") or ""),
                "target_id": target_id,
                "target_title": str((target_page or {}).get("title") or "") or target_id or "알 수 없음",
                "target_archived": bool(target_page) and target_page.get("status") == "archived",
                "source_ids": list(event.get("source_ids") or []),
                "source_titles": list(event.get("source_titles") or []),
                "reason": str(event.get("reason") or ""),
                "synthesis": str(event.get("synthesis") or ""),
            }
    ordered = sorted(events.values(), key=lambda item: item["occurred_at"], reverse=True)
    return ordered[: max(1, int(limit))]


def build_browser_model(pages: Iterable[dict[str, Any] | WikiPage], *, selected_page_id: str = "", query: str = "", surface: str = "all", status: str = "all") -> dict[str, Any]:
    normalized = _normalize_pages(pages)
    visible = _visible_pages(normalized, query=query, surface=surface, status=status)
    selected_id = _select_page_id_normalized(normalized, selected_page_id=selected_page_id, query=query, surface=surface, status=status)
    selected = next((page for page in visible if page.get("id") == selected_id), None)
    if selected is None and selected_id:
        selected = next((page for page in normalized if page.get("id") == selected_id), None)
    related = _related_pages_normalized(selected, normalized, limit=6) if selected else []
    return {
        "query": query,
        "surface": surface,
        "status": status,
        "visible": visible,
        "visible_count": len(visible),
        "groups": _group_visible_pages(visible),
        "selected_id": selected_id,
        "selected": selected,
        "related": related,
        "generated_at": _now(),
    }


def filter_pages(pages: Iterable[dict[str, Any] | WikiPage], *, query: str = "", surface: str = "all", status: str = "all") -> list[dict[str, Any]]:
    return build_browser_model(pages, query=query, surface=surface, status=status)["visible"]


def pick_selected_page(pages: Iterable[dict[str, Any] | WikiPage], *, selected_page_id: str = "", query: str = "", surface: str = "all", status: str = "all") -> str | None:
    return select_page_id(pages, selected_page_id=selected_page_id, query=query, surface=surface, status=status)


def _last_chat_exchange(rows: list[dict[str, Any]]) -> dict[str, str] | None:
    pending: dict[str, Any] | None = None
    for row in rows:
        role = str(row.get("role") or "").strip().lower()
        text = str(row.get("content") or "").strip()
        if not text:
            continue
        if role == "user":
            pending = row
            continue
        if role == "assistant" and pending:
            return {
                "id": f"{id(pending)}-{id(row)}",
                "question": str(pending.get("content") or "").strip(),
                "answer": text,
            }
    return None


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


@st.cache_data(ttl=600, show_spinner=False)
def _cached_context_section(fingerprint: tuple[int, str], *, query: str, surface: str, limit: int) -> str:
    """agent_console.wiki.build_context_section 캐시.

    실측(2026-09-06): 선택된 문서 1건 기준 이 호출이 4.4초 걸렸다 — query 가
    비어있지 않으면 내부적으로 검색 엔진(QMD 등)을 다시 타는 무거운 호출인데,
    문서를 열어둔 채 탭 전환·편집 토글처럼 그래프/문서와 무관한 rerun에도 매번
    똑같은 (query, surface) 조합으로 다시 검색하고 있었다. 위키 그래프 캐시와
    같은 지문(fingerprint)으로 실제 데이터 변경 때만 재검색한다.
    """
    return core_wiki.build_context_section(query=query, surface=surface, limit=limit)


@dataclass(frozen=True)
class _WikiSnapshot:
    signature: str
    pages: list[dict]
    by_id: dict[str, dict]
    normalized: NormalizedPages
    stats: dict
    search_health: dict
    lint: dict
    built_at: float = field(default_factory=monotonic)

    @property
    def fingerprint(self) -> tuple[int, str]:
        return len(self.pages), self.signature


def _snapshot_for(signature: str) -> _WikiSnapshot:
    # 돌려주는 객체는 모든 rerun 이 사본 없이 함께 읽는다(읽기 전용). st.cache_data 로 매번
    # 복원하면 이 크기에서 서버 기준 rerun 마다 2초였다. 화면 쪽 실수가 위키 모듈의 캐시까지
    # 번지지 않게 페이지는 따로 떠 둔다. pickle 왕복이 deepcopy 보다 빠르다.
    pages_all = pickle.loads(pickle.dumps(
        core_wiki.list_pages(query="", surface="all", status="all", limit=10000, shared=True),
        pickle.HIGHEST_PROTOCOL,
    ))
    try:
        search_health = core_wiki.search_health()
    except Exception:
        search_health = {"provider": "fallback", "fallback_available": True, "qmd": {}}
    try:
        lint = core_wiki.lint_pages()
    except Exception:
        lint = {"issue_count": 0, "issues": []}
    return _WikiSnapshot(
        signature, pages_all, {p["id"]: p for p in pages_all}, _normalize_pages(pages_all),
        core_wiki.stats(), search_health, lint,
    )


# 첫 방문과 직접 변경 직후만 동기식이다. 백그라운드 작업은 화면·세션에 접근하지 않고
# 완성본만 반환한다. clear() 뒤에는 이전 작업이 끝나도 새 저장소에 게시할 수 없다.
_refresh_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="wiki-refresh")


class _SnapshotCache:
    def __init__(self) -> None:
        self.current = _snapshot_for(core_wiki._cache_storage_signature())
        self.lock = Lock()
        self.pending: Future[_WikiSnapshot] | None = None
        self.retry_at = 0.0

    def read(self) -> _WikiSnapshot:
        with self.lock:
            signature = core_wiki._cache_storage_signature()
            now = monotonic()
            if self.pending is not None and self.pending.done():
                finished, self.pending = self.pending, None
                try:
                    candidate = finished.result()
                except Exception:
                    logging.getLogger(__name__).exception("위키 갱신 실패: 이전 화면 유지")
                    self.retry_at = now + 30
                else:
                    # 계산 중 다시 수집됐다면 서로 다른 시점의 지표와 문서를 섞지 않는다.
                    if candidate.signature == signature:
                        self.current = candidate
            stale = self.current.signature != signature or now - self.current.built_at >= 300
            if stale and self.pending is None and now >= self.retry_at:
                self.retry_at = 0.0
                self.pending = _refresh_pool.submit(_refresh_snapshot, signature)
            return self.current


def _refresh_snapshot(signature: str) -> _WikiSnapshot:
    from dashboard import wiki_mesh

    snapshot = _snapshot_for(signature)
    if snapshot.pages and signature == core_wiki._cache_storage_signature():
        wiki_mesh._warm_network(snapshot.pages, snapshot.fingerprint)
    return snapshot


@st.cache_resource(max_entries=1, show_spinner=False)
def _cached_wiki_snapshot(root: str) -> _SnapshotCache:
    return _SnapshotCache()


def _snapshot_cache() -> _SnapshotCache:
    return _cached_wiki_snapshot(str(core_wiki.shared_memory.shared_memory_dir()))


@st.fragment(run_every=3)
def _watch_snapshot(displayed_at: float) -> None:
    # 위키를 벗어나면 Streamlit이 타이머를 없앤다. 전체 rerun은 교체 시 한 번만.
    cache = _snapshot_cache()
    if cache.read().built_at != displayed_at:
        st.rerun(scope="app")
    if cache.retry_at:
        st.caption("위키 갱신에 실패해 이전 내용을 표시합니다. 잠시 후 다시 시도합니다.")
    elif cache.pending is not None:
        st.caption("새 위키를 불러오는 동안 이전 내용을 표시합니다.")


def _wiki_snapshot(*, watch: bool = False) -> _WikiSnapshot:
    snapshot = _snapshot_cache().read()
    if watch:
        _watch_snapshot(snapshot.built_at)
    return snapshot


WIKI_STATUS_LABELS = (("draft", "초안"), ("reviewed", "검토"), ("stable", "안정"), ("archived", "보관"))


def wiki_status_metrics(stats: dict[str, Any]) -> list[tuple[str, str]]:
    """페이지·상태별(없는 상태는 0)·최근 지표. 엔진 stats 는 문서가 없는 상태를 생략한다."""
    counts = stats.get("status_counts") or {}
    latest = stats.get("latest") or {}
    metrics = [("페이지", f"{int(stats.get('total') or 0):,}")]
    metrics += [(label, f"{int(counts.get(key) or 0):,}") for key, label in WIKI_STATUS_LABELS]
    metrics.append(("최근", (str(latest.get("title") or "—"))[:20]))
    return metrics


def render_wiki_status_metrics(stats: dict[str, Any], *, st_module: Any = st) -> None:
    metrics = wiki_status_metrics(stats)
    for col, (label, value) in zip(st_module.columns(len(metrics)), metrics):
        col.metric(label, value)


def render_page_article(page, pages, ontology, evidence, *, related=(), floating=False) -> None:
    article = wiki_article.build_article(
        page, pages=pages, ontology=ontology, related=related,
        labels={
            "surface": option_label(SURFACE_LABELS, str(page.get("surface") or WIKI_SURFACE)),
            "kind": option_label(KIND_LABELS, str(page.get("kind") or "note")),
            "status": option_label(STATUS_LABELS, str(page.get("status") or "draft")),
            "verification": option_label(VERIFY_LABELS, str(evidence.get("verification_status") or "unverified")),
        },
    )
    for warning in evidence.get("warnings") or []:
        st.warning(warning)
    markup = wiki_article.render_article(article)
    if floating:
        # The full article below the graph may have the same footnote and heading IDs.
        markup = markup.replace('id="wk-', 'id="reader-wk-').replace('href="#wk-', 'href="#reader-wk-')
    st.markdown(wiki_article.ARTICLE_CSS + "\n" + markup, unsafe_allow_html=True)


def render_wiki_tab(surface: str, pack: dict[str, Any] | None = None) -> None:
    import pandas as pd
    import streamlit as st

    from agent_console import wiki, wiki_ontology
    from dashboard import wiki_mesh

    if render_source_note_query(st.query_params):
        return
    # 문서 본문의 내부 링크(<a href="?wiki=<id>">) — app.py 의 ?tk= 처럼 소비하고 바로 지운다.
    # 링크 클릭은 브라우저 이동(세션 재생성)이라 선택 상태를 여기서 다시 세운다.
    wiki_target = st.query_params.get("wiki")
    if wiki_target:
        del st.query_params["wiki"]
        st.session_state["agent_wiki_selected_page_id"] = str(wiki_target)[:200]
        st.session_state["wiki_editor_mode"] = "read"

    editing = st.session_state.get("wiki_editor_mode") == "edit"
    if not editing:
        st.session_state.pop("_wiki_edit_page", None)
    snapshot = _wiki_snapshot(watch=not editing)
    pages_all, normalized = snapshot.pages, snapshot.normalized
    health = build_wiki_health_model(normalized, search_health=snapshot.search_health, lint=snapshot.lint)
    merge_log = build_merge_log(normalized, limit=30)
    with st.container(key="wiki_stats", horizontal=True, gap="small"):
        overview = st.expander(f"문서 {len(pages_all):,}개 · 출처 확인 {health['source_backed_count']:,}개")
        history = st.expander(f"최근 병합 이력 · {len(merge_log)}건")
    with overview:
        render_wiki_status_metrics(snapshot.stats)
        hcols = st.columns(6)
        hcols[0].metric("검색", option_label({"qmd": "검색 색인", "fallback": "기본 검색"}, str(health.get("provider") or "fallback")))
        for col, (label, key) in zip(hcols[1:], [
            ("색인 파일", "qmd_file_count"), ("출처 확인", "source_backed_count"), ("미확인", "unverified_count"),
            ("점검", "lint_issue_count"), ("열린 질문", "open_question_count"),
        ]):
            col.metric(label, f"{health.get(key, 0):,}")
    with history:
        if not merge_log:
            st.caption("아직 병합된 문서가 없습니다.")
        for item in merge_log:
            with st.container(border=True):
                sources = " · ".join(item["source_titles"]) or "(제목 없음)"
                st.markdown(f"{safe_markdown_bold(sources)} → {safe_markdown_bold(item['target_title'])}")
                meta = item["occurred_at"].replace("T", " ")[:19]
                if item.get("target_archived"):
                    meta += " · 이후 다시 병합됨"
                st.caption(meta)
                if item.get("reason"):
                    st.write(item["reason"])
                st.button("병합된 문서 보기", key=f"wiki_merge_log_open_{item['event_id']}", width="stretch",
                          on_click=_open_page, args=(item["target_id"],))

    if not pages_all:
        st.info("아직 위키 카드가 없습니다. 아래에서 현재 대화를 위키로 승격해 보세요.")
        return

    surfaces = ["all", *sorted({str(page.get("surface") or WIKI_SURFACE) for page in pages_all})]
    f1, f2, f3 = st.columns([1.15, 0.75, 0.75], gap="small")
    query = f1.text_input("위키 검색", key="agent_wiki_query", placeholder="제목, 본문, 태그 검색", icon=":material/search:")
    # AI 콘솔의 현재 surface는 답변 맥락이지 위키 그래프의 기본 필터가 아니다.
    # 기본값은 Obsidian처럼 전체 지식 그래프를 보여주고, 사용자가 고른 필터만 유지한다.
    current_surface = str(st.session_state.get("agent_wiki_surface_filter") or "all")
    surface_index = surfaces.index(current_surface) if current_surface in surfaces else 0
    surface_filter = f2.selectbox(
        "화면",
        surfaces,
        index=surface_index,
        key="agent_wiki_surface_filter",
        format_func=lambda value: option_label(SURFACE_LABELS, value),
    )
    # Obsidian 스타일의 활성 지식망 우선: 보관(archived)된 과거 문서는 분리하고 활성 지식을 기본 노출
    status_options = ["활성 위키 (전체)", "초안 (draft)", "검토완료 (reviewed)", "안정 (stable)", "보관 (archived)"]
    status_map = {
        "활성 위키 (전체)": "active",
        "초안 (draft)": "draft",
        "검토완료 (reviewed)": "reviewed",
        "안정 (stable)": "stable",
        "보관 (archived)": "archived",
    }
    status_sel = f3.selectbox(
        "상태",
        status_options,
        index=0,
        key="agent_wiki_status_filter_ui",
    )
    status_filter = status_map.get(status_sel, "active")

    # 트리·그래프 콜백은 스크립트 실행 전에 선택을 확정한다. 최초 선택과 삭제 후 대체
    # 선택까지 포함해 그래프·탐색기·본문이 이 모델 하나를 읽는다.
    browser = build_browser_model(
        normalized,
        selected_page_id=st.session_state.get("agent_wiki_selected_page_id", ""),
        query=query,
        surface=surface_filter,
        status=status_filter,
    )
    selected_page_id = browser.get("selected_id") or ""
    st.session_state["agent_wiki_selected_page_id"] = selected_page_id
    wiki_mesh.render_wiki_mesh(
        pages_all,
        selected_page_id=selected_page_id,
        query=query,
        surface=surface_filter,
        status=status_filter,
        depth=int(st.session_state.get("agent_wiki_graph_depth", 2)),
        max_nodes=None,
        key="agent_wiki_graph",
        fingerprint=snapshot.fingerprint,
    )

    # Obsidian 식 3단 레이아웃 — 좌측 탐색기(파일 트리) · 가운데 문서(읽기/편집
    # 토글, 한 페이지에서 전환) · 우측 백링크·태그·병합 이력 사이드바.
    left, center, right = st.columns([1, 2.4, 1], gap="medium")
    with left:
        with st.container(horizontal=True, horizontal_alignment="distribute", vertical_alignment="center", gap="small"):
            st.markdown("##### 탐색기", width="content")
            st.button("+ 새 글", key="wiki_new_page", on_click=_edit_page, args=({},))
        st.caption(f"{browser.get('visible_count', 0):,}개 · {len(browser.get('groups') or [])}개 그룹")
        groups = browser.get("groups") or []
        visible = browser.get("visible") or []
        if visible:
            filter_sig = f"{surface_filter}|{status_filter}|{query}"
            if st.session_state.get("_wiki_browser_filter_sig") != filter_sig:
                st.session_state["_wiki_browser_filter_sig"] = filter_sig
                st.session_state["wiki_browser_page"] = 1
            paged = paginate_browser_items(
                visible,
                page=st.session_state.get("wiki_browser_page", 1),
                page_size=DOCUMENT_BROWSER_PAGE_SIZE,
            )
            st.session_state["wiki_browser_page"] = paged["page"]
            page_items = paged["items"]
            if paged["total_pages"] > 1:
                st.caption(
                    f"{paged['start'] + 1}–{paged['end']} / 전체 {paged['total_items']}개 "
                    f"(페이지 {paged['page']}/{paged['total_pages']})"
                )
            if surface_filter == "all" and groups:
                grouped_slice: dict[str, list[dict[str, Any]]] = {}
                for page in page_items:
                    surf = str(page.get("surface") or WIKI_SURFACE)
                    grouped_slice.setdefault(surf, []).append(page)
                for surf, surf_pages in grouped_slice.items():
                    label = f"{option_label(SURFACE_LABELS, surf)} · {len(surf_pages)}"
                    with st.expander(label, expanded=True):
                        for page in surf_pages:
                            _render_tree_item(page, selected_page_id=selected_page_id)
            else:
                for page in page_items:
                    _render_tree_item(page, selected_page_id=selected_page_id)
            if paged["total_pages"] > 1:
                p_prev, p_info, p_next = st.columns([1, 1.2, 1])
                if p_prev.button("◀ 이전", key="wiki_page_prev", disabled=paged["page"] <= 1, width="stretch"):
                    st.session_state["wiki_browser_page"] = paged["page"] - 1
                    st.rerun()
                p_info.caption(f"{paged['page']} / {paged['total_pages']}")
                if p_next.button("다음 ▶", key="wiki_page_next", disabled=paged["page"] >= paged["total_pages"], width="stretch"):
                    st.session_state["wiki_browser_page"] = paged["page"] + 1
                    st.rerun()
        else:
            st.info("필터에 맞는 위키가 없습니다.")

    corpus_fingerprint = snapshot.fingerprint
    editor_mode = str(st.session_state.get("wiki_editor_mode") or "read")
    browser_selected = browser.get("selected") or {}
    preview_page = browser_selected
    if not preview_page.get("body") and selected_page_id:
        preview_page = wiki.get_page(selected_page_id) or browser_selected
    evidence = build_selected_evidence_model(preview_page) if preview_page else {}

    with center:
        title_col, mode_col = st.columns([3, 1])
        title_col.markdown("##### 문서 읽기" if editor_mode == "read" else "##### 문서 편집")
        if preview_page or editor_mode == "edit":
            toggle_label = "편집" if editor_mode == "read" else "읽기로"
            mode_col.button(
                toggle_label, key="wiki_mode_toggle", width="stretch",
                on_click=_edit_page if editor_mode == "read" else _open_page,
                args=(preview_page if editor_mode == "read" else selected_page_id,),
            )

        if editor_mode == "read":
            if not preview_page:
                st.info("왼쪽 탐색기에서 페이지를 선택해 보세요.")
            else:
                page_id = str(preview_page.get("id") or "")
                listed = snapshot.by_id.get(page_id)
                # 목록 항목(링크·태그 원본)을 쓰되, 본문 없는 목록 스텁이면 get_page 로 읽은 전체 문서를 쓴다.
                source_page = listed if listed and listed.get("body") else preview_page
                with st.container(border=True, key="wiki_article"):
                    render_page_article(source_page, pages_all, wiki_ontology.load_ontology(), evidence,
                                        related=browser.get("related") or [])
                    if not evidence.get("evidence"):
                        st.caption("원문 출처가 없어 대화 기반 참고로만 사용됩니다.")
                    render_verification_details(evidence)

                    if evidence.get("open_questions"):
                        with st.expander(f"열린 질문 · {len(evidence['open_questions'])}", expanded=False):
                            for item in evidence["open_questions"][:6]:
                                st.markdown(f"- {item}")

                    preview = st.expander("프롬프트 주입 참고", on_change="rerun")
                    if preview.open:
                        section = _cached_context_section(
                            corpus_fingerprint,
                            query=query or preview_page.get("title", ""),
                            surface=str(preview_page.get("surface") or surface_filter or surface),
                            limit=4,
                        )
                        if section:
                            preview.code(section, language="text")
                        else:
                            preview.caption("현재 필터로 주입될 위키 지식이 없습니다.")
        else:
            editor_page = st.session_state.get("_wiki_edit_page", preview_page)
            default_page = editor_page or {"title": query[:80] or "새 위키 페이지", "surface": surface if surface != "all" else "market", "kind": "note", "status": "draft", "tags": [], "summary": "", "body": "", "source_refs": [], "confidence": 0.7}
            with st.form("wiki_editor", clear_on_submit=False):
                title = st.text_input("제목", value=default_page.get("title", ""))
                editor_surface = st.selectbox(
                    "화면",
                    SURFACE_OPTIONS[1:],
                    index=max(0, SURFACE_OPTIONS[1:].index(default_page.get("surface", "market"))
                          if default_page.get("surface", "market") in SURFACE_OPTIONS[1:] else 0),
                    key="wiki_editor_surface",
                    format_func=lambda value: option_label(SURFACE_LABELS, value),
                )
                kind = st.selectbox(
                    "종류",
                    KIND_OPTIONS[1:],
                    index=max(0, KIND_OPTIONS[1:].index(default_page.get("kind", "note"))
                          if default_page.get("kind", "note") in KIND_OPTIONS[1:] else 0),
                    key="wiki_editor_kind",
                    format_func=lambda value: option_label(KIND_LABELS, value),
                )
                editor_status = st.selectbox(
                    "상태",
                    ["draft", "reviewed", "stable", "archived"],
                    index=max(0, ["draft", "reviewed", "stable", "archived"].index(default_page.get("status", "draft"))
                          if default_page.get("status", "draft") in ["draft", "reviewed", "stable", "archived"] else 0),
                    key="wiki_editor_status",
                    format_func=lambda value: option_label(STATUS_LABELS, value),
                )
                tags = st.text_input("태그", value=", ".join(default_page.get("tags", [])))
                summary = st.text_area("요약", value=default_page.get("summary", ""), height=130)
                body = st.text_area("본문", value=default_page.get("body", ""), height=280)
                source_refs = st.text_input("출처", value=", ".join(default_page.get("source_refs", [])))
                parsed_source_refs = [item.strip() for item in source_refs.replace(";", ",").split(",") if item.strip()]
                guardrail = promotion_guardrail(editor_status, parsed_source_refs)
                if not guardrail.get("allowed"):
                    st.warning(f"승격 불가: {guardrail.get('message')} 저장 시 {option_label(STATUS_LABELS, guardrail.get('downgraded_to'))}로 낮아집니다.")
                if st.form_submit_button("위키 저장", type="primary", width="stretch"):
                    saved = wiki.upsert_page(
                        {
                            "id": default_page.get("id"),
                            "title": title,
                            "surface": editor_surface,
                            "kind": kind,
                            "status": editor_status,
                            "tags": [item.strip() for item in tags.replace(";", ",").split(",") if item.strip()],
                            "summary": summary,
                            "body": body,
                            "source_refs": parsed_source_refs,
                            "confidence": default_page.get("confidence", 0.7),
                        }
                    )
                    _cached_wiki_snapshot.clear()
                    st.session_state["agent_wiki_selected_page_id"] = saved.get("id")
                    st.session_state["wiki_editor_mode"] = "read"
                    st.success("위키 페이지를 저장했습니다.")
                    st.rerun()
            if default_page.get("id") and ui_actions.confirm_delete(
                    default_page["id"],
                    button_key=f"wiki_delete_{default_page.get('id')}",
                    label="이 페이지 삭제"):
                if wiki.delete_page(default_page["id"]):
                    _cached_wiki_snapshot.clear()
                    st.session_state.pop("agent_wiki_selected_page_id", None)
                    st.session_state["wiki_editor_mode"] = "read"
                    st.toast("위키 페이지 삭제 완료")
                    st.rerun()
                st.toast("삭제하지 못했습니다.")

    with right:
        st.markdown("##### 백링크 · 태그")
        if not preview_page:
            st.caption("페이지를 선택하면 관련 문서·태그·병합 이력이 여기 표시됩니다.")
        else:
            related = browser.get("related") or []
            st.markdown("###### 관련 문서")
            if related:
                for page in related[:6]:
                    st.button(f"↳ {_clean(page.get('title') or '위키', 50)}", key=f"wiki_related_{page.get('id')}",
                              width="stretch", on_click=_open_page, args=(page["id"],))
            else:
                st.caption("관련 문서 없음")

            if evidence.get("tags"):
                st.markdown("###### 태그")
                st.caption(" · ".join(evidence["tags"]))

            if evidence.get("merge_history") or evidence.get("merged_into"):
                st.markdown("###### 병합/아카이브 기록")
                if evidence.get("merged_into"):
                    st.caption(f"이 문서는 {page_display_name(evidence['merged_into'], lookup=snapshot.by_id.get)}에 병합되어 보관 중입니다.")
                for event in evidence.get("merge_history") or []:
                    st.caption(merge_event_caption(event, lookup=snapshot.by_id.get))
                    if event.get("reason"):
                        st.write(event["reason"])

            split_children = [
                child for child_id in wiki.split_child_ids(preview_page, pages=pages_all)
                if (child := snapshot.by_id.get(child_id)) and child.get("status") != "archived"
            ]
            if split_children:
                st.markdown("###### 분할된 세부 문서")
                for child in split_children[:6]:
                    st.button(f"↳ {_clean(child.get('title') or '세부 문서', 50)}", key=f"wiki_split_child_{child.get('id')}",
                              width="stretch", on_click=_open_page, args=(child["id"],))

        st.divider()
        st.markdown("##### 최근 대화에서 승격")
        chat_rows = st.session_state.get("agent_chat_messages_auto", [])
        exchange = _last_chat_exchange(chat_rows)
        if exchange:
            st.markdown(f"**Q.** {exchange['question']}")
            st.markdown(f"**A.** {exchange['answer']}")
            capture_col, reset_col = st.columns(2)
            if capture_col.button("이 대화를 위키로", type="primary", width="stretch"):
                saved = wiki.capture_from_chat(
                    exchange["question"],
                    exchange["answer"],
                    surface=surface,
                    title=exchange["question"],
                    status="draft",
                    kind="playbook",
                    tags=["conversation", surface],
                    source_refs=[f"conversation:{exchange['id']}"],
                )
                _cached_wiki_snapshot.clear()
                st.session_state["agent_wiki_selected_page_id"] = saved.get("id")
                st.session_state["wiki_editor_mode"] = "read"
                st.toast("대화를 위키로 저장했습니다.")
                st.rerun()
            if reset_col.button("선택 해제", width="stretch"):
                st.session_state.pop("agent_wiki_selected_page_id", None)
                st.rerun()
        else:
            st.caption("현재 대화 기록이 없어 승격할 항목이 없습니다.")

        injection = st.expander("위키가 챗봇에 들어가는 방식", on_change="rerun")
        if injection.open:
            section = _cached_context_section(
                corpus_fingerprint,
                query=query or (preview_page.get("title", "") if preview_page else ""),
                surface=surface,
                limit=4,
            )
            if section:
                injection.code(section, language="text")
            else:
                injection.caption("아직 노출할 위키 지식이 없습니다.")
