"""구글 드라이브 주식 유튜버 트래커 → 소스 수집·LLM 위키 파이프라인 연동 테스트 (무네트워크)."""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from agent_console import wiki_ontology as wo
from reports import (
    raw_archive,
    source_collector as sc,
    source_pipeline,
    source_publishers,
    wiki_distillation as wd,
    wiki_source_compiler,
    wiki_source_revision,
    youtube_tracker as yt,
)
from reports.evidence_cards import event_to_evidence_card
from scripts import run_public_wiki_pilot as pilot

KST = timezone(timedelta(hours=9))
NOW = datetime(2026, 11, 29, 18, 0, tzinfo=KST)

SAMPLE_RAW = """\
제목: 피터 틸, 85만주 폭풍 매수!
채널: 수페TV
게시일: 2026-11-28 06:00 UTC (한국시간 2026-11-28 15:00)
URL: https://www.youtube.com/watch?v=Ra-qF3LVTyo
영상 길이: 16:08
수집일: 2026-11-29 03:20 KST
비고: YouTube ASR 자막 원문 (교정·요약은 wiki 폴더 참조)

=== 영상 설명란 ===
구독과 좋아요 부탁드립니다.

=== 자막 전문 (자동 생성, 타임스탬프 없음) ===
안녕하세요 수페입니다. 피터 틸이 13F 공시에서 엔비디아 지분을 줄이고 테슬라와 애플 그리고 마이크로소프트로 포트폴리오를 재편했습니다.
이 영상에서는 13F 보고서의 보유 주식 수량 변화와 데이터센터 전력 수요 그리고 AI 인프라 밸류에이션 리스크를 구체적으로 살펴봅니다.
"""

SAMPLE_WIKI = """\
---
title: "피터 틸, 85만주 폭풍 매수!"
channel: "수페TV"
published: "2026-11-28"
url: "https://www.youtube.com/watch?v=Ra-qF3LVTyo"
video_id: "Ra-qF3LVTyo"
tags: [피터틸, 13F, NVDA, TSLA, MSFT]
---

# 피터 틸, 85만주 폭풍 매수!

## 1. 문맥 교정 전문

〔0:01〕 안녕하세요 수페입니다. 피터 틸의 틸 매크로 13F 공시에서 엔비디아(NVDA) 보유 지분을 전량 정리하고 테슬라(TSLA)·애플(AAPL)·마이크로소프트(MSFT) 비중을 높였습니다.
〔1:20〕 이번 공시에서 신규 편입된 종목의 매수 수량은 85만 주 수준이며, AI 인프라 투자 사이클과 데이터센터 밸류에이션 부담이 핵심 배경으로 언급됩니다.

※ 교정 메모: 디행 → D램, 손정이 → 손정의

## 2. 요약 및 핵심 정리

### 절대 위키에 재투입되면 안 되는 외부 LLM 요약 문구
- 외부요약전용마커_DO_NOT_INGEST_SUMMARY
"""


class _FakeResp:
    def __init__(self, status=200, json_data=None, body=b"", headers=None):
        self.status_code = status
        self._json = json_data
        self._body = body
        self.headers = headers or {}

    def json(self):
        if self._json is None:
            raise ValueError("not json")
        return self._json

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def iter_content(self, chunk_size=65536):
        if self._body:
            yield self._body


@pytest.fixture(autouse=True)
def isolate_collector_globals(monkeypatch):
    monkeypatch.setattr(sc, "_LAST_ERRORS", {})
    monkeypatch.setattr(sc, "_SOURCE_AVAILABILITY", {})
    monkeypatch.setattr(sc, "_LAST_APPEND_STATS", {})
    monkeypatch.delenv("YOUTUBE_TRACKER_ENABLED", raising=False)
    monkeypatch.delenv("YOUTUBE_TRACKER_GDRIVE_FOLDER_ID", raising=False)
    monkeypatch.delenv("YOUTUBE_TRACKER_GDRIVE_FOLDER_NAME", raising=False)


def _write_token(path: Path, *, expired: bool = False) -> Path:
    expiry = (NOW - timedelta(hours=1)) if expired else (NOW + timedelta(hours=1))
    payload = {
        "token": "old-access-token" if expired else "valid-access-token",
        "refresh_token": "refresh-secret-token",
        "token_uri": "https://oauth2.googleapis.com/token",
        "client_id": "test-client-id",
        "client_secret": "test-client-secret",
        "scopes": ["https://www.googleapis.com/auth/drive"],
        "expiry": expiry.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _drive_stub(
    *,
    root_id="root-folder-1",
    raw_id="raw-folder-1",
    wiki_id="wiki-folder-1",
    raw_files=None,
    wiki_files=None,
    blobs=None,
    require_token=None,
):
    raw_files = raw_files if raw_files is not None else []
    wiki_files = wiki_files if wiki_files is not None else []
    blobs = blobs if blobs is not None else {}
    calls: list[tuple[str, dict]] = []

    def get(url, headers=None, params=None, timeout=20, stream=False):
        params = params or {}
        calls.append((url, dict(params)))
        if require_token and (headers or {}).get("Authorization") != f"Bearer {require_token}":
            return _FakeResp(401, {"error": "unauthorized"})
        if url.endswith("/drive/v3/files"):
            q = str(params.get("q") or "")
            if "name contains" in q:
                return _FakeResp(200, {"files": [{"id": root_id, "name": "주식 유튜버 tracker "}]})
            if f"'{root_id}' in parents" in q:
                children = [{"id": raw_id, "name": "raw"}]
                if wiki_id:
                    children.append({"id": wiki_id, "name": "wiki"})
                return _FakeResp(200, {"files": children})
            if f"'{raw_id}' in parents" in q:
                return _FakeResp(200, {"files": raw_files})
            if wiki_id and f"'{wiki_id}' in parents" in q:
                return _FakeResp(200, {"files": wiki_files})
            return _FakeResp(200, {"files": []})
        for fid, data in blobs.items():
            if url.endswith(f"/drive/v3/files/{fid}") and params.get("alt") == "media":
                return _FakeResp(200, body=data, headers={"Content-Length": str(len(data))})
        return _FakeResp(404, {"error": "not found"})

    return get, calls


def test_parse_wiki_strictly_excludes_section_two_summary():
    parsed = yt.build_extracted_transcript(
        SAMPLE_RAW,
        SAMPLE_WIKI,
        filename="2026-11-28_수페TV_피터-틸-85만주-폭풍-매수_Ra-qF3LVTyo.txt",
    )
    assert parsed["video_id"] == "Ra-qF3LVTyo"
    assert parsed["canonical_url"] == "https://www.youtube.com/watch?v=Ra-qF3LVTyo"
    assert parsed["channel"] == "수페TV"
    assert parsed["published_at"] == "2026-11-28T06:00:00+00:00"
    assert yt.parse_published_at(
        "2026-11-29 (KST 2026-11-29 15:03, UTC 2026-11-29T06:03:33+00:00)"
    ) == "2026-11-29T06:03:33+00:00"
    assert parsed["scope"] == "corrected_transcript"
    assert parsed["transcript_source"] == "wiki_corrected"
    assert "틸 매크로 13F 공시" in parsed["extracted_text"]
    assert "외부요약전용마커_DO_NOT_INGEST_SUMMARY" not in parsed["extracted_text"]
    assert "## 2. 요약 및 핵심 정리" not in parsed["extracted_text"]
    assert set(parsed["tags"]) >= {"피터틸", "NVDA", "TSLA", "MSFT"}


def test_falls_back_to_raw_transcript_when_wiki_absent_or_truncated():
    no_wiki = yt.build_extracted_transcript(
        SAMPLE_RAW, None, filename="2026-11-28_수페TV_피터-틸-85만주-폭풍-매수_Ra-qF3LVTyo.txt"
    )
    assert no_wiki["scope"] == "video_transcript"
    assert no_wiki["transcript_source"] == "raw_asr"
    assert "13F 보고서의 보유 주식 수량 변화" in no_wiki["extracted_text"]

    truncated_wiki = "---\ntitle: test\n---\n## 1. 문맥 교정 전문\n짧은 요약\n## 2. 요약 및 핵심 정리\n본문\n"
    short_wiki = yt.build_extracted_transcript(
        SAMPLE_RAW, truncated_wiki, filename="2026-11-28_수페TV_피터-틸-85만주-폭풍-매수_Ra-qF3LVTyo.txt"
    )
    assert short_wiki["scope"] == "video_transcript"
    assert short_wiki["transcript_source"] == "raw_asr"


def test_missing_token_returns_empty_and_marks_disabled(tmp_path):
    events = yt.fetch_youtube_tracker_events(
        cache_dir=tmp_path / "cache",
        token_path=tmp_path / "missing_token.json",
        now=NOW,
    )
    assert events == []
    assert sc._SOURCE_AVAILABILITY["youtube_tracker"]["availability"] == "disabled"


def test_expired_token_refreshes_atomically_and_recovers_on_401(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCK_REPORT_REPORTS_DIR", str(tmp_path / "reports"))
    token_path = _write_token(tmp_path / "google_token.json", expired=True)
    posts: list[dict] = []

    def post(url, data=None, timeout=15):
        posts.append({"url": url, "grant_type": (data or {}).get("grant_type")})
        return _FakeResp(200, {"access_token": "fresh-token-xyz", "expires_in": 3600})

    get, _ = _drive_stub(
        raw_files=[{
            "id": "raw-1",
            "name": "2026-11-28_수페TV_피터-틸-85만주-폭풍-매수_Ra-qF3LVTyo.txt",
            "modifiedTime": "2026-11-29T03:00:00Z",
        }],
        wiki_files=[{
            "id": "wiki-1",
            "name": "2026-11-28_수페TV_피터-틸-85만주-폭풍-매수_Ra-qF3LVTyo.md",
            "modifiedTime": "2026-11-29T03:05:00Z",
        }],
        blobs={
            "raw-1": SAMPLE_RAW.encode("utf-8"),
            "wiki-1": SAMPLE_WIKI.encode("utf-8"),
        },
        require_token="fresh-token-xyz",
    )

    events = yt.fetch_youtube_tracker_events(
        cache_dir=tmp_path / "cache",
        token_path=token_path,
        now=NOW,
        get=get,
        post=post,
    )
    assert len(posts) == 1
    assert len(events) == 1
    saved_token = json.loads(token_path.read_text(encoding="utf-8"))
    assert saved_token["token"] == "fresh-token-xyz"
    assert (os.stat(token_path).st_mode & 0o777) == 0o600


def test_fetch_dedupes_seen_and_refetches_when_wiki_corrected_arrives(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCK_REPORT_REPORTS_DIR", str(tmp_path / "reports"))
    token_path = _write_token(tmp_path / "google_token.json")
    cache = tmp_path / "cache"
    raw_file = {
        "id": "raw-1",
        "name": "2026-11-28_수페TV_피터-틸-85만주-폭풍-매수_Ra-qF3LVTyo.txt",
        "modifiedTime": "2026-11-29T03:00:00Z",
    }

    # 1차: raw만 올라온 상태
    get1, _ = _drive_stub(raw_files=[raw_file], wiki_files=[], blobs={"raw-1": SAMPLE_RAW.encode("utf-8")})
    events1 = yt.fetch_youtube_tracker_events(cache_dir=cache, token_path=token_path, now=NOW, get=get1)
    assert len(events1) == 1
    assert events1[0]["extraction_scope"] == "video_transcript"
    assert events1[0]["source"] == "youtube_tracker:수페TV"
    assert events1[0]["wiki_eligible"] is True
    assert events1[0]["classification"]["perspective"] == "youtube_creator"
    assert sc.append_events(events1, cache_dir=cache, now=NOW) == 1

    # 2차: 변경 없음 → 중복 다운로드/이벤트 0
    events2 = yt.fetch_youtube_tracker_events(cache_dir=cache, token_path=token_path, now=NOW, get=get1)
    assert events2 == []

    # 3차: 뒤늦게 wiki 교정본 업로드 → 자동 재수집 + 당일 캐시 업그레이드
    wiki_file = {
        "id": "wiki-1",
        "name": "2026-11-28_수페TV_피터-틸-85만주-폭풍-매수_Ra-qF3LVTyo.md",
        "modifiedTime": "2026-11-29T04:00:00Z",
    }
    get3, _ = _drive_stub(
        raw_files=[raw_file],
        wiki_files=[wiki_file],
        blobs={"raw-1": SAMPLE_RAW.encode("utf-8"), "wiki-1": SAMPLE_WIKI.encode("utf-8")},
    )
    events3 = yt.fetch_youtube_tracker_events(cache_dir=cache, token_path=token_path, now=NOW, get=get3)
    assert len(events3) == 1
    assert events3[0]["extraction_scope"] == "corrected_transcript"
    assert sc.append_events(events3, cache_dir=cache, now=NOW) == 1
    # raw 파일은 원본 바이트 그대로 불변 보존
    assert Path(events3[0]["raw_path"]).read_bytes() == SAMPLE_RAW.encode("utf-8")
    assert "외부요약전용마커_DO_NOT_INGEST_SUMMARY" not in Path(events3[0]["text_path"]).read_text(encoding="utf-8")


def test_source_pipeline_persists_dynamic_channel_sources_and_tracks_health(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCK_REPORT_REPORTS_DIR", str(tmp_path / "reports"))
    token_path = _write_token(tmp_path / "google_token.json")
    cache = tmp_path / "cache"
    get, _ = _drive_stub(
        raw_files=[{
            "id": "raw-1",
            "name": "2026-11-28_수페TV_피터-틸-85만주-폭풍-매수_Ra-qF3LVTyo.txt",
            "modifiedTime": "2026-11-29T03:00:00Z",
        }],
        wiki_files=[{
            "id": "wiki-1",
            "name": "2026-11-28_수페TV_피터-틸-85만주-폭풍-매수_Ra-qF3LVTyo.md",
            "modifiedTime": "2026-11-29T03:05:00Z",
        }],
        blobs={"raw-1": SAMPLE_RAW.encode("utf-8"), "wiki-1": SAMPLE_WIKI.encode("utf-8")},
    )
    registry = [
        source_pipeline.ProviderSpec(
            "youtube_tracker",
            ("youtube_tracker",),
            "news",
            lambda: yt.fetch_youtube_tracker_events(cache_dir=cache, token_path=token_path, now=NOW, get=get),
        )
    ]

    result = source_pipeline.run_providers(registry=registry, group="news", cache_dir=cache, now=NOW)

    assert result["ok"] is True
    assert result["providers"]["youtube_tracker"]["fetched"] == 1
    assert result["providers"]["youtube_tracker"]["persisted"] == 1
    health = result["health"]["youtube_tracker"]
    assert health["collection_mode"] == "on_demand"
    assert health["last_count"] == 1
    assert health["last_persisted_count"] == 1
    assert health["fetch_success"] is True
    assert health["persist_success"] is True
    assert sc.stale_sources(result["health"], now=NOW + timedelta(days=10)) == []


def test_youtube_tracker_passes_wiki_revision_compiler_distillation_and_pilot_gates(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCK_REPORT_REPORTS_DIR", str(tmp_path / "reports"))
    token_path = _write_token(tmp_path / "google_token.json")
    get, _ = _drive_stub(
        raw_files=[{
            "id": "raw-1",
            "name": "2026-11-28_수페TV_피터-틸-85만주-폭풍-매수_Ra-qF3LVTyo.txt",
            "modifiedTime": "2026-11-29T03:00:00Z",
        }],
        wiki_files=[{
            "id": "wiki-1",
            "name": "2026-11-28_수페TV_피터-틸-85만주-폭풍-매수_Ra-qF3LVTyo.md",
            "modifiedTime": "2026-11-29T03:05:00Z",
        }],
        blobs={"raw-1": SAMPLE_RAW.encode("utf-8"), "wiki-1": SAMPLE_WIKI.encode("utf-8")},
    )
    (event,) = yt.fetch_youtube_tracker_events(cache_dir=tmp_path / "cache", token_path=token_path, now=NOW, get=get)

    # 1) Evidence card
    card = event_to_evidence_card(event, now=NOW)
    assert card.source_type == "youtube_tracker"
    assert card.event_type == "video_transcript"
    assert card.confidence == 0.55

    # 2) Revision gate
    revision = wiki_source_revision.build_revision(event, now=NOW.astimezone(timezone.utc), allow_chunking=True)
    assert revision["provenance_class"] == "youtube_creator"
    assert revision["provider"] == "youtube_tracker:수페tv"
    assert revision["scope"] == "corrected_transcript"
    assert revision["canonical_url"] == "https://www.youtube.com/watch?v=Ra-qF3LVTyo"

    # 3) Pilot / rollout authorization gate (enabled even when WIKI_SOURCE_PIPELINE_ENABLED=0, toggleable)
    monkeypatch.setenv("WIKI_SOURCE_PIPELINE_ENABLED", "0")
    monkeypatch.delenv("YOUTUBE_TRACKER_WIKI_ENABLED", raising=False)
    assert not pilot.is_public(revision)      # Telegram-only pilot invariant stays intact
    assert pilot.source_allowed(revision)
    monkeypatch.setenv("YOUTUBE_TRACKER_WIKI_ENABLED", "0")
    assert not pilot.source_allowed(revision)

    # 4) Compiler prompt attribution & required creator limitation
    prompts: list[str] = []
    quote = "피터 틸의 틸 매크로 13F 공시에서 엔비디아(NVDA) 보유 지분을 전량 정리하고 테슬라(TSLA)·애플(AAPL)·마이크로소프트(MSFT) 비중을 높였습니다."

    def fake_llm(prompt: str) -> str:
        prompts.append(prompt)
        return json.dumps({
            "action": "create",
            "kind": "concept",
            "title": "수페TV 틸 매크로 13F 포트폴리오 변화",
            "body": "수페TV는 틸 매크로 13F 공시에서 엔비디아 지분을 정리하고 테슬라·애플·마이크로소프트 비중을 높였다고 전했다 [S1].",
            "claims": [{
                "text": "수페TV는 틸 매크로 13F 공시에서 엔비디아 지분을 전량 정리하고 테슬라·애플·마이크로소프트 비중을 높였다고 전했다.",
                "as_of": "2026-11-28",
                "scope": "틸 매크로 13F 공시",
                "anchor": {"quote": quote},
                "competing_claim_ids": [],
            }],
            "terms": ["엔비디아", "테슬라", "13F"],
            "limitations": [],
            "skip_reason": None,
        }, ensure_ascii=False)

    compiled = wiki_source_compiler.compile_source(revision, llm_fn=fake_llm)
    assert "YouTube video transcript" in prompts[0]
    assert '"publisher": "수페tv"' in prompts[0]
    assert any("YouTube creator commentary" in item for item in compiled["limitations"])
    assert len(compiled["claims"]) == 1

    # 5) Distillation caps confidence at <= 0.5 and keeps draft status
    article = {
        "evidence_id": card.id,
        "url": revision["canonical_url"],
        "text": revision["body"],
        "text_complete": True,
        "content_kind": "video_transcript",
        "source_text_scope": "corrected_transcript",
        "provenance": revision["provider"],
    }
    payload, outcome, reason = wd._distill_one_with_status(
        {"id": "yt-page", "_require_articles": True, "_source_articles": [article]},
        lambda prompt: json.dumps({
            "action": "create", "kind": "concept", "title": "13F 포지션 변화",
            "summary": "수페TV의 13F 해석", "body": "수페TV는 틸 매크로 13F 변화를 소개했다 [S1].",
            "status": "reviewed", "confidence": 0.95,
        }, ensure_ascii=False),
    )
    assert outcome == "created", reason
    assert payload["status"] == "draft"
    assert payload["confidence"] <= 0.5


def test_long_youtube_transcript_routes_to_chunking_when_over_budget(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCK_REPORT_REPORTS_DIR", str(tmp_path / "reports"))
    long_body = ("증시각도기TV 외국인 수급과 반도체 사이클 분석 문장입니다. " * 700).strip()
    raw_text = (
        "제목: 외국인 투자자들도 이제는 알게 될 거예요\n"
        "채널: 증시각도기TV\n"
        "게시일: 2026-11-29 03:27 UTC\n"
        "URL: https://www.youtube.com/watch?v=eE-L6VJvxUw\n\n"
        "=== 자막 전문 ===\n"
        f"{long_body}\n"
    )
    token_path = _write_token(tmp_path / "google_token.json")
    get, _ = _drive_stub(
        raw_files=[{
            "id": "raw-long",
            "name": "2026-11-29_증시각도기TV_외국인_eE-L6VJvxUw.txt",
            "modifiedTime": "2026-11-29T04:00:00Z",
        }],
        wiki_files=[],
        blobs={"raw-long": raw_text.encode("utf-8")},
    )
    (event,) = yt.fetch_youtube_tracker_events(cache_dir=tmp_path / "cache", token_path=token_path, now=NOW, get=get)
    assert event["text_chars"] > 20_000

    default_disc = wiki_source_revision.discover_revisions([event], now=NOW.astimezone(timezone.utc), allow_chunking=False)
    assert default_disc["eligible"] == []
    assert len(default_disc["pending_chunking"]) == 1

    chunk_disc = wiki_source_revision.discover_revisions([event], now=NOW.astimezone(timezone.utc), allow_chunking=True)
    assert len(chunk_disc["eligible"]) == 1
    assert chunk_disc["eligible"][0]["provenance_class"] == "youtube_creator"


@pytest.mark.parametrize("bad_url", [
    "https://www.youtube.com/watch?v=Ra-qF3LVTyo&token=secret",
    "https://evil.example/watch?v=Ra-qF3LVTyo",
    "https://www.youtube.com/watch?v=short",
    "http://www.youtube.com/watch?v=Ra-qF3LVTyo",
    "https://www.youtube.com/watch?v=Ra-qF3LVTyo#frag",
])
def test_youtube_url_gate_rejects_malformed_or_parameter_smuggled_urls(bad_url):
    article = {
        "evidence_id": "yt-bad",
        "url": bad_url,
        "text": "Some transcript body.",
        "text_complete": True,
        "content_kind": "video_transcript",
        "source_text_scope": "corrected_transcript",
        "provenance": "youtube_tracker:수페tv",
    }
    assert wd._full_body_source_class(article) == ""
    assert not wd._article_is_eligible(article)
    assert not pilot.is_youtube_tracker_source({
        "provider": "youtube_tracker:수페tv",
        "scope": "corrected_transcript",
        "canonical_url": bad_url,
    })


def test_publisher_identity_separates_youtube_channels_and_normalizes_case():
    a = source_publishers.publisher("youtube_tracker:수페TV")
    b = source_publishers.publisher("youtube_tracker:수페tv")
    c = source_publishers.publisher("youtube_tracker:전인구경제연구소")
    assert a["id"] == b["id"] == "youtube:수페tv"
    assert a["role"] == c["role"] == "youtube_creator"
    assert a["id"] != c["id"]
    assert "youtube_creator" in wo.PERSPECTIVES


def test_rollout_selection_gives_untried_youtube_creator_round_robin_turns():
    from scripts import run_public_wiki_rollout as rollout

    sources = [
        *[
            {
                "revision_id": f"sell-{i}",
                "provider": "telegram:kwusa",
                "scope": "public_message",
                "canonical_url": f"https://t.me/kwusa/{i}",
                "published_at": f"2026-11-29T0{i}:00:00+00:00",
            }
            for i in range(1, 6)
        ],
        {
            "revision_id": "yt-1",
            "provider": "youtube_tracker:수페tv",
            "scope": "corrected_transcript",
            "canonical_url": "https://www.youtube.com/watch?v=Ra-qF3LVTyo",
            "published_at": "2026-11-28T06:00:00+00:00",
        },
        {
            "revision_id": "comm-1",
            "provider": "telegram:insidertracking",
            "scope": "public_message",
            "canonical_url": "https://t.me/insidertracking/1",
            "published_at": "2026-11-29T09:00:00+00:00",
        },
    ]
    selected = rollout._balanced(sources, limit=3, served={"키움증권": "2026-11-29T01:00:00+00:00"})
    assert "yt-1" in [row["revision_id"] for row in selected]
    assert selected[0]["revision_id"] == "yt-1"
