"""One approved five-source pilot; defaults to read-only source validation."""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
import re
import shutil

from dotenv import load_dotenv
load_dotenv()   # provider model names and keys — see run_public_wiki_rollout

import safe_io
from agent_console import agent, shared_memory, wiki
from reports import raw_archive, source_collector, wiki_source_pipeline as pipeline, wiki_source_revision
from reports.wiki_source_journal import Journal

APPROVED_REVISIONS = (
    '38a0647521f39d932e255c91dc702c648bdb912a1f4060b6d1a3e746271b30a6',
    'd36f709dd03025e1066d9409857d70a00ea60d7af9653f4daa3b36bbed79db3a',
    '0194f091c31c9d84c02774f74f670f3bce97fb81bad911b555b135bf057ad847',
    '30f69905bbc1c2488e16a7d5cae472f8e80e013625d004c7a2e15f75270707fc',
    '3ce20c82442525f12fd7157a9528dfc82cebee8a72b2f6eafd9245b7b9650cc8',
)


def is_public(source):
    return (str(source.get('provider', '')).startswith('telegram:')
            and source.get('scope') == 'public_message'
            and re.fullmatch(r'https://t\.me/[A-Za-z][A-Za-z0-9_]{3,31}/[0-9]+',
                             str(source.get('canonical_url', ''))) is not None)


def is_youtube_tracker_source(source):
    provider = str(source.get('provider', '')).lower()
    root = provider.split(':', 1)[0]
    return (root == 'youtube_tracker'
            and source.get('scope') in {'corrected_transcript', 'video_transcript', 'extracted_text'}
            and re.fullmatch(
                r'https://(?:www\.youtube\.com/watch\?v=[A-Za-z0-9_-]{11}|youtu\.be/[A-Za-z0-9_-]{11})',
                str(source.get('canonical_url', '')),
            ) is not None)


def source_allowed(source):
    """Authorization policy after build_revision has verified the complete archive."""
    if is_public(source):
        return True
    if is_youtube_tracker_source(source):
        return os.getenv('YOUTUBE_TRACKER_WIKI_ENABLED', '1') != '0'
    if os.getenv('WIKI_SOURCE_PIPELINE_ENABLED', '0') != '1':
        return False
    provider, scope = str(source.get('provider', '')), source.get('scope')
    if provider in {'saveticker', 'saveticker_report_pdf'}:
        return (os.getenv('WIKI_SOURCE_ALLOW_PRIVATE', '0') == '1'
                and scope in {'authorized_article', 'rendered_article', 'article_fulltext',
                              'ocr_extracted_text'})
    return scope in {'article_fulltext', 'rendered_article', 'extracted_text', 'public_message',
                     'ocr_extracted_text', 'series_notes', 'corrected_transcript', 'video_transcript'}


def select_sources(revisions):
    by_id = {source['revision_id']: source for source in revisions if is_public(source)}
    if any(identity not in by_id for identity in APPROVED_REVISIONS):
        raise ValueError('pilot_sources_unavailable')
    return [by_id[identity] for identity in APPROVED_REVISIONS]


def filter_targets(state, allowed):
    result = deepcopy(state)
    result['candidate_ids'] = [identity for identity in result['candidate_ids'] if identity in allowed]
    result['unexamined'] = result['candidate_ids'][:]
    return result


def _only_deletions(current, frozen):
    """``current`` is ``frozen`` with at most a tenth of its characters removed; nothing added or reordered."""
    current, frozen = current.strip(), frozen.strip()
    if len(current) < len(frozen) * 0.9 or len(current) > len(frozen):
        return False
    rest = iter(frozen)
    return all(char in rest for char in current)


def _index_rows(rows):
    """Index records by ID and parent/split relationship so fingerprint checks stay O(1) per page."""
    by_id = {}
    children_by_parent = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        rid = row.get('id')
        if rid is not None:
            by_id.setdefault(rid, []).append(row)
        parent = row.get('parent_page_id')
        if parent:
            children_by_parent.setdefault(parent, []).append(row)
        for tag in row.get('tags') or ():
            if isinstance(tag, str) and tag.startswith('split_from:'):
                children_by_parent.setdefault(tag[len('split_from:'):], []).append(row)
    return by_id, children_by_parent


def _subset_for_page(identity, by_id, children_by_parent):
    subset = []
    seen = set()

    def add(row):
        marker = id(row)
        if marker not in seen:
            seen.add(marker)
            subset.append(row)

    for row in by_id.get(identity, ()):
        add(row)
        for tag in row.get('tags') or ():
            if isinstance(tag, str) and tag.startswith('split_into:'):
                for child in by_id.get(tag[len('split_into:'):], ()):
                    add(child)
    for child in children_by_parent.get(identity, ()):
        add(child)
    return subset


def _matches_receipt_page(identity, batch, rows, *, fingerprint_cache=None):
    """Maintenance may relink a page and delete a few characters of its body, nothing else.

    Rebuilding a record strips the body's blank edges, and the 2026-11-12 style pass removed commas and emoji
    (95 pages, at most 9.5 % of a body). A deletion cannot bring in knowledge the receipt did not hold; an
    added or reordered character, or a changed field, still takes the page out of the public targets.
    """
    expected = batch['expected_after'][identity]
    if fingerprint_cache is not None and identity in fingerprint_cache:
        current_fp = fingerprint_cache[identity]
    else:
        current_fp = wiki._source_fingerprint(identity, rows)
        if fingerprint_cache is not None:
            fingerprint_cache[identity] = current_fp
    if current_fp == expected:
        return True
    originals = {row['id']: row for row in batch['upserts']}

    def committed(row):
        original = originals.get(row['id'])
        if original is None:
            return row
        restored = {**row, 'links': original.get('links', [])}
        if (isinstance(original.get('body'), str) and isinstance(row.get('body'), str)
                and _only_deletions(row['body'], original['body'])):
            restored['body'] = original['body']
        return restored

    return wiki._source_fingerprint(identity, [committed(row) for row in rows]) == expected


def _public_v3_target_ids(journal, allowed_revisions, rows, *, row_index=None, fingerprint_cache=None):
    from reports.wiki_source_notes import pin_source_note
    from reports.wiki_topic_snapshot_context import _same
    from reports.wiki_topic_transaction_v3 import topic_commit_record_v3

    by_id, children_by_parent = row_index if row_index is not None else _index_rows(rows)
    allowed = set()
    for path in sorted((journal.root / 'topic-operations-v3').glob('*.json')):
        try:
            receipt = journal.load_topic_operation_v3(path.stem)
            if not receipt or receipt['stage'] != 'committed':
                continue
            batch = receipt['batch']
            entries = list(batch['source_map'].values())
            revisions = {entry['revision_id'] for entry in entries}
            if (not revisions or not revisions <= allowed_revisions
                    or revisions != set(batch['source_inputs'])):
                continue
            witness = topic_commit_record_v3(batch)
            if not _same(by_id.get(witness['id'], []), [witness]):
                continue
            now = datetime.now(timezone.utc)
            for entry in entries:
                frozen = batch['source_inputs'][entry['revision_id']]
                pin = pin_source_note(frozen['note_id'], journal=journal, now=now)
                if (pin['revision_id'] != entry['revision_id']
                        or pin['canonical_url'] != entry['canonical_url']
                        or any(pin[key] != digest for key, digest in frozen['note_hashes'].items())):
                    raise ValueError('public_topic_source_changed')
            roots = set(batch['target_ids'])
            originals = {row['id']: row for row in batch['upserts']}
            children = {identity for identity, row in originals.items()
                        if row.get('parent_page_id') in roots
                        or any(f'split_from:{root}' in row.get('tags', []) for root in roots)}
            batch_allowed = set()
            for identity in [*sorted(roots), *sorted(children - roots)]:
                matches = by_id.get(identity, [])
                if len(matches) != 1:
                    continue
                row = matches[0]
                # Canonical visibility is always local-only, including public
                # source derivatives; it is not source access classification.
                if (row.get('private', False) is not False or row.get('requires_login', False) is not False):
                    continue
                if identity not in roots and not any(root in batch_allowed and (
                        originals[identity].get('parent_page_id') == root
                        or f'split_from:{root}' in originals[identity].get('tags', [])) for root in roots):
                    continue
                subset = _subset_for_page(identity, by_id, children_by_parent)
                if _matches_receipt_page(identity, batch, subset, fingerprint_cache=fingerprint_cache):
                    batch_allowed.add(identity)
            allowed.update(batch_allowed)
        except (ValueError, KeyError, TypeError, OSError, UnicodeError):
            continue
    return allowed


_OP_RECEIPT_CACHE: dict[tuple[str, int, int], dict | None] = {}
_OP_RECEIPT_CACHE_MAX = 8192
_UPSERT_FIELDS = ('id', 'links', 'body')   # all _matches_receipt_page reads from an upserted row


def _receipt_for_targets(receipt):
    """Keep only what public_target_ids reads.

    A full receipt carries every upserted page with its raw source and claims. On 2026-12-14 the 2,891 cached
    receipts (609 MiB of JSON) took 1.1 GiB in this process and the worker hit its 3 GiB MemoryMax on every run;
    this projection holds the same receipts in about 80 MiB.
    """
    if not isinstance(receipt, dict):
        return receipt
    kept = {key: receipt[key] for key in ('schema_version', 'stage', 'revision_id') if key in receipt}
    if 'batch' in receipt:
        batch = receipt['batch']
        if isinstance(batch, dict):
            kept_batch = {key: batch[key] for key in ('protocol_version', 'target_ids', 'expected_after') if key in batch}
            if 'upserts' in batch:
                upserts = batch['upserts']
                kept_batch['upserts'] = ([{key: row[key] for key in _UPSERT_FIELDS if key in row}
                                          if isinstance(row, dict) else row for row in upserts]
                                         if isinstance(upserts, list) else upserts)
            batch = kept_batch
        kept['batch'] = batch
    return kept


def _read_cached_operation(journal, path):
    try:
        st = path.stat()
    except OSError:
        return None
    key = (str(path), st.st_mtime_ns, st.st_size)
    if key in _OP_RECEIPT_CACHE:
        return _OP_RECEIPT_CACHE[key]
    receipt = _receipt_for_targets(journal._read(path))
    if len(_OP_RECEIPT_CACHE) >= _OP_RECEIPT_CACHE_MAX:
        _OP_RECEIPT_CACHE.clear()
    _OP_RECEIPT_CACHE[key] = receipt
    return receipt


def _operation_mtime(path):
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


def public_target_ids(journal, allowed_revisions=None, *, records=None):
    allowed_revisions = set(APPROVED_REVISIONS) if allowed_revisions is None else set(allowed_revisions)
    allowed = set()
    rows = shared_memory.inspect_records() if records is None else records
    row_index = _index_rows(rows)
    by_id, children_by_parent = row_index
    fingerprint_cache = {}
    for path in sorted((journal.root / 'operations').glob('*.json'), key=_operation_mtime, reverse=True):
        try:
            receipt = _read_cached_operation(journal, path)
            if (not receipt or type(receipt.get('schema_version')) is not int
                    or receipt['schema_version'] != 1):
                continue
            batch = receipt['batch']
            if ('protocol_version' in batch and
                    (type(batch['protocol_version']) is not int or batch['protocol_version'] != 1)):
                continue
            if receipt['stage'] != 'committed' or receipt['revision_id'] not in allowed_revisions:
                continue
            for identity in batch['target_ids']:
                if identity in allowed:
                    continue
                subset = _subset_for_page(identity, by_id, children_by_parent)
                if _matches_receipt_page(identity, batch, subset, fingerprint_cache=fingerprint_cache):
                    allowed.add(identity)
        except (ValueError, KeyError, TypeError, OSError, UnicodeError):
            continue
    # Topic receipts are separate from legacy single-source operations. Their
    # source set and atomic store witness must both remain verifiable.
    for path in (journal.root / 'topic-operations').glob('*.json'):
        try:
            from reports.wiki_topic_context import _verified_source
            from reports.wiki_topic_transaction import _commit_record
            receipt = journal.load_topic_operation(path.stem)
            if (not receipt or type(receipt.get('schema_version')) is not int
                    or receipt['schema_version'] != 2 or receipt['stage'] != 'committed'):
                continue
            batch = receipt['batch']
            if type(batch.get('protocol_version')) is not int or batch['protocol_version'] != 2:
                continue
            entries = list(batch['source_map'].values())
            revisions = {entry['revision_id'] for entry in entries}
            if not revisions or not revisions <= allowed_revisions:
                continue
            now = datetime.now(timezone.utc)
            for entry in entries:
                source, _, source_receipt = _verified_source(journal, entry['revision_id'], now)
                expected = batch['source_hashes'][entry['revision_id']]
                if (source['canonical_url'] != entry['canonical_url']
                        or source['raw_sha256'] != expected['raw_sha256']
                        or source['text_sha256'] != expected['text_sha256']
                        or source_receipt['compile_sha256'] != expected['compile_sha256']):
                    raise ValueError('public_topic_source_changed')
            witness = _commit_record(batch)
            witness_subset = _subset_for_page(witness['id'], by_id, children_by_parent)
            if wiki._source_fingerprint(witness['id'], witness_subset) != wiki._source_fingerprint(witness['id'], [witness]):
                continue
            for identity in batch['target_ids']:
                if identity in allowed:
                    continue
                subset = _subset_for_page(identity, by_id, children_by_parent)
                if _matches_receipt_page(identity, batch, subset, fingerprint_cache=fingerprint_cache):
                    allowed.add(identity)
        except (ValueError, KeyError, TypeError, OSError, UnicodeError):
            continue
    allowed.update(_public_v3_target_ids(journal, allowed_revisions, rows,
                                         row_index=row_index, fingerprint_cache=fingerprint_cache))
    return allowed


def validate_public_targets(targets, journal, allowed_revisions=None, *, records=None, allowed=None):
    rows = shared_memory.inspect_records() if records is None else records
    allowed = public_target_ids(journal, allowed_revisions, records=rows) if allowed is None else allowed
    by_id, children_by_parent = _index_rows(rows)
    def matches(supplied, current):
        if isinstance(supplied, dict):
            return isinstance(current, dict) and all(
                key in current and matches(value, current[key]) for key, value in supplied.items())
        if isinstance(supplied, list):
            return isinstance(current, list) and len(supplied) == len(current) and all(
                matches(left, right) for left, right in zip(supplied, current))
        return supplied == current
    for target in targets:
        if target['page_id'] not in allowed:
            raise ValueError('public_target_changed')
        subset = _subset_for_page(target['page_id'], by_id, children_by_parent)
        current = wiki.semantic_snapshot(target['page_id'], records=subset)
        current.update(title=current['page']['title'], summary=current['page'].get('summary', ''))
        # 'ref' is the router's short label for the candidate, not page content.
        supplied = {key: value for key, value in target.items() if key != 'ref'}
        if target.get('revision_hash') != current['revision_hash'] or not matches(supplied, current):
            raise ValueError('public_target_changed')


def hydrate_public_target(identity, journal, allowed_revisions=None, *, records=None, allowed=None):
    if records is not None:
        by_id, children_by_parent = _index_rows(records)
        snapshot = wiki.semantic_snapshot(identity, records=_subset_for_page(identity, by_id, children_by_parent))
    else:
        snapshot = wiki.semantic_snapshot(identity)
    validate_public_targets([{'page_id': identity, 'revision_hash': snapshot['revision_hash']}],
                            journal, allowed_revisions, records=records, allowed=allowed)
    return snapshot


def verify_repeat(repeat, pages, source_states):
    return (bool(pages) and len(source_states) == 5
            and all(page and page.get('status') == 'draft' for page in pages)
            and all(receipt and receipt.get('compile_state') in {'compiled', 'skipped'} for receipt in source_states)
            and all(repeat.get(field) == 0 for field in
                    ('data_committed', 'compile_failed', 'routing_pending', 'effects_pending', 'stale_base')))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    rows = [row for row in source_collector.load_recent_events(hours=72)
            if str(row.get('source', '')).startswith('telegram:')]
    discovery = wiki_source_revision.discover_revisions(rows, now=datetime.now(timezone.utc), allow_chunking=True)
    sources = select_sources(discovery['eligible'])
    selected_urls = {source['canonical_url'] for source in sources}
    events = [row for row in rows if row.get('url') in selected_urls]
    if not args.apply:
        print(json.dumps({'apply': False, 'verified_sources': len(sources),
                          'revisions': [source['revision_id'] for source in sources]}))
        return 0

    journal = Journal(raw_archive.reports_root() / 'public-wiki-pilot-20261013')
    journal.root.mkdir(parents=True, exist_ok=True)
    run_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    backup = journal.root / 'before-events.jsonl'
    with shared_memory._events_lock():
        if not backup.exists():
            shutil.copyfile(shared_memory._paths()['events'], backup)
    calls = []

    def llm(prompt):
        if prompt.startswith('Compile'):
            metadata = json.loads(prompt.split('\nBEGIN UNTRUSTED SOURCE TEXT\n', 1)[0].splitlines()[-1])
            identity = metadata['revision_id']
        else:
            payload = json.loads(prompt.rsplit('\n', 1)[1])
            identity = payload['compiled']['revision_id']
            validate_public_targets(payload.get('candidates', payload.get('targets', [])), journal)
        if identity not in APPROVED_REVISIONS:
            raise ValueError('pilot_source_not_approved')
        calls.append({'phase': prompt.split(' ', 1)[0], 'revision_id': identity})
        safe_io.atomic_write_json(str(journal.root / 'model-calls' / f'{run_id}.json'), calls)
        print(json.dumps({'phase': calls[-1]['phase'], 'source': APPROVED_REVISIONS.index(identity) + 1,
                          'call': len(calls)}), flush=True)
        response = agent._try_codex_chat(
            'Use only the supplied public evidence. Do not use tools, read files, load memories, or browse. '
            'Return only the requested JSON object.\n' + prompt,
            max_timeout=180, search=False, reasoning_effort='medium', structured_output=True)
        safe_io.atomic_write_json(str(journal.root / 'public-model-responses' / run_id / f'{len(calls):03d}.json'),
                                  {'phase': calls[-1]['phase'], 'revision_id': identity, 'response': response})
        return response

    original_targets = pipeline.discover_targets
    pipeline.discover_targets = lambda compiled, **kwargs: filter_targets(
        original_targets(compiled, **kwargs), public_target_ids(journal))
    pipeline.hydrate_target = lambda identity: hydrate_public_target(identity, journal)
    pipeline.Journal = lambda: journal
    os.environ['AGENT_CONSOLE_QMD_ENABLED'] = '0'
    os.environ['AGENT_CONSOLE_CODEX_SEARCH'] = '0'
    first = pipeline.run(events=events, dry_run=False, llm_fn=llm, source_limit=5)
    print(json.dumps({'first': first, 'model_calls': len(calls)}), flush=True)
    if first['compile_failed'] or first['routing_pending'] or first['effects_pending'] or first['stale_base']:
        safe_io.atomic_write_json(str(journal.root / 'verification.json'), {'first': first, 'calls': calls, 'ok': False})
        return 2
    before_repeat = len(calls)
    repeat = pipeline.run(events=events, dry_run=False,
                          llm_fn=lambda _: (_ for _ in ()).throw(ValueError('pilot_repeat_model_call')), source_limit=5)
    source_states = [journal.load_source(source['revision_id']) for source in sources]
    allowed = public_target_ids(journal)
    pages = [wiki.get_page(identity) for identity in allowed]
    revalidated = wiki_source_revision.discover_revisions(events, now=datetime.now(timezone.utc), allow_chunking=True)
    select_sources(revalidated['eligible'])
    ok = verify_repeat(repeat, pages, source_states) and len(calls) == before_repeat
    result = {'ok': ok, 'first': first, 'repeat': repeat, 'model_calls': len(calls),
              'source_states': [receipt['compile_state'] for receipt in source_states],
              'public_page_ids': sorted(allowed), 'qmd_external_indexing': False,
              'persistent_pipeline_enabled': pipeline._mode_enabled()}
    safe_io.atomic_write_json(str(journal.root / 'verification.json'), result)
    print(json.dumps(result, sort_keys=True), flush=True)
    return 0 if ok else 2


if __name__ == '__main__':
    raise SystemExit(main())
