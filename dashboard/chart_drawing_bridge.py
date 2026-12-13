"""Keep the price chart mounted while its Streamlit fragment saves drawings."""
from __future__ import annotations

import logging
import sqlite3
from functools import lru_cache

import streamlit as st

from agent_console import storage

WORKSPACE = "ticker"
_COMPONENT_KEY = "chart_drawing_bridge"
_RESPONSE = "_chart_drawing_response"
_LOG = logging.getLogger(__name__)

# Respond to either mount order. Saves go through the server; a local echo
# would report success even when the database write failed.
_BRIDGE_JS = """
export default function({setTriggerValue, data}) {
  // Streamlit can re-run the renderer without unmounting the previous one.
  // Only the latest chart may reply, even on an A → B → A symbol switch.
  const active = Symbol.for('stock-report.price-chart-bridge');
  window[active]?.();
  const {key, doc, error, ack} = data;
  const respond = detail => window.dispatchEvent(new CustomEvent('tn:drawing-response', {detail}));
  const load = {key, op:'load', doc, error};
  function onRequest({detail}) {
    if (detail?.key !== key) return;
    if (detail.op === 'load' && !error) respond(load);
    else if (detail.op === 'save' || detail.op === 'load') setTriggerValue('request', detail);
  }
  window.addEventListener('tn:drawing-request', onRequest);
  respond(load);
  if (ack) respond(ack);
  const dispose = () => {
    window.removeEventListener('tn:drawing-request', onRequest);
    if (window[active] === dispose) delete window[active];
  };
  window[active] = dispose;
  return dispose;
}
"""


def _valid_doc(doc: object) -> bool:
    if not isinstance(doc, dict) or doc.get("v") != 1 or doc.get("coordinates") != "time-price":
        return False
    for name in ("shapes", "anns"):
        items = doc.get(name)
        if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
            return False
    anchors = doc.get("vwaps")
    return isinstance(anchors, list) and all(isinstance(ms, (int, float)) for ms in anchors)


def _snapshot(key: str, request: dict | None = None) -> dict:
    data = {"key": key, "doc": None, "ack": None, "error": False}
    saving = request is not None and request.get("op") == "save"
    try:
        if saving:
            data["ack"] = {"key": key, "op": "save", "requestId": request.get("requestId")}
            if request.get("key") != key or not _valid_doc(request.get("doc")):
                raise ValueError("invalid drawing request")
            row = storage.save_chart_drawing_snapshot(WORKSPACE, key, request["doc"], source="chart_bridge")
        else:
            row = storage.get_chart_drawing_snapshot(WORKSPACE, key)
        # An explicitly cleared document must supersede another device's cached drawings.
        if row is not None:
            data["doc"] = row["drawing"]
    except (sqlite3.Error, OSError, ValueError, RuntimeError):
        _LOG.exception("Chart drawing snapshot failed for %s", key)
        data["error"] = True
        if saving:
            data["ack"]["error"] = True
    return data


def _on_request(key: str) -> None:
    request = st.session_state[_COMPONENT_KEY].request
    st.session_state[_RESPONSE] = _snapshot(key, request)


@lru_cache(maxsize=1)
def _component(runtime):
    # Registration belongs to a running Streamlit runtime.
    return st.components.v2.component("chart_drawing_bridge", js=_BRIDGE_JS)


@st.fragment
def render(store_key: str) -> None:
    data = st.session_state.pop(_RESPONSE, None)
    if not data or data["key"] != store_key:
        data = _snapshot(store_key)
    _component(st.runtime.get_instance())(
        key=_COMPONENT_KEY, data=data, on_request_change=lambda: _on_request(store_key),
    )
