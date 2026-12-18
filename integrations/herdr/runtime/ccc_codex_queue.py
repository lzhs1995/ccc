"""Recover one stranded CCC prompt without adding another queued message.

Codex 0.154 may suppress queue autosend after a provider error. Reuse its
visible edit-queued-message binding only after the original process transcript
proves the turn ended. Every key is write-ahead recorded; ambiguity stops here.
"""
from __future__ import annotations

from datetime import datetime
from collections import OrderedDict
import copy
import ctypes
import fcntl
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import threading
import time
import uuid
import weakref

from ccc_provider_retry import (BLOCKED as PROVIDER_BLOCKED, LOCAL_UPSTREAM_409,
                                native_conflict_kind, native_failure_veto, native_rate_limit_kind, structured_error_type)


_FOOTER_ID = r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{4,12}'
_FOOTER_MODEL = re.compile(
    rf'^(?:{_FOOTER_ID}\s*·\s*)?(?:gpt-[\w.-]+|o[134](?:-[\w.-]+)?|codex-[\w.-]+)'
    r'(?:\s+(?:none|minimal|low|medium|high|xhigh|max|ultra|fast|auto)){0,3}'
    r'(?=$|\s*·|\s+(?:[~/]|\d+%|context\s+\d+%|plan mode\b))', re.I)
_FOOTER_HINT = re.compile(
    r'^(?:context\s+(?:\d+%\s+)?(?:left|used)|\d+%\s+(?:context\s+)?(?:left|used)|'
    r'\d+[km]\s+window|fast(?:\s+(?:mode|on|off))?|plan mode(?:\s+\([^)]*\))?|'
    r'← for agents|\? for shortcuts|goal (?:stalled|paused|achieved|hit usage limits)|pursuing goal)'
    r'(?=$|\s*·|\s+⚠|\s{2,}|\s+\(/goal\b)', re.I)


def codex_footer_after_prompt(lines):
    """A bare prompt may hide a multiline draft before the real status line."""
    rows = [line.strip() for line in lines]
    while rows and not rows[-1]:
        rows.pop()
    start = next((i for i, line in enumerate(rows) if line), len(rows))
    rows = rows[start:]
    if not rows:
        return True
    if '' in rows or any(_FOOTER_MODEL.match(line) for line in rows[1:]):
        return False
    first = rows[0]
    return bool(_FOOTER_MODEL.match(first) or _FOOTER_HINT.match(first)
                or re.fullmatch(_FOOTER_ID, first, re.I)
                or (first.startswith(('~/', '/')) and ' · ' in first))


_QUEUE_TITLE = re.compile(
    r'•\s+(?:queued\s+follow-?up\s+inputs?|messages?\s+to\s+be\s+submitted'
    r'(?:\s+after\s+next\s+tool\s+call)?(?:\s+\(press esc to interrupt and send immediately\))?)', re.I)
_QUEUE_HINT = re.compile(r'(?:alt|⌥)\s*\+?\s*(?:up|↑)\s+(?:to\s+)?edit last queued message', re.I)


def queue_header_rows(lines):
    """Return the start and exclusive end of each complete native header."""
    for start, line in enumerate(lines):
        if not line.strip().startswith('•'):
            continue
        for stop in range(start + 1, min(len(lines), start + 3) + 1):
            if not lines[stop - 1].strip():
                break
            if (stop < len(lines) and lines[stop].strip().startswith('↳')
                    and _QUEUE_TITLE.fullmatch(' '.join(' '.join(lines[start:stop]).split()))):
                yield start, stop
                break


class QueueDraftChanged(Exception):
    """The composer ceased to be the draft created by this attempt."""


def _bordered_multiline(grid):
    """The cursor may be on a continuation row with no prompt glyph."""
    cursor = grid.cursor.row
    border = '─' * grid.columns
    start = next((r + 1 for r in range(cursor - 1, -1, -1) if grid.lines[r] == border), None)
    if start is None or not grid.lines[start].startswith(('› ', '» ')):
        return False
    end = next((r for r in range(cursor + 1, grid.rows) if grid.lines[r] == border), None)
    if end is None or end <= start + 1 or not any(s.strip() for s in grid.lines[start + 1:end]):
        return False
    return _composer_extent(grid, end - 1) is not None


def _composer_extent(grid, row):
    """Return the first footer/border row and reject ambiguous geometry."""
    if (row is None or not grid.cursor.visible
            or grid.raw.get('full', True) is not True):
        return None
    below = list(grid.lines[row + 1:])
    if below and below[0] == '─' * grid.columns:
        below.pop(0)
        if not below or not below[0].strip():
            return None
        below[0] = re.sub(r'^( *gpt-[a-zA-Z0-9._-]+) default(?= +·|$)', r'\1', below[0], flags=re.I)
        end = row + 1
    else:
        occupied = [i for i, line in enumerate(below, row + 1) if line.strip()]
        if len(occupied) != 1:
            return None
        end = occupied[0]
    if not codex_footer_after_prompt(below):
        return None
    # _render_lines strips whitespace. A separate span between prompt and
    # footer can be part of a draft even when the rendered line looks empty.
    if any(row < sp.row < end for sp in grid.spans):
        return None
    return end


def _explicit_suffix(grid, row, *, bare_prompt=False):
    """Rendered lines trim whitespace. Check the final occupied cells as well."""
    last = max((sp for sp in grid.spans if sp.row == row and sp.text),
               key=lambda sp: sp.column + sp.cell_width, default=None)
    if last is None or not last.text[-1].isspace():
        return False
    if bare_prompt and last.column + last.cell_width == 2:
        return False
    # A single dim placeholder may fill the composer width. This exception
    # never applies to a standalone space, a queue row, or an edited draft.
    if (bare_prompt and last.column == 2 and last.column + last.cell_width == grid.columns
            and grid.style(last.style_id).get('faint') and not grid.style(last.style_id).get('invisible')
            and last.text.rstrip(' ') == 'Ask Codex to do anything'
            and len(last.text) == last.cell_width
            and all(sp is last or sp.row != row or sp.column + sp.cell_width <= 2 for sp in grid.spans)):
        return False
    return True


def draft_observation(grid, kind, row):
    """None is inconclusive, b'' is displaced, a digest identifies visible text."""
    if not grid.cursor.visible or grid.raw.get('full', True) is not True:
        return None
    if row is None:
        return b'' if _bordered_multiline(grid) else None
    if grid.cursor.row != row or kind not in ('empty', 'composer_busy'):
        return None
    if _composer_extent(grid, row) is None:
        # A whitespace-only second line can also belong to a draft. Require
        # a recognizable footer before treating it as a displacement.
        if (row + 2 < grid.rows and not grid.lines[row + 1].strip()
                and any(sp.row == row + 1 and sp.text for sp in grid.spans)
                and any(grid.lines[row + 2:]) and codex_footer_after_prompt(grid.lines[row + 2:])):
            return b''
        # A second visible input line followed by the actual status line
        # disproves the one-line draft, even if the cursor never moved.
        tail = [s for s in grid.lines[row + 1:] if s.strip()]
        if (_bordered_multiline(grid) or (len(tail) > 1 and tail[0] != '─' * grid.columns
                                          and codex_footer_after_prompt(tail[-1:]))):
            return b''
        return None
    if kind == 'empty':
        return b''
    line = grid.lines[row]
    if not line.startswith(('› ', '» ')):
        return None
    text = line[2:]
    if not text:
        return None
    # Moving left is inconclusive. A cursor beyond the visible text or a
    # trailing space can disprove ownership even when the trimmed text matches.
    if (_explicit_suffix(grid, row)
            or grid.cursor.column > 2 + sum(2 if ord(c) > 127 else 1 for c in text)):
        return b''
    for sp in grid.spans:
        if sp.row == row and (grid.style(sp.style_id).get('faint')
                               or grid.style(sp.style_id).get('invisible')):
            return None
    # A moved cursor cannot authorize Enter. Different visible text still
    # revokes ownership before a pause, throttle or later repaint.
    return hashlib.sha256(text.encode()).digest()


def queue_frame(grid, kind, row, message):
    """Input authority requires one whole entry, then one whole composer."""
    closed = dict(empty=False, draft='', queued=[], editable=False)
    if not message or any(c in message for c in '\r\n\t'):
        return closed
    if grid.cursor.row != row or _composer_extent(grid, row) is None:
        return {**closed, 'draft_unknown': draft_observation(grid, kind, row) is None}
    lines = grid.lines[:row]
    headers = list(queue_header_rows(lines))
    arrows = [i for i, line in enumerate(lines) if line.strip().startswith('↳')]
    if headers or arrows:
        if kind != 'empty' or len(headers) != 1 or len(arrows) != 1:
            return closed
        _, stop = headers[0]
        entry = arrows[0]
        if entry != stop or lines[entry].strip() != '↳ ' + message or entry + 1 >= row:
            return closed
        if (grid.cursor.column != 2 or _explicit_suffix(grid, entry)
                or _explicit_suffix(grid, entry + 1) or _explicit_suffix(grid, row, bare_prompt=True)):
            return closed
        hint = lines[entry + 1].strip()
        if _QUEUE_HINT.fullmatch(hint):
            if any('⇧← edit last queued message' in line for line in lines[entry + 2:]):
                return closed
            edit_key = 'alt+up'
        elif lines[entry + 1] == '    ⇧← edit last queued message':
            # Only the observed ordinary queue has this binding. An interrupt
            # header, extra answer, or contradictory hint cannot grant Edit.
            start = headers[0][0]
            tail = lines[entry + 2:]
            if (start + 1 != stop or lines[start] != '• Queued follow-up inputs'
                    or lines[entry] != '  ↳ ' + message
                    or grid.raw.get('full') is not True
                    or grid.cursor.row != row or grid.cursor.column != 2
                    or any(line.strip() for line in tail[:-1])
                    or tail and tail[-1].strip() and tail[-1] != '─' * grid.columns):
                return closed
            edit_key = 'shift+left'
        else:
            return closed
        return dict(empty=True, draft='', queued=[message], editable=True, edit_key=edit_key)
    if (kind != 'composer_busy' or grid.lines[row] not in ('› ' + message, '» ' + message)
            or grid.cursor.column != 2 + sum(2 if ord(c) > 127 else 1 for c in message)):
        observed = draft_observation(grid, kind, row)
        return {**closed, 'draft_unknown': observed in (None, hashlib.sha256(message.encode()).digest())}
    if _explicit_suffix(grid, row):
        return closed
    for span in grid.spans:
        if span.row == row:
            style = grid.style(span.style_id)
            if style.get('faint') or style.get('invisible') or span.column + span.cell_width > grid.cursor.column:
                return {**closed, 'draft_unknown': True}
    return dict(empty=False, draft=message, queued=[], editable=False)


def epoch(value):
    return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()


def writable_open_files(output):
    """lsof names alone include unrelated history being indexed at startup."""
    descriptor, access = "", ""
    paths = set()
    for line in output.splitlines():
        if line.startswith("f"):
            descriptor, access = line[1:], ""
        elif line.startswith("a"):
            access = line[1:]
        elif line.startswith("n") and descriptor.isdecimal() and access in {"w", "u"}:
            paths.add(Path(line[1:]).resolve())
    return paths


_task_snapshots = OrderedDict()
_task_snapshot_lock = threading.Lock()


def _task_stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def task_snapshot(path, session_id):
    """Read the original thread's lifecycle and subsequent native input/output.

    Some Codex versions persist accepted user input only as response_item, not
    event_msg/user_message. Ignoring it could reuse a failure from before that
    input. A complete terminal record followed only by authenticated passive
    child-completion events proves the same terminal boundary. The proof hashes
    the entire span through the stable EOF, independently of an older Goal DB.
    """
    path = Path(path)
    before = path.stat()
    key, signature = (str(path), session_id), _task_stamp(before)
    with _task_snapshot_lock:
        cached = _task_snapshots.get(key)
        if cached and cached[0] == signature:
            _task_snapshots.move_to_end(key)
    if cached and cached[0] == signature:
        return copy.deepcopy(cached[1]) if _task_stamp(path.stat()) == signature else None
    with path.open("rb") as handle:
        first = json.loads(handle.readline())
        if first.get("type") != "session_meta" or first.get("payload", {}).get("id") != session_id:
            return None
        if _task_stamp(os.fstat(handle.fileno())) != signature:
            return None
        latest, terminal_tail, limit = None, None, min(before.st_size, 16384)
        while latest is None:
            offset = max(0, before.st_size - limit)
            handle.seek(offset)
            lines = handle.read(limit).splitlines(keepends=True)
            if offset:
                lines = lines[1:]
            end = before.st_size
            passive_tail = []
            passive_only = True
            for line in reversed(lines):
                start, record_end = end - len(line), end
                end = start
                # A torn trailing record may be new input. Never skip it to
                # resurrect an older completion, even while the writer is idle.
                if not line.endswith(b'\n'):
                    return None
                try:
                    event = json.loads(line)
                except (ValueError, UnicodeError):
                    return None
                if not isinstance(event, dict):
                    return None
                payload = event.get("payload", {})
                if not isinstance(payload, dict):
                    return None
                if event.get("type") == "event_msg" and payload.get("type") in {
                    "task_started", "task_complete", "turn_aborted", "user_message",
                    "agent_message", "agent_reasoning",
                }:
                    latest = event
                    latest_kind = payload['type']
                    turn_id = payload.get('turn_id')
                    if latest_kind == 'task_complete' and (
                            record_end == before.st_size or (
                                passive_only and passive_tail
                                and isinstance(turn_id, str) and turn_id
                                and _retryable_completed_error(payload.get('error'))
                                and all(item[0] == turn_id for item in passive_tail))):
                        span = line + b''.join(item[1] for item in reversed(passive_tail))
                        terminal_tail = {'offset': start, 'end': before.st_size,
                                         'sha256': hashlib.sha256(span).hexdigest()}
                    break
                if event.get('type') == 'response_item':
                    latest = event
                    latest_kind = ('user_message' if payload.get('type') == 'message'
                                   and payload.get('role') == 'user' else 'native_activity')
                    break
                item = payload.get('item')
                if (event.get('type') == 'event_msg'
                        and payload.get('type') == 'item_completed'
                        and payload.get('thread_id') == session_id
                        and isinstance(payload.get('turn_id'), str) and payload['turn_id']
                        and isinstance(item, dict)
                        and item.get('type') == 'SubAgentActivity'
                        and item.get('kind') == 'completed'):
                    passive_tail.append((payload['turn_id'], line))
                else:
                    passive_only = False
            if limit >= min(before.st_size, 1024 * 1024):
                break
            limit = min(before.st_size, 1024 * 1024, max(1, limit * 4))
    if not latest:
        return None
    after = path.stat()
    if _task_stamp(after) != signature:
        return None
    try:
        at = epoch(latest.get("timestamp"))
    except (TypeError, ValueError):
        return None
    snapshot = {**({"model_provider": first["payload"]["model_provider"]} if first["payload"].get("model_provider") else {}),
            "kind": latest_kind, "at": at,
            "turn_id": latest["payload"].get("turn_id"), "error": latest["payload"].get("error"),
            "last_agent_message": latest["payload"].get("last_agent_message"),
            "signature": [after.st_ino, after.st_size, after.st_mtime_ns]}
    if terminal_tail is not None:
        snapshot['terminal_tail'] = terminal_tail
    with _task_snapshot_lock:
        _task_snapshots[key] = (signature, snapshot)
        _task_snapshots.move_to_end(key)
        if len(_task_snapshots) > 8192:
            _task_snapshots.popitem(last=False)
    return copy.deepcopy(snapshot)


_RECOVERABLE_400 = {'upstream_invalid', 'resource_mismatch', 'invalid_encrypted_content', 'encrypted_function_output'}


def _completed_text_veto(normalized, compact, structured):
    status_4xx = set(re.findall(
        r'(?:unexpected\s+status(?:\s+code)?|unknown\s+status\s+code|http(?:/\d(?:\.\d)?)?|last\s+status)\s*[:=]?\s*(400|401|403)\b',
        normalized))
    if compact.lstrip('■⚠└').startswith(('documentation:', 'example:', 'quoted:', 'sample:')):
        return 'provider_error_unknown'
    if structured in PROVIDER_BLOCKED:
        return structured
    if (('"error":{' in compact and '"insufficient_quota"' in compact)
            or '401' in normalized and any(x in normalized for x in (
                '额度已用尽', 'remainquota', 'insufficient_quota', 'quota exceeded'))):
        return 'token_exhausted'
    for status in ('401', '403'):
        if status in status_4xx:
            return 'http_' + status
    if '400' in status_4xx and structured not in _RECOVERABLE_400:
        return 'http_400'
    return None


def native_retry_status_kind(error):
    """Use the official exhausted-retry status only on a native completed error."""
    if not isinstance(error, dict):
        return None
    info = error.get('codex_error_info')
    failed = info.get('response_too_many_failed_attempts') if isinstance(info, dict) else None
    status = failed.get('http_status_code') if isinstance(failed, dict) else None
    message = error.get('message')
    message = message if isinstance(message, str) else ''
    structured = structured_error_type(message)
    if blocker := native_failure_veto(error):
        return blocker
    conflict = native_conflict_kind(error)
    if conflict is not None:
        return conflict
    rate = native_rate_limit_kind(error)
    if rate is not None:
        return rate
    if type(status) is not int:
        return None
    if status in (401, 403, 413):
        return 'http_' + str(status)
    if status == 400 and structured not in _RECOVERABLE_400:
        return 'http_400'
    return None


def _retryable_completed_error(error):
    kind = native_retry_status_kind(error)
    if kind is not None:
        return kind in {'rate_limit', LOCAL_UPSTREAM_409, 'session_binding_invalid'}
    message = error.get('message') if isinstance(error, dict) else None
    return isinstance(message, str) and _retryable_completed_message(message)


def _retryable_completed_message(message):
    normalized = " ".join(message.lower().split())
    compact = re.sub(r'\s+', '', normalized)
    structured = structured_error_type(message)
    if _completed_text_veto(normalized, compact, structured):
        return False
    prefix = compact.lstrip('■⚠└')
    # Codex's exhausted retry banner is a terminal transport failure even
    # though it carries no JSON envelope. Keep this exact shape narrow: an
    # arbitrary "last status: 429" fragment in user/quoted text must not make
    # a completed turn eligible for input.
    exhausted_429 = bool(re.fullmatch(
        r'exceededretrylimit,laststatus:429toomanyrequests(?:,requestid:[a-z0-9._:-]+)?',
        prefix))
    # 2026-10-20 user rule: an exact Azure "different resource" failure is
    # retryable like rate limits (ccc_provider_retry.RETRYABLE). Reuse the
    # shared structured classifier, not a free-text substring.
    # Native completed provider 5xx banners already RETRYABLE on screen
    # (http_500/502/503/504/524). Only the complete leading status banner;
    # every block/quota/4xx veto above has already run. 405/408 excluded.
    native_5xx = re.match(r'unexpected\s+status(?:\s+code)?\s*[:=]?\s*(?:500|502|503|504|524)\b',
                          normalized.lstrip('■⚠└ '))
    return (exhausted_429
            or bool(native_5xx)
            or structured in (LOCAL_UPSTREAM_409, 'resource_mismatch', 'upstream_invalid', 'budget_pool_exhausted', 'invalid_encrypted_content', 'encrypted_function_output', 'sse_idle_timeout', 'session_binding_invalid', 'rate_limit', 'compaction_cooldown')
            or any(x in normalized for x in ("currently experiencing high demand", "rate limit exceeded",
                                              "temporarily unavailable", "stream disconnected before completion"))
            or normalized == "connection failed: error sending request"
            # 2026-10-31: agentrouter 409 code=30013 rejects stale encrypted
            # reasoning; sanitizer v10q strips it on resend, so the same
            # session can continue. Only this exact leading 409 banner.
            or bool(re.match(r'unexpected\s+status(?:\s+code)?\s*[:=]?\s*409\b.*session binding invalidated.*code=30013(?!\d)',
                             normalized.lstrip('■⚠└ '))))


def completed_error(path, session_id, now):
    latest = task_snapshot(path, session_id)
    if not latest or latest["kind"] != "task_complete":
        return None
    if not _retryable_completed_error(latest["error"]):
        return None
    completed = latest["at"]
    if not 5 <= now - completed <= 24 * 3600:
        return None
    return {"completed_at": completed, "turn_id": latest["turn_id"], "signature": latest["signature"]}


class _BsdInfo(ctypes.Structure):
    # Darwin sys/proc_info.h: PROC_PIDTBSDINFO, stable public 136-byte ABI.
    _fields_ = [("flags", ctypes.c_uint32), ("status", ctypes.c_uint32),
                ("xstatus", ctypes.c_uint32), ("pid", ctypes.c_uint32),
                ("ppid", ctypes.c_uint32), ("ids", ctypes.c_uint32 * 7),
                ("comm", ctypes.c_char * 16), ("name", ctypes.c_char * 32),
                ("misc", ctypes.c_uint32 * 6), ("start_sec", ctypes.c_uint64),
                ("start_usec", ctypes.c_uint64)]


class _FdInfo(ctypes.Structure):
    _fields_ = [("fd", ctypes.c_int32), ("kind", ctypes.c_uint32)]


class _VnodeFdInfo(ctypes.Structure):
    # Darwin sys/proc_info.h: vnode_fdinfowithpath, 1200-byte public ABI.
    # proc_fileinfo is 24 bytes; vnode_info is 152; MAXPATHLEN is 1024.
    _fields_ = [("openflags", ctypes.c_uint32), ("status", ctypes.c_uint32),
                ("offset", ctypes.c_int64), ("kind", ctypes.c_int32),
                ("guardflags", ctypes.c_uint32), ("vnode", ctypes.c_byte * 152),
                ("path", ctypes.c_char * 1024)]


_proc_pidinfo = None
_proc_pidpath = None
_proc_pidfdinfo = None
_proc_listpids = None
_procargs_sysctl = None
_procargs_bytes = 0
if sys.platform == "darwin":
    try:
        _proc_pidinfo = ctypes.CDLL("/usr/lib/libproc.dylib").proc_pidinfo
        _proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64,
                                 ctypes.c_void_p, ctypes.c_int]
        _proc_pidinfo.restype = ctypes.c_int
        _proc_pidpath = ctypes.CDLL("/usr/lib/libproc.dylib").proc_pidpath
        _proc_pidpath.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        _proc_pidpath.restype = ctypes.c_int
        _proc_listpids = ctypes.CDLL("/usr/lib/libproc.dylib").proc_listpids
        _proc_listpids.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_int]
        _proc_listpids.restype = ctypes.c_int
        _proc_pidfdinfo = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True).proc_pidfdinfo
        _proc_pidfdinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_void_p, ctypes.c_int]
        _proc_pidfdinfo.restype = ctypes.c_int
    except (OSError, AttributeError):
        pass
    try:
        _procargs_sysctl = ctypes.CDLL(None, use_errno=True).sysctl
        _procargs_sysctl.argtypes = [ctypes.POINTER(ctypes.c_int), ctypes.c_uint,
                                    ctypes.c_void_p, ctypes.POINTER(ctypes.c_size_t),
                                    ctypes.c_void_p, ctypes.c_size_t]
        _procargs_sysctl.restype = ctypes.c_int
        _procargs_bytes = os.sysconf("SC_ARG_MAX")
    except (OSError, AttributeError):
        pass


class IncompleteVnodeRead(OSError):
    """A vnode observation failed; no partial inventory is usable."""


class VnodeInventoryChanged(OSError):
    """Two complete reads disagreed; neither is stable identity evidence."""


class _VnodePathPass:
    """Share parent walks only inside one pass, then recheck every parent.

    Leaf symlinks and failed lstats retain full pathlib resolution. Each
    inventory's second pass creates a new instance, so no cached canonical
    path crosses the native descriptor recheck or an observation boundary.
    """
    def __init__(self):
        self.parents = {}

    def resolve(self, path):
        if path.name in {"", ".", ".."}:
            return path.resolve()
        try:
            linked = stat.S_ISLNK(path.lstat().st_mode)
        except OSError:
            return path.resolve()
        if linked:
            return path.resolve()
        parent = path.parent
        if parent not in self.parents:
            self.parents[parent] = parent.resolve()
        return self.parents[parent] / path.name

    def verify(self):
        for parent, resolved in self.parents.items():
            if parent.resolve() != resolved:
                raise VnodeInventoryChanged("canonical vnode parent changed")


def process_writable_files(pid, *, identities=False, writer_identity_only=False):
    """Inspect one process directly, without forking lsof for every CLI poll.

    Incomplete native reads or changing vnode descriptors remain unknown.
    Callers separately recheck PID generation, placement and original session.
    lsof is only the portable fallback when the native API is unavailable.
    Standby may explicitly compare writer identities only: both complete native
    inventories are still read, including every new descriptor. Read-only churn
    is irrelevant to writer ownership; short reads and any writer drift fail.
    This is not an atomic OS snapshot; callers retain their final live checks.
    """
    if type(pid) is not int or not 0 < pid < 2**31:
        raise OSError("invalid process identity")
    if _proc_pidinfo is None or _proc_pidfdinfo is None:
        if identities or writer_identity_only:
            raise OSError("native file identities unavailable")
        result = subprocess.run(["/usr/sbin/lsof", "-n", "-P", "-a", "-p", str(pid), "-Ffan"],
                                capture_output=True, text=True, timeout=2)
        if result.returncode:
            raise OSError("process file inventory unavailable")
        return writable_open_files(result.stdout)

    def descriptors():
        item_size = ctypes.sizeof(_FdInfo)
        needed = _proc_pidinfo(pid, 1, 0, None, 0)  # PROC_PIDLISTFDS
        if needed <= 0 or needed % item_size or needed // item_size > 16320:
            raise OSError("incomplete process descriptor inventory")
        entries = (_FdInfo * (needed // item_size + 64))()
        size = ctypes.sizeof(entries)
        count = _proc_pidinfo(pid, 1, 0, entries, size)
        if count <= 0 or count >= size or count % item_size:
            raise OSError("truncated process descriptor inventory")
        return frozenset(e.fd for e in entries[:count // item_size] if e.kind == 1)

    def vnodes(fds, phase):
        result = {}
        for fd in fds:
            info = _VnodeFdInfo()
            size = ctypes.sizeof(info)
            ctypes.set_errno(0)
            returned = _proc_pidfdinfo(pid, fd, 2, ctypes.byref(info), size)
            native_errno = ctypes.get_errno()
            if returned != size:
                raise IncompleteVnodeRead(native_errno, "incomplete vnode descriptor: "
                    f"pid={pid} fd={fd} phase={phase} returned={returned} expected={size}")
            # Access mode, path, device and inode also detect reuse of an FD
            # number between the two inventories. Ignore changing timestamps.
            vnode = bytes(info.vnode)
            result[fd] = (info.openflags & 3, os.fsdecode(info.path), vnode[:4], vnode[8:16])
        return result

    before = descriptors()
    files = vnodes(before, 'initial')
    def resolved_writers():
        # Cache only within this resolution pass. Duplicate descriptors are
        # common; resolving each one amplifies filesystem work across slots.
        writers = {(name, device, inode)
                   for flags, name, device, inode in files.values() if flags & 2}
        result = {}
        raw = {}
        resolver = _VnodePathPass()
        for name, device, inode in writers:
            path = Path(name)
            if not path.is_absolute():
                raise OSError("missing vnode path")
            path = resolver.resolve(path)
            identity = (device, inode)
            if name in raw and raw[name] != (path, identity):
                raise VnodeInventoryChanged("conflicting raw vnode identity")
            raw[name] = (path, identity)
            if path in result and result[path] != identity:
                raise VnodeInventoryChanged("conflicting canonical vnode identity")
            result[path] = identity
        resolver.verify()
        return result, raw

    paths, raw = resolved_writers()
    after = descriptors()
    verified = vnodes(after, 'verification') if writer_identity_only or after == before else None
    if writer_identity_only:
        # Never infer that a new/removed FD is harmless from its number. Read
        # every member of both snapshots and retain FD numbers in comparison,
        # so duplicate writer paths cannot conceal an added/replaced writer.
        initial_writers = {fd: value for fd, value in files.items() if value[0] & 2}
        final_writers = {fd: value for fd, value in verified.items() if value[0] & 2}
        changed_inventory = initial_writers != final_writers
    else:
        changed_inventory = after != before or verified != files
    if changed_inventory:
        error = VnodeInventoryChanged("process vnode descriptors changed")
        # Bounded diagnostics from reads already required by the guard. Never
        # perform another native read, expose paths, or accept partial evidence.
        changed = sorted(before ^ after if after != before else
                         (fd for fd in before if files[fd] != verified[fd]))
        def describe(value):
            if value is None:
                return None
            flags, name, device, inode = value
            return {'access': flags, 'path_sha256': hashlib.sha256(os.fsencode(name)).hexdigest(),
                    'device': int.from_bytes(device, sys.byteorder),
                    'inode': int.from_bytes(inode, sys.byteorder)}
        error.inventory_change = {
            'kind': 'descriptor_set' if after != before else 'descriptor_identity',
            'before_count': len(before), 'after_count': len(after),
            'changed_count': len(changed), 'truncated': len(changed) > 16,
            'descriptors': [{'fd': fd, 'present_before': fd in before,
                             'present_after': fd in after,
                             'before': describe(files.get(fd)),
                             'after': describe(verified.get(fd)) if verified is not None else None}
                            for fd in changed[:16]]}
        raise error
    if resolved_writers() != (paths, raw):
        raise VnodeInventoryChanged("canonical vnode paths changed")
    if identities:
        return {path: {"device": int.from_bytes(device, sys.byteorder),
                       "inode": int.from_bytes(inode, sys.byteorder)}
                for path, (device, inode) in paths.items()}
    return set(paths)


CODEX_NATIVE_NAMES = frozenset({"codex", "codex-aarch64-apple-darwin", "codex-x86_64-apple-darwin"})


def codex_process_name(pid, name):
    """Keep legacy discovery; authenticate versioned names by kernel executable.

    Darwin can truncate comm to 16 bytes, and argv can retain any symlink name.
    A nonlegacy name is accepted only for the installed, verified native CLI.
    """
    if name == b"codex":
        return True
    if _proc_pidpath is None:
        return False
    buffer = ctypes.create_string_buffer(4096)
    count = _proc_pidpath(pid, buffer, len(buffer))
    if not 0 < count < len(buffer):
        return False
    try:
        executable = Path(buffer.value.decode("utf-8", errors="strict"))
        if executable.name not in CODEX_NATIVE_NAMES:
            return False
        releases_root = Path.home() / "Developer" / "codex-releases"
        if executable.is_relative_to(releases_root):
            info = executable.lstat()
            if stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and not (info.st_mode & 0o022):
                return True
        from ccc_batch_guard import native_binary
        return executable == Path(native_binary())
    except (OSError, ValueError, RuntimeError, ImportError):
        return False


def codex_process_starts(pids):
    """Read only the requested live PID identities, without enumerating the OS.

    On a busy Mac even `ps -p` can stall for seconds. libproc reads each bound
    PID directly; failed/short reads never become identity evidence. The same
    uncached check is used at the send boundary, preserving PID reuse guards.
    """
    pids = {pid for pid in pids if type(pid) is int and 0 < pid < 2**31}
    starts = {}
    if _proc_pidinfo is not None:
        for pid in pids:
            info = _BsdInfo()
            size = ctypes.sizeof(info)
            if (_proc_pidinfo(pid, 3, 0, ctypes.byref(info), size) == size
                    and info.pid == pid and info.status != 5
                    and codex_process_name(pid, info.name or info.comm) and info.start_sec > 0):
                starts[pid] = info.start_sec
        return starts
    if not pids:
        return starts
    try:
        result = subprocess.run(["/bin/ps", "-o", "pid=,lstart=,comm=", "-p",
            ",".join(str(pid) for pid in sorted(pids))], capture_output=True, text=True, timeout=1)
        for line in result.stdout.splitlines():
            fields = line.split(None, 6)
            try:
                if len(fields) == 7 and int(fields[0]) in pids and Path(fields[6]).name == "codex":
                    starts[int(fields[0])] = time.mktime(time.strptime(" ".join(fields[1:6]), "%a %b %d %H:%M:%S %Y"))
            except ValueError:
                continue
    except (OSError, subprocess.SubprocessError):
        pass
    return starts


def process_matches(record):
    pid, started = record.get("pid"), record.get("pidStartSeconds")
    if type(pid) is not int or type(started) not in (int, float):
        return False
    actual = codex_process_starts([pid]).get(pid)
    return actual is not None and abs(actual - started) < 1


def batch_shell_identity(pid):
    """Pin the bootstrap's parent shell without an all-process scan."""
    if _proc_pidinfo is None or type(pid) is not int or not 0 < pid < 2**31:
        return None
    info = _BsdInfo()
    size = ctypes.sizeof(info)
    if (_proc_pidinfo(pid, 3, 0, ctypes.byref(info), size) != size or info.pid != pid
            or info.status == 5 or (info.name or info.comm) not in {b'zsh', b'bash', b'sh', b'fish'}):
        return None
    return [info.start_sec, info.start_usec]


def batch_child_label(shell_pid, shell_start, target):
    """Read only one receipt-pinned shell's descendants; fail closed on races.

    This is a discovery hint. QueueRecovery still verifies the native writer,
    session UUID and process placement immediately before every input.
    """
    if (_proc_listpids is None or not shell_start
            or batch_shell_identity(shell_pid) != shell_start):
        return None
    pending, seen, agents = [shell_pid], set(), []
    other = False
    while pending and len(seen) < 64:
        parent = pending.pop()
        if parent in seen:
            continue
        seen.add(parent)
        children = (ctypes.c_int * 64)()
        size = ctypes.sizeof(children)
        count = _proc_listpids(6, parent, children, size)  # PROC_PPID_ONLY
        if count < 0 or count >= size or count % ctypes.sizeof(ctypes.c_int):
            return None
        for pid in children[:count // ctypes.sizeof(ctypes.c_int)]:
            info = _BsdInfo()
            if (_proc_pidinfo(pid, 3, 0, ctypes.byref(info), ctypes.sizeof(info)) != ctypes.sizeof(info)
                    or info.pid != pid or info.ppid != parent or info.status == 5):
                return None
            if codex_process_name(pid, info.name or info.comm):
                if process_placement_start(pid, target) is None:
                    return None
                agents.append(pid)
            else:
                other |= (info.name or info.comm) not in {b'zsh', b'bash', b'sh', b'fish', b'sleep'}
                pending.append(pid)
    if pending or batch_shell_identity(shell_pid) != shell_start:
        return None
    if len(agents) == 1:
        return {'agent_kind': 'codex', 'agent_pids': agents, 'process_snapshot_present': True}
    if not agents and not other:
        return {'agent_kind': 'shell', 'agent_pids': [], 'process_snapshot_present': True}
    return None


def _process_placement_args(data):
    """Decode Darwin KERN_PROCARGS2, keeping only the two placement variables.

    argv is length-delimited by argc, not by text that resembles environment
    assignments. Never retain or log the rest of the process environment.
    """
    size = ctypes.sizeof(ctypes.c_int)
    if len(data) <= size:
        return None
    argc = ctypes.c_int.from_buffer_copy(data[:size]).value
    if not 1 <= argc <= 65536:
        return None
    end = data.find(b"\0", size)
    if end < 0:
        return None
    position = end + 1
    while position < len(data) and data[position] == 0:
        position += 1
    for index in range(argc):
        end = data.find(b"\0", position)
        if end < 0:
            return None
        if index == 0 and data[position:end].rsplit(b"/", 1)[-1].decode("utf-8") not in CODEX_NATIVE_NAMES:
            return None
        position = end + 1
    placement = {}
    for value in data[position:].split(b"\0"):
        if not value:
            break
        name, separator, content = value.partition(b"=")
        if separator and name in {b"CMUX_SURFACE_ID", b"CMUX_WORKSPACE_ID"}:
            if name.decode() in placement:
                return None
            placement[name.decode()] = content.decode("utf-8", errors="strict")
    return placement


def process_placement_start(pid, target):
    """Uncached PID/start and exact surface ownership for a legacy session."""
    if _procargs_sysctl is not None and _proc_pidinfo is not None:
        started = codex_process_starts([pid]).get(pid)
        if started is None:
            return None
        # Darwin rejects buffers larger than the host's ARG_MAX with EINVAL.
        # One direct query avoids spawning ps twice for every old session.
        if not 0 < _procargs_bytes <= 2 * 1024 * 1024:
            return None
        buffer = ctypes.create_string_buffer(_procargs_bytes)
        length = ctypes.c_size_t(len(buffer))
        mib = (ctypes.c_int * 3)(1, 49, pid)  # CTL_KERN, KERN_PROCARGS2
        if _procargs_sysctl(mib, 3, buffer, ctypes.byref(length), None, 0) != 0:
            return None
        if length.value > len(buffer):
            return None
        try:
            # Copy only bytes returned by sysctl. buffer.raw first copies the
            # full ARG_MAX allocation (1 MiB here) on every identity check.
            placement = _process_placement_args(ctypes.string_at(buffer, length.value))
        except UnicodeError:
            return None
        if placement is None or any(placement.get(name) != str(target[key]) for name, key in (
                ("CMUX_SURFACE_ID", "surface_id"), ("CMUX_WORKSPACE_ID", "workspace_id"))):
            return None
        return started
    result = subprocess.run(["/bin/ps", "eww", "-o", "lstart=,command=", "-p", str(pid)],
                            capture_output=True, text=True, timeout=2)
    fields = result.stdout.strip().split(None, 5)
    if (result.returncode or len(fields) != 6 or Path(fields[5].split()[0]).name != "codex"
            or not all(re.search(r"(?:^|\s)" + name + "=" + re.escape(str(target[key])) + r"(?:\s|$)", fields[5])
                       for name, key in (("CMUX_SURFACE_ID", "surface_id"), ("CMUX_WORKSPACE_ID", "workspace_id")))):
        return None
    return time.mktime(time.strptime(" ".join(fields[:5]), "%a %b %d %H:%M:%S %Y"))


class NativeCompletionWatcher:
    """Wake existing viewport checks from bounded, read-only transcript tails.

    Source identities are advisory here. The existing send path re-verifies
    the live process, original failed turn, composer, authorization and ledger.
    This watcher has no terminal-input operation.
    """
    def __init__(self, sources, wake, *, interval=0.25, tail_bytes=16384,
                 retry_needed=None, clock=time.monotonic, retry_interval=1.0,
                 on_failure=None, daemon_threads=True):
        self.sources, self.wake = sources, wake
        self.interval, self.tail_bytes = interval, tail_bytes
        self.signatures, self.seen_turns = {}, {}
        self.pending, self.retry_needed, self.clock = {}, retry_needed, clock
        self.retry_interval, self.on_failure = retry_interval, on_failure
        self.daemon_threads = daemon_threads
        self.lifecycle, self.coverage = {}, {}
        self.scan_seconds = 0.0
        self.scans_completed = 0
        self.scan_failures = 0
        self.last_scan_at = None
        self.last_scan_error = None
        self._last_error_log_at = float('-inf')
        self.coverage_seconds = max(1, 3 * interval)
        self.stop = threading.Event()
        self.thread = None

    def scan(self):
        started = self.clock()
        sources = self.sources()
        active = set()
        for source in sources:
            key = (source["surface_id"], source["workspace_id"],
                   source["session_id"], str(source["path"]))
            active.add(key)
            path = Path(source["path"])
            try:
                before = path.stat()
                signature = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
                if self.signatures.get(key) == signature:
                    if key in self.lifecycle and source.get("identity_current"):
                        self.coverage[key[:2]] = self.clock()
                    else:
                        self.coverage.pop(key[:2], None)
                    pending = self.pending.get(key)
                    if pending and self.retry_needed and self.clock() >= pending[1]:
                        if self.retry_needed(key[0], key[1], pending[0]):
                            self.wake(key[0], key[1])
                        self.pending[key] = (pending[0], self.clock() + self.retry_interval)
                    continue
                with path.open("rb") as handle:
                    offset = max(0, before.st_size - self.tail_bytes)
                    handle.seek(offset)
                    tail = handle.read(self.tail_bytes)
                after = path.stat()
                if signature != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
                    self.coverage.pop(key[:2], None)
                    continue
                lines = tail.splitlines()
                if offset:
                    lines = lines[1:]  # Never parse a partial leading record.
                latest = None
                for line in reversed(lines):
                    try:
                        event = json.loads(line)
                    except (ValueError, UnicodeError):
                        continue
                    payload = event.get("payload", {})
                    if event.get("type") == "event_msg" and payload.get("type") in {
                        "task_started", "task_complete", "turn_aborted", "user_message",
                    }:
                        latest = event
                        break
                if latest is None:
                    # New native builds append large world/turn context after
                    # task_started. A fixed tail may contain no lifecycle even
                    # though the original task is working. Use the existing
                    # bounded, session-checked snapshot reader in that case.
                    snapshot = task_snapshot(path, source["session_id"])
                    if snapshot and snapshot.get("signature") == [after.st_ino, after.st_size, after.st_mtime_ns]:
                        latest = {"timestamp":datetime.fromtimestamp(snapshot["at"]).astimezone().isoformat(),
                            "payload":{"type":snapshot["kind"], "turn_id":snapshot.get("turn_id"),
                                       "error":snapshot.get("error")}}
                if latest and latest["payload"].get("type") == "task_complete" and latest["payload"].get("error"):
                    turn = (latest["payload"].get("turn_id"), latest.get("timestamp"))
                    if self.seen_turns.get(key) != turn:
                        failed_at = epoch(latest.get("timestamp"))
                        if self.on_failure is not None:
                            self.on_failure(key[0], key[1], key[2], turn[0], failed_at)
                        if not self.wake(key[0], key[1]):
                            continue  # The scheduler may still be discovering this UUID.
                        self.seen_turns[key] = turn
                        self.pending[key] = (failed_at, self.clock() + self.retry_interval)
                elif latest:
                    self.pending.pop(key, None)
                if latest:
                    self.lifecycle[key] = latest["payload"]["type"]
                    if source.get("identity_current"):
                        self.coverage[key[:2]] = self.clock()
                    else:
                        self.coverage.pop(key[:2], None)
                else:
                    self.lifecycle.pop(key, None)
                    self.coverage.pop(key[:2], None)
                self.signatures[key] = signature
            except (OSError, ValueError, TypeError, AttributeError):
                self.coverage.pop(key[:2], None)
                continue
        self.signatures = {key: value for key, value in self.signatures.items() if key in active}
        self.seen_turns = {key: value for key, value in self.seen_turns.items() if key in active}
        self.pending = {key: value for key, value in self.pending.items() if key in active}
        self.lifecycle = {key: value for key, value in self.lifecycle.items() if key in active}
        active_surfaces = {key[:2] for key in active}
        self.coverage = {key: at for key, at in self.coverage.items() if key in active_surfaces}
        self.scan_seconds = max(0, self.clock() - started)
        # A busy fleet must not lose all coverage merely because one pass
        # takes longer than the idle polling interval. Publish each surface
        # immediately, and bound the measured scan allowance to five seconds.
        # Missing/unreadable/mismatched sources are removed on that same pass.
        self.coverage_seconds = max(1, min(5, 2 * self.scan_seconds + 3 * self.interval))
        self.scans_completed += 1
        self.last_scan_at = self.clock()
        self.last_scan_error = None

    def status(self):
        """Report real scanner progress, separately from daemon liveness."""
        checked = self.last_scan_at
        return {
            "alive": self.thread is not None and self.thread.is_alive(),
            "scans_completed": self.scans_completed,
            "scan_failures": self.scan_failures,
            "last_scan_age_sec": None if checked is None else max(0, self.clock() - checked),
            "scan_seconds": self.scan_seconds,
            "last_error": self.last_scan_error,
        }

    def observation_interval(self, target, fallback):
        """Healthy native monitoring replaces redundant reads, never send guards.

        A failed source falls back on that scan; a stalled scanner loses its
        bounded lease. Native failures still request an immediate priority read.
        """
        identity = (str(target["surface_id"]), str(target["workspace_id"]))
        if self.thread is not None and not self.thread.is_alive():
            return fallback
        # Native failure events retain their immediate priority path. Only
        # periodic viewport reads for a live, identity-checked transcript use
        # the quieter cadence; visible errors still receive a check each second.
        # Unknown, aborted, stale and pending-failure sources stay fast.
        # These owned snapshots are scheduling hints, never input permission.
        lifecycle = self.lifecycle.copy()
        kinds = [kind for key, kind in lifecycle.items() if key[:2] == identity]
        checked = self.coverage.get(identity)
        if not kinds or checked is None or not 0 <= self.clock() - checked <= self.coverage_seconds:
            return fallback
        active = {"task_started", "user_message", "agent_message", "agent_reasoning", "native_activity"}
        if all(kind in active for kind in kinds):
            if any(key[:2] == identity for key in self.pending.copy()):
                return fallback
            return max(fallback, 1.0)
        if all(kind == "task_complete" for kind in kinds):
            return max(fallback, 10.0)
        return fallback

    def start(self):
        def run():
            while not self.stop.is_set():
                started = self.clock()
                try:
                    self.scan()
                except Exception as exc:
                    # This is a read-only scheduling hint. A failed pass must
                    # neither kill its thread nor retain a healthy coverage
                    # lease. Regular guarded viewport checks remain available.
                    self.coverage = {}
                    self.scan_failures += 1
                    self.last_scan_error = f"{type(exc).__name__}: {exc}"[:300]
                    now = self.clock()
                    if now - self._last_error_log_at >= 30:
                        logging.getLogger(__name__).exception(
                            "native completion scan failed; retaining viewport fallback")
                        self._last_error_log_at = now
                self.stop.wait(max(0, self.interval - (self.clock() - started)))
        self.thread = threading.Thread(target=run, name="ccc-native-wakeup", daemon=self.daemon_threads)
        self.thread.start()

    def close(self):
        self.stop.set()
        if self.thread is not None:
            self.thread.join()


class _BindingRecords(dict):
    """Index a single immutable file generation by exact surface/workspace."""
    def __init__(self, records):
        super().__init__(records)
        self.by_target = {}
        for sid, record in records.items():
            if not isinstance(sid, str) or not isinstance(record, dict):
                raise ValueError("invalid native session binding")
            surface, workspace = record.get("surfaceId"), record.get("workspaceId")
            if isinstance(surface, str) and isinstance(workspace, str):
                self.by_target.setdefault((surface, workspace), []).append((sid, record))


def _selected_bindings(records, targets):
    if isinstance(records, _BindingRecords):
        return (item for target in targets for item in records.by_target.get(target, ()))
    # Injected clients and legacy tests can still supply an ordinary mapping.
    return ((sid, record) for sid, record in records.items()
            if (record.get("surfaceId"), record.get("workspaceId")) in targets)


class _BindingFile:
    """Share advisory bindings, never a cached permission to send input.

    Reconciled historical jobs used to each retain and reparse the same large
    hook index every two seconds. File identity is checked on every use here;
    missing, malformed or concurrently replaced files never reuse old data.
    Actual native process, transcript and send checks remain uncached.
    """
    def __init__(self, path):
        self.path, self.lock = Path(path), threading.RLock()
        self.signature, self.value = None, None

    @staticmethod
    def stamp(info):
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns

    def read(self):
        with self.lock:
            before = self.stamp(self.path.stat())
            if before == self.signature:
                return self.value
            with self.path.open("rb") as handle:
                opened = self.stamp(os.fstat(handle.fileno()))
                data = handle.read()
                if opened != before or self.stamp(os.fstat(handle.fileno())) != opened:
                    raise OSError("native session bindings changed while reading")
            document = json.loads(data)
            if not isinstance(document, dict) or not isinstance(document.get("sessions", {}), dict):
                raise ValueError("invalid native session bindings")
            records = _BindingRecords(document.get("sessions", {}))
            if self.stamp(self.path.stat()) != opened:
                raise OSError("native session bindings replaced while reading")
            self.signature, self.value = opened, records
            return records


_binding_files_lock = threading.Lock()
_binding_files = weakref.WeakValueDictionary()


def _shared_binding_file(path):
    # Keep the pathname, not its resolved symlink target, so replacements are
    # noticed. Weak entries disappear with their last QueueRecovery owner.
    key = str(Path(path).absolute())
    with _binding_files_lock:
        value = _binding_files.get(key)
        if value is None:
            value = _BindingFile(key)
            _binding_files[key] = value
        return value


class QueueRecovery:
    def __init__(self, ledger, bindings, sessions_root, message):
        self.ledger, self.bindings, self.sessions_root = Path(ledger), Path(bindings), Path(sessions_root)
        self.message = message
        self.lock = threading.RLock()
        self.next_probe = {}
        self._binding_file = _shared_binding_file(self.bindings)
        self.process_lookup = None
        self.guard_config_path = None
        self.open_file_cache = {}
        self.idle_file_cache = {}
        self.open_file_sources = {}
        self._native_wakeup_bindings = {}
        self.wakeup_process_cache = (0.0, frozenset(), {})
        self.wakeup_root_cache = (None, None)
        self.wakeup_path_cache = {}
        self._ledger_seen = self.ledger.exists()
        self._last_probe_stamp = None
        try:
            self.attempts = json.loads(self.ledger.read_text())
        except FileNotFoundError:
            self.attempts = {}
        except (OSError, ValueError):
            self.attempts = None  # A broken delivery record cannot be reset.

    def records(self):
        return self._binding_file.read()

    @staticmethod
    def _native_wakeup_binding(source):
        """Immutable provenance from the full native reader, never a Hook flag."""
        try:
            born = tuple(source['birth'])
            writer = source['shared_writer']
            writer_born = tuple(writer['birth'])
            if (not source.get('native_foreground') or len(born) != 2 or len(writer_born) != 2
                    or any(type(n) is not int for n in (*born, *writer_born))):
                return None
            return (source['surface_id'], source['workspace_id'], source['session_id'],
                    source['pid'], source['process_start'], born, str(source['path']),
                    writer['pid'], writer_born, str(writer['sessions_root']))
        except (KeyError, TypeError):
            return None

    def wakeup_sources(self, targets):
        """Latest known original transcript for each currently enabled UUID."""
        active_targets = {str(t["surface_id"]): t for t in targets
                          if t.get("enabled", True) and not t.get("paused", False)}
        active = {sid: str(t["workspace_id"]) for sid, t in active_targets.items()}
        try:
            records = self.records()
        except (OSError, ValueError):
            records = {}
        with self.lock:
            candidates = [(dict(source), True) for source in self.open_file_sources.values()]
            native_bindings = dict(self._native_wakeup_bindings)
        candidates.extend(({"surface_id": r.get("surfaceId"), "workspace_id": r.get("workspaceId"),
                           "session_id": sid, "path": r.get("transcriptPath"),
                           "pid": r.get("pid"),
                           "process_start": r.get("pidStartSeconds", 0)}, False)
                          for sid, r in _selected_bindings(records, set(active.items())))
        chosen = {}
        root_key = str(self.sessions_root)
        with self.lock:
            if self.wakeup_root_cache[0] != root_key:
                self.wakeup_root_cache = (root_key, self.sessions_root.resolve())
                self.wakeup_path_cache = {}
            root = self.wakeup_root_cache[1]
            # The main dispatcher and native watcher scan different target
            # sets concurrently. Each pass owns its cache snapshot; never
            # iterate or update the other pass's in-progress dictionary.
            path_cache = self.wakeup_path_cache.copy()
            process_cache = self.wakeup_process_cache
        from ccc_guard_scope import birth
        from ccc_shared_codex_turn import _protected_root
        protected = _protected_root()
        native_births = {}
        paths = set()
        for source, from_reader in candidates:
            sid = source["surface_id"]
            if active.get(sid) != source["workspace_id"] or not source["path"]:
                continue
            try:
                path_key = str(source["path"])
                paths.add(path_key)
                path = path_cache.get(path_key)
                if path is None:
                    path = Path(path_key).resolve()
                    path_cache[path_key] = path
                # Check provenance on EVERY candidate, including cache hits.
                # A Hook naming the same protected path must not inherit a
                # native source's cached placement or original process proof.
                native_source = from_reader and source.get('native_foreground') is True
                if native_source:
                    pin = self._native_wakeup_binding(source)
                    if pin is None or native_bindings.get(sid) != pin or path_key != str(path):
                        continue
                    pid = source['pid']
                    if pid not in native_births:
                        native_births[pid] = birth(pid, codex=True)
                    if native_births[pid] != list(pin[5]):
                        continue
                if not path.is_relative_to(root) and not (
                        native_source and path.is_relative_to(protected)):
                    continue
                # Keep the original canonical file as an advisory source.
                # Re-resolving hundreds of unchanged paths every 250 ms made
                # the event thread compete with the viewport fleet for I/O/GIL.
                # A later symlink retarget cannot redirect this pinned hint;
                # actual sends independently verify the current native writer.
                if (sid not in chosen
                        or (native_source and not chosen[sid].get('native_foreground'))
                        or (bool(native_source) == bool(chosen[sid].get('native_foreground'))
                            and source["process_start"] > chosen[sid]["process_start"])):
                    chosen[sid] = {**source, "path": path}
            except (OSError, ValueError, TypeError):
                continue
        # Scheduling must not depend on cmux's expensive GUI process snapshot:
        # its normal refresh gap used to discard every healthy native monitor
        # at once, producing another full-fleet burst of viewport requests.
        # Direct OS queries check the already-bound PID/start identities.
        # This is advisory coverage only; send still performs its full guards.
        pids = frozenset(s["pid"] for s in chosen.values()
                         if not s.get('native_foreground') and type(s.get("pid")) is int and s["pid"] > 0)
        cached_at, cached_pids, starts = process_cache
        now = time.monotonic()
        if pids != cached_pids or now - cached_at >= 1:
            starts = codex_process_starts(pids) if pids else {}
            process_cache = (now, pids, starts)
        with self.lock:
            if self.wakeup_root_cache[0] == root_key:
                self.wakeup_path_cache = {key: value for key, value in path_cache.items() if key in paths}
                self.wakeup_process_cache = process_cache
        return [{**source, "identity_current": (True if source.get('native_foreground') else
                  bool(source.get("pid") in starts
                       and abs(starts[source["pid"]] - source["process_start"]) < 1))}
                for source in chosen.values()]

    def evidence(self, target):
        turn = self.current_turn(target)
        if not turn or turn.get("kind") != "task_complete":
            return None
        if (not _retryable_completed_error(turn.get("error"))
                or not 5 <= time.time() - turn["at"] <= 24 * 3600):
            return None
        return {"session_id": turn["session_id"], "pid": turn["pid"], "process_start": turn["process_start"],
                "completed_at": turn["at"], "turn_id": turn["turn_id"], "signature": turn["signature"]}

    def _batch_local_409(self, target, guarded):
        """Pin the guard's own app-server writer and native EOF on both reads."""
        from ccc_batch_guard import binding
        refused = {'kind': 'unknown', 'reason': 'batch 409 native completion unverified'}
        try:
            pid, born, sid = guarded['pid'], guarded['birth'], guarded['session_id']
            turn_id, error = guarded['turn_id'], guarded['turn_error']
            if (not guarded.get('start_id') or not isinstance(sid, str) or not sid.strip()
                    or not isinstance(turn_id, str) or not turn_id.strip()
                    or type(guarded.get('at')) not in (int, float)
                    or guarded.get('kind') != 'task_complete' or guarded.get('in_scope') is not True
                    or any(guarded.get(k) is not False for k in ('active', 'pending_turn', 'backend_exited'))
                    or guarded.get('interrupt_requested') or guarded.get('error')
                    or not isinstance(born, list) or len(born) != 2 or any(type(x) is not int for x in born)
                    or born[0] != guarded['process_start'] or not 0 <= born[1] < 1000000
                    or not born[0] + born[1] / 1e6 <= guarded['at'] <= time.time() + 1
                    or native_retry_status_kind(error) != LOCAL_UPSTREAM_409):
                return refused
            path = Path(guarded['transcript'])
            if (not path.is_absolute() or path.suffix != '.jsonl' or path.is_symlink()
                    or path.resolve(strict=True) != path or not path.is_relative_to(self.sessions_root.resolve())):
                return refused
            before = path.stat()
            held = {'device': before.st_dev, 'inode': before.st_ino}
            if (not stat.S_ISREG(before.st_mode)
                    or process_writable_files(pid, identities=True).get(path) != held):
                return refused
            snapshot = task_snapshot(path, sid)
            native_error = (snapshot or {}).get('error')
            if (not snapshot or snapshot['kind'] != 'task_complete' or snapshot['turn_id'] != turn_id
                    or not snapshot.get('terminal_tail')
                    or native_retry_status_kind(native_error) != LOCAL_UPSTREAM_409
                    or native_error.get('message') != error.get('message')
                    or not born[0] + born[1] / 1e6 <= snapshot['at'] <= time.time() + 1
                    or snapshot['signature'] != [before.st_ino, before.st_size, before.st_mtime_ns]
                    or process_writable_files(pid, identities=True).get(path) != held
                    or binding(self.guard_config_path, target) != guarded
                    or _task_stamp(path.stat()) != _task_stamp(before)):
                return refused
            return {**snapshot, 'session_id': sid, 'pid': pid, 'process_start': guarded['process_start'],
                    'birth': born, 'transcript_path': str(path)}
        except (OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError, OverflowError):
            return refused

    def current_turn(self, target):
        """Native lifecycle veto for the window between error display and Stop.

        Legacy clients without a native binding retain the viewport guard. Once
        a current PID/start binding exists, missing/changing lifecycle evidence
        must not turn a displayed error into permission to submit early.
        """
        if self.guard_config_path is not None:
            from ccc_batch_guard import binding
            guarded = binding(self.guard_config_path, target)
            error = guarded.get('turn_error') if guarded else None
            if (isinstance(error, dict) and guarded.get('kind') == 'task_complete'
                    and structured_error_type(error.get('message')) == LOCAL_UPSTREAM_409):
                return self._batch_local_409(target, guarded)
            if guarded and guarded.get("session_id"):
                return {"session_id": guarded["session_id"], "pid": guarded["pid"],
                        "process_start": guarded["process_start"], "kind": guarded["kind"],
                        **({"birth": guarded["birth"]} if "birth" in guarded else {}),
                        "turn_id": guarded.get("turn_id"), "at": guarded.get("at", 0),
                        "error": guarded.get("turn_error"),
                        "signature": [guarded.get("start_id"), guarded.get("turn_id"), guarded.get("at")]}
        if self.process_lookup is not None:
            turn = self._foreground_process_turn(target, self.process_lookup(target))
            if turn is not None:
                return turn
        try:
            records = self.records()
        except FileNotFoundError:
            return self._open_process_turn(target)
        except (OSError, ValueError):
            return {"kind": "unknown"}
        from ccc_guard_scope import birth
        matches = []
        for sid, record in _selected_bindings(records, {(target["surface_id"], target["workspace_id"])}):
            if (record.get("surfaceId") != target["surface_id"]
                    or record.get("workspaceId") != target["workspace_id"]):
                continue
            try:
                if not process_matches(record):
                    continue
                exact_birth = birth(record["pid"], codex=True)
                if ((exact_birth is None and (sys.platform == "darwin" or _proc_pidinfo is not None))
                        or (exact_birth is not None and exact_birth[0] != record["pidStartSeconds"])):
                    return {"kind": "unknown"}
                if record.get("transcriptPath") in (None, ""):
                    # SessionStart can omit this optional locator. Use the same
                    # authentic reader as a missing Hook, with this Hook's exact
                    # session/generation and a new lifecycle; never its old turn.
                    turn = self._open_process_turn(target, fresh=True)
                    if (not isinstance(turn, dict) or turn.get("kind") == "unknown"
                            or exact_birth is None
                            or turn.get("session_id") != sid or turn.get("pid") != record["pid"]
                            or turn.get("process_start") != record["pidStartSeconds"]
                            or turn.get("birth") != list(exact_birth)
                            or not isinstance(turn.get("at"), (int, float))
                            or turn["at"] < exact_birth[0] + exact_birth[1] / 1e6
                            or not process_matches(record) or birth(record["pid"], codex=True) != exact_birth):
                        return {"kind": "unknown"}
                    path = Path(str(turn.get("transcript_path") or "")).resolve()
                    if not path.is_relative_to(self.sessions_root.resolve()):
                        return {"kind": "unknown"}
                    before = path.stat()
                    snapshot = task_snapshot(path, sid)
                    after = path.stat()
                    if (not snapshot or any(snapshot.get(key) != turn.get(key)
                                             for key in ("kind", "at", "turn_id", "error", "signature"))
                            or (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
                               != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
                            or not process_matches(record) or birth(record["pid"], codex=True) != exact_birth
                            or self._open_process_turn(target, fresh=True) != turn):
                        return {"kind": "unknown"}
                    matches.append(turn)
                    continue
                path = Path(str(record.get("transcriptPath") or "")).resolve()
                if not path.is_relative_to(self.sessions_root.resolve()):
                    return {"kind": "unknown"}
                before = path.stat()
                snapshot = task_snapshot(path, sid)
                after = path.stat()
                if (not snapshot or snapshot.get("kind") == "unknown"
                        or not process_matches(record) or birth(record["pid"], codex=True) != exact_birth
                        or (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
                           != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)):
                    return {"kind": "unknown"}
                # Hook records retain their original second-resolution identity.
                # Freshly verified native birth and the same stable transcript
                # must travel with the turn to the Goal and recovery guards.
                generation = {"birth": list(exact_birth)} if exact_birth is not None else {}
                matches.append({"session_id": sid, "pid": record["pid"],
                                "process_start": record["pidStartSeconds"],
                                "transcript_path": str(path), **generation,
                                **(snapshot or {"kind": "unknown"})})
            except (OSError, ValueError, subprocess.SubprocessError):
                return {"kind": "unknown"}
        if not matches:
            return self._open_process_turn(target)
        return matches[0] if len(matches) == 1 else {"kind": "unknown"}

    def _foreground_process_turn(self, target, label):
        """Keep a locator through inventory gaps, never a cached native verdict.

        Shared app-server clients do not hold their own rollout open. Their
        authenticated foreground path must also feed the native wakeup scanner
        and outrank historical Hooks while the GUI process inventory refreshes.
        Every use still verifies the foreground, client, connected writer, lock,
        file identity and current lifecycle through the shared native reader.
        """
        from ccc_client_thread_observation import read_foreground
        from ccc_request_observation_policy import request_observation_directory_matches
        from ccc_shared_codex_turn import current_turn, foreground_selection

        with self.lock:
            known = dict(self.open_file_sources.get(str(target['surface_id']), {}))
        if (not known.get('native_foreground')
                or known.get('workspace_id') != str(target['workspace_id'])):
            known = {}
        pids = label.get('agent_pids', [])
        hinted = label.get('agent_kind') != 'codex' or len(pids) != 1
        if hinted:
            if not known:
                return None
            if label.get('summary') not in {'process refresh pending', 'process lookup unavailable'}:
                return {'kind': 'unknown', 'reason': 'current process inventory conflicts with native client'}
            pids = [known['pid']]
        pid = pids[0]
        status, _, _ = foreground_selection(pid, target)
        if status == 'absent' and not (hinted or known.get('pid') == pid):
            return None  # A client without native foreground support uses the legacy reader.
        if status == 'invalid' and not hinted and not known:
            standalone = self._stale_foreground_standalone_turn(target, pid)
            if standalone is not None:
                return standalone
        turn = current_turn(target, pid, self.sessions_root)
        if turn.get('kind') == 'unknown':
            return turn
        if hinted and any(turn.get(key) != known.get(key) for key in
                          ('pid', 'process_start', 'birth', 'session_id', 'shared_writer')):
            return {'kind': 'unknown', 'reason': 'original native client or selection changed during inventory refresh'}
        path = turn.get('transcript_path')
        if not path or (hinted and path != str(known.get('path'))):
            return {'kind': 'unknown', 'reason': 'original native transcript changed during inventory refresh'}
        with self.lock:
            source = {
                'surface_id': str(target['surface_id']), 'workspace_id': str(target['workspace_id']),
                'session_id': turn['session_id'], 'path': Path(path), 'pid': pid,
                'process_start': turn['process_start'], 'birth': turn['birth'],
                'shared_writer': turn['shared_writer'], 'native_foreground': True,
            }
            self.open_file_sources[str(target['surface_id'])] = source
            self._native_wakeup_bindings[str(target['surface_id'])] = self._native_wakeup_binding(source)
        return turn

    def _stale_foreground_standalone_turn(self, target, pid):
        """Authenticate the primary and all native child writers independently."""
        turn = self._standalone_process_turn(target, pid)
        return turn if turn.get('kind') != 'unknown' else None

    def _standalone_process_turn(self, target, pid):
        from ccc_standalone_primary import current_turn
        turn = current_turn(target, pid, self.sessions_root)
        if turn.get('kind') != 'unknown':
            with self.lock:
                self.open_file_sources[str(target['surface_id'])] = {
                    'surface_id': str(target['surface_id']),
                    'workspace_id': str(target['workspace_id']),
                    'session_id': turn['session_id'], 'path': Path(turn['transcript_path']),
                    'pid': pid, 'process_start': turn['process_start'], 'birth': turn['birth'],
                }
        return turn

    def _open_process_turn(self, target, *, fresh=False):
        """Recover read-only identity when a real SessionStart Hook was lost.

        The current process must belong to this exact workspace and surface.
        Authenticated native selection uses the complete foreground reader;
        legacy clients retain the single-writer locator. No Hook is synthesized.
        Native selection always rechecks its writer and lifecycle; fresh legacy
        admission bypasses the locator cache and rechecks the writer inventory.
        """
        if self.process_lookup is None:
            return None
        from ccc_guard_scope import birth
        # A configured native reader losing its sessions directory is not a
        # legacy client. None permits viewport-only dispatch downstream and
        # could submit while the original turn is still reconnecting.
        if not self.sessions_root.is_dir():
            return {"kind": "unknown"}
        label = self.process_lookup(target)
        hint_started = None
        hint_source = None
        if label.get("agent_kind") != "codex":
            # A GUI refresh gap must not erase an already verified original
            # process. Reuse only its PID hint, then recheck the native start,
            # exact CMUX environment and actual open transcript below. A fresh
            # conflicting/absent label still vetoes this path.
            if label.get("summary") not in {"process refresh pending", "process lookup unavailable"}:
                return {"kind": "unknown"}
            with self.lock:
                known = dict(self.open_file_sources.get(str(target["surface_id"]), {}))
            pid = known.get("pid")
            current = codex_process_starts([pid]).get(pid)
            if (known.get("workspace_id") != str(target["workspace_id"])
                    or known.get("surface_id") != str(target["surface_id"])
                    or current is None or current != known.get("process_start")):
                return {"kind": "unknown"}
            hint_started, pids = current, [pid]
            hint_source = known
        else:
            pids = label.get("agent_pids", [])
        if len(pids) != 1:
            return {"kind": "unknown"}
        pid = pids[0]

        # A native client may hold several thread locks or closed/protected
        # rollouts. Its authenticated foreground selection determines the
        # original thread; a single-open-file assumption must not override it.
        # Legacy/optional stale metadata keeps the existing standalone path.
        from ccc_client_thread_observation import read_foreground
        from ccc_request_observation_policy import request_observation_directory_matches
        from ccc_shared_codex_turn import foreground_selection
        selection_status = foreground_selection(pid, target)[0]
        if selection_status == 'native_tui_invalid':
            return {"kind": "unknown", "reason": "official TUI enrollment invalid"}
        if selection_status == "ok":
            # Reuse the complete foreground path: it pins any inventory-gap
            # hint and publishes authenticated native wakeup provenance.
            return self._foreground_process_turn(target, label) or {"kind": "unknown"}
        if selection_status != 'absent':
            # A stale-generation exception must authenticate the complete
            # primary family. Invalid/required/cleared records never fall
            # through to a single open child rollout.
            return self._standalone_process_turn(target, pid)

        def identity():
            return process_placement_start(pid, target)

        try:
            started = identity()
            exact_birth = birth(pid, codex=True)
            if (started is None or (hint_started is not None and started != hint_started)
                    or (exact_birth is None and (sys.platform == "darwin" or _proc_pidinfo is not None))
                    or (exact_birth is not None and exact_birth[0] != started)
                    or (hint_source is not None and 'birth' in hint_source
                        and hint_source['birth'] != exact_birth)):
                return {"kind": "unknown"}
            cache_key = (pid, started, tuple(exact_birth or ()))
            # Even a cached primary locator must not conceal newly opened
            # primary/child writers in this same process generation.
            held_now = process_writable_files(pid, identities=True)
            if len([p for p in held_now if p.parent.name == 'thread-writer-locks'
                    and p.suffix == '.lock']) > 1:
                return self._standalone_process_turn(target, pid)
            with self.lock:
                cached = self.open_file_cache.get(cache_key)
            if not fresh and cached and time.monotonic() - cached[0] < 1:
                path, sid = cached[1:]
            else:
                files = process_writable_files(pid, identities=True) if fresh else process_writable_files(pid)
                if len([p for p in files if p.parent.name == 'thread-writer-locks'
                        and p.suffix == '.lock']) > 1:
                    return self._standalone_process_turn(target, pid)
                paths = {path for path in files
                         if path.suffix == ".jsonl" and path.is_relative_to(self.sessions_root.resolve())}
                if not paths:
                    return self._idle_process_turn(target, pid, hint_source)
                if len(paths) != 1:
                    return self._standalone_process_turn(target, pid)
                path = paths.pop()
                with path.open() as handle:
                    meta = json.loads(handle.readline())
                sid = meta.get("payload", {}).get("id")
                if meta.get("type") != "session_meta" or not isinstance(sid, str) or not sid:
                    return {"kind": "unknown"}
                with self.lock:
                    self.open_file_cache[cache_key] = (time.monotonic(), path, sid)
            from ccc_standalone_primary import primary_metadata
            if not primary_metadata(path, sid):
                return self._standalone_process_turn(target, pid)
            if hint_source is not None and (
                    sid != hint_source.get("session_id")
                    or path != Path(str(hint_source.get("path") or "")).resolve()):
                return {"kind": "unknown"}
            if fresh:
                held = files[path]
                before = path.stat()
                if held != {"device": before.st_dev, "inode": before.st_ino}:
                    return {"kind": "unknown"}
            snapshot = task_snapshot(path, sid)
            if fresh:
                current_files = process_writable_files(pid, identities=True)
                current_paths = {p for p in current_files
                                 if p.suffix == ".jsonl" and p.is_relative_to(self.sessions_root.resolve())}
                after = path.stat()
                if (current_paths != {path} or current_files.get(path) != held
                        or _task_stamp(before) != _task_stamp(after)
                        or not snapshot
                        or snapshot.get("signature") != [after.st_ino, after.st_size, after.st_mtime_ns]):
                    return {"kind": "unknown"}
            if identity() != started or birth(pid, codex=True) != exact_birth:
                return {"kind": "unknown"}
            # Legacy platforms can lack microsecond birth inspection. When
            # available, carry this freshly checked identity through every
            # open/idle transition; never fill it from the source cache.
            generation = {'birth': list(exact_birth)} if exact_birth is not None else {}
            with self.lock:
                self.open_file_sources[str(target["surface_id"])] = {
                    "surface_id": str(target["surface_id"]), "workspace_id": str(target["workspace_id"]),
                    "session_id": sid, "path": path, "process_start": started,
                    "pid": pid, **generation,
                }
            return {"session_id": sid, "pid": pid, "process_start": started,
                    "transcript_path": str(path),
                    **generation, **(snapshot or {"kind": "unknown"})}
        except (OSError, ValueError, subprocess.SubprocessError):
            return {"kind": "unknown"}

    def _idle_process_turn(self, target, pid, hint_source=None):
        """Codex closes its rollout while idle but retains the thread writer lock.

        A missed SessionStart Hook must not make that original failed turn
        permanently unknowable. The live lock's inode and UUID, exact process
        birth/placement, original file identity and current lifecycle all have
        to agree. This never creates a Hook, session, or continuation itself.
        """
        import ccc_guard_scope as scope

        def linked(path, identity):
            info = path.stat()
            return info.st_dev == identity["device"] and info.st_ino == identity["inode"]

        try:
            process = scope.process(pid)
            if (not process or process["surface_id"] != str(target["surface_id"])
                    or process["environment_workspace_id"] != str(target["workspace_id"])
                    or process.get("remote")):
                return {"kind": "unknown"}
            argv, _ = scope.arguments(pid)
            options = argv[:argv.index("--")] if "--" in argv else argv
            if any(arg == "--remote" or arg.startswith("--remote=") for arg in options):
                return {"kind": "unknown"}
            files = process_writable_files(pid, identities=True)
            locks = [p for p in files if p.parent.name == "thread-writer-locks" and p.suffix == ".lock"]
            if not locks:
                from ccc_shared_codex_turn import current_turn
                return current_turn(target, pid, self.sessions_root)
            if len(locks) != 1:
                return self._standalone_process_turn(target, pid)
            lock = locks[0]
            sid = str(uuid.UUID(lock.stem))
            root = self.sessions_root.resolve()
            native_sessions = (lock.parent.parent / "sessions").resolve()
            if (not native_sessions.is_relative_to(root) or not native_sessions.is_dir()
                    or not linked(lock, files[lock])):
                return {"kind": "unknown"}
            key = (pid, tuple(process["birth"]), sid, files[lock]["device"], files[lock]["inode"])
            with self.lock:
                cached = self.idle_file_cache.get(key)
            if cached:
                path, file_identity = cached
                if not linked(path, file_identity):
                    return {"kind": "unknown"}
            else:
                candidates = list(native_sessions.rglob(f"*-{sid}.jsonl"))
                if len(candidates) != 1:
                    return {"kind": "unknown"}
                path = candidates[0].resolve()
                if not path.is_relative_to(native_sessions):
                    return {"kind": "unknown"}
                info = path.stat()
                file_identity = {"device": info.st_dev, "inode": info.st_ino}
            if hint_source is not None and (
                    sid != hint_source.get("session_id")
                    or path != Path(str(hint_source.get("path") or "")).resolve()):
                return {"kind": "unknown"}
            from ccc_standalone_primary import primary_metadata
            if not primary_metadata(path, sid):
                return {"kind": "unknown", "reason": "native writer is not a primary CLI"}
            snapshot = task_snapshot(path, sid)
            born = process["birth"][0] + process["birth"][1] / 1e6
            if not snapshot or snapshot["at"] < born:
                return {"kind": "unknown"}
            current_files = process_writable_files(pid, identities=True)
            current_locks = {p for p in current_files if p.parent.name == "thread-writer-locks" and p.suffix == ".lock"}
            current_rollouts = {p for p in current_files if p.suffix == ".jsonl" and p.is_relative_to(root)}
            if (scope.process(pid) != process or current_locks != {lock}
                    or current_files.get(lock) != files[lock] or not linked(lock, files[lock])
                    or not linked(path, file_identity)
                    or current_rollouts - {path}
                    or (path in current_files and current_files[path] != file_identity)):
                return {"kind": "unknown"}
            with self.lock:
                self.idle_file_cache[key] = (path, file_identity)
                self.open_file_sources[str(target["surface_id"])] = {
                    "surface_id": str(target["surface_id"]), "workspace_id": str(target["workspace_id"]),
                    "session_id": sid, "path": path, "process_start": process["process_start"], "pid": pid,
                    "birth": list(process["birth"]),
                }
            return {"session_id": sid, "pid": pid, "process_start": process["process_start"],
                    "transcript_path": str(path), "birth": process["birth"], **snapshot}
        except (OSError, ValueError, RuntimeError, KeyError, TypeError):
            return {"kind": "unknown"}

    def initial_session(self, target, created_after):
        """Identify a newly created, still empty CLI for the explicit batch action.

        Codex 0.154 holds its native UUID writer lock before it creates a rollout.
        This is never failed-turn evidence and cannot authorize guard retries.
        Require the exact live process, a newly minted UUID, and no prior rollout.
        """
        if self.process_lookup is None:
            return None
        label = self.process_lookup(target)
        pids = label.get("agent_pids", [])
        if label.get("agent_kind") != "codex" or len(pids) != 1:
            return None
        pid = pids[0]
        try:
            started = process_placement_start(pid, target)
            if started is None or started < created_after - 1:
                return None
            files = process_writable_files(pid)
            root = self.sessions_root.resolve()
            if any(p.suffix == ".jsonl" and p.is_relative_to(root) for p in files):
                return None
            locks = [p for p in files if p.suffix == ".lock" and p.parent.name == "thread-writer-locks"]
            if len(locks) != 1:
                return None
            lock = locks[0]
            session = uuid.UUID(lock.stem)
            minted = (session.int >> 80) / 1000
            native_sessions = lock.parent.parent / "sessions"
            if (session.version != 7 or not created_after - .001 <= minted <= time.time() + 1
                    or not native_sessions.resolve().is_relative_to(root)
                    or not native_sessions.is_dir()
                    or next(native_sessions.rglob(f"*{session}.jsonl"), None) is not None
                    or process_placement_start(pid, target) != started):
                return None
            return {"kind": "uninitialized", "session_id": str(session), "pid": pid, "process_start": started}
        except (OSError, ValueError, subprocess.SubprocessError):
            return None

    def write_attempt(self, key, record):
        with self.lock:
            if self.attempts is None:
                raise RuntimeError("queue recovery ledger unreadable")
            # Separate native lanes share this historical ledger. Merge the
            # current file under an OS lock, never overwrite another lane's
            # input intent with an old in-memory snapshot.
            self.ledger.parent.mkdir(parents=True, exist_ok=True)
            with self.ledger.with_name(self.ledger.name + ".lock").open("a+b") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                try:
                    self._refresh_attempts()
                    if self.attempts is None:
                        raise RuntimeError("queue recovery ledger unreadable")
                    prior = self.attempts.get(key)
                    if prior and prior.get('phase') != record.get('phase'):
                        if prior.get('phase') == 'draft_changed':
                            raise QueueDraftChanged('draft was already retired')
                        if (record.get('phase') == 'draft_changed'
                                and prior.get('phase') not in {'editing', 'awaiting_echo', 'edited', 'submitting'}):
                            return
                    updated = {**self.attempts, key: record}
                    from cmux_codex_watch import atomic_write_json
                    atomic_write_json(self.ledger, updated)
                    self.attempts, self._ledger_seen = updated, True
                finally:
                    fcntl.flock(lock, fcntl.LOCK_UN)

    def _refresh_attempts(self):
        try:
            value = json.loads(self.ledger.read_bytes())
            if not isinstance(value, dict) or any(not isinstance(r, dict) for r in value.values()):
                raise ValueError("invalid queue recovery ledger")
            self.attempts, self._ledger_seen = value, True
        except FileNotFoundError:
            if self._ledger_seen:
                self.attempts = None
        except (OSError, ValueError, TypeError):
            self.attempts = None

    def observe_draft(self, target, fingerprint):
        """Retire a displaced draft on the first observed frame, even while paused."""
        sid = target['surface_id']
        with self.lock:
            pending = [(key, item) for key, item in (self.attempts or {}).items()
                       if item.get('surface_id') == sid and item.get('phase') == 'edited']
            if not pending:
                return
            for key, item in pending:
                message = item.get('message', self.message)
                if (target.get('workspace_id') == item.get('workspace_id')
                        and (fingerprint is None or (message and fingerprint == hashlib.sha256(message.encode()).digest()))):
                    continue
                self.write_attempt(key, {**item, 'phase': 'draft_changed'})

    def has_pending_draft(self, sid):
        with self.lock:
            # A second lane can replace the ledger. Avoid rereading unchanged
            # JSON on every unrelated surface. The write lock rechecks it.
            try:
                info = self.ledger.stat()
            except (OSError, AttributeError):
                self._refresh_attempts()
                self._last_probe_stamp = None
            else:
                stamp = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
                if stamp != self._last_probe_stamp:
                    self._refresh_attempts()
                    self._last_probe_stamp = stamp
            return bool(self.attempts and any(r.get("surface_id") == sid and r.get("phase") == "edited"
                                             for r in self.attempts.values()))

    def blocks_turn(self, target, turn):
        """A queue key already attempted for this turn also consumes goal retry.

        Includes ambiguous edits/Enter and survives daemon restart. Transport
        acknowledgement does not mean native lifecycle has caught up yet.
        """
        with self.lock:
            self._refresh_attempts()
            return self.attempts is None or any(
                r.get('surface_id') == target['surface_id']
                and r.get('workspace_id') == target['workspace_id']
                and r.get('session_id') == turn.get('session_id')
                and r.get('turn_id') == turn.get('turn_id')
                for r in self.attempts.values())

    def recover(self, target, runtime, *, read_view, edit_queued, enter, authorized, message=None, read_evidence=None):
        # Each invocation owns its exact text. Never mutate the shared default
        # while other B/b/N surfaces are recovering their own queued inputs.
        message = self.message if message is None else message
        evidence_now = (lambda: self.evidence(target)) if read_evidence is None else read_evidence
        sid = target["surface_id"]
        with self.lock:
            self._refresh_attempts()
            if self.attempts is None or time.monotonic() < self.next_probe.get(sid, 0):
                return ""
            self.next_probe[sid] = time.monotonic() + 5
        if (runtime.delivery_status in {"unknown", "sending"}
                or (runtime.send_count < 1 and not self.has_pending_draft(sid))
                or target.get("paused") or not target.get("enabled", True)):
            return ""
        try:
            evidence = evidence_now()
            if not evidence:
                return ""
            turn = {k: evidence.get(k) for k in ("session_id", "pid", "process_start", "completed_at", "turn_id")}
            key = hashlib.sha256(json.dumps([sid, turn], sort_keys=True).encode()).hexdigest()
            with self.lock:
                previous = self.attempts.get(key)
            if previous is None and self.blocks_turn(target, evidence):
                return "queue_recovery_unconfirmed"

            def valid():
                return evidence_now() == evidence

            if previous and (previous.get('workspace_id') != target['workspace_id']
                             or previous.get('signature') != evidence.get('signature')):
                return "queue_recovery_unconfirmed"
            if previous and previous.get('message', self.message) != message:
                return "queue_recovery_unconfirmed"
            if previous and previous['phase'] not in {'edit_refused', 'edited'}:
                # Legacy unconfirmed records cannot prove continuous ownership.
                return "" if previous['phase'] == 'submitted' else "queue_recovery_unconfirmed"
            if previous and previous['phase'] == 'edited':
                # Older releases persisted edited on transport ACK alone.
                if previous.get('echo_verified') is not True:
                    return 'queue_recovery_unconfirmed'
                record = previous
                view = read_view()
            else:
                view = read_view()
                if (not view.get('empty') or view.get('busy') or not view.get('editable')
                        or view.get('queued') != [message] or not authorized() or not valid()):
                    return ""
                record = {"surface_id": sid, "workspace_id": target["workspace_id"],
                          **evidence, "message": message, "phase": "editing", "at": time.time()}
                self.write_attempt(key, record)
                if edit_queued() is False:
                    # Only a proven refusal before input can release Edit.
                    self.write_attempt(key, {**record, 'phase': 'edit_refused'})
                    return ""
                # The edit may have been accepted without any observable echo.
                # On timeout or restart this phase permits neither key.
                self.write_attempt(key, {**record, 'phase': 'awaiting_echo'})
                # The transport may acknowledge the key one redraw before the
                # TUI updates. Only re-read the exact original queue, bounded
                # by two additional frames. Never resend Edit or poll a draft.
                original_view = view
                for delay in (0.15, 0.1, 0.2):
                    time.sleep(delay)
                    view = read_view()
                    if view != original_view or view.get('busy'):
                        break
                    if not authorized() or not valid():
                        break

            if view.get('draft_unknown'):
                return 'queue_recovery_unconfirmed'
            if view.get('queued') or view.get('draft') != message:
                # Once an unrelated draft is observed, matching text later is
                # insufficient evidence of ownership, including across restart.
                self.write_attempt(key, {**record, 'phase': 'draft_changed'})
                return "queue_recovery_unconfirmed"
            if view.get('busy'):
                return 'queue_recovery_unconfirmed'
            if record.get('phase') != 'edited':
                record = {**record, 'phase': 'edited', 'echo_verified': True}
                self.write_attempt(key, record)
            if not authorized() or not valid():
                return "queue_recovery_unconfirmed"
            self.write_attempt(key, {**record, 'phase': 'submitting'})
            if enter() is False:
                # The final guard refused before I/O. No exceptions or lost
                # acknowledgements reach this path.
                self.write_attempt(key, {**record, 'phase': 'edited'})
                return "queue_recovery_unconfirmed"
            self.write_attempt(key, {**record, 'phase': 'submitted', 'submitted_at': time.time()})
            return "queue_recovery_submitted"
        except QueueDraftChanged:
            if 'record' in locals():
                self.write_attempt(key, {**record, 'phase': 'draft_changed'})
            return 'queue_recovery_unconfirmed'
        except Exception:
            # Do not repeat a potentially delivered key. The pre-written record
            # survives both transport uncertainty and daemon restarts.
            return "queue_recovery_unconfirmed" if 'record' in locals() else ""
