"""구글 드라이브의 주식 유튜버 트래커(raw/ + wiki/)를 소스 수집·LLM 위키 파이프라인에 연결한다.

설계 원칙:
- 원본 보존: Drive `raw/*.txt` 바이트를 그대로 `raw_archive` 불변 원본(`raw_path`)으로 저장한다.
- 요약본 재투입 금지(`config/wiki-maintainer.md`): 매칭되는 `wiki/*.md`가 있더라도
  `## 1. 문맥 교정 전문`만 추출해 자막 오탈자·숫자 오류를 줄이고, `## 2. 요약 및 핵심 정리`
  이후의 외부 LLM 요약은 절대 본문(`text_path`)으로 쓰지 않는다.
- 증분·변경 감지: `youtube_tracker_seen.json`에 `(raw_id, raw_modified, wiki_id, wiki_modified)`를
  기록해 중복 다운로드를 막되, 뒤늦게 `wiki/*.md` 교정본이 올라오거나 수정되면 자동으로 재수집한다.
- 무의존 OAuth: `googleapiclient` 없이 표준 `requests`만으로 OAuth2 토큰 갱신(원자적 0600 저장)과
  Google Drive REST v3 조회·다운로드를 수행하며, 토큰·시크릿은 로그나 예외에 남기지 않는다.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import requests
import yaml

import safe_io
from reports import source_collector
from reports.source_exceptions import SourceProviderUnavailable

logger = logging.getLogger(__name__)

DRIVE_API_BASE = "https://www.googleapis.com/drive/v3"
DEFAULT_TOKEN_URI = "https://oauth2.googleapis.com/token"
DEFAULT_ACCOUNT = "personal2"
DEFAULT_FOLDER_NAME = "주식 유튜버 tracker"

SEEN_FILE = "youtube_tracker_seen.json"
SEEN_DAYS = 180
RAW_TTL_DAYS = 60
BODY_MAX = 6000          # 이벤트 캐시에 싣는 본문; 전체 전문은 보관 파일(text_path)에 있다.
MIN_TEXT = 120           # 이보다 짧으면 자막 없는 영상/빈 파일로 보고 건너뛴다.
MAX_BYTES = 2_000_000    # 텍스트 파일 1건당 크기 상한 (2 MiB)
MAX_FILES_PER_FOLDER = 200
TOKEN_REFRESH_SKEW_SECONDS = 120

_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_FILENAME_RE = re.compile(
    r"^(?P<date>\d{4}-\d{2}-\d{2})_(?P<channel>[^_]+)_(?P<slug>.+)_(?P<video_id>[A-Za-z0-9_-]{11})$"
)
_TRAILING_VID_RE = re.compile(r"_([A-Za-z0-9_-]{11})$")
_ISO_EMBEDDED_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:Z|[+-]\d{2}:\d{2}))\b")
_UTC_PUBLISHED_RE = re.compile(r"(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2})(?::(\d{2}))?\s*UTC\b", re.I)
_KST_PUBLISHED_RE = re.compile(r"(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2})(?::(\d{2}))?\s*(?:KST|한국시간)\b", re.I)
_DATE_ONLY_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_RAW_HEADER_RE = re.compile(r"^(제목|채널|게시일|URL|영상\s*길이|수집일|비고)\s*:\s*(.*)$")
_RAW_SECTION_RE = re.compile(r"^===\s*(.+?)\s*===$")
_CORRECTED_HEADING_RE = re.compile(r"^##\s*1\.\s*.*$")
_H2_HEADING_RE = re.compile(r"^##\s+")
_FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.S)


def resolve_token_path(token_path: Path | str | None = None) -> Path:
    explicit = str(token_path or os.getenv("YOUTUBE_TRACKER_GDRIVE_TOKEN_PATH") or "").strip()
    if explicit:
        return Path(explicit).expanduser()
    account = str(os.getenv("YOUTUBE_TRACKER_GDRIVE_ACCOUNT") or DEFAULT_ACCOUNT).strip() or DEFAULT_ACCOUNT
    return Path.home() / ".hermes" / "google_accounts" / account / "google_token.json"


def _escape_drive_query(value: str) -> str:
    return str(value or "").replace("\\", "\\\\").replace("'", "\\'")


def _parse_iso_utc(value: object) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _atomic_write_secret_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    safe_io.atomic_write_json(str(path), data)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _load_and_refresh_token(
    token_path: Path,
    *,
    force_refresh: bool = False,
    now: datetime | None = None,
    post=requests.post,
) -> str:
    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    with safe_io.file_write_lock(str(token_path)):
        try:
            payload = json.loads(token_path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise SourceProviderUnavailable(
                "youtube_tracker Google token file not found",
                availability="disabled",
            ) from exc
        except (OSError, ValueError) as exc:
            raise SourceProviderUnavailable(
                "youtube_tracker Google token file unreadable",
                availability="error",
            ) from exc
        if not isinstance(payload, dict):
            raise SourceProviderUnavailable(
                "youtube_tracker Google token payload invalid",
                availability="error",
            )

        access_token = str(payload.get("token") or payload.get("access_token") or "").strip()
        expiry = _parse_iso_utc(payload.get("expiry"))
        needs_refresh = (
            force_refresh
            or not access_token
            or expiry is None
            or expiry <= now_utc + timedelta(seconds=TOKEN_REFRESH_SKEW_SECONDS)
        )
        if not needs_refresh:
            return access_token

        refresh_token = str(payload.get("refresh_token") or "").strip()
        client_id = str(payload.get("client_id") or "").strip()
        client_secret = str(payload.get("client_secret") or "").strip()
        token_uri = str(payload.get("token_uri") or DEFAULT_TOKEN_URI).strip() or DEFAULT_TOKEN_URI
        if not (refresh_token and client_id and client_secret):
            if access_token and not force_refresh:
                return access_token
            raise SourceProviderUnavailable(
                "youtube_tracker OAuth refresh credentials incomplete",
                availability="error",
            )

        try:
            resp = post(
                token_uri,
                data={
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token",
                },
                timeout=15,
            )
        except requests.RequestException as exc:
            raise SourceProviderUnavailable(
                f"youtube_tracker OAuth token refresh failed: {type(exc).__name__}",
                availability="error",
            ) from exc

        status_code = getattr(resp, "status_code", None)
        if status_code != 200:
            raise SourceProviderUnavailable(
                f"youtube_tracker OAuth token refresh HTTP {status_code or 'error'}",
                availability="error",
                status_code=status_code if isinstance(status_code, int) else None,
            )
        try:
            refreshed = resp.json()
        except ValueError as exc:
            raise SourceProviderUnavailable(
                "youtube_tracker OAuth refresh returned invalid JSON",
                availability="error",
            ) from exc
        new_token = str((refreshed or {}).get("access_token") or "").strip()
        if not new_token:
            raise SourceProviderUnavailable(
                "youtube_tracker OAuth refresh returned empty access_token",
                availability="error",
            )
        expires_in = int((refreshed or {}).get("expires_in") or 3600)
        updated = dict(payload)
        updated["token"] = new_token
        updated["expiry"] = (now_utc + timedelta(seconds=max(60, expires_in))).strftime("%Y-%m-%dT%H:%M:%SZ")
        if refreshed.get("refresh_token"):
            updated["refresh_token"] = str(refreshed["refresh_token"])
        _atomic_write_secret_json(token_path, updated)
        return new_token


class _DriveClient:
    """Google Drive REST v3 read-only client with automatic single-shot 401 refresh."""

    def __init__(self, token_path: Path, *, now: datetime | None = None,
                 get=requests.get, post=requests.post):
        self._token_path = token_path
        self._now = now
        self._get = get
        self._post = post
        self._token = _load_and_refresh_token(token_path, now=now, post=post)

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}", **source_collector.PLAIN_HEADERS}

    def get_json(self, path: str, *, params: dict[str, Any] | None = None) -> dict[str, Any]:
        url = f"{DRIVE_API_BASE}{path}"
        for attempt in range(2):
            resp = self._get(url, headers=self._headers(), params=params, timeout=20)
            if resp.status_code == 401 and attempt == 0:
                self._token = _load_and_refresh_token(
                    self._token_path, force_refresh=True, now=self._now, post=self._post
                )
                continue
            if resp.status_code != 200:
                raise SourceProviderUnavailable(
                    f"Google Drive API HTTP {resp.status_code} on {path}",
                    availability="error",
                    status_code=resp.status_code,
                )
            data = resp.json()
            if not isinstance(data, dict):
                raise SourceProviderUnavailable(f"Google Drive API invalid JSON on {path}")
            return data
        raise SourceProviderUnavailable(f"Google Drive API unauthorized on {path}", status_code=401)

    def download_bytes(self, file_id: str, *, max_bytes: int = MAX_BYTES) -> bytes:
        url = f"{DRIVE_API_BASE}/files/{file_id}"
        for attempt in range(2):
            with self._get(
                url,
                headers=self._headers(),
                params={"alt": "media", "supportsAllDrives": "true"},
                timeout=30,
                stream=True,
            ) as resp:
                if resp.status_code == 401 and attempt == 0:
                    self._token = _load_and_refresh_token(
                        self._token_path, force_refresh=True, now=self._now, post=self._post
                    )
                    continue
                if resp.status_code != 200:
                    raise SourceProviderUnavailable(
                        f"Google Drive download HTTP {resp.status_code} for {file_id}",
                        availability="error",
                        status_code=resp.status_code,
                    )
                declared = str(resp.headers.get("Content-Length") or "")
                if declared.isdigit() and int(declared) > max_bytes:
                    raise ValueError(f"drive_file_too_large:{declared}")
                buf = bytearray()
                for chunk in resp.iter_content(chunk_size=65536):
                    if not chunk:
                        continue
                    buf.extend(chunk)
                    if len(buf) > max_bytes:
                        raise ValueError(f"drive_file_too_large:>{max_bytes}")
                return bytes(buf)
        raise SourceProviderUnavailable(f"Google Drive download unauthorized for {file_id}", status_code=401)


def _find_tracker_folder_id(client: _DriveClient, *, folder_id: str = "", folder_name: str = DEFAULT_FOLDER_NAME) -> str:
    if folder_id.strip():
        return folder_id.strip()
    target = folder_name.strip()
    if not target:
        raise SourceProviderUnavailable("youtube_tracker folder name is empty", availability="disabled")
    q = (
        "mimeType = 'application/vnd.google-apps.folder' and trashed = false "
        f"and name contains '{_escape_drive_query(target)}'"
    )
    data = client.get_json(
        "/files",
        params={
            "q": q,
            "fields": "files(id,name,modifiedTime)",
            "orderBy": "modifiedTime desc",
            "pageSize": 25,
            "includeItemsFromAllDrives": "true",
            "supportsAllDrives": "true",
        },
    )
    files = data.get("files") or []
    exact = [row for row in files if str(row.get("name") or "").strip().lower() == target.lower()]
    chosen = exact[0] if exact else (files[0] if files else None)
    if not chosen or not chosen.get("id"):
        raise SourceProviderUnavailable(
            f"youtube_tracker Drive folder not found: {target}",
            availability="error",
        )
    return str(chosen["id"])


def _find_child_folder_id(client: _DriveClient, parent_id: str, child_name: str) -> str | None:
    q = (
        f"'{_escape_drive_query(parent_id)}' in parents "
        "and mimeType = 'application/vnd.google-apps.folder' and trashed = false"
    )
    data = client.get_json(
        "/files",
        params={
            "q": q,
            "fields": "files(id,name,modifiedTime)",
            "orderBy": "modifiedTime desc",
            "pageSize": 50,
            "includeItemsFromAllDrives": "true",
            "supportsAllDrives": "true",
        },
    )
    target = child_name.strip().lower()
    for row in data.get("files") or []:
        if str(row.get("name") or "").strip().lower() == target and row.get("id"):
            return str(row["id"])
    return None


def _list_folder_files(client: _DriveClient, folder_id: str, *, suffix: str) -> list[dict[str, Any]]:
    q = (
        f"'{_escape_drive_query(folder_id)}' in parents "
        "and mimeType != 'application/vnd.google-apps.folder' and trashed = false"
    )
    items: list[dict[str, Any]] = []
    page_token: str | None = None
    suffix_low = suffix.lower()
    while len(items) < MAX_FILES_PER_FOLDER:
        params: dict[str, Any] = {
            "q": q,
            "fields": "nextPageToken,files(id,name,mimeType,size,modifiedTime,md5Checksum)",
            "orderBy": "modifiedTime desc",
            "pageSize": min(100, MAX_FILES_PER_FOLDER - len(items)),
            "includeItemsFromAllDrives": "true",
            "supportsAllDrives": "true",
        }
        if page_token:
            params["pageToken"] = page_token
        data = client.get_json("/files", params=params)
        for row in data.get("files") or []:
            name = str(row.get("name") or "")
            if name.lower().endswith(suffix_low) and row.get("id"):
                items.append(row)
        page_token = data.get("nextPageToken")
        if not page_token:
            break
    return items


def extract_video_id(*candidates: object) -> str:
    """Return canonical 11-char YouTube video ID from an ID, URL, or tracker filename."""
    for candidate in candidates:
        text = str(candidate or "").strip()
        if not text:
            continue
        if _VIDEO_ID_RE.fullmatch(text):
            return text
        if "://" in text:
            try:
                parsed = urlsplit(text)
            except ValueError:
                parsed = None
            if parsed is not None:
                host = (parsed.hostname or "").lower()
                if host in {"youtube.com", "www.youtube.com", "m.youtube.com"}:
                    if parsed.path.rstrip("/") == "/watch":
                        vid = (parse_qs(parsed.query).get("v") or [""])[0].strip()
                        if _VIDEO_ID_RE.fullmatch(vid):
                            return vid
                    else:
                        match = re.fullmatch(r"/(?:shorts|live|embed)/([A-Za-z0-9_-]{11})/?", parsed.path)
                        if match:
                            return match.group(1)
                elif host == "youtu.be":
                    vid = parsed.path.strip("/").split("/", 1)[0]
                    if _VIDEO_ID_RE.fullmatch(vid):
                        return vid
        stem = Path(text).stem
        match = _TRAILING_VID_RE.search(stem)
        if match:
            return match.group(1)
    return ""


def canonical_youtube_url(video_id: str) -> str:
    if not _VIDEO_ID_RE.fullmatch(str(video_id or "")):
        return ""
    return f"https://www.youtube.com/watch?v={video_id}"


def clean_channel_name(value: object) -> str:
    text = str(value or "").replace("\x00", " ").replace(":", " ").replace("/", " ").replace("\\", " ")
    text = " ".join(text.split()).strip()
    return text[:60]


def parse_published_at(value: object, *, fallback_date: str = "") -> str:
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return dt.isoformat(timespec="seconds")
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=source_collector.KST).isoformat(timespec="seconds")
    text = str(value or "").strip()
    if text:
        match = _ISO_EMBEDDED_RE.search(text)
        if match:
            parsed_iso = _parse_iso_utc(match.group(1))
            if parsed_iso is not None:
                return parsed_iso.isoformat(timespec="seconds")
        match = _UTC_PUBLISHED_RE.search(text)
        if match:
            day_s, hm_s, sec_s = match.group(1), match.group(2), match.group(3) or "00"
            return f"{day_s}T{hm_s}:{sec_s}+00:00"
        match = _KST_PUBLISHED_RE.search(text)
        if match:
            day_s, hm_s, sec_s = match.group(1), match.group(2), match.group(3) or "00"
            return f"{day_s}T{hm_s}:{sec_s}+09:00"
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.isoformat(timespec="seconds")
        except ValueError:
            pass
        match = _DATE_ONLY_RE.search(text)
        if match:
            return f"{match.group(1)}T00:00:00+09:00"
    if fallback_date and re.fullmatch(r"\d{4}-\d{2}-\d{2}", fallback_date):
        return f"{fallback_date}T00:00:00+09:00"
    return ""


def parse_raw_transcript(raw_text: str, *, filename: str = "") -> dict[str, Any]:
    """Parse `raw/*.txt` header metadata and verbatim transcript body."""
    headers: dict[str, str] = {}
    sections: dict[str, list[str]] = {}
    current_section: str | None = None
    body_lines: list[str] = []

    for line in (raw_text or "").splitlines():
        sec_match = _RAW_SECTION_RE.match(line.strip())
        if sec_match:
            current_section = sec_match.group(1).strip()
            sections.setdefault(current_section, [])
            continue
        if current_section is None:
            hdr_match = _RAW_HEADER_RE.match(line.strip())
            if hdr_match:
                key = re.sub(r"\s+", "", hdr_match.group(1))
                headers[key] = hdr_match.group(2).strip()
                continue
            body_lines.append(line)
        else:
            sections[current_section].append(line)

    transcript_lines: list[str] = []
    description_lines: list[str] = []
    for sec_name, lines in sections.items():
        if "자막" in sec_name or "전문" in sec_name or "transcript" in sec_name.lower():
            transcript_lines.extend(lines)
        elif "설명" in sec_name or "description" in sec_name.lower():
            description_lines.extend(lines)
        else:
            transcript_lines.extend(lines)

    transcript = "\n".join(transcript_lines).strip()
    if not transcript:
        transcript = "\n".join(body_lines).strip() or (raw_text or "").strip()

    stem = Path(filename).stem if filename else ""
    fn_match = _FILENAME_RE.match(stem)
    fn_date = fn_match.group("date") if fn_match else ""
    fn_channel = fn_match.group("channel") if fn_match else ""
    fn_title = fn_match.group("slug").replace("-", " ") if fn_match else ""

    video_id = extract_video_id(headers.get("URL"), filename)
    return {
        "title": headers.get("제목") or fn_title or stem,
        "channel": clean_channel_name(headers.get("채널") or fn_channel),
        "published_raw": headers.get("게시일") or "",
        "published_at": parse_published_at(headers.get("게시일"), fallback_date=fn_date),
        "url": canonical_youtube_url(video_id) or headers.get("URL") or "",
        "video_id": video_id,
        "duration": headers.get("영상길이") or "",
        "collected_raw": headers.get("수집일") or "",
        "note": headers.get("비고") or "",
        "description": "\n".join(description_lines).strip(),
        "transcript": transcript,
        "fallback_date": fn_date,
    }


def parse_wiki_corrected_transcript(markdown: str) -> dict[str, Any]:
    """Extract frontmatter and ONLY `## 1. 문맥 교정 전문` from tracker `wiki/*.md`.

    `## 2. 요약 및 핵심 정리` and all later sections are strictly discarded so external
    LLM summaries never enter our LLM Wiki as source text.
    """
    text = str(markdown or "")
    meta: dict[str, Any] = {}
    body = text
    fm_match = _FRONTMATTER_RE.match(text)
    if fm_match:
        try:
            loaded = yaml.safe_load(fm_match.group(1))
            if isinstance(loaded, dict):
                meta = loaded
        except yaml.YAMLError:
            meta = {}
        body = text[fm_match.end():]

    collecting = False
    collected: list[str] = []
    for line in body.splitlines():
        stripped = line.strip()
        if not collecting:
            if _CORRECTED_HEADING_RE.match(stripped):
                collecting = True
            continue
        if _H2_HEADING_RE.match(stripped):
            break
        collected.append(line)

    corrected = "\n".join(collected).strip()
    return {"meta": meta, "corrected_transcript": corrected}


def build_extracted_transcript(
    raw_text: str,
    wiki_markdown: str | None = None,
    *,
    filename: str = "",
) -> dict[str, Any]:
    """Combine immutable raw metadata with lossless full transcript text (never summary)."""
    raw_info = parse_raw_transcript(raw_text, filename=filename)
    wiki_info = parse_wiki_corrected_transcript(wiki_markdown) if wiki_markdown else {"meta": {}, "corrected_transcript": ""}
    meta = wiki_info["meta"]

    video_id = extract_video_id(meta.get("video_id"), meta.get("url"), raw_info["video_id"], raw_info["url"], filename)
    canonical_url = canonical_youtube_url(video_id)
    channel = clean_channel_name(meta.get("channel") or raw_info["channel"])
    title = " ".join(str(meta.get("title") or raw_info["title"] or "").split()).strip()
    published_at = parse_published_at(
        raw_info["published_raw"] or meta.get("published"),
        fallback_date=raw_info["fallback_date"],
    )
    if not published_at:
        published_at = parse_published_at(meta.get("published"), fallback_date=raw_info["fallback_date"])

    raw_transcript = raw_info["transcript"].strip()
    corrected = wiki_info["corrected_transcript"].strip()
    # Guard: only accept `## 1. 문맥 교정 전문` if it is a complete transcript, not a truncated stub.
    min_corrected_len = max(MIN_TEXT, int(len(raw_transcript) * 0.45)) if raw_transcript else MIN_TEXT
    use_corrected = bool(corrected and len(corrected) >= min_corrected_len)

    transcript_body = corrected if use_corrected else raw_transcript
    scope = "corrected_transcript" if use_corrected else "video_transcript"
    transcript_source = "wiki_corrected" if use_corrected else "raw_asr"

    header_lines = [
        f"제목: {title}" if title else "",
        f"채널: {channel}" if channel else "",
        f"게시일: {raw_info['published_raw'] or published_at}" if (raw_info["published_raw"] or published_at) else "",
        f"URL: {canonical_url}" if canonical_url else "",
    ]
    header_block = "\n".join(line for line in header_lines if line)
    extracted_text = f"{header_block}\n\n{transcript_body}".strip() if header_block else transcript_body

    raw_tags = meta.get("tags") if isinstance(meta.get("tags"), list) else []
    tags = [str(tag).strip() for tag in raw_tags if str(tag).strip()]

    return {
        "video_id": video_id,
        "canonical_url": canonical_url,
        "channel": channel,
        "title": title,
        "published_at": published_at,
        "tags": tags,
        "duration": raw_info["duration"],
        "scope": scope,
        "transcript_source": transcript_source,
        "transcript_chars": len(transcript_body),
        "extracted_text": extracted_text,
    }


def _pair_drive_files(
    raw_files: list[dict[str, Any]],
    wiki_files: list[dict[str, Any]],
) -> list[tuple[dict[str, Any], dict[str, Any] | None]]:
    wiki_by_stem: dict[str, dict[str, Any]] = {}
    wiki_by_vid: dict[str, dict[str, Any]] = {}
    for wf in wiki_files:
        name = str(wf.get("name") or "")
        stem = Path(name).stem
        if stem and stem not in wiki_by_stem:
            wiki_by_stem[stem] = wf
        vid = extract_video_id(name)
        if vid and vid not in wiki_by_vid:
            wiki_by_vid[vid] = wf

    pairs: list[tuple[dict[str, Any], dict[str, Any] | None]] = []
    for rf in raw_files:
        name = str(rf.get("name") or "")
        stem = Path(name).stem
        vid = extract_video_id(name)
        matched = wiki_by_stem.get(stem) or (wiki_by_vid.get(vid) if vid else None)
        pairs.append((rf, matched))
    return pairs


def _load_seen(cache_dir: Path, now: datetime) -> dict[str, dict[str, Any]]:
    try:
        seen = json.loads((cache_dir / SEEN_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(seen, dict):
        return {}
    cutoff = (now - timedelta(days=SEEN_DAYS)).isoformat()
    return {
        key: row for key, row in seen.items()
        if isinstance(row, dict) and str(row.get("at") or "") >= cutoff
    }


def _pair_signature(raw_file: dict[str, Any], wiki_file: dict[str, Any] | None) -> dict[str, str]:
    return {
        "raw_id": str(raw_file.get("id") or ""),
        "raw_modified": str(raw_file.get("modifiedTime") or ""),
        "wiki_id": str((wiki_file or {}).get("id") or ""),
        "wiki_modified": str((wiki_file or {}).get("modifiedTime") or ""),
    }


def _build_event(
    parsed: dict[str, Any],
    raw_bytes: bytes,
    raw_file: dict[str, Any],
    wiki_file: dict[str, Any] | None,
    *,
    folder_id: str,
    now: datetime,
) -> dict[str, Any]:
    from reports.raw_archive import save_extracted_text, save_raw_artifact

    channel = parsed["channel"]
    source = f"youtube_tracker:{channel}" if channel else "youtube_tracker"
    title_core = parsed["title"] or parsed["video_id"]
    event_title = f"[{channel}] {title_core}" if channel else title_core
    event_title = event_title[:200]
    canonical_url = parsed["canonical_url"]
    extracted_text = parsed["extracted_text"]
    scope = parsed["scope"]

    record = save_raw_artifact(
        source="youtube_tracker",
        kind="text",
        fetched_at=now,
        title=event_title,
        url=canonical_url,
        payload=raw_bytes,
        suffix=".txt",
        ttl_days=RAW_TTL_DAYS,
    )
    coverage = {
        "text_complete": True,
        "fulltext_status": "full",
        "body_coverage": "full",
        "extraction_scope": scope,
        "source_text_scope": scope,
        "transport": "google_drive_youtube_tracker",
    }
    record.update(coverage)
    save_extracted_text(record, extracted_text)
    text_sha256 = hashlib.sha256(extracted_text.encode("utf-8")).hexdigest()

    scan_head = f"{event_title}\n{extracted_text[:12000]}"
    tags = list(dict.fromkeys([
        *parsed["tags"],
        *source_collector._extract_news_tags(f"{event_title}\n{extracted_text[:BODY_MAX]}"),
    ]))
    return {
        "source": source,
        "source_url": f"https://drive.google.com/file/d/{raw_file['id']}/view",
        "title": event_title,
        "url": canonical_url,
        "published_at": parsed["published_at"],
        "channel": channel,
        "video_id": parsed["video_id"],
        "kind": "video_transcript",
        "content_kind": "video_transcript",
        "body_raw": extracted_text[:BODY_MAX],
        "body": extracted_text[:source_collector.TELEGRAM_BODY_MAX],
        "body_excerpt": extracted_text[:500],
        "text_chars": len(extracted_text),
        "tickers": source_collector._mention_tickers(scan_head),
        "tags": tags,
        "duration": parsed["duration"],
        "transcript_source": parsed["transcript_source"],
        "drive_folder_id": folder_id,
        "drive_raw_file_id": str(raw_file.get("id") or ""),
        "drive_wiki_file_id": str((wiki_file or {}).get("id") or ""),
        "raw_path": record["raw_path"],
        "text_path": record["text_path"],
        "manifest_path": record["manifest_path"],
        "raw_sha256": record["sha256"],
        "text_sha256": text_sha256,
        "raw_source": record["source"],
        **coverage,
    }


def fetch_youtube_tracker_events(
    *,
    cache_dir: Path | str | None = None,
    token_path: Path | str | None = None,
    folder_id: str | None = None,
    folder_name: str | None = None,
    limit: int | None = None,
    now: datetime | None = None,
    get=requests.get,
    post=requests.post,
) -> list[dict[str, Any]]:
    """구글 드라이브 주식 유튜버 트래커에서 신규·갱신된 영상을 수집해 이벤트 목록을 돌려준다."""
    source_collector._LAST_ERRORS.pop("youtube_tracker", None)
    source_collector._SOURCE_AVAILABILITY.pop("youtube_tracker", None)

    if os.getenv("YOUTUBE_TRACKER_ENABLED", "1") == "0":
        source_collector._SOURCE_AVAILABILITY["youtube_tracker"] = {
            "availability": "disabled",
            "availability_reason": "YOUTUBE_TRACKER_ENABLED=0",
        }
        return []

    resolved_token = resolve_token_path(token_path)
    if not resolved_token.exists():
        source_collector._SOURCE_AVAILABILITY["youtube_tracker"] = {
            "availability": "disabled",
            "availability_reason": "google_token_not_configured",
        }
        return []

    now = (now or datetime.now(source_collector.KST)).astimezone(source_collector.KST)
    if cache_dir is not None:
        cache_dir = Path(cache_dir)
    elif os.getenv("STOCK_REPORT_REPORTS_DIR"):
        cache_dir = Path(os.getenv("STOCK_REPORT_REPORTS_DIR")).expanduser() / "source-cache"
    else:
        cache_dir = Path(source_collector.DEFAULT_CACHE_DIR)
    limit = int(os.getenv("YOUTUBE_TRACKER_PER_RUN", "8")) if limit is None else max(1, int(limit))
    resolved_folder_id = str(folder_id if folder_id is not None else os.getenv("YOUTUBE_TRACKER_GDRIVE_FOLDER_ID", "")).strip()
    resolved_folder_name = str(
        folder_name if folder_name is not None else os.getenv("YOUTUBE_TRACKER_GDRIVE_FOLDER_NAME", DEFAULT_FOLDER_NAME)
    ).strip() or DEFAULT_FOLDER_NAME

    client = _DriveClient(resolved_token, now=now, get=get, post=post)
    root_folder_id = _find_tracker_folder_id(client, folder_id=resolved_folder_id, folder_name=resolved_folder_name)
    raw_folder_id = _find_child_folder_id(client, root_folder_id, "raw")
    if not raw_folder_id:
        raise SourceProviderUnavailable(
            f"youtube_tracker missing 'raw' child folder under {root_folder_id}",
            availability="error",
        )
    wiki_folder_id = _find_child_folder_id(client, root_folder_id, "wiki")

    raw_files = _list_folder_files(client, raw_folder_id, suffix=".txt")
    wiki_files = _list_folder_files(client, wiki_folder_id, suffix=".md") if wiki_folder_id else []
    pairs = _pair_drive_files(raw_files, wiki_files)

    seen = _load_seen(cache_dir, now)
    events: list[dict[str, Any]] = []
    attempts = 0
    seen_changed = False

    for raw_file, wiki_file in pairs:
        if len(events) >= limit or attempts >= limit * 3:
            break
        raw_name = str(raw_file.get("name") or "")
        seen_key = extract_video_id(raw_name) or str(raw_file.get("id") or "")
        sig = _pair_signature(raw_file, wiki_file)
        prev = seen.get(seen_key)
        if (isinstance(prev, dict)
                and prev.get("status") == "ok"
                and all(prev.get(k) == v for k, v in sig.items())):
            continue

        attempts += 1
        status = "error"
        channel = ""
        title = ""
        try:
            raw_bytes = client.download_bytes(str(raw_file["id"]))
            raw_text = raw_bytes.decode("utf-8", errors="replace")
            wiki_md: str | None = None
            if wiki_file and wiki_file.get("id"):
                try:
                    wiki_bytes = client.download_bytes(str(wiki_file["id"]))
                    wiki_md = wiki_bytes.decode("utf-8", errors="replace")
                except Exception as exc:
                    logger.warning("youtube_tracker wiki 교정본 다운로드 실패 (%s): %s", raw_name, exc)

            parsed = build_extracted_transcript(raw_text, wiki_md, filename=raw_name)
            channel = parsed["channel"]
            title = parsed["title"]
            if not parsed["video_id"] or not parsed["canonical_url"]:
                status = "no_video_id"
            elif parsed["transcript_chars"] < MIN_TEXT:
                status = "no_text"
            else:
                events.append(_build_event(parsed, raw_bytes, raw_file, wiki_file, folder_id=root_folder_id, now=now))
                status = "ok"
        except Exception as exc:
            logger.warning("youtube_tracker 수집 실패 %s: %s", raw_name, exc)
            source_collector._note_error("youtube_tracker", f"{raw_name}: {type(exc).__name__}")
            status = f"error:{type(exc).__name__}"

        seen[seen_key] = {
            **sig,
            "at": now.isoformat(timespec="seconds"),
            "status": status,
            "channel": channel,
            "title": title[:120],
        }
        seen_changed = True

    if seen_changed:
        cache_dir.mkdir(parents=True, exist_ok=True)
        safe_io.atomic_write_json(str(cache_dir / SEEN_FILE), seen)

    return [source_collector._classify_event(event) for event in events]
