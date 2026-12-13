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
  // Geometry belongs to this browser tab. A fragment remount must not reset it
  // or send a Streamlit event on every pointer movement.
  const layouts = window[Symbol.for('stock-report.wiki-layouts')] ??= {};
  const mode = () => matchMedia('(max-width:760px)').matches ? 'mobile' : 'desktop';
  const clamp = (n, lo, hi) => Math.max(lo, Math.min(n, hi));
  let panel, drag;
  function place(rect) {
    if (!rect) {
      delete panel.dataset.placed;
      return;
    }
    const width = Math.min(rect.width, innerWidth);
    const height = Math.min(rect.height, innerHeight);
    const x = clamp(rect.x, 0, innerWidth - width);
    const y = clamp(rect.y, 0, innerHeight - height);
    panel.style.setProperty('--wk-x', `${x}px`);
    panel.style.setProperty('--wk-y', `${y}px`);
    panel.style.setProperty('--wk-w', `${width}px`);
    panel.style.setProperty('--wk-h', `${height}px`);
    panel.dataset.placed = '';
  }
  function adjust(rect, edge, dx, dy) {
    let {x, y, width, height, right, bottom} = rect;
    if (!edge) {
      x += dx;
      y += dy;
    } else {
      const minW = Math.min(320, width), minH = Math.min(240, height);
      if (edge.includes('w')) x = clamp(x + dx, 0, right - minW);
      if (edge.includes('n')) y = clamp(y + dy, 0, bottom - minH);
      if (edge.includes('e')) right = clamp(right + dx, x + minW, innerWidth);
      if (edge.includes('s')) bottom = clamp(bottom + dy, y + minH, innerHeight);
      width = right - x;
      height = bottom - y;
    }
    place({x, y, width, height});
  }
  function reset() {
    delete layouts[mode()];
    place(null);
  }
  function finish() {
    if (!drag) return;
    const {id, handle} = drag;
    drag = null;
    delete panel.dataset.dragging;
    if (handle.hasPointerCapture(id)) handle.releasePointerCapture(id);
    if (panel.hasAttribute('data-placed')) layouts[mode()] = panel.getBoundingClientRect();
  }
  function mount(next) {
    finish();
    panel = next;
    if (!panel) return;
    place(layouts[mode()]);
    if (!panel.querySelector('.wk-grip')) {
      for (const edge of ['n','s','w','e','nw','ne','sw','se']) {
        const handle = document.createElement('span');
        handle.className = 'wk-grip';
        handle.dataset.edge = edge;
        handle.style.cursor = edge + '-resize';
        handle.title = '드래그로 크기 조절';
        panel.append(handle);
      }
    }
    const on = (name, fn) => panel.addEventListener(name, fn, opts);
    const isBar = target => target.closest('.st-key-wiki_reader_bar') && !target.closest('button');
    on('pointerdown', e => {
      const edge = e.target.dataset.edge;
      if (!e.isPrimary || e.button !== 0 || drag || (!edge && !isBar(e.target))) return;
      const handle = e.target;
      handle.setPointerCapture(e.pointerId);
      drag = {handle, id:e.pointerId, edge, x:e.clientX, y:e.clientY, rect:panel.getBoundingClientRect()};
      panel.dataset.dragging = edge || 'move';
    });
    on('pointermove', e => {
      if (drag?.id === e.pointerId) adjust(drag.rect, drag.edge, e.clientX-drag.x, e.clientY-drag.y);
    });
    on('lostpointercapture', e => { if (drag?.id === e.pointerId) finish(); });
    on('dblclick', e => { if (isBar(e.target)) reset(); });
    on('keydown', e => {
      if (!e.target.matches('.wk-context')) return;
      if (e.key === 'Home') reset();
      else {
        const delta = {ArrowLeft:[-16,0], ArrowRight:[16,0], ArrowUp:[0,-16], ArrowDown:[0,16]}[e.key];
        if (!delta) return;
        adjust(panel.getBoundingClientRect(), e.shiftKey ? 'se' : '', ...delta);
        layouts[mode()] = panel.getBoundingClientRect();
      }
      e.preventDefault();
    });
  }
  window.addEventListener('resize', () => {
    if (panel) {
      finish();
      place(layouts[mode()]);
    }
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
    const next = document.querySelector('.st-key-wiki_reader');
    if (next !== panel) mount(next);
    const body = panel?.querySelector('.st-key-wiki_reader_body');
    const article = body?.querySelector('[class*="st-key-wiki_reading_"]');
    if (article && body.dataset.article !== article.className) {
      body.dataset.article = article.className;
      body.scrollTop = 0;
    }
  }
  syncReader();
  const observer = new MutationObserver(syncReader);
  observer.observe(document.body, {childList:true, subtree:true});
  const dispose = () => {
    finish();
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
            st.markdown(
                '<div class="wk-context" role="status" tabindex="0" '
                'title="드래그 또는 방향키로 이동 · Shift+방향키로 크기 조절 · 더블클릭 또는 Home으로 초기화">'
                f'{escape(title)}</div>', unsafe_allow_html=True,
            )
            st.button("닫기", icon=":material/close:", key="wiki_reader_close", on_click=close, help="닫기 (Esc)")
        _render_body(options, kind, target, snapshot, ontology, on_open)


def _render_body(options, kind, target, snapshot, ontology, on_open) -> None:
    with st.container(key="wiki_reader_body"):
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
