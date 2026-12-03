"""Verified source identity, independent of collection deliveries and wiki routing."""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import TypedDict
from urllib.parse import urlsplit, urlunsplit

from agent_console import shared_memory
from reports import raw_archive
from reports.evidence_cards import event_to_evidence_card
from reports.source_publishers import publisher

PROTOCOL_VERSION = 1
MAX_SOURCE_ARTICLE_CHARS = 20_000   # longer bodies compile only through the chunk pipeline


def full_body_source_class(article: dict) -> str:
    """Return a narrowly recognized non-editorial full-body source class."""
    if article.get("text_complete") is not True:
        return ""
    content_kind = str(article.get("content_kind") or "").lower()
    scope = str(article.get("source_text_scope") or "").lower()
    provenance = str(article.get("provenance") or "").lower()
    try:
        parsed = urlsplit(str(article.get("url") or ""))
    except ValueError:
        return ""
    if parsed.scheme != "https" or parsed.fragment or parsed.username or parsed.password:
        return ""
    if provenance == "youtube_tracker" or provenance.startswith("youtube_tracker:"):
        youtube_watch = (
            parsed.netloc.lower() == "www.youtube.com"
            and parsed.path == "/watch"
            and re.fullmatch(r"v=[A-Za-z0-9_-]{11}", parsed.query) is not None
        )
        youtube_short = (
            parsed.netloc.lower() == "youtu.be"
            and not parsed.query
            and re.fullmatch(r"/[A-Za-z0-9_-]{11}/?", parsed.path) is not None
        )
        if (
            (youtube_watch or youtube_short)
            and content_kind in {"video_transcript", "transcript", "analysis"}
            and scope in {"corrected_transcript", "video_transcript", "extracted_text"}
        ):
            return "youtube_creator"
        return ""
    if parsed.query:
        return ""

    if content_kind in {"community_signal", "analysis", "news", "earnings", "info", "breaking", "premarket",
                        "broker_comment"}:
        telegram = re.fullmatch(r"telegram:([a-z0-9_]+)", provenance)
        message = re.fullmatch(r"/(?:s/)?([a-z0-9_]+)/\d+/?", parsed.path, re.I)
        if (telegram and parsed.netloc.lower() == "t.me" and message
                and telegram.group(1).lower() == message.group(1).lower()
                and scope in {"article_fulltext", "public_message", "extracted_text"}):
            # 증권사가 운영하는 채널의 글은 커뮤니티 전달 글과 다른 등급으로 다룬다 (source_publishers).
            return "sell_side" if publisher(provenance)["role"] == "sell_side" else "community"
        if (provenance in {"arca", "arca:stock"} and parsed.netloc.lower() == "arca.live"
                and re.fullmatch(r"/b/stock/\d+/?", parsed.path)
                and scope in {"article_fulltext", "authorized_article", "rendered_article", "extracted_text"}):
            return "community"

    if (content_kind in {"unknown", "series_notes"} and provenance == "fred"
            and parsed.netloc.lower() == "fred.stlouisfed.org"
            and re.fullmatch(r"/series/[A-Za-z0-9_-]+/?", parsed.path)
            and scope in {"series_notes", "extracted_text"}):
        return "fred_series_notes"
    return ""


def article_is_eligible(article: dict) -> bool:
    """Whether a complete body may be compiled: a recognized full-body class or a complete editorial text."""
    if not str(article.get("text") or "").strip():
        return False
    url = str(article.get("url") or "").strip()
    if len(url) > shared_memory.ARTIFACT_REF_MAX_CHARS:
        return False
    if not (url or str(article.get("evidence_id") or "").strip()):
        return False
    provenance = str(article.get("provenance") or "").lower()
    # Provider-specific provenance must not fall through to editorial validation.
    if provenance.split(":", 1)[0] in {"arca", "telegram", "fred", "youtube_tracker"}:
        return bool(full_body_source_class(article))
    if url:
        try:
            parsed = urlsplit(url)
            if (parsed.scheme not in {"https", "http"} or not parsed.hostname
                    or parsed.username or parsed.password):
                return False
        except ValueError:
            return False
    return (
        str(article.get("content_kind") or "").lower() in {"article", "news", "report", "analysis"}
        and str(article.get("source_text_scope") or "").lower()
        in {"article_fulltext", "source_event_body", "extracted_text", "ocr_extracted_text", "attached_source_body"}
    )


class SourceRevision(TypedDict):
    revision_id: str
    protocol_version: int
    provider: str
    canonical_url: str
    raw_sha256: str
    text_sha256: str
    scope: str
    provenance_class: str
    body: str
    title: str
    published_at: str
    collected_at: str
    ingested_at: str
    raw_ref: str
    text_ref: str
    manifest_ref: str
    observed_evidence_ids: list[str]
    role: str
    content_kind: str


class DiscoveryResult(TypedDict):
    eligible: list[SourceRevision]
    unavailable: list[dict]
    pending_chunking: list[dict]


class SourceGateError(ValueError):
    def __init__(self, reason: str, *, details: dict | None = None):
        super().__init__(reason)
        self.reason = reason
        self.details = details or {}


def _hash_json(payload: dict) -> str:
    data = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _provider(value: object) -> str:
    provider = str(value or "").strip().lower()
    return {"saveticker_article": "saveticker", "arca:stock": "arca"}.get(provider, provider)


def _canonical_url(value: object) -> str:
    try:
        url = urlsplit(str(value or ""))
        if (url.scheme != "https" or not url.hostname or url.username or url.password
                or url.fragment or url.port not in (None, 443)):
            raise ValueError()
        return urlunsplit(("https", url.netloc.lower(), url.path, url.query, ""))
    except ValueError as exc:
        raise SourceGateError("source_url_invalid") from exc


def _archive_path(value: object, directory: str) -> Path:
    try:
        path = Path(str(value or "")).expanduser().resolve()
        roots = [raw_archive.reports_root() / directory]
        if os.getenv("WIKI_SOURCE_ALLOW_PRIVATE", "0") == "1":
            roots.append(raw_archive.reports_root() / "private-sources" / directory)
        if not any(path.is_relative_to(root.resolve()) for root in roots):
            raise ValueError()
        return path
    except (ValueError, OSError, RuntimeError) as exc:
        raise SourceGateError("archive_path_invalid") from exc


def build_revision(event: dict, *, now: datetime, allow_chunking: bool = False) -> SourceRevision:
    raw_path = _archive_path(event.get("raw_path"), "raw")
    text_path = _archive_path(event.get("text_path"), "text")
    manifest_path = _archive_path(event.get("manifest_path"), "raw")
    manifest_text = raw_archive.read_raw_text(manifest_path)
    try:
        manifest = json.loads(manifest_text) if manifest_text else None
        if not isinstance(manifest, dict):
            raise ValueError()
    except (ValueError, TypeError) as exc:
        raise SourceGateError("manifest_unavailable") from exc
    for field, path, directory in (("raw_path", raw_path, "raw"),
                                   ("text_path", text_path, "text"),
                                   ("manifest_path", manifest_path, "raw")):
        if _archive_path(manifest.get(field), directory) != path:
            raise SourceGateError("manifest_path_mismatch")

    provider = _provider(event.get("source"))
    manifest_provider = _provider(manifest.get("source"))
    if not provider or not (
        provider == manifest_provider
        or provider.startswith("telegram:") and manifest_provider == "telegram"
        or provider.startswith("youtube_tracker:") and manifest_provider == "youtube_tracker"
    ):
        raise SourceGateError("provider_mismatch")
    url = _canonical_url(event.get("url"))
    if url != _canonical_url(manifest.get("source_url") or manifest.get("url")):
        raise SourceGateError("url_mismatch")
    scope = str(manifest.get("source_text_scope") or manifest.get("extraction_scope") or "")
    event_scope = str(event.get("source_text_scope") or event.get("extraction_scope") or scope)
    if not scope or event_scope != scope:
        raise SourceGateError("scope_mismatch")
    complete = (manifest.get("text_complete") is True or
                manifest.get("body_coverage") in {"full", "complete"} or
                manifest.get("fulltext_status") == "full")
    if (not complete or manifest.get("text_complete") is False or
            manifest.get("body_coverage") in {"preview", "partial", "truncated"}):
        raise SourceGateError("body_incomplete")
    try:
        expires = datetime.fromisoformat(str(manifest["expires_at"]).replace("Z", "+00:00"))
        if expires.tzinfo is None or now.tzinfo is None:
            raise ValueError()
    except (KeyError, ValueError, TypeError) as exc:
        raise SourceGateError("expiry_unverifiable") from exc
    if expires <= now:
        raise SourceGateError("raw_expired")

    raw = raw_archive.read_raw_artifact(raw_path)
    if not isinstance(raw, bytes):
        raise SourceGateError("raw_unavailable")
    raw_hash = hashlib.sha256(raw).hexdigest()
    if manifest.get("sha256") != raw_hash or event.get("raw_sha256", raw_hash) != raw_hash:
        raise SourceGateError("raw_hash_mismatch")
    text_bytes = raw_archive.read_raw_artifact(text_path)
    if not isinstance(text_bytes, bytes):
        raise SourceGateError("text_unavailable")
    try:
        body = text_bytes.decode("utf-8")
    except UnicodeError as exc:
        raise SourceGateError("text_encoding_invalid") from exc
    if not body.strip():
        raise SourceGateError("text_unavailable")
    text_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()
    if any(owner.get("text_sha256", text_hash) != text_hash for owner in (event, manifest)):
        raise SourceGateError("text_hash_mismatch")
    scan = body.lower() + "\n" + raw[:100000].decode("utf-8", errors="ignore").lower()
    if re.search(r"cf-chl-|cf-mitigated|cloudflare challenge|just a moment|"
                 r"(?:sign|log)\s*in to (continue|read)|"
                 r"\uB85C\uADF8\uC778\s*\uD6C4\s*(\uC774\uC6A9|\uC5F4\uB78C)", scan):
        raise SourceGateError("reauth_required")

    classification = event.get("classification")
    classified_kind = classification.get("kind") if isinstance(classification, dict) else None
    if provider.startswith("telegram:") and scope == "public_message":
        default_kind = "community_signal"
    elif (provider == "youtube_tracker" or provider.startswith("youtube_tracker:")) and scope in {
        "corrected_transcript", "video_transcript"
    }:
        default_kind = "video_transcript"
    else:
        default_kind = "article"
    content_kind = str(event.get("content_kind") or event.get("kind") or classified_kind or default_kind)
    parsed_url = urlsplit(url)
    if provider in {"saveticker", "saveticker_report_pdf"} and (
            parsed_url.hostname not in {"saveticker.com", "www.saveticker.com"} or
            parsed_url.query or
            provider == "saveticker" and not re.fullmatch(r"/news/[A-Za-z0-9_-]+/?", parsed_url.path)):
        raise SourceGateError("source_class_ineligible")
    article_scope = "article_fulltext" if scope in {"authorized_article", "rendered_article"} else scope
    article = {"text": body, "url": url, "provenance": provider,
               "text_complete": True, "content_kind": content_kind,
               "source_text_scope": article_scope}
    if provider == "fred" and content_kind == "series_notes":
        article["content_kind"] = "series_notes"
    if not article_is_eligible(article):
        raise SourceGateError("source_class_ineligible")
    source_class = full_body_source_class(article) or (
        "ocr_report" if scope == "ocr_extracted_text" else "editorial")
    identity = {"protocol_version": PROTOCOL_VERSION, "provider": provider,
                "canonical_url": url, "raw_sha256": raw_hash, "text_sha256": text_hash,
                "scope": scope, "provenance_class": source_class}
    revision: SourceRevision = {
        **identity, "revision_id": _hash_json(identity), "body": body,
        "title": str(event.get("title") or manifest.get("title") or ""),
        "published_at": str(event.get("published_at") or ""),
        "collected_at": str(event.get("source_collected_at") or event.get("collected_at") or ""),
        "ingested_at": str(event.get("collected_at") or manifest.get("fetched_at") or ""),
        "raw_ref": str(raw_path), "text_ref": str(text_path), "manifest_ref": str(manifest_path),
        "observed_evidence_ids": [event_to_evidence_card(event, now=now).id], "role": "support",
        "content_kind": content_kind,
    }
    if len(body) > MAX_SOURCE_ARTICLE_CHARS and not allow_chunking:
        raise SourceGateError("source_budget_exceeded", details={k: v for k, v in revision.items() if k != "body"})
    return revision


def discover_revisions(events: list[dict], *, now: datetime,
                       evidence_roles: dict[str, str] | None = None,
                       allow_chunking: bool = False) -> DiscoveryResult:
    result: DiscoveryResult = {"eligible": [], "unavailable": [], "pending_chunking": []}
    groups: dict[tuple[str, str], SourceRevision] = {}
    for event in events:
        evidence_id = event_to_evidence_card(event, now=now).id
        try:
            revision = build_revision(event, now=now, allow_chunking=allow_chunking)
        except SourceGateError as exc:
            item = {"discovery_id": evidence_id, "reason": exc.reason,
                    "observed_evidence_ids": [evidence_id], **exc.details}
            result["pending_chunking" if exc.reason == "source_budget_exceeded" else "unavailable"].append(item)
            continue
        except (OSError, UnicodeError) as exc:
            result["unavailable"].append({"discovery_id": evidence_id,
                                          "observed_evidence_ids": [evidence_id],
                                          "reason": "archive_read_failed"})
            continue
        role = (evidence_roles or {}).get(evidence_id, "support")
        if role not in {"support", "conflict"}:
            raise ValueError("evidence_role_invalid")
        revision["role"] = role
        key = (revision["revision_id"], role)
        if key in groups:
            groups[key]["observed_evidence_ids"] = list(dict.fromkeys(
                [*groups[key]["observed_evidence_ids"], evidence_id]))
        else:
            groups[key] = revision
    result["eligible"] = list(groups.values())
    return result
