"""Graph selections redraw only the reader, never the canvas or its viewport."""
from __future__ import annotations

from functools import lru_cache
from html import escape

import streamlit as st

from agent_console import wiki_ontology
from dashboard import wiki_article, wiki_browser

# Only send object IDs. Page bodies and evidence stay in the server-side snapshot.
_READER_JS = """
export default function({setTriggerValue, data}) {
  // A new mount can arrive before the stale tab is removed by Streamlit.
  const subscription = Symbol.for('stock-report.wiki-reader');
  window[subscription]?.();
  const controller = new AbortController();
  const opts = {signal: controller.signal};
  const send = value => setTriggerValue('pick', value);
  window.addEventListener('wiki:read', event => send(event.detail), opts);
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !event.defaultPrevented && !event.target.closest('[role=combobox]')
        && document.querySelector('.st-key-wiki_reader')) send('close');
  }, opts);
  document.addEventListener('click', event => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    const link = event.target.closest('.st-key-wiki_reader a.wk-link[href^="?wiki="]');
    if (!link) return;
    event.preventDefault();
    send('page:' + new URL(link.href).searchParams.get('wiki'));
  }, opts);
  // The document section can still be rendering after a transfer from the graph.
  let jump = data.jump;
  function syncReader() {
    if (jump) {
      const target = document.querySelector('.st-key-wiki_mode_toggle');
      if (target) {
        target.scrollIntoView({block:'start'});
        jump = false;
      }
    }
    const panel = document.querySelector('.st-key-wiki_reader');
    const article = panel?.querySelector('[class*="st-key-wiki_reading_"]');
    if (article && panel.dataset.article !== article.className) {
      panel.dataset.article = article.className;
      panel.scrollTop = 0;
    }
  }
  syncReader();
  const observer = new MutationObserver(syncReader);
  observer.observe(document.body, {childList:true, subtree:true});
  const dispose = () => {
    controller.abort();
    observer.disconnect();
    if (window[subscription] === dispose) delete window[subscription];
  };
  window[subscription] = dispose;
  return dispose;
}
"""


@lru_cache(maxsize=1)
def _component(runtime):
    # The v2 registry belongs to a running server, not to the module that imported us.
    return st.components.v2.component("wiki_reader_events", js=_READER_JS)


def reading_options(ontology: dict, by_id: dict[str, dict], kind: str, target: str) -> tuple[str, dict[str, str]]:
    """Map an entity or edge to its own sources, never an unrelated default page."""
    if kind == "page":
        return "문서", {target: "문서"} if target in by_id else {}
    options: dict[str, str] = {}
    if kind == "entity":
        entity = (ontology.get("entities") or {}).get(target)
        if not entity:
            return "개체", {}
        title = entity["name"]
        insights = (page for page in by_id.values() if page.get("kind") == wiki_ontology.INSIGHT_KIND
                    and page.get("status") != "archived" and wiki_ontology.insight_entity_id(page).casefold() == target.casefold())
        insight = max(insights, key=lambda page: page.get("updated_at") or page.get("created_at") or "", default=None)
        if insight:
            options[insight["id"]] = "인사이트"
        sources = [("근거", entity.get("claims"))]
    else:
        edge = next((r for r in ontology.get("relations") or [] if r["id"] == target), None)
        if not edge:
            return "관계", {}
        title = wiki_ontology.relation_phrase(ontology, edge) + " · " + wiki_ontology.relation_label(edge)
        sources = [("근거", edge.get("evidence")), ("반대 근거", edge.get("counter"))]
    for label, pairs in sources:
        ids = {pid for pid, _ in pairs or [] if pid in by_id}
        for pid in sorted(ids, key=lambda key: (by_id[key].get("updated_at") or by_id[key].get("created_at") or "", key), reverse=True):
            if pid in options and options[pid] != label and label == "반대 근거":
                options[pid] = "근거·반대 근거"
            else:
                options.setdefault(pid, label)
    return title, options


def close() -> None:
    st.session_state.pop("_wiki_reading", None)


def show(kind: str, target: str) -> None:
    st.session_state["_wiki_reading"] = (kind, target)


def _on_pick() -> None:
    action = st.session_state["wiki_reader_bridge"].pick
    if action == "close":
        close()
    elif isinstance(action, str):
        kind, _, target = action.partition(":")
        if kind in {"page", "entity", "relation"} and target:
            show(kind, target)


@st.fragment
def render(on_open) -> None:
    events = _component(st.runtime.get_instance())
    events(key="wiki_reader_bridge", data={"jump": st.session_state.pop("_wiki_jump", False)}, on_pick_change=_on_pick)
    if not (selection := st.session_state.get("_wiki_reading")):
        return

    kind, target = selection
    snapshot = wiki_browser._snapshot_cache().current
    ontology = wiki_ontology.load_ontology() or {}
    title, options = reading_options(ontology, snapshot.by_id, kind, target)
    with st.container(key="wiki_reader", gap="small"):
        with st.container(key="wiki_reader_bar", horizontal=True, vertical_alignment="center",
                          horizontal_alignment="distribute"):
            st.markdown(f'<div class="wk-context" role="status">{escape(title)}</div>', unsafe_allow_html=True)
            st.button("닫기", icon=":material/close:", key="wiki_reader_close", on_click=close, help="닫기 (Esc)")
        if not options:
            st.info("현재 위키에서 연결된 문서를 찾지 못했습니다. 다른 항목을 선택해 주세요.")
            return
        pid = next(iter(options))
        if len(options) > 1:
            pid = st.selectbox(
                f"연결 문서 {len(options):,}개", list(options), key=f"wiki_sources_{kind}_{target}",
                format_func=lambda key: f"{options[key]} · {snapshot.by_id[key].get('title') or '제목 없음'}",
            )
        elif kind != "page":
            st.caption(options[pid])
        page = snapshot.by_id[pid]
        if st.button("문서에서 열기", key="wiki_reader_full", icon=":material/open_in_full:"):
            close()
            on_open(pid)
            st.session_state["_wiki_jump"] = True
            st.rerun(scope="app")
        with st.container(key=f"wiki_reading_{pid}"):
            evidence = wiki_browser.build_selected_evidence_model(page)
            wiki_browser.render_page_article(page, snapshot.pages, ontology, evidence, floating=True)
            wiki_browser.render_verification_details(evidence)
