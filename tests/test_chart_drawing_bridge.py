from __future__ import annotations

import sqlite3

import pytest

pytest.importorskip("streamlit")
from dashboard import chart_drawing_bridge as bridge  # noqa: E402


def test_shared_drawings_are_scoped_and_clear_survives_reopen(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENT_CONSOLE_DB", str(tmp_path / "drawings.sqlite3"))
    key = "^GSPC:price"
    doc = {"v": 1, "coordinates": "time-price", "shapes": [{"name": "tool-line", "x0": "2026-03-05", "y0": 91}],
           "anns": [], "vwaps": []}
    request = {"key": key, "op": "save", "doc": doc, "requestId": "test:1", "version": 0}
    assert bridge._snapshot(key, request)["ack"] == {"key": key, "op": "save", "requestId": "test:1", "version": 1}
    assert bridge._snapshot(key)["doc"] == doc
    assert bridge._snapshot("^GSPC:pct")["doc"] is None
    assert bridge._snapshot("MSFT:price", request)["ack"]["error"]
    assert bridge._snapshot("MSFT:price")["doc"] is None
    assert bridge._snapshot(key, {**request, "doc": {**doc, "shapes": [None]}})["ack"]["error"]
    assert bridge._snapshot(key)["doc"] == doc
    cleared = {**doc, "shapes": []}
    assert bridge._snapshot(key, {**request, "doc": cleared})["ack"]["conflict"]
    assert bridge._snapshot(key)["doc"] == doc
    bridge._snapshot(key, {**request, "doc": cleared, "version": 1})
    assert bridge._snapshot(key)["doc"] == cleared


def test_failed_database_access_never_reports_success_or_empty(monkeypatch):
    def locked(*args, **kwargs):
        raise sqlite3.OperationalError("database locked")

    key = "005930.KS:price"
    monkeypatch.setattr(bridge.storage, "get_chart_drawing_snapshot", locked)
    monkeypatch.setattr(bridge.storage, "save_chart_drawing_snapshot", locked)
    assert bridge._snapshot(key)["error"]
    doc = {"v": 1, "coordinates": "time-price", "shapes": [], "anns": [], "vwaps": []}
    ack = bridge._snapshot(key, {"key": key, "op": "save", "doc": doc, "requestId": "test:2"})["ack"]
    assert ack["requestId"] == "test:2" and ack["error"]
