"""Allowlisted AGY failures in authenticated Herdr and cmux terminals. Never select by title."""
from __future__ import annotations

import hashlib
import itertools
import json
import math
import os
from pathlib import Path
import re
import stat
import subprocess
import time
import uuid

PROMPT = '任务请继续'
LEDGER = 'herdr-agy-input-ledger.json'
TRANSCRIPT_TAIL_LIMIT = 512 * 1024
RECEIPT_TRANSCRIPT_LIMIT = 4 * 1024 * 1024
LOG_TAIL_LIMIT = 4 * 1024 * 1024
LOG_MAX_TAIL_LIMIT = 32 * 1024 * 1024
LOG_APPEND_DELTA_LIMIT = 256 * 1024
CONSECUTIVE_BACKOFF = (15, 30, 60, 120, 300)
PREFIX = 'agent executor error: '
SUFFIX = ': Error 524, Message: , Status: 524 Origin Time-out, Details: []'
STAGES = {'generation': 'generating and executing',
          'summary': 'pre-invocation hook: context summarization'}
ALLOWED = {PREFIX + stage + SUFFIX: name for name, stage in STAGES.items()}
ALLOWED_KINDS = frozenset(STAGES) | {stage + '_502_' + reason for stage in STAGES
                                    for reason in ('eof', 'closed', 'transport', 'route')}
HEADS_502 = {key: PREFIX + stage + ': Error 502, Message: ' for key, stage in STAGES.items()}
EOF_502_PREFIX = HEADS_502['generation']
END_502 = ', Status: UNAVAILABLE, Details: []'
EOF_502_TAIL = re.compile(r'EOF occurred in violation of protocol \(_ssl\.c:[0-9]+\)' + re.escape(END_502))
CLOSED_502_TAIL = 'Remote end closed connection without response' + END_502
TRANSPORT_ERRORS = frozenset(('RemoteDisconnected', 'ConnectionResetError', 'ConnectionAbortedError',
                              'BrokenPipeError', 'TimeoutError', 'timeout', 'SSLEOFError'))


def _extra_502_eof_prefixes(guard_config):
    config = guard_config or {}
    raw = config.get('agy_502_eof_prefixes') or ()
    require(isinstance(raw, (list, tuple)), 'invalid_agy_502_eof_prefixes')
    for item in raw:
        require(isinstance(item, str) and item and '\n' not in item
                and '\r' not in item and ',' not in item, 'invalid_agy_502_eof_prefixes')
    relay = config.get('agy_relay')
    if relay is None:
        return tuple(raw)
    fields = ('transport_prefix', 'id_separator', 'route_prefix', 'log', 'profile')
    require(isinstance(relay, dict) and set(relay) == set(fields) and all(
        isinstance(relay[k], str) and 0 < len(relay[k]) <= 512 and relay[k].isprintable()
        for k in fields) and relay['transport_prefix'] != relay['route_prefix']
        and all(Path(relay[k]).is_absolute() for k in ('log', 'profile')), 'invalid_relay_config')
    return dict(relay, legacy=tuple(raw))


def match_allowed(text, extra_502_eof_prefixes=()):
    """Classify syntax only. A numbered error still requires independent relay evidence."""
    if text in ALLOWED:
        return ALLOWED[text]
    cfg = extra_502_eof_prefixes
    prefixes = cfg['legacy'] if isinstance(cfg, dict) else cfg
    for stage, head in HEADS_502.items():
        if not text.startswith(head) or not text.endswith(END_502):
            continue
        rest = text[len(head):]
        for prefix in prefixes:
            if prefix and rest.startswith(prefix):
                if EOF_502_TAIL.fullmatch(rest[len(prefix):]):
                    return stage + '_502_eof'
                if rest[len(prefix):] == CLOSED_502_TAIL:
                    return stage + '_502_closed'
        if not isinstance(cfg, dict):
            return None
        body = rest[:-len(END_502)]
        ident = body[-32:]
        if not re.fullmatch('[0-9a-f]{32}', ident):
            return None
        if body[:-32] == cfg['route_prefix']:
            return (stage + '_502_route', 'RouteError', ident)
        if body.startswith(cfg['transport_prefix']) and body[:-32].endswith(cfg['id_separator']):
            name = body[len(cfg['transport_prefix']):-32-len(cfg['id_separator'])]
            if name in TRANSPORT_ERRORS:
                return (stage + '_502_transport', name, ident)
    return None


SGR = re.compile(r'\x1b\[[0-9;]*m')
UUID = r'[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}'
HEADER = re.compile(r'([IEWF])\d{4} \d\d:\d\d:\d\d\.\d{6}\s+\d+ ([a-z_]+\.go):\d+\] (.*)')
ID = re.compile(r'Error ID: (' + UUID + r')-([1-9][0-9]{0,9})')
RULE = re.compile(r'─{12,}')
EMPTY_PROMPT_RAW = '\x1b[0m\x1b[38;5;12m>\x1b[0m'
ARTIFACT_BANNER_RAW = re.compile(
    r' +\x1b\[0m\x1b\[1m\x1b\[38;5;3m[1-9][0-9]* artifacts? · /artifact to review\x1b\[0m'
)
ARTIFACT_BANNER_PLAIN = re.compile(r' +[1-9][0-9]* artifacts? · /artifact to review')
SURVEY_LINE1_RAW = " \x1b[0m\x1b[1mHow's the CLI experience so far? Help us improve:\x1b[0m"
SURVEY_LINE2_RAW = ' \x1b[0m\x1b[38;5;12m[1] Good  [2] Fine  [3] Bad  [0] Skip\x1b[0m'
SURVEY_LINE1_PLAIN = " How's the CLI experience so far? Help us improve:"
SURVEY_LINE2_PLAIN = ' [1] Good  [2] Fine  [3] Bad  [0] Skip'
STATUS_TRAY_TIMER_PREFIXES = (
    '  \x1b[0m\x1b[38;5;3m●\x1b[0m [',
    '  \x1b[0m\x1b[38;5;2m●\x1b[0m [',
)
STATUS_TRAY_TIMER_CLEAN = re.compile(
    r'  ● \[\d\d:\d\d:\d\d\] [^\r\n]+ (?:running|pending|scheduled|done|completed|exited|idle)'
)
STATUS_TRAY_AGENT_PREFIX = '  \x1b[0m\x1b[38;5;220m●\x1b[0m Agent('
STATUS_TRAY_AGENT_CLEAN = re.compile(r'  ● Agent\([^\r\n]+\) · [^\r\n]+')
STATUS_TRAY_SWARM_PREFIXES = (
    '  \x1b[0m\x1b[38;5;3m●\x1b[0m Swarm(',
    '  \x1b[0m\x1b[38;5;2m●\x1b[0m Swarm(',
)
STATUS_TRAY_SWARM_CLEAN = re.compile(r'  ● Swarm\([^\r\n]+\)[^\r\n]* · alt\+s board · alt\+x dismiss')
FOOTER = re.compile(
    r'\? for shortcuts +(?:Gemini|Claude|GPT)[ -][\w .+()/\-]+ · [\w -]+'
    r'(?: · (?:[1-9][0-9]* task\(s\) · /tasks|[1-9][0-9]* subagent\(s\)|周配额 [^\r\n]+))*'
)


def _valid_status_tray_line(raw_line, clean_line):
    """Accept only structured AGY timer/subagent/Swarm status tray rows, never arbitrary prompts."""
    if raw_line.startswith(STATUS_TRAY_TIMER_PREFIXES):
        return bool(STATUS_TRAY_TIMER_CLEAN.fullmatch(clean_line))
    if raw_line.startswith(STATUS_TRAY_AGENT_PREFIX):
        return bool(STATUS_TRAY_AGENT_CLEAN.fullmatch(clean_line))
    if raw_line.startswith(STATUS_TRAY_SWARM_PREFIXES):
        return bool(STATUS_TRAY_SWARM_CLEAN.fullmatch(clean_line))
    return False


class Hold(ValueError):
    pass


def require(value, reason):
    if not value:
        raise Hold(reason)


def digest(data):
    return hashlib.sha256(data).hexdigest()


MAX_CARD_ROWS = 8
MAX_ID_ROWS = 3
MAX_CARD_CHARS = 4096
_SCREEN_HEADS = {h: re.compile(h.replace(' ', ' +')) for h in HEADS_502.values()}


def _ink_joins(rows):
    """Ink may break a word or consume one space between words."""
    parts = [part.lstrip(' ') for part in rows]
    for seps in itertools.product(('', ' '), repeat=len(parts) - 1):
        yield parts[0] + ''.join(sep + part for sep, part in zip(seps, parts[1:]))


def _screen_message(message):
    # Only fixed display text can lose padding. Preserve the pinned relay verbatim.
    for prefix, pattern in _SCREEN_HEADS.items():
        head = pattern.match(message)
        if head:
            body = message[head.end():]
            for label in ('EOF ', 'Remote ', ', Status:'):
                relay, marker, tail = body.rpartition(label)
                if marker:
                    return prefix + relay + re.sub(' +', ' ', marker + tail)
            return message
    return re.sub(' +', ' ', message).replace('Message:,', 'Message: ,')


def _match_wrapped_card(raw_seg, clean_seg, extra_502_eof_prefixes=()):
    """Require a unique full allowlisted message across at most seven physical breaks."""
    if (not 1 <= len(clean_seg) <= MAX_CARD_ROWS or not all(clean_seg)
            or sum(map(len, raw_seg)) > MAX_CARD_CHARS):
        return None

    def messages():
        if len(clean_seg) > 1:
            yield ''.join(SGR.sub('', x) for x in raw_seg).lstrip(' ')[2:].lstrip(' ')
        for joined in _ink_joins(clean_seg):
            yield joined[2:].lstrip(' ')

    matched = kind = None
    for text in messages():
        for message in (text, _screen_message(text)):
            candidate = match_allowed(message, extra_502_eof_prefixes)
            if candidate is not None:
                # Different pinned relay strings can map to the same 502 kind.
                if matched is not None and matched != message:
                    return None
                matched, kind = message, candidate
    return kind


def _colored_fragment(row, color):
    """Require each complete card fragment in the pinned color."""
    prefix = f'\x1b[0m\x1b[38;5;{color}m'
    row = row.lstrip(' ')
    if not row.startswith(prefix):
        return False
    content = row[len(prefix):].rstrip(' ').removesuffix('\x1b[0m')
    return bool(content.strip(' ')) and '\x1b' not in content


def _latest_error_id(lines, end, raw=None):
    """Read only the adjacent ID block. Do not extend a complete ID with later digits."""
    for start in range(end, max(0, end - MAX_ID_ROWS), -1):
        row = lines[start]
        require(row and len(row) <= 128, 'no_latest_error_id')
        if raw is not None:
            require(_colored_fragment(raw[start], 8), 'no_latest_error_id')
        if not row.lstrip(' ').startswith('E'):
            continue
        for stop in range(start, end + 1):
            for joined in _ink_joins(lines[start:stop + 1]):
                m = ID.fullmatch(re.sub(' +', ' ', joined))
                if m:
                    require(stop == end, 'no_latest_error_id')
                    return start, m
        break
    raise Hold('no_latest_error_id')


def _parse_error_card_above(raw, lines, end_idx, extra_502_eof_prefixes=()):
    i = end_idx
    if i >= 0 and ARTIFACT_BANNER_RAW.fullmatch(raw[i]):
        i -= 1
    while i >= 0 and not lines[i]:
        i -= 1
    i, m = _latest_error_id(lines, i, raw)
    for j in range(i - 1, max(-1, i - MAX_CARD_ROWS - 1), -1):
        require(_colored_fragment(raw[j], 1), 'untrusted_error_card')
        if lines[j].lstrip(' ').startswith('⚠ '):
            kind = _match_wrapped_card(raw[j:i], lines[j:i], extra_502_eof_prefixes)
            if kind is not None:
                return kind, m[1], int(m[2])
            break
    raise Hold('outside_524_allowlist')


def screen_survey(text, extra_502_eof_prefixes=()):
    """Match AGY's exact 2-line CLI experience survey directly below an allowlisted error card."""
    raw = text.replace('\r\n', '\n').rstrip('\n').split('\n')
    lines = [SGR.sub('', line).rstrip(' ') for line in raw]
    if len(lines) < 6 or not FOOTER.fullmatch(lines[-1]):
        return None
    k = len(lines) - 2
    while k >= 0 and not lines[k]:
        k -= 1
    if k < 2 or raw[k] != SURVEY_LINE2_RAW or raw[k - 1] != SURVEY_LINE1_RAW:
        return None
    try:
        return _parse_error_card_above(raw, lines, k - 2, extra_502_eof_prefixes)
    except Hold:
        return None


def screen(text, extra_502_eof_prefixes=()):
    """Only the last complete red card immediately before an empty idle editor."""
    raw = text.replace('\r\n', '\n').rstrip('\n').split('\n')
    lines = [SGR.sub('', line).rstrip(' ') for line in raw]
    require(len(lines) >= 6 and FOOTER.fullmatch(lines[-1]), 'busy_or_dialog')
    bottom_rule = len(lines) - 2
    rule = lines[bottom_rule]
    require(RULE.fullmatch(rule), 'draft_or_unknown')
    if bottom_rule >= 2 and lines[bottom_rule - 2] == rule and raw[bottom_rule - 1] == EMPTY_PROMPT_RAW:
        top_rule = bottom_rule - 2
    else:
        # Optional AGY native status tray (background timer/tasks/subagents/Swarm)
        # between the empty composer's bottom rule and the footer's rule.
        top_rule = None
        for tray_len in range(1, 9):
            mid_rule = bottom_rule - tray_len - 1
            if mid_rule < 2:
                break
            if (lines[mid_rule] == rule and lines[mid_rule - 2] == rule
                    and raw[mid_rule - 1] == EMPTY_PROMPT_RAW
                    and all(_valid_status_tray_line(raw[k], lines[k])
                            for k in range(mid_rule + 1, bottom_rule))):
                top_rule = mid_rule - 2
                break
        require(top_rule is not None, 'draft_or_unknown')
    return _parse_error_card_above(raw, lines, top_rule - 1, extra_502_eof_prefixes)


def _valid_status_tray_plain(clean_line):
    return bool(STATUS_TRAY_TIMER_CLEAN.fullmatch(clean_line)
                or STATUS_TRAY_AGENT_CLEAN.fullmatch(clean_line)
                or STATUS_TRAY_SWARM_CLEAN.fullmatch(clean_line))


def _parse_error_card_above_plain(lines, end_idx, extra_502_eof_prefixes=()):
    i = end_idx
    if i >= 0 and ARTIFACT_BANNER_PLAIN.fullmatch(lines[i]):
        i -= 1
    while i >= 0 and not lines[i]:
        i -= 1
    i, m = _latest_error_id(lines, i)
    for j in range(i - 1, max(-1, i - MAX_CARD_ROWS - 1), -1):
        require(bool(lines[j]), 'untrusted_error_card')
        if lines[j].lstrip(' ').startswith('⚠ '):
            kind = _match_wrapped_card(lines[j:i], lines[j:i], extra_502_eof_prefixes)
            if kind is not None:
                return kind, m[1], int(m[2])
            break
    raise Hold('outside_524_allowlist')


def screen_plain(text, extra_502_eof_prefixes=()):
    """Plain-text equivalent of screen() for pure cmux surfaces (always paired with kernel native proof)."""
    lines = [SGR.sub('', line).rstrip(' ') for line in text.replace('\r\n', '\n').rstrip('\n').split('\n')]
    require(len(lines) >= 6 and FOOTER.fullmatch(lines[-1]), 'busy_or_dialog')
    bottom_rule = len(lines) - 2
    rule = lines[bottom_rule]
    require(RULE.fullmatch(rule), 'draft_or_unknown')
    if bottom_rule >= 2 and lines[bottom_rule - 2] == rule and lines[bottom_rule - 1] == '>':
        top_rule = bottom_rule - 2
    else:
        top_rule = None
        for tray_len in range(1, 9):
            mid_rule = bottom_rule - tray_len - 1
            if mid_rule < 2:
                break
            if (lines[mid_rule] == rule and lines[mid_rule - 2] == rule
                    and lines[mid_rule - 1] == '>'
                    and all(_valid_status_tray_plain(lines[k]) for k in range(mid_rule + 1, bottom_rule))):
                top_rule = mid_rule - 2
                break
        require(top_rule is not None, 'draft_or_unknown')
    return _parse_error_card_above_plain(lines, top_rule - 1, extra_502_eof_prefixes)


def screen_survey_plain(text, extra_502_eof_prefixes=()):
    """Plain-text AGY CLI feedback survey detector for pure cmux surfaces."""
    lines = [SGR.sub('', line).rstrip(' ') for line in text.replace('\r\n', '\n').rstrip('\n').split('\n')]
    if len(lines) < 6 or not FOOTER.fullmatch(lines[-1]):
        return None
    k = len(lines) - 2
    while k >= 0 and not lines[k]:
        k -= 1
    if k < 2 or lines[k] != SURVEY_LINE2_PLAIN or lines[k - 1] != SURVEY_LINE1_PLAIN:
        return None
    try:
        return _parse_error_card_above_plain(lines, k - 2, extra_502_eof_prefixes)
    except Hold:
        return None


def tail(path, held=None, limit=TRANSCRIPT_TAIL_LIMIT, *, allow_append=False):
    before = path.lstat()
    require(stat.S_ISREG(before.st_mode) and before.st_uid == os.geteuid()
            and not before.st_mode & 0o022 and path.resolve(strict=True) == path,
            'unsafe_evidence_path')
    if held is not None:
        require(held == dict(device=before.st_dev, inode=before.st_ino), 'writer_replaced')
    with path.open('rb') as f:
        require(os.path.samestat(os.fstat(f.fileno()), before), 'descriptor_changed')
        offset = max(0, before.st_size - limit)
        # A bounded window may start exactly on a record boundary.
        f.seek(offset - 1 if offset else 0)
        partial = offset > 0 and f.read(1) != b'\n'
        want = before.st_size - offset
        data = f.read(want)
        after = path.lstat()
        if allow_append:
            require(os.path.samestat(before, after) and after.st_size >= before.st_size
                    and len(data) == want and data.endswith(b'\n'), 'unstable_tail')
            cursor = before.st_size
            total_extra = 0
            for _ in range(3):
                if after.st_size == cursor:
                    break
                delta = after.st_size - cursor
                total_extra += delta
                require(0 < delta and total_extra <= LOG_APPEND_DELTA_LIMIT, 'unstable_tail')
                extra = f.read(delta)
                require(len(extra) == delta and extra.endswith(b'\n'), 'unstable_tail')
                # Appended tail may only contain benign non-event lines (e.g. telemetry);
                # any new submit, session switch, veto, or error blocks this cycle.
                for entry in extra.splitlines():
                    match = HEADER.fullmatch(entry.decode('utf-8', 'replace'))
                    require(match and (match[1], match[2]) == ('E', 'client.go')
                            and match[3].startswith('Post "https://play.googleapis.com/log')
                            and not any(log_events(entry + b'\n', cursor)), 'unstable_tail')
                cursor = after.st_size
                after = path.lstat()
                require(os.path.samestat(before, after) and after.st_size >= cursor, 'unstable_tail')
            else:
                require(after.st_size == cursor, 'unstable_tail')
        else:
            stable = (os.path.samestat(before, after) and before.st_size == after.st_size
                      and before.st_mtime_ns == after.st_mtime_ns
                      and len(data) == want and data.endswith(b'\n'))
            require(stable, 'unstable_tail')
    if partial:
        require(b'\n' in data, 'unstable_tail')
        pos = data.index(b'\n') + 1
        offset += pos
        data = data[pos:]
    return (before.st_dev, before.st_ino), offset, data


def _recorded_502(attempt, offset, line, msg):
    """Recognize one already written failure for reconciliation only."""
    if attempt and 'failure_kind' in attempt:
        stage = attempt['kind']
        return (stage in STAGES and attempt['failure_kind'].startswith(stage + '_502_')
                and msg.startswith(HEADS_502[stage]) and msg.endswith(END_502)
                and attempt.get('phase') in ('submitted', 'write_unknown')
                and attempt.get('input_operations') == 1 and offset == attempt.get('log_end')
                and line.endswith(b'\n') and digest(line) == attempt.get('failure_hash'))
    return (attempt is not None and attempt.get('kind') == 'generation_502_eof'
            and attempt.get('phase') in ('submitted', 'write_unknown')
            and attempt.get('input_operations') == 1 and offset == attempt.get('log_end')
            and line.endswith(b'\n') and digest(line) == attempt.get('failure_hash')
            and re.fullmatch(r'agent executor error: generating and executing: Error 502, Message: '
                             r'[^,\r\n]+EOF occurred in violation of protocol \(_ssl\.c:[0-9]+\), '
                             r'Status: UNAVAILABLE, Details: \[\]', msg) is not None)


_SENDING_FIELDS = {'items': '1', 'media': '0', 'tags': '0',
                   'files': '0', 'images': '0', 'attachments': '0'}


def _sending_counts(body):
    """Closed set of explicit counts. Never let a second occurrence mask a conflict."""
    if len(body) > 128:
        return False
    seen = set()
    for field in body.split(', '):
        key, sep, value = field.partition('=')
        if not sep or key in seen or _SENDING_FIELDS.get(key) != value:
            return False
        seen.add(key)
    return {'items', 'media'} <= seen


def log_events(data, offset=0, extra_502_eof_prefixes=(), *, receipt_attempt=None):
    duplicate = None
    for line in data.splitlines(keepends=True):
        offset += len(line)
        expected, duplicate = duplicate, None
        match = HEADER.fullmatch(line[:-1].decode('utf-8', 'replace'))
        if not match:
            continue
        level, where, msg = match.groups()
        if where == 'latency_breakdown.go' and msg.startswith('SEND_USER_CASCADE_MESSAGE_LATENCY '):
            ids = [re.findall(r'\b' + k + r':(' + UUID + r')\b', msg)
                   for k in ('cascade_id', 'trajectory_id')]
            if level == 'I' and ' status:OK ' in msg and all(len(v) == 1 for v in ids):
                yield offset, 'submit', (ids[0][0], ids[1][0]), digest(line)
            else:
                yield offset, 'veto', None, None
        elif msg.startswith(('Sending user message to conversation ',
                             'Forwarding user message to conversation ')):
            m = re.fullmatch(r'(Forwarding|Sending) user message to conversation (' + UUID +
                             r') [(]([^()]*)[)]', msg)
            if (m and level == 'I'
                    and ((m[1] == 'Sending' and where == 'server.go' and _sending_counts(m[3]))
                         or (m[1] == 'Forwarding' and where == 'conversation_manager.go'
                             and m[3] == 'items=1, media=0'))):
                yield offset, 'prefix', (m[1], m[2]), None
            else:
                yield offset, 'veto', None, None
        elif msg.startswith('agent executor error'):
            kind = match_allowed(msg, extra_502_eof_prefixes) if (level == 'E' and where == 'errorreport.go') else None
            if (level == 'E' and where == 'errorreport.go'
                    and _recorded_502(receipt_attempt, offset, line, msg)):
                kind = receipt_attempt['kind']
            if kind is not None:
                duplicate = msg[len(PREFIX):]
                yield offset, 'error', kind, digest(line)
            else:
                yield offset, 'veto', None, None
        elif where == 'errorreport.go' and level in ('E', 'F'):
            # A second line duplicates the same failure without the executor prefix.
            if level != 'E' or msg != expected:
                yield offset, 'veto', None, None


def _progress_between_failures(log, transcript, chain, index, extra_502_eof_prefixes=()):
    """Require evidence of resumed model work after earlier 524s.

    An AGY CLI log has local month/day and no year. Bind each event to the
    transcript's UTC timestamp, then require the matching skipped error step,
    SYSTEM_MESSAGE and completed model work. Never skip a submit or a veto.
    """
    from datetime import datetime, timedelta
    reason = 'unproven_524_sequence'
    require(transcript is not None and len(chain) >= 3, reason)
    _, offset, data = log
    _, _, history = transcript
    rows = []
    for raw in reversed(history.splitlines()):
        row = json.loads(raw)
        require(isinstance(row, dict) and type(row.get('step_index')) is int, reason)
        rows.append(row)
        if row.get('type') == 'USER_INPUT':
            break
    require(rows and rows[-1].get('type') == 'USER_INPUT'
            and rows[-1].get('source') == 'USER_EXPLICIT' and rows[-1].get('status') == 'DONE'
            and rows[0]['step_index'] == index - 1, reason)
    rows.reverse()

    def wall_time(row):
        stamp = row.get('created_at')
        require(isinstance(stamp, str) and re.fullmatch(
            r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?Z', stamp), reason)
        return datetime.fromisoformat(stamp[:-1] + '+00:00')

    def event_time(event, anchor):
        end = event[0] - offset
        start = data.rfind(b'\n', 0, end - 1) + 1
        token = data[start + 1:start + 21].decode('ascii')
        matches = []
        for day in (-1, 0, 1):
            date = (anchor + timedelta(days=day)).astimezone().date()
            if date.strftime('%m%d') != token[:4]:
                continue
            clock = datetime.strptime(token[5:], '%H:%M:%S.%f').time()
            local = datetime.combine(date, clock)
            for fold in (0, 1):
                stamp = local.replace(fold=fold).astimezone()
                if datetime.fromtimestamp(stamp.timestamp()) == local and stamp.timestamp() not in matches:
                    matches.append(stamp.timestamp())
        require(len(matches) == 1, reason)
        return matches[0]

    stamps = [wall_time(row) for row in rows]
    last_event = event_time(chain[0], stamps[0])
    require(abs(last_event - stamps[0].timestamp()) <= 2, reason)

    accounted = set()

    def child_events(start):
        # A wake can flush queued subagent notices alongside one parent error.
        # Match their machine-generated sender, precise type and timestamp.
        notices = []
        for j in range(start, len(rows)):
            row = rows[j]
            if (stamps[j] != stamps[start] or row.get('type') != 'SYSTEM_MESSAGE'
                    or row.get('source') != 'SYSTEM' or row.get('status') != 'DONE'):
                break
            text = row.get('content', '')
            if PREFIX not in text:
                continue
            notice = re.fullmatch(
                r'The following is a <SYSTEM_MESSAGE> not actually sent by the user\. '
                r'It is provided by the system as important information to pay attention to\.\n\n'
                r'<SYSTEM_MESSAGE>\n\[Message\] timestamp=(\S+) sender=system '
                r'priority=MESSAGE_PRIORITY_HIGH content=The subagent [^\n]{1,256} with id "'
                + UUID + r'" encountered an error and has either stopped or failed to start execution: '
                r'([^\n]+)\n</SYSTEM_MESSAGE>\s*', text)
            notice_kind = match_allowed(notice[2], extra_502_eof_prefixes) if notice else None
            require(notice_kind is not None, reason)
            at = wall_time({'created_at': notice[1]})
            accounted.add(j)
            notices.append((int(at.timestamp()), notice_kind))
        return notices

    matched = 1
    progressed = terminal_done = False
    for i, row in enumerate(rows[1:], 1):
        require(stamps[i] >= stamps[i-1], reason)
        gap = row['step_index'] - rows[i-1]['step_index']
        if gap == 2:
            require(matched < len(chain) - 1 and (matched == 1 or progressed)
                    and row.get('type') == 'SYSTEM_MESSAGE' and row.get('source') == 'SYSTEM'
                    and row.get('status') == 'DONE', reason)
            # AGY writes subagent errors to the same log. A single wake may
            # cover several of them. Account for all of them inside this
            # interval, without treating a quoted error as an input trigger.
            start = matched
            notices = child_events(i)
            matched_notices = 0
            unmatched = 0
            seen = set()
            while matched < len(chain) - 1:
                at = event_time(chain[matched], stamps[i])
                if int(at) > int(stamps[i].timestamp()):
                    break
                require(at > last_event and at >= stamps[i-1].timestamp(), reason)
                # Notices identify a failure only to the second. Never guess
                # which of two same-kind events belonged to the parent.
                marker = (int(at), chain[matched][2])
                require(marker not in seen, reason)
                seen.add(marker)
                if (matched_notices < len(notices)
                        and notices[matched_notices] == marker):
                    matched_notices += 1
                else:
                    unmatched += 1
                matched += 1
                last_event = at
            require(matched > start and int(last_event) == int(stamps[i].timestamp())
                    and matched_notices == len(notices) and unmatched == 1, reason)
            progressed = False
        else:
            require(gap == 1, reason)
        if row.get('type') == 'SYSTEM_MESSAGE' and PREFIX in row.get('content', ''):
            require(i in accounted, reason)
        # A prior completed step does not settle later open or failed work.
        terminal_done = (row.get('type') in ('PLANNER_RESPONSE', 'GENERIC') and row.get('source') == 'MODEL'
                         and row.get('status') == 'DONE' and stamps[i].timestamp() > last_event)
        progressed = progressed or terminal_done
    require(matched == len(chain) - 1 and terminal_done, reason)
    final = event_time(chain[-1], stamps[-1])
    require(final > last_event and final >= stamps[-1].timestamp() + 1
            and final <= time.time() + 2, reason)
    return digest(history + b''.join(h.encode('ascii') for _, _, _, h in chain))


def _eof_retry_evidence(log, transcript, events, sid, trajectory, index, pins):
    """Prove an exhausted EOF run after a closed, independently paired historical 502."""
    why = 'unproven_eof_history'
    require(transcript and events[-1][1:3] == ('error', 'generation_502_eof'), why)
    submit = max((i for i, e in enumerate(events) if e[1] == 'submit'), default=-1)
    require(submit >= 2 and events[submit][2] == (sid, trajectory)
            and events[submit-2][1:3] == ('prefix', ('Forwarding', sid))
            and events[submit-1][1:3] == ('prefix', ('Sending', sid)), why)
    turn = events[submit+1:]
    require(4 <= len(turn) <= 32 and [e[1] for e in turn].count('veto') == 2, why)
    rows = []
    for raw in reversed(transcript[2].splitlines()):
        row = json.loads(raw)
        require(isinstance(row, dict) and type(row.get('step_index')) is int, why)
        rows.append(row)
        if row.get('type') == 'USER_INPUT':
            break
    rows.reverse()
    require(len(rows) >= 12 and rows[0].get('type') == 'USER_INPUT'
            and rows[0].get('source') == 'USER_EXPLICIT' and rows[0].get('status') == 'DONE'
            and rows[-1]['step_index'] == index - 1, why)
    times = [_input_time(r) for r in rows]
    stamps = [_logged_at(log, e, times[0]) for e in events[submit-2:submit+1]]
    require(stamps == sorted(stamps) and all(abs(t-times[0]) <= 2 for t in stamps), why)
    _, base, data = log

    def record(end):
        start = data.rfind(b'\n', 0, end-1) + 1
        line = data[start:end-1].decode('utf-8')
        h = HEADER.fullmatch(line)
        require(h and h[1] == 'E' and h[2] == 'errorreport.go', why)
        return start, line[21:].split()[0], h[3]

    history = []
    retired = None
    for n, ev in enumerate(turn):
        if n and retired == n-1:
            continue
        require(ev[1] in ('error', 'veto'), why)
        end = ev[0] - base
        start, worker, msg = record(end)
        next_end = data.find(b'\n', end) + 1
        require(next_end > end and msg.startswith(PREFIX), why)
        near, mirror_worker, mirror = record(next_end)
        require(near == end and worker == mirror_worker and mirror == msg[len(PREFIX):], why)
        if ev[1] == 'veto':
            require(retired is None and n+2 < len(turn) and turn[n+1][:2] == (base+next_end, 'veto')
                    and turn[n+2][1:3] in (('error', 'generation'), ('error', 'summary'))
                    and re.fullmatch(re.escape(EOF_502_PREFIX) + r'[^,\r\n]{1,512}, Status: UNAVAILABLE, Details: \[\]', msg)
                    and 'EOF occurred' not in msg, why)
            retired = n
        history.append((ev, start, worker, msg, next_end))
    require(retired is not None, why)
    previous = stamps[-1]
    gap_count = 0
    progressed = False
    for k, r in enumerate(rows[1:-8], 1):
        require(times[k] >= times[k-1] and r.get('source') in ('SYSTEM', 'MODEL')
                and r.get('type') in ('PLANNER_RESPONSE', 'GENERIC', 'SYSTEM_MESSAGE', 'ERROR_MESSAGE')
                and PREFIX not in str(r.get('content', '')), why)
        delta = r['step_index'] - rows[k-1]['step_index']
        require(delta in (1, 2), why)
        if delta == 2:
            require(gap_count < len(history)-1 and r['type'] == 'SYSTEM_MESSAGE'
                    and r['source'] == 'SYSTEM' and r.get('status') == 'DONE', why)
            prior, _, _, _, mirror_end = history[gap_count]
            stamp = _logged_at(log, prior, times[k])
            require(previous < stamp and times[k-1] <= stamp and int(stamp) == int(times[k])
                    and 0 <= _logged_at(log, (base+mirror_end,), times[k]) - stamp < 1, why)
            if gap_count and history[gap_count-1][0][1] == 'veto':
                require(progressed, why)
            previous, progressed = stamp, False
            gap_count += 1
        if (r['source'] == 'MODEL' and r['type'] in ('GENERIC', 'PLANNER_RESPONSE')
                and r.get('status') == 'DONE' and times[k] > previous):
            progressed = True
    require(progressed and gap_count == len(history)-1 and rows[-9]['type'] == 'SYSTEM_MESSAGE'
            and rows[-9]['source'] == 'SYSTEM' and rows[-9].get('status') == 'DONE'
            and rows[-10]['source'] == 'MODEL' and rows[-10].get('status') == 'DONE'
            and rows[-10]['type'] in ('GENERIC', 'PLANNER_RESPONSE'), why)
    failure, stop, worker, message, mirror_end = history[-1]
    require(match_allowed(message, pins) == 'generation_502_eof', why)
    detail = message[len(PREFIX + 'generating and executing: '):]
    start = history[-2][4]
    checkpoints = []
    end = start
    for line in data[start:].splitlines(keepends=True):
        end += len(line)
        if b'machine_generate.go:' not in line:
            continue
        h = HEADER.fullmatch(line[:-1].decode('utf-8'))
        require(h and h[1] == 'I' and h[2] == 'machine_generate.go', why)
        if end < stop and _logged_at(log, (base+end,), times[-10]) < times[-10]:
            continue
        require(end <= stop and line[21:].split()[0].decode() == worker, why)
        checkpoints.append((end, h[3]))
    require(len(checkpoints) == 8, why)
    due = None
    for n, (end, text) in enumerate(checkpoints, 1):
        r = rows[n-9]
        msg = re.fullmatch(r'Run: attempt ' + str(n) + r' failed \(' + re.escape(detail)
                           + r'\), retrying in ([0-9]{1,3}(?:\.[0-9]{1,9})?)s', text)
        stamp = _logged_at(log, (base+end,), times[n-9])
        require(msg and 0 < float(msg[1]) <= 120 and stamp > previous
                and times[n-10] <= times[n-9] and int(stamp) == int(times[n-9])
                and (due is None or abs(stamp-due) <= 2)
                and r['step_index'] == index - 9 + n and r['step_index'] == rows[n-10]['step_index'] + 1
                and r.get('type') == 'ERROR_MESSAGE' and r.get('source') == 'SYSTEM'
                and r.get('status') == 'DONE' and r.get('error') == f'API error (attempt {n}): ' + detail, why)
        previous, due = stamp, stamp + float(msg[1])
    final = _logged_at(log, failure, times[-1])
    require(previous < final <= time.time()+2 and abs(final-due) <= 2
            and 0 <= _logged_at(log, (base+mirror_end,), times[-1]) - final < 1, why)
    stable_rows = b'\n'.join(transcript[2].splitlines()[-len(rows):])
    return submit, digest(stable_rows + data[events[submit-2][0]-base:mirror_end])


def provenance(log, sid, card, transcript=None, extra_502_eof_prefixes=()):
    kind, trajectory, index = card
    _, offset, data = log
    events = list(log_events(data, offset, extra_502_eof_prefixes))
    latest = len(events) - 1
    require(latest > 0 and events[latest][1:3] == ('error', kind), 'no_current_native_524')
    submit = latest - 1
    while submit >= 0 and events[submit][1] == 'error':
        submit -= 1
    eof_hash = None
    if kind == 'generation_502_eof' and submit >= 0 and events[submit][1] == 'veto':
        try:
            submit, eof_hash = _eof_retry_evidence(
                log, transcript, events, sid, trajectory, index, extra_502_eof_prefixes)
        except (ValueError, KeyError, IndexError, TypeError, OverflowError, OSError) as exc:
            raise Hold('no_current_native_524') from exc
    require(submit >= 0 and events[submit][1:3] == ('submit', (sid, trajectory)),
            'no_current_native_524')
    proof = dict(trajectory=trajectory, index=index, kind=kind, log_end=events[-1][0],
                 failure_hash=events[-1][3], submit_hash=events[submit][3])
    # Keep the v1 ledger kind readable by the previous release on rollback.
    # Match the full token above, including the request number, before encoding.
    if isinstance(kind, tuple):
        kind, proof['relay_class'], proof['relay_id'] = kind
    if kind not in ('generation', 'summary', 'generation_502_eof'):
        proof.update(kind=kind.split('_', 1)[0], failure_kind=kind)
    if eof_hash is not None:
        proof['sequence_hash'] = eof_hash
    elif latest > submit + 1:
        try:
            proof['sequence_hash'] = _progress_between_failures(
                log, transcript, events[submit:], index, extra_502_eof_prefixes)
        except Hold:
            raise
        except (TypeError, ValueError, OverflowError, OSError) as exc:
            raise Hold('unproven_524_sequence') from exc
    return proof


def _pending_transcript(path, initial, identity, pending):
    """Recover a displaced receipt anchor only for one submitted input on this store."""
    pin, start, data = initial
    if not start:
        return initial
    matching = [a for a in pending if a['native']['sid'] == identity['sid']]
    if len(matching) != 1:
        return initial
    prior = matching[0]
    if (prior['phase'] != 'submitted' or prior['native'] != identity
            or prior.get('input_operations') != 1):
        return initial
    end = prior['position']['end']
    distance = start + len(data) - end
    if end > start or distance >= RECEIPT_TRANSCRIPT_LIMIT:
        return initial
    # The complete original row fit in the ordinary window at submission.
    limit = min(RECEIPT_TRANSCRIPT_LIMIT, distance + TRANSCRIPT_TAIL_LIMIT)
    wider = tail(path, limit=limit)
    new_pin, new_start, block = wider
    require(new_pin == pin and new_start + len(block) == start + len(data)
            and block.endswith(data), 'unstable_tail')
    return wider if new_start < end else initial


def native(process, files, *, min_offset=None, pending=(), extra_502_eof_prefixes=()):
    """Resolve AGY's current store via kernel-held files, including profile homes."""
    locks = [p for p in files if p.parent.name == 'presence' and p.suffix == '.lock']
    logs = [p for p in files if p.parent.name == 'log' and re.fullmatch(r'cli-[0-9_]+\.log', p.name)]
    require(len(locks) == len(logs) == 1, 'ambiguous_native_files')
    lock, log = locks[0], logs[0]
    root = lock.parent.parent
    sid = str(uuid.UUID(lock.stem))
    require(sid == lock.stem and root.name == 'antigravity-cli' and log.parent.parent == root,
            'mixed_store')
    st = lock.lstat()
    require(lock.resolve(strict=True) == lock and stat.S_ISREG(st.st_mode)
            and st.st_uid == os.geteuid() and files[lock] == dict(device=st.st_dev, inode=st.st_ino),
            'unbound_presence')
    argv = process['argv']
    choices = [a.split('=', 1)[1] for a in argv if a.startswith('--conversation=')]
    choices.extend(argv[i+1] if i+1 < len(argv) else '' for i, a in enumerate(argv)
                   if a in ('--conversation', '-c'))
    require(not choices or choices == [sid], 'process_conversation_conflict')
    transcript = root / 'brain' / sid / '.system_generated/logs/transcript.jsonl'
    log_pin, off, log_data = tail(log, files[log], limit=LOG_TAIL_LIMIT, allow_append=True)
    need_expand = False
    if off > 0:
        # Telemetry spam can push either the preceding submit, the 524 error
        # itself, or a pending attempt's log_end behind the 4 MiB tail. Expand
        # once up to 32 MiB when needed; native() only runs on active 524/pending panes.
        need_expand = (min_offset is not None and off >= min_offset)
        if not need_expand and min_offset is None:
            tail_events = list(log_events(log_data, off, extra_502_eof_prefixes))
            need_expand = not any(k == 'submit' for _, k, _, _ in tail_events)
        if need_expand and LOG_TAIL_LIMIT < LOG_MAX_TAIL_LIMIT:
            exp_pin, off, log_data = tail(log, files[log], limit=LOG_MAX_TAIL_LIMIT, allow_append=True)
            require(exp_pin == log_pin, 'writer_replaced')
    initial = tail(transcript)
    identity = dict(sid=sid, log=list(log_pin), transcript=list(initial[0]), lock=files[lock])
    pin, start, data = _pending_transcript(transcript, initial, identity, pending)
    if off and min_offset is not None and not need_expand and LOG_TAIL_LIMIT < LOG_MAX_TAIL_LIMIT:
        # Only queued receipts need a pre-error submit chain. Never widen a
        # direct receipt merely because there are fewer than nine submits.
        for attempt in pending:
            if (attempt['phase'] != 'submitted' or attempt['native']['sid'] != sid
                    or attempt['native']['transcript'] != list(pin) or attempt['native']['log'] != list(log_pin)):
                continue
            cursor = attempt['position']['end'] - start
            if not 0 < cursor < len(data) or data[cursor-1:cursor] != b'\n':
                continue
            rows = data[cursor:].splitlines()[:9]
            for number, raw in enumerate(rows):
                item = json.loads(raw)
                if item.get('type') != 'USER_INPUT':
                    break
                if _request_text(item.get('content')) == PROMPT:
                    if number:
                        needed = 1 + 2 * number
                        chain = log_events(log_data[:attempt['log_end']-off], off, extra_502_eof_prefixes,
                                           receipt_attempt=attempt)
                        if sum(end < attempt['log_end'] for end, *_ in chain) < needed:
                            exp_pin, off, log_data = tail(log, files[log], limit=LOG_MAX_TAIL_LIMIT, allow_append=True)
                            require(exp_pin == log_pin, 'writer_replaced')
                            # Recheck the same transcript after extending the log. Do not
                            # silently drop an older receipt by reverting to the short tail.
                            again = tail(transcript, limit=max(TRANSCRIPT_TAIL_LIMIT, len(data)))
                            require(again == (pin, start, data), 'unstable_tail')
                    break
            break
    item = json.loads(data.splitlines()[-1])
    require(type(item.get('step_index')) is int, 'missing_native_step')
    position = dict(step=item['step_index'], end=start+len(data), last=digest(data.splitlines()[-1]))
    return identity, position, (log_pin, off, log_data), (pin, start, data)


def _logged_at(log, event, anchor):
    """Match local month/day and clock to a UTC anchor, rejecting DST ambiguity."""
    from datetime import datetime, timedelta
    _, off, data = log
    end = event[0] - off
    start = data.rfind(b'\n', 0, end - 1) + 1
    token = data[start + 1:start + 21].decode('ascii')
    date = datetime.fromtimestamp(anchor).date()
    clock = datetime.strptime(token[5:], '%H:%M:%S.%f').time()
    matches = set()
    for delta in (-1, 0, 1):
        local = datetime.combine(date + timedelta(days=delta), clock)
        if local.strftime('%m%d') != token[:4]:
            continue
        for fold in (0, 1):
            stamp = local.replace(fold=fold).timestamp()
            if datetime.fromtimestamp(stamp) == local:
                matches.add(stamp)
    if len(matches) != 1:
        raise ValueError('ambiguous_log_clock')
    return matches.pop()


_RELAY_PHASES = ('client_body_read', 'clash_preflight', 'proxy_connect_tunnel',
                 'clash_route_check', 'tls_handshake', 'request_send', 'response_headers')
_ROUTE_PHASES = {'connection_not_visible': ('clash_route_check',),
                 'controller_timeout': ('clash_preflight', 'clash_route_check'),
                 'route_deadline': _RELAY_PHASES[1:4]}


def _relay_record(path, ident):
    """Read one stable rotation set without locking the relay or retaining request bodies."""
    require(re.fullmatch('[0-9a-f]{32}', ident), 'relay_id')
    folder = path.parent
    st = folder.lstat()
    require(folder.resolve(strict=True) == folder and stat.S_ISDIR(st.st_mode)
            and st.st_uid == os.geteuid() and not st.st_mode & 0o022, 'relay_directory')
    paths = [path] + [path.with_name(path.name + '.' + str(i)) for i in range(1, 4)]

    def version(st):
        require(stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid() and not st.st_mode & 0o077
                and st.st_nlink == 1 and st.st_size <= 32 * 1024 * 1024, 'relay_file')
        return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns

    def snapshot():
        files = {}
        for p in paths:
            try:
                files[p] = version(p.lstat())
            except FileNotFoundError:
                require(p != path, 'relay_log_missing')
        return files

    def unique(pairs):
        value = dict(pairs)
        require(len(value) == len(pairs), 'relay_duplicate_key')
        return value

    files = snapshot()
    needle = ident.encode('ascii')
    found = None
    for p, pin in files.items():
        fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            require(version(os.fstat(fd)) == pin, 'relay_changed')
            data = stream.read(pin[2])
            require(len(data) == pin[2] and (not data or data.endswith(b'\n')), 'relay_incomplete')
        # Older lines have no id. Include JSON unicode escapes so a second spelling
        # of the same request id cannot escape the global uniqueness check.
        if needle not in data and b'\\u' not in data:
            continue
        for raw in data.split(b'\n'):
            if needle not in raw and b'\\u' not in raw:
                continue
            require(len(raw) <= 65536, 'relay_record_size')
            record = json.loads(raw.decode('utf-8'), object_pairs_hook=unique)
            require(isinstance(record, dict), 'relay_record')
            if record.get('request_id') == ident:
                require(found is None, 'relay_duplicate_id')
                found = record, digest(raw)
    require(snapshot() == files, 'relay_changed')
    require(found is not None, 'relay_unproven_id')
    return found


def _relay_contract(row, ev, leader, log):
    from datetime import datetime
    require(type(row.get('pid')) is int and row['pid'] == leader['pid']
            and row.get('method') == 'POST' and 'kind' not in row
            and row.get('op') in ('streamGenerateContent', 'generateContent')
            and isinstance(row.get('model'), str) and row['model'].strip()
            and type(row.get('status')) is int and row['status'] == 502
            and row.get('status_source') == row.get('response_source') == 'local_relay'
            and row.get('relay_auto_retry') is False and row.get('error_class') == ev['relay_class']
            and row.get('error', ev['relay_class']) == ev['relay_class'], 'relay_request_mismatch')
    require(not any(k in row for k in ('upstream_status', 'provider_request_id', 'body_state', 'usage'))
            and row.get('client_closed', False) is False
            and all(type(row.get(k, 0)) is int and row.get(k, 0) == 0
                    for k in ('bytes', 'upstream_bytes', 'client_bytes')), 'relay_response_started')
    phase = row.get('terminal_phase')
    reason = row.get('route_reason')
    if ev['failure_kind'].endswith('_route'):
        require(ev['relay_class'] == 'RouteError' and reason in _ROUTE_PHASES
                and phase in _ROUTE_PHASES[reason] and not row.get('route'), 'relay_route_denied')
    else:
        require(ev['failure_kind'].endswith('_transport') and ev['relay_class'] in TRANSPORT_ERRORS
                and reason == 'verified' and phase in _RELAY_PHASES[4:], 'relay_transport_denied')
    times = row.get('timings_ms')
    require(isinstance(times, dict) and set(times) == set(_RELAY_PHASES[:_RELAY_PHASES.index(phase)+1])
            and all(type(ms) is int and ms >= 0 for ms in times.values()), 'relay_phase_mismatch')
    start, end = (datetime.strptime(row[k], '%Y-%m-%dT%H:%M:%S%z').timestamp()
                  for k in ('started_at', 't'))
    failure = _logged_at(log, (ev['log_end'],), end)
    require(leader['birth'][0] <= start <= end <= time.time() + 2
            and type(row.get('ms')) is int and row['ms'] >= 0
            # Sleep can advance the wall clock while the relay's monotonic clock stops.
            and sum(times.values()) <= row['ms'] + 2 and row['ms'] <= (end - start + 2) * 1000
            and abs(failure - end) <= 3,
            'relay_time_mismatch')


def _profile_matches(identity, profile):
    path = Path(profile) / 'presence' / (identity['sid'] + '.lock')
    try:
        st = path.lstat()
        return (stat.S_ISREG(st.st_mode) and path.resolve(strict=True) == path
                and identity['lock'] == dict(device=st.st_dev, inode=st.st_ino))
    except (OSError, RuntimeError):
        return False


def _verified_event(log, identity, card, transcript, extra, leader):
    """Admission only. A pending receipt must not depend on relay log retention."""
    ev = provenance(log, identity['sid'], card, transcript, extra)
    if 'relay_id' in ev:
        try:
            require(_profile_matches(identity, extra['profile']), 'relay_profile_mismatch')
            record, fingerprint = _relay_record(Path(extra['log']), ev['relay_id'])
            _relay_contract(record, ev, leader, log)
            ev['relay_record_hash'] = fingerprint
        except Hold:
            raise
        except (OSError, ValueError, KeyError, TypeError, OverflowError, RuntimeError) as exc:
            raise Hold('relay_evidence_unavailable') from exc
    return ev


def _input_time(item):
    from datetime import datetime
    stamp = item['created_at']
    if not re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?Z', stamp):
        raise ValueError('invalid_input_clock')
    return datetime.fromisoformat(stamp[:-1] + '+00:00').timestamp()


def _request_text(text):
    if not isinstance(text, str):
        return None
    # A prefix cannot prove that the transcript contains a single request.
    if any(text.count(tag) > 1 for tag in ('<USER_REQUEST>', '</USER_REQUEST>',
                                         '<ADDITIONAL_METADATA>', '</ADDITIONAL_METADATA>')):
        return None
    match = re.fullmatch(r'<USER_REQUEST>\n(.+?)\n</USER_REQUEST>'
                         r'(?:\n<ADDITIONAL_METADATA>\n.*?</ADDITIONAL_METADATA>)?\n?', text, re.S)
    if not match or any(tag in match[1] for tag in ('<ADDITIONAL_METADATA>', '</ADDITIONAL_METADATA>')):
        return None
    return match[1]


def _receipt_window(a):
    """Bind native receipt times to the only wire that could have sent the input."""
    if a['binding'].get('host') == 'cmux':
        if (a['phase'] not in ('submitted', 'write_unknown') or a['input_operations'] != 1
                or a['wire_requests'] != 1):
            raise ValueError('ambiguous_wire')
        start = a['write_started_at']
        end = a.get('response_at', start) if a['phase'] == 'submitted' else start
        clocks = (a['attempted_at'], start, end)
        if not all(type(t) in (int, float) and math.isfinite(t) for t in clocks) or tuple(sorted(clocks)) != clocks:
            raise ValueError('invalid_wire_clock')
        return start, end + 2
    from ccc_herdr_lifecycle import canonical
    wires = a['wire_subattempts']
    if (a['phase'] not in ('submitted', 'write_unknown') or a['input_operations'] != 1
            or not isinstance(wires, list) or len(wires) != a['wire_requests'] or len(wires) not in (1, 2)):
        raise ValueError('ambiguous_wire')
    wire = wires[-1]
    target = a['binding']['pane_id']
    if len(wires) == 2:
        from ccc_herdr_guard import single_input_wire_proven
        if a['phase'] != 'submitted' or not single_input_wire_proven(a):
            raise ValueError('unproven_fallback')
        method, params = 'pane.send_input', dict(pane_id=target, text=PROMPT, keys=['enter'])
    else:
        method, params = 'agent.prompt', dict(target=target, text=PROMPT)
    if (wire['method'] != method or a['last_wire_method'] != method or wire['params'] != params
            or wire['schema'] != 'herdr-original-wire-intent-v1' or wire['ordinal'] != len(wires)
            or not re.fullmatch('[a-f0-9]{32}', wire['wire_intent_id'])
            or wire['binding_sha256'] != digest(canonical(a['binding']))
            or wire['params_sha256'] != digest(canonical(params))
            or wire['parent_intent_id'] != a['intent_id'] or wire['pane_id'] != target
            or wire['socket'] != a['binding']['socket'] or wire['input_operations'] != 1
            or wire['wire_requests'] != 1):
        raise ValueError('unbound_wire')
    start = wire['write_started_at']
    if a['phase'] == 'submitted':
        response = a['host_response']
        if (wire['phase'] != 'host_accepted' or wire['host_response'] != response
                or not isinstance(response, dict) or 'result' not in response or 'error' in response):
            raise ValueError('unconfirmed_wire')
        end = wire['response_at']
    else:
        # A disconnected write can yield a native observation only.
        if wire['phase'] != 'write_unknown' or 'host_response' in wire or 'host_response' in a:
            raise ValueError('ambiguous_disconnect')
        end = start
    clocks = (a['attempted_at'], wire['created_at'], a['write_started_at'], start, end)
    if not all(type(t) in (int, float) and math.isfinite(t) for t in clocks) or tuple(sorted(clocks)) != clocks:
        raise ValueError('invalid_wire_clock')
    return start, end + 2


def _receipt_timing(item, times, window):
    # Integer-second AGY rows represent a whole second. Preserve precision
    # when the transcript explicitly supplies a fractional UTC timestamp.
    start, end = window
    received = _input_time(item)
    return (start <= times[0] <= times[-1] <= end and times == sorted(times)
            and int(times[-1]) == int(received)
            and ('.' not in item['created_at'] or start <= received <= end))


def _queued_receipt(a, log, events, failure, prior, rows, window):
    """Reconcile late transcript rows only against the exact pre-error submit chain."""
    if a['phase'] != 'submitted' or a['wire_requests'] != 1 or a.get('sequence_hash'):
        return False
    sid = a['native']['sid']
    start = a['write_started_at']
    anchor = json.loads(prior)
    if (anchor.get('step_index') != a['position']['step'] or anchor.get('type') != 'USER_INPUT'
            or anchor.get('source') != 'USER_EXPLICIT' or anchor.get('status') != 'DONE'):
        return False
    first = failure - 2 * (len(rows) - 1) - 1
    if first < 0 or events[failure-1][3] != a['submit_hash']:
        return False
    submit = ('submit', (sid, a['trajectory']))
    stamp = _input_time(anchor)
    if events[first][1:3] != submit or int(_logged_at(log, events[first], stamp)) != stamp:
        return False
    for earlier in reversed(events[:first]):
        if earlier[1] == 'prefix':
            continue
        if earlier[1] == 'submit' and _logged_at(log, earlier, stamp) >= stamp:
            return False
        break
    for n, row in enumerate(rows[:-1]):
        stamped = _input_time(row)
        sending, sent = events[first+1+2*n:first+3+2*n]
        if (not stamp < stamped or sending[1:3] != ('prefix', ('Sending', sid))
                or sent[1:3] != submit or int(_logged_at(log, sending, stamped)) != stamped
                or int(_logged_at(log, sent, stamped)) != stamped
                or not _logged_at(log, sending, stamped) <= _logged_at(log, sent, stamped)):
            return False
        stamp = stamped
    failed_at = _logged_at(log, events[failure], start)
    if not stamp + 1 <= failed_at <= a['attempted_at']:
        return False
    after = events[failure+1:failure+4]
    if [e[1:3] for e in after] != [('prefix', ('Forwarding', sid)), ('prefix', ('Sending', sid)), submit]:
        return False
    received = _input_time(rows[-1])
    times = [_logged_at(log, event, start) for event in after]
    if not _receipt_timing(rows[-1], times, window) or int(times[0]) != int(received):
        return False
    return _uncontested(log, events[failure+4:], received, window[1])


def _uncontested(log, subsequent, received, deadline=None):
    # Exclude contenders in the receipt second and, for wire receipts, through the deadline.
    last = int(received) + 1
    for event in subsequent:
        if event[1] in ('prefix', 'submit', 'veto'):
            when = _logged_at(log, event, received)
            if when < last or (deadline is not None and when <= deadline):
                return False
            last = when
    return True


def receipt(attempt, proof, extra_502_eof_prefixes=()):
    """Require the original file and the first post-error request on its trajectory."""
    identity, pos, log, transcript = proof
    if identity != attempt['native'] or pos['end'] <= attempt['position']['end']:
        return False
    _, offset, data = transcript
    pos0 = attempt['position']['end'] - offset
    if pos0 <= 0 or data[pos0-1:pos0] != b'\n':
        return False
    prior = data[:pos0].splitlines()
    if not prior or digest(prior[-1]) != attempt['position']['last']:
        return False
    rows = []
    remaining = iter(data[pos0:].splitlines())
    system_count = 0
    for raw in remaining:
        item = json.loads(raw)
        if not isinstance(item, dict):
            return False
        if item.get('type') in ('SYSTEM_MESSAGE', 'CHECKPOINT') and not rows:
            system_count += 1
            if (item.get('source') != 'SYSTEM' or item.get('status') != 'DONE'
                    or item.get('step_index') != attempt['index'] + system_count):
                return False
            continue
        text = item.get('content')
        if (item.get('type') != 'USER_INPUT' or item.get('source') != 'USER_EXPLICIT'
                or item.get('status') != 'DONE' or type(item.get('step_index')) is not int
                or item['step_index'] != attempt['index'] + system_count + len(rows) + 1
                or not isinstance(text, str)):
            return False
        rows.append(item)
        request = _request_text(text)
        if request == PROMPT:
            break
        if len(rows) > 8 or request is None:
            return False
    else:
        return False
    _, off, log_bytes = log
    if off >= attempt['log_end']:
        return False
    events = list(log_events(log_bytes, off, extra_502_eof_prefixes, receipt_attempt=attempt))
    failure = next((i for i, e in enumerate(events) if e == (
        attempt['log_end'], 'error', attempt['kind'], attempt['failure_hash'])), None)
    if failure is None:
        return False
    try:
        received = _input_time(rows[-1])
        # A competing input can fall in the same wire window across a second boundary.
        window = _receipt_window(attempt)
        last = int(received) + 1
        step = rows[-1]['step_index']
        for raw in remaining:
            other = json.loads(raw)
            if other.get('type') == 'USER_INPUT' or other.get('source') == 'USER_EXPLICIT':
                stamp = _input_time(other)
                if stamp < last or stamp <= window[1] or other['step_index'] <= step:
                    return False
                last, step = stamp, other['step_index']
        if len(rows) > 1:
            if system_count:
                return False
            return _queued_receipt(attempt, log, events, failure, prior[-1], rows, window)
        prefixes = []
        for n, event in enumerate(events[failure+1:], failure+1):
            _, kind, value, _ = event
            if kind == 'prefix' and value[1] == identity['sid']:
                prefixes.append(value[0])
                if prefixes not in (['Forwarding'], ['Forwarding', 'Sending'], ['Sending']):
                    return False
                continue
            if kind != 'submit' or value != (identity['sid'], attempt['trajectory']):
                return False
            times = [_logged_at(log, e, window[0]) for e in events[failure+1:n+1]]
            return (_receipt_timing(rows[0], times, window)
                    and _uncontested(log, events[n+1:], received, window[1]))
    except (KeyError, TypeError, ValueError, OSError, OverflowError):
        return False
    return False


def _previous_owner_gone(guard, prior, leader):
    """Only a verified newer process may reconcile a predecessor on this SID."""
    from ccc_request_recovery import process_absent
    pid, old = prior['pid'], prior['birth']
    if (type(pid) is not int or not 1 < pid < 2**31 or not callable(getattr(guard.scope, 'birth', None))
            or not all(isinstance(v, list) and len(v) == 2 and all(type(n) is int for n in v)
                       for v in (old, leader['birth'])) or leader['birth'] <= old
            or guard.scope.birth(leader['pid']) != leader['birth']):
        return False
    birth = guard.scope.birth(pid)
    return birth > old if birth is not None else process_absent(pid)


def _file_version(path, pin):
    st = path.lstat()
    require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_uid == os.geteuid()
            and not st.st_mode & 0o022 and path.resolve(strict=True) == path
            and (st.st_dev, st.st_ino) == tuple(pin), 'changed_evidence')
    return st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _store_paths(leader, identity):
    import ccc_codex_queue as queue
    files = queue.process_writable_files(leader['pid'], identities=True)
    locks = [p for p in files if p.parent.name == 'presence' and p.suffix == '.lock']
    logs = [p for p in files if p.parent.name == 'log' and re.fullmatch(r'cli-[0-9_]+\.log', p.name)]
    require(len(locks) == len(logs) == 1, 'ambiguous_native_files')
    lock, log = locks[0], logs[0]
    root = lock.parent.parent
    require(lock.stem == identity['sid'] and files[lock] == identity['lock']
            and root.name == 'antigravity-cli' and log.parent.parent == root
            and files[log] == dict(device=identity['log'][0], inode=identity['log'][1]), 'mixed_store')
    tr = root / 'brain' / lock.stem / '.system_generated/logs/transcript.jsonl'
    return lock, log, tr


def _old_proof(a, observed, leader, extra):
    """Reopen only the original inode in the current kernel-bound profile.

    The ledger never supplies a pathname. Do not read arbitrary archived logs
    or carry a previous generation's authority over to the active terminal.
    """
    cur, pos, _, tr = observed
    old = a['native']
    lock, active, path = _store_paths(leader, cur)
    found = None
    with os.scandir(active.parent) as entries:
        for i, entry in enumerate(entries):
            require(i < 4096, 'history_scan_limit')
            if entry.inode() == old['log'][1] and re.fullmatch(r'cli-[0-9_]+\.log', entry.name):
                require(found is None, 'ambiguous_previous_log')
                found = Path(entry.path)
    if found is None:
        return None

    def versions():
        return (_file_version(found, old['log']), _file_version(path, old['transcript']),
                _file_version(lock, (old['lock']['device'], old['lock']['inode'])))

    before = versions()
    require(before[1][0] == pos['end'], 'changed_evidence')
    log = tail(found, dict(device=old['log'][0], inode=old['log'][1]), limit=LOG_MAX_TAIL_LIMIT)
    tr = _pending_transcript(path, tr, old, [a])
    stop, end = a['log_end'] - log[1], a['position']['end'] - tr[1]
    if not (0 < stop < len(log[2]) and 0 < end < len(tr[2])):
        return None
    events = list(log_events(log[2][:stop], log[1], extra, receipt_attempt=a))
    if not events or events[-1] != (a['log_end'], 'error', a['kind'], a['failure_hash']):
        return None
    start = next((e for e in reversed(events[:-1]) if e[1] != 'error'), None)
    if not start or start[1:] != ('submit', (old['sid'], a['trajectory']), a['submit_hash']):
        return None
    original = old, pos, log, tr
    ok = receipt(a, original, extra)
    require(before == versions() and (lock, active, path) == _store_paths(leader, cur), 'changed_evidence')
    return original if ok else None


def _progress_evidence(a, observed, extra, read_card):
    """Identify a later independent turn. It is never a delivery receipt."""
    identity, pos, log, tr = observed
    _, deadline = _receipt_window(a)
    pin, off, block = tr
    cursor = a['position']['end'] - off
    if (len(block) > TRANSCRIPT_TAIL_LIMIT or list(pin) != a['native']['transcript'] or not 0 < cursor < len(block)
            or pos['end'] != off + len(block) or block[cursor-1:cursor] != b'\n'):
        return None
    anchor = block[:cursor].splitlines()[-1]
    if digest(anchor) != a['position']['last'] or json.loads(anchor)['step_index'] != a['index'] - 1:
        return None
    user = model = None
    for n, raw in enumerate(block[cursor:].splitlines(), a['index'] + 1):
        row = json.loads(raw)
        if (type(row['step_index']) is not int or row['step_index'] != n or row.get('status') != 'DONE'):
            return None
        source, kind = row.get('source'), row.get('type')
        if source == 'SYSTEM' and kind in ('SYSTEM_MESSAGE', 'CHECKPOINT', 'ERROR_MESSAGE'):
            continue
        if source == 'USER_EXPLICIT' and kind == 'USER_INPUT':
            text = _request_text(row.get('content'))
            stamp = _input_time(row)
            if not text or not text.strip() or user and stamp < int(user[0]) + 1:
                return None
            user, model = (stamp, n, text.strip()), None
        elif source == 'MODEL' and kind in ('PLANNER_RESPONSE', 'GENERIC') and user:
            model = _input_time(row)
            if model < user[0]:
                return None
        else:
            return None
    if (not user or user[0] <= deadline or user[2] == PROMPT or pos['step'] != n
            or max(user[0], model or 0) > time.time() + 2):
        return None
    events = list(log_events(log[2], log[1], extra, receipt_attempt=a))
    if identity['log'] == a['native']['log']:
        target = (a['log_end'], 'error', a['kind'], a['failure_hash'])
        if target not in events:
            return None
        events = events[events.index(target)+1:]
    submits = [i for i, e in enumerate(events) if e[1] == 'submit']
    if not submits:
        return None
    last = submits[-1]
    if (events[last][2] != (identity['sid'], a['trajectory']) or events[last][3] == a['submit_hash']
            or len(submits) > 1 and _logged_at(log, events[submits[-2]], user[0]) >= int(user[0])):
        return None
    first = last
    while first > 0 and events[first-1][1] == 'prefix':
        first -= 1
    prefix = [e[2] for e in events[first:last]]
    valid = ((), ('Sending',), ('Forwarding',), ('Forwarding', 'Sending'))
    if (prefix not in ([(v, identity['sid']) for v in group] for group in valid)
            or any(e[1] == 'veto' for e in events[(submits[-2]+1 if len(submits) > 1 else 0):last])):
        return None
    times = [_logged_at(log, e, user[0]) for e in events[first:last+1]]
    if times != sorted(times) or times[0] <= deadline or int(times[-1]) != int(user[0]):
        return None
    result = dict(step=user[1], submit_hash=events[last][3], position=pos)
    if model and len(events) == last + 1:
        return dict(result, reason='independent_model')
    if len(events) != last + 2 or events[-1][1] != 'error':
        return None
    card = read_card()
    event = provenance(log, identity['sid'], card, tr, extra)
    failed_at = _logged_at(log, events[-1], user[0])
    if (card != read_card() or event['index'] != pos['step'] + 1 or event['index'] <= a['index']
            or event['trajectory'] != a['trajectory'] or event['failure_hash'] == a['failure_hash']
            or not times[-1] <= failed_at <= time.time() + 2):
        return None
    return dict(result, reason='independent_failure', next_event=event_key(dict(event, native=identity)))


def _resolve_pending(guard, wire, pending, observed, leader, binding, save, this_cycle, read_card, recheck):
    """Both hosts consume the same event once. Resolution never authorizes input."""
    require(len(pending) == 1, 'ambiguous_pending')
    a, = pending
    sid = a['native']['sid']
    require(sid not in this_cycle, 'session_pending')
    this_cycle.add(sid)
    # The one-shot repair owns its exact targets, including disputed entries.
    plan = guard.guard_config.get('agy_receipt_repair')
    if plan is not None and (not isinstance(plan, dict) or event_key(a) in plan):
        return 'pending_no_replay'
    if proven_unwritten(a):
        a['phase'] = 'prewrite_refused'
        save()
        return 'recovered_before_write'
    identity, pos, _, _ = observed
    if (a['phase'] not in ('submitted', 'write_unknown') or a.get('input_operations') != 1
            or dict(identity, log=a['native']['log']) != a['native']
            or pos['end'] <= a['position']['end']):
        return 'pending_no_replay'
    extra = _extra_502_eof_prefixes(guard.guard_config)
    original = a['processes'][0]
    same = (original['pid'], original['birth']) == (leader['pid'], leader['birth'])
    if same and (a['binding'] != binding or original != leader):
        return 'pending_no_replay'
    if not same and not _previous_owner_gone(guard, original, leader):
        return 'pending_no_replay'
    try:
        if identity == a['native']:
            received = receipt(a, observed, extra)
        else:
            received = _old_proof(a, observed, leader, extra) is not None
        if received:
            accepted = a['phase'] == 'submitted' and wire.single_input_wire_proven(a)
            update = dict(phase='native_received' if accepted else 'native_observed')
        else:
            progress = _progress_evidence(a, observed, extra, read_card)
            if not progress:
                return 'pending_no_replay'
            update = dict(phase='native_observed', resolution='superseded',
                          superseded_by_human=True, successor=progress)
        if not same or identity != a['native'] or not received:
            fresh = recheck()
            if fresh[:2] != observed[:2] or fresh[2][:2] != observed[2][:2]:
                return 'pending_no_replay'
            if not received and _progress_evidence(a, fresh, extra, read_card) != progress:
                return 'pending_no_replay'
    except (AttributeError, KeyError, TypeError, ValueError, OSError, IndexError, OverflowError):
        return 'pending_no_replay'
    a.update(update, received_at=time.time(), sender_proven=False)
    save()
    return a['phase']


def policy(guard, endpoint):
    config = json.loads(Path(guard.guard_config['ccc_config']).read_bytes())
    require(guard.guard_config.get('armed') is True and guard.guard_config.get('agy_524') is True
            and not endpoint.get('discovered_read_only') and config.get('mode') == 'armed'
            and config.get('global_paused') is False and config.get('agy_enabled', True) is True,
            'disabled_or_paused')
    workspace = endpoint['cmux_workspace_id']
    require(endpoint['cmux_surface_id'] in config.get('discovery_excluded_surface_ids', [])
            and workspace not in config.get('agy_excluded_workspace_ids', []), 'workspace_excluded')
    for rule in config.get('workspace_rules', []):
        if rule.get('workspace_id') == workspace:
            require(rule.get('paused', False) is False and rule.get('enabled', True) is True,
                    'workspace_paused')
            require(endpoint['cmux_surface_id'] not in rule.get('excluded_surface_ids', []),
                    'surface_excluded')


def _raw_pane_read(guard, endpoint, row, wire):
    params = dict(pane_id=row['pane_id'], source='recent', lines=32, format='ansi', strip_ansi=False)
    response = wire.request(endpoint, row['server'], 'pane.read', params, guard.scope)
    data = response['result']['read']
    require('error' not in response and data['pane_id'] == row['pane_id']
            and data['tab_id'] == row['inner_tab_id'] and data['workspace_id'] == row['inner_workspace_id']
            and data['source'] == 'recent' and data['format'] == 'ansi', 'pane_read_changed')
    return data['text']


def card_read(guard, endpoint, row, wire):
    return screen(_raw_pane_read(guard, endpoint, row, wire), _extra_502_eof_prefixes(guard.guard_config))


def _survey_target(guard, endpoint, row, wire):
    terminal = row['native_terminal_observation']
    leader = _snapshot_leader(terminal, guard.guard_config.get('agy_binary'))
    target = dict(generation=wire.generation(endpoint, row, leader, row['server']),
                  binding=terminal['binding'], workspace=row['inner_workspace_id'], tab=row['inner_tab_id'])
    return digest(json.dumps(target, sort_keys=True).encode())


def _try_dismiss_survey(guard, endpoint, row, wire, ledger, save, this_cycle):
    """Only skip a proven survey. Never combine the key and a continuation in one cycle."""
    text = _raw_pane_read(guard, endpoint, row, wire)
    extra = _extra_502_eof_prefixes(guard.guard_config)
    card = screen_survey(text, extra)
    if card is None:
        return None
    target = _survey_target(guard, endpoint, row, wire)

    def verify():
        require(_extra_502_eof_prefixes(guard.guard_config) == extra
                and _raw_pane_read(guard, endpoint, row, wire) == text, 'screen_changed')
        identity, position, log, transcript = observation(guard, endpoint, row, wire)
        leader = _snapshot_leader(row['native_terminal_observation'], guard.guard_config['agy_binary'])
        event = _verified_event(log, identity, card, transcript, extra, leader)
        _admit_retry(ledger['attempts'], dict(event, native=identity, position=position),
                     transcript, log, guard.guard_config)
        require(position['step'] + 1 == event['index'], 'old_error_or_native_progress')
        require(_survey_target(guard, endpoint, row, wire) == target, 'placement_changed')
        require(_raw_pane_read(guard, endpoint, row, wire) == text, 'screen_changed')
        policy(guard, endpoint)
        return dict(event, native=identity, position=position)

    ev = verify()
    key = event_key(ev)
    surveys = ledger.setdefault('surveys', {})
    if key in surveys:
        return 'survey_pending_no_replay'
    attempts = ledger['attempts']
    require(key not in attempts, 'already_recorded')
    require(ev['native']['sid'] not in this_cycle, 'session_pending')
    require(not any(a['native']['sid'] == ev['native']['sid'] and a['phase'] in
                    ('intent', 'submitted', 'write_unknown') for a in attempts.values()), 'session_pending')
    require(len(attempts) < 2048 and len(surveys) < 2048, 'ledger_full')
    # A text paste may be bracketed by the terminal. Send exactly the survey key.
    # Keep the logical v1 shape readable by older guards after a rollback.
    params = dict(pane_id=row['pane_id'], text='0', keys=[])
    wire_params = dict(pane_id=row['pane_id'], keys=['0'])
    item = surveys[key] = dict(event=ev, target=target, frame=digest(text.encode()), params=params,
                               wire_params=wire_params,
                               phase='intent', intent_id=uuid.uuid4().hex, attempted_at=time.time(),
                               input_operations=0, wire_requests=0)
    this_cycle.update((key, ev['native']['sid']))
    save()

    def before_write():
        require(item['phase'] == 'intent' and verify() == ev, 'changed_before_write')
        item.update(phase='write_unknown', input_operations=1, wire_requests=1, write_started_at=time.time())
        save()
        # Recheck pauses, native progress and the two frames after durable reservation.
        require(verify() == ev, 'changed_before_write')

    response = wire.request(endpoint, row['server'], 'pane.send_input', wire_params,
                            guard.scope, before_write=before_write)
    require(item['phase'] == 'write_unknown', 'survey_missing_admission')
    if not isinstance(response, dict) or 'error' in response or not isinstance(response.get('result'), dict):
        return 'survey_write_unknown'
    item.update(phase='submitted', response_at=time.time())
    save()
    return 'survey_submitted'


def _fd_inventory(native, pid):
    """Read a complete, unique Darwin file-descriptor inventory."""
    import ctypes
    size = ctypes.sizeof(native._FdInfo)
    needed = native._proc_pidinfo(pid, 1, 0, None, 0)
    require(size == 8 and 0 < needed <= 65536 and needed % size == 0, 'child_stdin_unknown')
    entries = (native._FdInfo * (needed // size + 32))()
    limit = ctypes.sizeof(entries)
    used = native._proc_pidinfo(pid, 1, 0, entries, limit)
    require(0 < used < limit and used % size == 0, 'child_stdin_unknown')
    rows = [(item.fd, item.kind) for item in entries[:used // size]]
    require(all(type(fd) is int and fd >= 0 and type(kind) is int and kind >= 0
                for fd, kind in rows)
            and len({fd for fd, _ in rows}) == len(rows), 'child_stdin_unknown')
    return tuple(sorted(rows))


def _stdin_kind(native, pid):
    """Identify fd 0 from a complete Darwin descriptor inventory, including pipes."""
    matches = [kind for fd, kind in _fd_inventory(native, pid) if fd == 0]
    require(len(matches) <= 1, 'child_stdin_unknown')
    return matches[0] if matches else None


def _child_reads_tty(guard, wire, pid, tty, slave):
    """Refuse if any live child descriptor can read from the controlling PTY."""
    native = getattr(guard, 'native', None)
    native_info = getattr(guard, 'native_info', None)
    require(tty and native is not None and callable(getattr(wire, '_pty_node', None))
            and callable(native_info),
            'child_stdin_unknown')
    try:
        def identity():
            info = native_info(pid)
            value = (info.pid, info.ppid, info.ids[0], info.start_sec, info.start_usec,
                     info.misc[3], info.misc[4])
            require(info.pid == pid and info.ids[0] == os.geteuid() and info.misc[3] == slave,
                    'child_stdin_unknown')
            return value

        before_identity = identity()
        before = _fd_inventory(native, pid)
        tty_reader = False
        known = {0, 2, 3, 4, 5, 6, 7, 9, 10, 11}
        vnode_facts = {}
        for fd, kind in before:
            if kind != 1:  # PROX_FDTYPE_VNODE
                require(kind in known, 'child_stdin_unknown')
                continue
            path, flags, is_chr, dev = wire._pty_node(native, pid, fd)
            require(flags in (1, 2, 3), 'child_stdin_unknown')
            vnode_facts[fd] = (path, flags, is_chr, dev)
            if flags & 1 and (dev == slave or path in ('/dev/tty', '/dev/' + tty)):
                require(is_chr and dev == slave, 'child_stdin_unknown')
                tty_reader = True
        after = _fd_inventory(native, pid)
        after_facts = {}
        for fd, kind in after:
            if kind == 1:
                after_facts[fd] = wire._pty_node(native, pid, fd)
            else:
                require(kind in known, 'child_stdin_unknown')
        require(before == after and vnode_facts == after_facts
                and before_identity == identity(), 'child_stdin_unknown')
    except Hold:
        raise
    except Exception as exc:
        raise Hold('child_stdin_unknown') from exc
    return tty_reader


_VERIFIED_AGY_SIGNATURES = {}


def is_agy_executable_path(exe_path, agy_binary):
    """Match pinned agy_binary or its in-place auto-update backup (<name>.<digits>.old)."""
    if not (isinstance(exe_path, str) and isinstance(agy_binary, str) and exe_path and agy_binary):
        return False
    if exe_path == agy_binary:
        return True
    exe_p, pin_p = Path(exe_path), Path(agy_binary)
    return (exe_p.parent == pin_p.parent
            and re.fullmatch(re.escape(pin_p.name) + r'\.[0-9]{10,20}\.old', exe_p.name) is not None)


def _verify_codesign_identity(exe, expected_team, expected_identifier):
    try:
        v = subprocess.run(['/usr/bin/codesign', '--verify', '--strict', str(exe)],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5, check=False)
        if v.returncode != 0:
            return False
        d = subprocess.run(['/usr/bin/codesign', '-dv', '--verbose=2', str(exe)],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5, check=False)
        if d.returncode != 0:
            return False
    except OSError:
        return False
    lines = set(((d.stdout or '') + '\n' + (d.stderr or '')).splitlines())
    return (f'TeamIdentifier={expected_team}' in lines and f'Identifier={expected_identifier}' in lines)


def _verify_agy_binary(exe, guard_config):
    info = exe.stat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid in (os.geteuid(), 0)
            and not info.st_mode & 0o022, 'binary_changed')
    stat_pin = [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]
    if stat_pin == guard_config.get('agy_pin'):
        return
    key = tuple(stat_pin)
    verified = _VERIFIED_AGY_SIGNATURES.get(key)
    if verified is None:
        team = guard_config.get('agy_codesign_team_id', 'EQHXZ8M8AV')
        ident = guard_config.get('agy_codesign_identifier', 'cli')
        verified = bool(team and ident and _verify_codesign_identity(exe, team, ident))
        if len(_VERIFIED_AGY_SIGNATURES) >= 64:
            _VERIFIED_AGY_SIGNATURES.clear()
        _VERIFIED_AGY_SIGNATURES[key] = verified
    require(verified, 'binary_changed')


def _valid_agy_argv0(argv0, exe, agy_binary):
    if argv0 in ('agy', 'agy.real'):
        return True
    p = Path(argv0)
    if not p.is_absolute():
        return False
    if str(p) == agy_binary:
        return True
    try:
        return p.resolve(strict=True) == exe
    except OSError:
        return False


def _snapshot_leader(terminal, agy_binary):
    """Pin the historical leader only. Disappeared helpers have no current authority."""
    if not (isinstance(terminal, dict) and agy_binary and terminal.get('phase') == 'program_foreground'):
        raise Hold('no_verified_foreground')
    processes = terminal.get('processes')
    fg_pgid = terminal.get('foreground_pgid')
    if not isinstance(processes, list) or not processes or type(fg_pgid) is not int or fg_pgid <= 1:
        raise Hold('no_verified_foreground')
    require(len(processes) <= 64 and all(isinstance(p, dict) and type(p.get('pid')) is int
            and p['pid'] > 1 and p.get('agent_kind') not in ('codex', 'claude') for p in processes)
            and len({p['pid'] for p in processes}) == len(processes), 'ambiguous_foreground_group')
    agys = [p for p in processes if is_agy_executable_path(p.get('executable'), agy_binary)]
    require(len(agys) == 1, 'no_verified_foreground')
    leader = agys[0]
    require(leader['pid'] == fg_pgid, 'protected_or_ambiguous')
    return leader


def select_agy_process(guard, terminal, agy_binary, wire=None):
    """Only a fresh terminal observation can prove the entire current group."""
    leader = _snapshot_leader(terminal, agy_binary)
    processes = terminal['processes']
    fg_pgid = terminal['foreground_pgid']
    leader_pid = leader['pid']
    leader_birth = leader.get('birth')
    if len(processes) > 1:
        native_info = getattr(guard, 'native_info', None)
        require(callable(native_info), 'ambiguous_foreground_group')
        uid = os.geteuid()
        leader_info = native_info(leader_pid)
        leader_tdev = leader_info.misc[3]
        require(leader_info.pid == leader_pid and leader_info.ids[0] == uid
                and [leader_info.start_sec, leader_info.start_usec] == leader_birth
                and leader_info.misc[4] == fg_pgid, 'ambiguous_foreground_group')
        tty = terminal.get('tty')
        for other in processes:
            if not isinstance(other, dict):
                raise Hold('ambiguous_foreground_group')
            pid = other.get('pid')
            if pid == leader_pid:
                continue
            require(type(pid) is int and pid > 1 and other.get('agent_kind') not in ('codex', 'claude')
                    and not is_agy_executable_path(other.get('executable'), agy_binary), 'ambiguous_foreground_group')
            child_info = native_info(pid)
            child_birth = [child_info.start_sec, child_info.start_usec]
            require(child_info.pid == pid and child_info.ids[0] == uid
                    and child_birth == other.get('birth')
                    and child_info.misc[3] == leader_tdev and child_info.misc[4] == fg_pgid,
                    'ambiguous_foreground_group')
            require(not _child_reads_tty(guard, wire, pid, tty, leader_tdev), 'child_tty_input_active')
            seen = {pid}
            cur_info = child_info
            for _ in range(8):
                ppid = cur_info.ppid
                if ppid <= 1 or ppid in seen:
                    raise Hold('ambiguous_foreground_group')
                seen.add(ppid)
                parent_info = native_info(ppid)
                parent_birth = [parent_info.start_sec, parent_info.start_usec]
                cur_birth = [cur_info.start_sec, cur_info.start_usec]
                require(parent_info.pid == ppid and parent_info.ids[0] == uid
                        and parent_birth <= cur_birth, 'ambiguous_foreground_group')
                if ppid == leader_pid:
                    require(parent_birth == leader_birth, 'ambiguous_foreground_group')
                    break
                require(parent_info.misc[3] == leader_tdev and parent_info.misc[4] == fg_pgid,
                        'ambiguous_foreground_group')
                cur_info = parent_info
            else:
                raise Hold('ambiguous_foreground_group')
    return leader


def _image_kernel(pid, *, deleted):
    """Pin the Darwin main text vnode, process instance and live code directory."""
    import ctypes
    import errno
    import struct
    import sys
    require(sys.platform == 'darwin' and type(pid) is int and 1 < pid < 2**31,
            'agy_image_unavailable')
    lib = ctypes.CDLL('/usr/lib/libproc.dylib', use_errno=True)
    csops = ctypes.CDLL(None, use_errno=True).csops
    path = ctypes.create_string_buffer(4096)
    ctypes.set_errno(0)
    count = lib.proc_pidpath(pid, path, len(path))
    error = ctypes.get_errno()
    if deleted:
        require(count == 0 and error == errno.ENOENT, 'agy_image_not_unlinked')
    else:
        require(0 < count < len(path), 'agy_image_unavailable')
    status = ctypes.c_uint32()
    cdhash = ctypes.create_string_buffer(20)
    require(csops(pid, 0, ctypes.byref(status), 4) == 0 and status.value & 1
            and not status.value & 0x10000000  # CS_DEBUGGED
            and csops(pid, 5, cdhash, 20) == 0 and any(cdhash.raw), 'agy_image_signature')
    # Mach-O images without LC_UUID have 16 zero bytes. Require the kernel
    # process unique ID and retain the entire record for identity comparisons.
    unique = ctypes.create_string_buffer(56)
    region = ctypes.create_string_buffer(1272)  # proc_regionwithpathinfo
    require(lib.proc_pidinfo(pid, 17, 0, unique, len(unique)) == len(unique)
            and any(unique.raw[16:24])
            and lib.proc_pidinfo(pid, 8, 0, region, len(region)) == len(region), 'agy_image_region')
    protection, = struct.unpack_from('=I', region.raw)
    dev, mode, links, inode = struct.unpack_from('=IHHQ', region.raw, 96)
    require(protection & 7 == 5 and stat.S_ISREG(mode) and dev and inode
            and links == (0 if deleted else 1), 'agy_image_region')
    image = (dev, inode, unique.raw, cdhash.raw.hex())
    return image, None if deleted else os.fsdecode(path.value)


def _image_signature(guard, exe, image):
    """A configured stat pin alone never qualifies a deleted image."""
    team = guard.guard_config.get('agy_codesign_team_id', 'EQHXZ8M8AV')
    ident = guard.guard_config.get('agy_codesign_identifier', 'cli')
    info = exe.lstat()
    require(exe.resolve(strict=True) == exe and stat.S_ISREG(info.st_mode)
            and info.st_uid in (os.geteuid(), 0) and not info.st_mode & 0o022
            and info.st_nlink == 1 and (info.st_dev, info.st_ino) == image[:2]
            and team and ident, 'agy_image_signature')
    key = (image[:2], image[3], info.st_size, info.st_mtime_ns, info.st_ctime_ns, team, ident)
    if getattr(guard, '_agy_signed_image', None) == key:
        return
    # Verify the Team ID and identifier in the same validation as the signature.
    require(re.fullmatch('[A-Z0-9]{10}', team) and re.fullmatch('[a-zA-Z0-9._-]+', ident),
            'agy_image_signature')
    requirement = f'=anchor apple generic and certificate leaf[subject.OU] = "{team}" and identifier "{ident}"'
    checked = subprocess.run(['/usr/bin/codesign', '--verify', '--strict', '-R', requirement, str(exe)],
                             stdin=subprocess.DEVNULL, capture_output=True, timeout=5, check=False)
    require(checked.returncode == 0, 'agy_image_signature')
    report = subprocess.run(['/usr/bin/codesign', '-dv', '--verbose=4', str(exe)],
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=5, check=False)
    after = exe.lstat()
    require(report.returncode == 0 and b'CDHash=' + image[3].encode('ascii') in report.stderr.splitlines()
            and os.path.samestat(info, after) and info.st_ctime_ns == after.st_ctime_ns
            and exe.resolve(strict=True) == exe, 'agy_image_signature')
    guard._agy_signed_image = key


def _image_store(pid, argv, prior=None):
    """Recheck the unique writable store and the previous complete transcript row."""
    import ccc_codex_queue as queue
    files = queue.process_writable_files(pid, identities=True)
    lock, = [p for p in files if p.parent.name == 'presence' and p.suffix == '.lock']
    log, = [p for p in files if p.parent.name == 'log' and re.fullmatch(r'cli-[0-9_]+[.]log', p.name)]
    root = lock.parent.parent
    sid = str(uuid.UUID(lock.stem))
    require(root.name == 'antigravity-cli' and root == log.parent.parent and sid == lock.stem,
            'agy_image_store')
    choices = [a.split('=', 1)[1] for a in argv if a.startswith('--conversation=')]
    choices.extend(argv[i+1] if i+1 < len(argv) else '' for i, a in enumerate(argv)
                   if a in ('--conversation', '-c'))
    require(not choices or choices == [sid], 'process_conversation_conflict')
    transcript = root / 'brain' / sid / '.system_generated/logs/transcript.jsonl'
    def pin(path):
        st = path.lstat()
        require(stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid() and not st.st_mode & 0o022
                and path.resolve(strict=True) == path, 'agy_image_store')
        return dict(device=st.st_dev, inode=st.st_ino)
    require(pin(lock) == files[lock] and pin(log) == files[log], 'agy_image_store')
    tr = pin(transcript)
    identity = dict(sid=sid, log=files[log], lock=files[lock], transcript=tr)
    if prior is None:
        _, start, data = tail(transcript)
        row = data.splitlines(keepends=True)[-1]
        require(type(json.loads(row)['step_index']) is int and row.endswith(b'\n'), 'agy_image_store')
        anchor = (start + len(data) - len(row), len(row), digest(row))
    else:
        previous, anchor = prior
        require(identity == previous, 'agy_image_store')
    offset, size, checksum = anchor
    with transcript.open('rb') as stream:
        st = os.fstat(stream.fileno())
        require((st.st_dev, st.st_ino) == (tr['device'], tr['inode']) and st.st_size >= offset + size
                and (not offset or os.pread(stream.fileno(), 1, offset-1) == b'\n')
                and digest(os.pread(stream.fileno(), size, offset)) == checksum
                and pin(transcript) == tr, 'agy_image_anchor')
    return identity, anchor


def _image_terminal(guard, wire, row, terminal, pid):
    """Require the original Herdr server's master and the leader's input PTY."""
    tty, shell = terminal['tty'], terminal['shell_pid']
    require(re.fullmatch('ttys[0-9]+', tty) and terminal['foreground_pgid'] == pid
            and shell != pid and shell > 1 and pid != wire.PROTECTED_PID
            and row['cmux_surface_id'] != wire.PROTECTED_SURFACE, 'agy_image_pty')
    server = row['server']
    before = guard.scope.birth(shell)
    node = os.stat('/dev/' + tty, follow_symlinks=False)
    require(stat.S_ISCHR(node.st_mode) and before and guard.scope.birth(server['pid']) == server['birth']
            and os.getsid(pid) == shell == os.getsid(shell), 'agy_image_pty')
    for owner in (shell, pid):
        info = guard.native_info(owner)
        require(info.pid == owner and info.ids[0] == os.geteuid() and info.misc[3] == node.st_rdev
                and info.misc[4] == pid and wire._pty_node(guard.native, owner, 0)
                == ('/dev/' + tty, 3, True, node.st_rdev), 'agy_image_pty')
    master = wire._paired_master(guard.native, server['pid'], node.st_rdev)
    require(guard.scope.birth(shell) == before and guard.scope.birth(server['pid']) == server['birth'],
            'agy_image_pty')
    return (terminal['binding'], tty, node.st_dev, node.st_ino, node.st_rdev, shell, before, master)


def _image_policy(guard):
    config = guard.guard_config
    return (config['agy_binary'], config.get('agy_codesign_team_id', 'EQHXZ8M8AV'),
            config.get('agy_codesign_identifier', 'cli'))


_WITNESS_SCHEMA = 'ccc-agy-images-v1'
_WITNESS_FILE = 'herdr-agy-images-v1.json'
_WITNESS_KEY = '.herdr-agy-images-v1.key'
_WITNESS_LIMIT = 1024 * 1024


def _image_boot_id():
    result = subprocess.run(['/usr/sbin/sysctl', '-n', 'kern.bootsessionuuid'],
                            stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=2)
    boot = uuid.UUID(result.stdout.decode('ascii').strip())
    require(boot.int, 'agy_image_boot')
    return str(boot)


def _witness_domain(guard, state):
    st = state.lstat()
    require(state.resolve(strict=True) == state and stat.S_ISDIR(st.st_mode)
            and st.st_uid == os.geteuid() and stat.S_IMODE(st.st_mode) == 0o700, 'agy_image_directory')
    if not getattr(guard, '_agy_boot', None):
        guard._agy_boot = _image_boot_id()
    return dict(boot=guard._agy_boot, uid=st.st_uid, directory=[st.st_dev, st.st_ino])


def _witness_bytes(path, limit):
    def pin(s):
        require(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and s.st_uid == os.geteuid()
                and stat.S_IMODE(s.st_mode) == 0o600 and 0 < s.st_size <= limit, 'agy_image_file')
        return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
    before = pin(path.lstat())
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        require(pin(os.fstat(fd)) == before, 'agy_image_changed')
        data = os.pread(fd, limit + 1, 0)
        require(len(data) == before[2] and pin(os.fstat(fd)) == pin(path.lstat()) == before,
                'agy_image_changed')
        return data
    finally:
        os.close(fd)


def _witness_key(state, *, create=False):
    # Local integrity check within the existing owner-only state boundary.
    # This is not a defense against an actor with the guard's own privileges.
    path = state / _WITNESS_KEY
    if create and not (path.exists() or path.is_symlink()):
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(os.urandom(32))
            stream.flush()
            os.fsync(stream.fileno())
    key = _witness_bytes(path, 32)
    require(len(key) == 32, 'agy_image_key')
    return key


def _witness_json(obj):
    return json.dumps(obj, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('ascii')


def _witness_row(key, record):
    dev, ino, unique, cdhash = record['image']
    leader = record['leader']
    require(set(leader) <= {'pid', 'birth', 'executable', 'agent_kind'} and len(unique) == 56
            and any(unique[16:24]) and re.fullmatch('[0-9a-f]{40}', cdhash), 'agy_image_record')
    return dict(key=key, leader=leader, image=[dev, ino, unique.hex(), cdhash],
                pty=record['pty'], store=record['store'], policy=record['policy'], args=record['args'])


def _witness_id(key, record):
    # A new signature may choose a later transcript anchor on a linked process.
    row = _witness_row(key, record)
    row['store'] = row['store'][0]
    return digest(_witness_json(row))


def _witness_record(row):
    key = row['key']
    if isinstance(key, list):
        require(len(key) == 2 and all(isinstance(k, str) and k for k in key), 'agy_image_key')
        key = tuple(key)
    require(key and isinstance(key, (str, tuple)), 'agy_image_key')
    leader = row['leader']
    dev, ino, raw, code = row['image']
    identity, anchor = row['store']
    offset, size, checksum = anchor
    require(type(leader['pid']) is int and 1 < leader['pid'] < 2**31
            and len(leader['birth']) == 2 and all(type(n) is int for n in leader['birth'])
            and type(offset) is int and 0 <= offset < 2**63 and type(size) is int
            and 0 < size <= TRANSCRIPT_TAIL_LIMIT and re.fullmatch('[0-9a-f]{64}', checksum)
            and len(raw) == 112 and len(row['pty']) == (8 if isinstance(key, str) else 5)
            and is_agy_executable_path(leader['executable'], row['policy'][0]), 'agy_image_record')
    record = dict(leader=leader, image=(dev, ino, bytes.fromhex(raw), code), pty=tuple(row['pty']),
                  store=(identity, tuple(anchor)), policy=tuple(row['policy']), args=row['args'])
    require(_witness_json(_witness_row(key, record)) == _witness_json(row), 'agy_image_record')
    return key, record


def _read_witnesses(guard, state):
    import hmac
    def unique(items):
        obj = dict(items)
        require(len(items) == len(obj), 'agy_image_duplicate')
        return obj
    domain = _witness_domain(guard, state)
    path = state / _WITNESS_FILE
    herdr, cmux = {}, {}
    if not path.exists() and not path.is_symlink():
        return herdr, cmux
    data = json.loads(_witness_bytes(path, _WITNESS_LIMIT), object_pairs_hook=unique)
    tag = data.pop('mac')
    expected = hmac.digest(_witness_key(state), _witness_json(data), 'sha256').hex()
    require(hmac.compare_digest(tag, expected) and data['schema'] == _WITNESS_SCHEMA
            and isinstance(data['rows'], list) and len(data['rows']) <= 256, 'agy_image_integrity')
    if data['domain'] != domain:
        return herdr, cmux
    for row in data['rows']:
        key, record = _witness_record(row)
        cache = herdr if isinstance(key, str) else cmux
        require(key not in cache and len(cache) < 128, 'agy_image_duplicate')
        if record['policy'] == _image_policy(guard):
            cache[key] = record
    return herdr, cmux


def _witness_rows(guard):
    return [_witness_row(k, r) for attr in ('_agy_images', '_cmux_agy_images')
            for k, r in sorted(getattr(guard, attr, {}).items()) if r['policy'] == _image_policy(guard)]


def _save_witnesses(guard, state, wire):
    import hmac
    path = state / _WITNESS_FILE
    domain = _witness_domain(guard, state)
    rows = _witness_rows(guard)
    saved = len(rows)
    for name, pending in zip(('_agy_images', '_cmux_agy_images'), getattr(guard, '_agy_pending_images', ())):
        cache = getattr(guard, name, {})
        for key, record in list(pending.items()):
            if key in cache:
                del pending[key]
        require(len(cache) + len(pending) <= 128, 'agy_image_size')
        rows.extend(_witness_row(k, r) for k, r in sorted(pending.items()))
    data = dict(schema=_WITNESS_SCHEMA, domain=domain, rows=rows)
    raw = _witness_json(data)
    require(len(rows) <= 256 and len(raw) < _WITNESS_LIMIT - 1024, 'agy_image_size')
    stamp = digest(raw)
    if rows:
        # Never replace an unreadable store, or issue a new key over existing evidence.
        present = path.exists() or path.is_symlink()
        if present:
            _read_witnesses(guard, state)
        key = _witness_key(state, create=not present)
        mac = hmac.digest(key, raw, 'sha256').hex()
        if not present or getattr(guard, '_agy_saved_stamp', None) != stamp:
            wire.atomic(path, dict(data, mac=mac))
            fd = os.open(state, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        require(_witness_domain(guard, state) == domain and
                json.loads(_witness_bytes(path, _WITNESS_LIMIT))['mac'] == mac, 'agy_image_changed')
        guard._agy_saved_stamp = stamp
    return dict(schema=_WITNESS_SCHEMA, boot_id=domain['boot'], status='ok', saved=saved,
                pending=len(rows) - saved)


def _live_witness(guard, record):
    pid = record['leader']['pid']
    observer = _ImageObserver(guard, record)
    real = observer.process(pid)
    _image_store(pid, real['argv'], record['store'])
    require(observer.process(pid) == real, 'agy_image_changed')


def _image_import_probe(state, cfg):
    """Read-only deployment preflight. No CLI writes, prompts, or ledger access."""
    import ctypes
    from types import SimpleNamespace
    import ccc_guard_scope as scope
    def native_info(pid):
        info = scope.native._BsdInfo()
        length = ctypes.sizeof(info)
        require(scope.native._proc_pidinfo(pid, 3, 0, ctypes.byref(info), length) == length
                and info.pid == pid and info.status != 5, 'agy_image_generation')
        return info
    guard = SimpleNamespace(guard_config=cfg, scope=scope, native_info=native_info)
    verified = set()
    for cache in _read_witnesses(guard, state):
        for key, record in cache.items():
            try:
                _live_witness(guard, record)
                verified.add(_witness_id(key, record))
            except Exception:
                continue
    return verified


def _load_unlinked(guard, state):
    # An in-progress transcript append must not discard another panel's sole
    # witness on startup. Pending rows have no terminal authority.
    if not hasattr(guard, '_agy_pending_images'):
        guard._agy_pending_images = _read_witnesses(guard, state)
    for name, records in zip(('_agy_images', '_cmux_agy_images'), guard._agy_pending_images):
        cache = getattr(guard, name, {})
        for key, record in list(records.items()):
            if key in cache or record['policy'] != _image_policy(guard):
                del records[key]
                continue
            pid = record['leader']['pid']
            try:
                if guard.scope.birth(pid) != record['leader']['birth']:
                    del records[key]
                    continue
                # Linked processes always go through a fresh signature check.
                if _image_kernel(pid, deleted=True)[0] != record['image']:
                    del records[key]
                    continue
                _live_witness(guard, record)
            except Hold as exc:
                if str(exc) == 'agy_image_not_unlinked':
                    del records[key]
                continue
            except Exception:
                continue
            if len(cache) < 128:
                cache[key] = records.pop(key)
        setattr(guard, name, cache)


def _witness_fields(result, key, record, continuity):
    result['image_continuity'] = continuity
    result.update(witness_pid=record['leader']['pid'], witness_birth=list(record['leader']['birth']))
    try:
        result['witness_identity'] = _witness_id(key, record)
    except (ValueError, TypeError, KeyError):
        result['witness_saved'] = False



def _remember_image(guard, row, wire):
    """Capture only independent, signed evidence. Failure leaves normal AGY policy intact."""
    term = row['native_terminal_observation']
    leader = _snapshot_leader(term, guard.guard_config['agy_binary'])
    pid = leader['pid']
    cache = getattr(guard, '_agy_images', {})
    old = cache.get(row['key'])
    if (old and old['leader'] == leader and old['pty'][0] == term['binding']
            and old['policy'] == _image_policy(guard)):
        return
    require(select_agy_process(guard, term, guard.guard_config['agy_binary'], wire) == leader,
            'agy_image_group')
    real = guard.process(pid)
    image, path = _image_kernel(pid, deleted=False)
    require(real['pid'] == pid and real['birth'] == leader['birth'] and real['pgid'] == pid
            and real['executable'] == path == leader['executable']
            and _valid_agy_argv0(real['argv'][0], Path(path), guard.guard_config['agy_binary']),
            'agy_image_unavailable')
    _image_signature(guard, Path(path), image)
    pty = _image_terminal(guard, wire, row, term, pid)
    store = _image_store(pid, real['argv'])
    require(_image_kernel(pid, deleted=False) == (image, path) and guard.process(pid) == real,
            'agy_image_changed')
    if len(cache) >= 128 and row['key'] not in cache:
        cache.pop(next(iter(cache)))
    cache[row['key']] = dict(leader=dict(leader), image=image, pty=pty, store=store,
                             policy=_image_policy(guard), args=digest(json.dumps(real['argv']).encode()))
    guard._agy_images = cache


class _ImageObserver:
    """A local observer for this one AGY pane. Never replace the host's process reader."""
    def __init__(self, guard, record):
        self.guard = guard
        self.record = record

    def __getattr__(self, name):
        return getattr(self.guard, name)

    def process(self, pid):
        leader = self.record['leader']
        if pid != leader['pid']:
            return self.guard.process(pid)
        require(self.record['policy'] == _image_policy(self.guard), 'agy_image_policy')
        require(self.scope.birth(pid) == leader['birth'], 'agy_image_generation')
        require(_image_kernel(pid, deleted=True)[0] == self.record['image'], 'agy_image_changed')
        argv, environment = self.scope.arguments(pid)
        info = self.native_info(pid)
        require(info.pid == pid and info.ids[0] == os.geteuid() and info.misc[1] == info.misc[4] == pid
                and [info.start_sec, info.start_usec] == leader['birth']
                and digest(json.dumps(argv).encode()) == self.record['args']
                and self.scope.arguments(pid) == (argv, environment)
                and self.scope.birth(pid) == leader['birth']
                and _image_kernel(pid, deleted=True)[0] == self.record['image'], 'agy_image_generation')
        return dict(leader, ppid=info.ppid, pgid=pid, argv=argv, environment=environment)

    def check(self, row, wire, terminal, real):
        require(self.record['leader'] == select_agy_process(self, terminal, self.guard_config['agy_binary'], wire)
                and self.record['pty'] == _image_terminal(self, wire, row, terminal, real['pid']),
                'agy_image_placement')
        _image_store(real['pid'], real['argv'], self.record['store'])
        require(self.process(real['pid']) == real, 'agy_image_changed')


def _recover_image(guard, row, wire):
    """Retry terminal observation only for an already attested, unlinked AGY leader."""
    record = getattr(guard, '_agy_images', {}).get(row['key'])
    require(record is not None, 'agy_image_unattested')
    endpoint = wire.endpoint_for(guard.config, row['session'])
    wire.verify_membership(guard, endpoint, row['server'])
    pane = dict(pane_id=row['pane_id'], terminal_id=row['terminal_id'], tab_id=row['inner_tab_id'],
                workspace_id=row['inner_workspace_id'])
    observer = _ImageObserver(guard, record)
    leader = record['leader']
    real = observer.process(leader['pid'])
    terminal = wire.terminal_program_observation(observer, endpoint, pane, row['server'])
    observer.check(row, wire, terminal, real)
    return observer, dict(row, native_terminal_observation=terminal)


def observation(guard, endpoint, row, wire, *, reconciling=False, min_log_offset=None, pending=()):
    import ccc_codex_queue as queue
    require(row['cmux_surface_id'] == endpoint['cmux_surface_id']
            and row['cmux_workspace_id'] == endpoint['cmux_workspace_id']
            and row['key'] == endpoint['socket'] + '#' + row['pane_id'], 'placement_changed')
    server = row['server']
    wire.verify_membership(guard, endpoint, server)
    snap = guard.cli(endpoint['session'], ['api', 'snapshot'])['snapshot']
    pane, = [p for p in snap['panes'] if p['pane_id'] == row['pane_id']]
    require(pane['terminal_id'] == row['terminal_id'] and pane['tab_id'] == row['inner_tab_id']
            and pane['workspace_id'] == row['inner_workspace_id'] and pane.get('agent') in (None, 'agy')
            and (pane.get('agent_session') or {}).get('agent') in (None, 'agy'), 'pane_changed')
    current = wire.terminal_program_observation(guard, endpoint, pane, server)
    require(current['phase'] == 'program_foreground', 'not_foreground')
    agy_binary = guard.guard_config.get('agy_binary')
    proc = select_agy_process(guard, current, agy_binary, wire)
    prev = row['native_terminal_observation']
    prev_proc = _snapshot_leader(prev, agy_binary)
    require(proc == prev_proc and all(current.get(k) == prev.get(k) for k in (
        'binding', 'tty', 'foreground_pgid', 'shell_pid', 'server_handoff')), 'process_changed')
    require(proc['pid'] != wire.PROTECTED_PID and endpoint['cmux_surface_id'] != wire.PROTECTED_SURFACE
            and current['foreground_pgid'] == proc['pid'], 'protected_or_ambiguous')
    real = guard.process(proc['pid'])
    exe = Path(real['executable'])
    argv0 = real['argv'][0]
    require(is_agy_executable_path(str(exe), agy_binary)
            and real['birth'] == proc['birth'] and str(exe) == proc['executable']
            and _valid_agy_argv0(argv0, exe, agy_binary),
            'other_executable')
    if type(guard) is _ImageObserver:
        guard.check(row, wire, current, real)
    else:
        require(exe.resolve(strict=True) == exe, 'other_executable')
        _verify_agy_binary(exe, guard.guard_config)
    proof = native(real, queue.process_writable_files(proc['pid'], identities=True),
                   min_offset=min_log_offset, pending=pending,
                   extra_502_eof_prefixes=_extra_502_eof_prefixes(guard.guard_config))
    if type(guard) is _ImageObserver:
        require(proof[0] == dict(guard.record['store'][0],
                log=list(guard.record['store'][0]['log'].values()),
                transcript=list(guard.record['store'][0]['transcript'].values())), 'agy_image_store')
        guard.check(row, wire, current, real)
    require(real == guard.process(proc['pid']), 'generation_changed')
    # A stale Herdr display SID can outlive a CLI. Only the unique current
    # presence lock, active log, argv and foreground process may establish identity.
    if not reconciling:
        require(pane.get('agent_status') in ('unknown', 'idle', 'done', None), 'agent_busy')
    return proof


def _candidate_with_transcript(guard, endpoint, row, wire):
    card = card_read(guard, endpoint, row, wire)
    identity, position, log, transcript = observation(guard, endpoint, row, wire)
    leader = _snapshot_leader(row['native_terminal_observation'], guard.guard_config['agy_binary'])
    event = _verified_event(log, identity, card, transcript,
                            _extra_502_eof_prefixes(guard.guard_config), leader)
    require(position['step'] + 1 == event['index'], 'old_error_or_native_progress')
    require(card_read(guard, endpoint, row, wire) == card, 'screen_changed')
    return dict(event, native=identity, position=position), transcript, log


def candidate(guard, endpoint, row, wire):
    return _candidate_with_transcript(guard, endpoint, row, wire)[0]


def has_real_progress(transcript, start_end, end_end, *, previous=None):
    """Return True only if the same-file transcript window proves a DONE MODEL step."""
    if end_end <= start_end:
        return False
    _, offset, data = transcript
    # Fail closed if the start offset fell outside the bounded verified tail.
    if start_end < offset:
        return False
    rel_start = start_end - offset
    rel_end = min(len(data), end_end - offset)
    if previous is not None:
        if rel_start <= 0 or data[rel_start-1:rel_start] != b'\n' or end_end > offset + len(data):
            return False
        prior = data[:rel_start].splitlines()
        if not prior or digest(prior[-1]) != previous['last']:
            return False
    if rel_end <= rel_start:
        return False
    for raw in data[rel_start:rel_end].splitlines():
        if not raw.strip():
            continue
        item = json.loads(raw)
        if (item.get('source') == 'MODEL' and item.get('status') == 'DONE'
                and item.get('type') in ('PLANNER_RESPONSE', 'GENERIC')):
            return True
    return False


def _retry_streak(attempts, sid, transcript, current_pos):
    """Both hosts share a SID streak. Exclude unwritten reservations and survey keys."""
    prior = [a for a in attempts.values() if a['native']['sid'] == sid
             and a['phase'] in ('submitted', 'write_unknown', 'native_received', 'native_observed')]
    if not prior:
        return 0, 0.0, 0

    def anchor(a):
        return a.get('write_started_at') if isinstance(a.get('write_started_at'), (int, float)) else a['attempted_at']

    prior.sort(key=lambda a: (anchor(a), a['index']), reverse=True)
    next_end = current_pos['end']
    streak = routes = 0
    for item in prior:
        if item['native']['transcript'] != list(transcript[0]):
            # No continuity proof across replaced files. Keep all earlier debits.
            streak = len(prior)
            routes = sum(a.get('failure_kind', '').endswith('_route') for a in prior)
            break
        if has_real_progress(transcript, item['position']['end'], next_end, previous=item['position']):
            break
        streak += 1
        routes += item.get('failure_kind', '').endswith('_route')
        next_end = item['position']['end']
    if not streak:
        return 0, 0.0, 0
    return CONSECUTIVE_BACKOFF[min(streak, len(CONSECUTIVE_BACKOFF)) - 1], anchor(prior[0]), routes


def consecutive_backoff_seconds(attempts, sid, transcript, current_pos):
    return _retry_streak(attempts, sid, transcript, current_pos)[:2]


def _retry_deadline(ev, log, last_at, delay, profile):
    """Only extend an existing cooldown for a verified relay profile."""
    original = last_at + delay
    if not delay or not profile or not _profile_matches(ev['native'], profile):
        return original
    try:
        now = time.time()
        failed_at = _logged_at(log, (ev['log_end'],), now)
    except (OSError, ValueError, OverflowError, RuntimeError):
        return original
    if not last_at < failed_at <= now + 2:
        return original
    spread = min(30, delay // 3)
    offset = int(event_key(ev)[:8], 16) % (spread + 1)
    return failed_at + delay + offset


def _admit_retry(attempts, ev, transcript, log, config):
    # Exclude this reservation when rechecking immediately before the physical write.
    key = event_key(ev)
    history = {k: a for k, a in attempts.items() if k != key}
    if 'relay_id' in ev:
        require(not any(a.get('relay_id') == ev['relay_id'] and a['input_operations']
                        for a in history.values()), 'relay_already_recorded')
    delay, last_at, routes = _retry_streak(history, ev['native']['sid'], transcript, ev['position'])
    if ev.get('failure_kind', '').endswith('_route'):
        require(routes < 3, 'relay_route_limit')
    if delay:
        profile = (config.get('agy_relay') or {}).get('profile')
        deadline = _retry_deadline(ev, log, last_at, delay, profile)
        require(time.time() >= deadline, 'consecutive_524_backoff')


def _validate_failure(ev):
    detail = ev.get('failure_kind', ev['kind'])
    if 'failure_kind' in ev:
        require(detail in ALLOWED_KINDS and detail.startswith(ev['kind'] + '_502_'), 'invalid_failure_kind')
    else:
        require(detail in ('generation', 'summary', 'generation_502_eof'), 'invalid_failure_kind')
    if detail.endswith(('_transport', '_route')):
        classes = ('RouteError',) if detail.endswith('_route') else TRANSPORT_ERRORS
        require(ev.get('relay_class') in classes and re.fullmatch('[a-f0-9]{32}', ev.get('relay_id', ''))
                and re.fullmatch('[a-f0-9]{64}', ev.get('relay_record_hash', '')), 'invalid_relay_anchor')
    else:
        require(not any(k in ev for k in ('relay_class', 'relay_id', 'relay_record_hash')), 'invalid_relay_anchor')


def load(path):
    if not path.exists():
        require(not path.is_symlink(), 'invalid_ledger')
        return {'schema': 'ccc-agy-524-v1', 'attempts': {}}
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o077
            and info.st_size < 16 * 1024 * 1024, 'invalid_ledger')
    def unique(items):
        out = dict(items)
        require(len(out) == len(items), 'duplicate_ledger_entry')
        return out
    value = json.loads(path.read_bytes(), object_pairs_hook=unique)
    require(value.get('schema') == 'ccc-agy-524-v1' and isinstance(value['attempts'], dict), 'invalid_ledger')
    surveys = value.get('surveys', {})
    require(isinstance(surveys, dict) and len(surveys) <= 2048, 'invalid_surveys')
    for key, item in surveys.items():
        event = item['event']
        _validate_failure(event)
        started = item['phase'] != 'intent'
        require(item['phase'] in ('intent', 'write_unknown', 'submitted')
                and event_key(event) == key and event['kind'] in ALLOWED_KINDS
                and re.fullmatch(UUID, event['native']['sid']) and re.fullmatch(UUID, event['trajectory'])
                and type(event['index']) is int and event['index'] == event['position']['step'] + 1
                and re.fullmatch('[a-f0-9]{32}', item['intent_id'])
                and all(re.fullmatch('[a-f0-9]{64}', h) for h in (item['frame'], item['target'],
                        event['failure_hash'], event['submit_hash'], event['position']['last']))
                and isinstance(item['params']['pane_id'], str)
                and item['params'] == dict(pane_id=item['params']['pane_id'], text='0', keys=[])
                and ('wire_params' not in item or item['wire_params'] == dict(
                    pane_id=item['params']['pane_id'], keys=['0']))
                and type(item['input_operations']) is int and type(item['wire_requests']) is int
                and item['input_operations'] == item['wire_requests'] == int(started)
                and ('write_started_at' in item) == started, 'invalid_survey')
    for key, attempt in value['attempts'].items():
        validate_attempt(attempt, key)
        history = attempt.get('refusals', [])
        require(isinstance(history, list) and len(history) <= 2, 'invalid_refusals')
        for prior in history:
            validate_attempt(prior, key)
            require(prior['phase'] in ('host_refused', 'prewrite_refused') and 'refusals' not in prior,
                    'invalid_refusal')
    return value


def validate_attempt(a, key):
    _validate_failure(a)
    phase = a['phase']
    zero = phase in ('intent', 'host_refused', 'prewrite_refused')
    require(zero or phase in ('write_unknown', 'submitted', 'native_received', 'native_observed'),
            'invalid_phase')
    require(type(a['input_operations']) is int and a['input_operations'] == int(not zero)
            and type(a['wire_requests']) is int and a['wire_requests'] in
            ((0,) if phase in ('intent', 'prewrite_refused') else (1,) if zero else (1, 2)),
            'invalid_counts')
    require(type(a['attempted_at']) in (int, float) and math.isfinite(a['attempted_at'])
            and re.fullmatch('[a-f0-9]{32}', a['intent_id']) and a['message'] == PROMPT
            and isinstance(a['key'], str) and a['binding']['key'] == a['key']
            and isinstance(a['processes'], list) and len(a['processes']) == 1
            and re.fullmatch(UUID, a['native']['sid']) and re.fullmatch(UUID, a['trajectory'])
            and type(a['index']) is int and a['index'] == a['position']['step'] + 1
            and a['kind'] in ALLOWED_KINDS and a['log_end'] > 0 and a['position']['end'] > 0
            and all(re.fullmatch('[a-f0-9]{64}', x) for x in
                    (a['submit_hash'], a['failure_hash'], a['position']['last']))
            and event_key(a) == key, 'invalid_attempt')


def event_key(ev):
    return digest((ev['native']['sid'] + '/' + ev['trajectory'] + '/' + str(ev['index'])).encode())


def proven_unwritten(attempt):
    return (attempt.get('phase') == 'intent' and attempt.get('wire_requests') == 0
            and attempt.get('input_operations') == 0 and 'write_started_at' not in attempt
            and all(w.get('phase') == 'intent' and w.get('input_operations') == 0
                    and w.get('wire_requests') == 0 and 'write_started_at' not in w
                    and 'host_response' not in w for w in attempt.get('wire_subattempts', []))
            and 'host_response' not in attempt and 'received_at' not in attempt)


def _open_attempts(attempts):
    return [a for a in attempts.values() if a['phase'] in ('intent', 'submitted', 'write_unknown')]


def _log_floor(pending, key):
    return min((a['log_end'] for a in pending if a['key'] == key), default=None)


def panel(guard, row, wire, ledger, save, this_cycle):
    ep = wire.endpoint_for(guard.config, row['session'])
    leader = _snapshot_leader(row['native_terminal_observation'], guard.guard_config.get('agy_binary'))
    attempts = ledger['attempts']
    pending = _open_attempts(attempts)
    if pending:
        def observe_pending():
            return observation(guard, ep, row, wire, reconciling=True,
                               min_log_offset=_log_floor(pending, row['key']), pending=pending)
        observed = observe_pending()
        sid = observed[0]['sid']
        retired = [a for a in pending if a['key'] == row['key'] and a['native']['sid'] != sid
                   and proven_unwritten(a)]
        for item in retired:
            item['phase'] = 'prewrite_refused'
        if retired:
            save()
        current = [a for a in pending if a['native']['sid'] == sid]
        if current:
            binding = dict(row['native_terminal_observation']['binding'], socket=ep['socket'])
            return _resolve_pending(guard, wire, current, observed, leader, binding, save, this_cycle,
                                    lambda: card_read(guard, ep, row, wire), observe_pending)
    try:
        ev, transcript, failure_log = _candidate_with_transcript(guard, ep, row, wire)
    except Hold as exc:
        if str(exc) == 'draft_or_unknown':
            status = _try_dismiss_survey(guard, ep, row, wire, ledger, save, this_cycle)
            if status is not None:
                return status
        raise
    key = event_key(ev)
    policy(guard, ep)
    survey = ledger.get('surveys', {}).get(key)
    if survey is not None:
        # The normal candidate path just proved the original failure and an empty editor twice.
        require(key not in this_cycle, 'survey_wait_next_cycle')
        require(survey['event'] == ev and survey['target'] == _survey_target(guard, ep, row, wire),
                'different_original')
    previous = attempts.get(key)
    history = []
    if previous is not None:
        require(wire.retryable_zero_input(previous), 'already_recorded')
        terminal = row['native_terminal_observation']
        require(previous['binding'] == dict(terminal['binding'], socket=ep['socket']) and previous['processes'] == [leader]
                and all(previous[k] == v for k, v in ev.items()), 'different_original')
        history = list(previous.get('refusals', []))
        require(len(history) < 2, 'refusal_limit')
        require(time.time() >= previous['attempted_at'] + 15 * (2 ** len(history)), 'refusal_backoff')
        history.append({k: v for k, v in previous.items() if k != 'refusals'})
    _admit_retry(attempts, ev, transcript, failure_log, guard.guard_config)
    require(not any(a['native']['sid'] == ev['native']['sid'] and a['phase'] in (
        'intent', 'submitted', 'write_unknown') for a in attempts.values()), 'session_pending')
    require(len(attempts) < 2048, 'ledger_full')
    require(ev['native']['sid'] not in this_cycle, 'session_pending')
    this_cycle.add(ev['native']['sid'])
    terminal = row['native_terminal_observation']
    a = dict(ev, key=row['key'], binding=dict(terminal['binding'], socket=ep['socket']),
             processes=[leader], message=PROMPT, refusals=history,
             phase='intent', intent_id=uuid.uuid4().hex, attempted_at=time.time(),
             input_operations=0, wire_requests=0, input_cas_available=False)
    attempts[key] = a
    save()

    def revalidate():
        fresh, tr, active_log = _candidate_with_transcript(guard, ep, row, wire)
        require(fresh == ev, 'changed_before_write')
        _admit_retry(attempts, ev, tr, active_log, guard.guard_config)
        policy(guard, ep)

    def before():
        revalidate()
        a.update(input_operations=1, wire_requests=1, phase='write_unknown', write_started_at=time.time())
        save()

    def persist_wire():
        save()
        # Both transport routes persist a prospective request after admission.
        # Recheck after that last durable write, never while recording a reply.
        wires = a.get('wire_subattempts')
        if wires and wires[-1]['phase'] == 'write_unknown' and 'host_response' not in wires[-1]:
            revalidate()

    try:
        response = wire.submit_with_fallback(ep, row['server'], row['pane_id'], PROMPT,
                                              guard.scope, a, persist_wire, before, revalidate)
        a['host_response'] = response
        if 'error' in response:
            if wire.zero_input_refusal(a, response):
                a.update(phase='host_refused', input_operations=0)
            else:
                a['phase'] = 'write_unknown'
        else:
            a['phase'] = 'submitted'
    except Exception:
        if not a['wire_requests']:
            a['phase'] = 'prewrite_refused'
        raise
    finally:
        save()
    return a['phase']


def _historical_receipt(guard, row, wire, a, pin):
    """Only a pinned single submitted Herdr input on the same pinned profile."""
    from ccc_herdr_lifecycle import canonical
    require(a['phase'] == 'submitted' and a['kind'] in ('summary', 'generation')
            and a['wire_requests'] == 1 and not a.get('refusals') and wire.single_input_wire_proven(a)
            and digest(canonical(a)) == pin['attempt_sha256'], 'repair_attempt_changed')
    ep = wire.endpoint_for(guard.config, row['session'])
    term = row['native_terminal_observation']
    leader = _snapshot_leader(term, guard.guard_config['agy_binary'])
    require(a['binding'] == dict(term['binding'], socket=ep['socket'])
            and leader['birth'] > a['processes'][0]['birth'], 'repair_placement_changed')
    policy(guard, ep)
    observed = observation(guard, ep, row, wire, reconciling=True)
    current, pos, _, tr = observed
    old = a['native']
    require(current['log'] != old['log'] and dict(current, log=old['log']) == old,
            'repair_store_changed')
    root = Path(guard.guard_config['agy_relay']['profile'])
    require(root.is_absolute() and root.name == 'antigravity-cli', 'repair_wrong_profile')
    card = root.parent
    proc = guard.process(leader['pid'])
    require(proc['birth'] == leader['birth'] and [arg for arg in proc['argv'] if
            arg.split('=', 1)[0] in ('--gemini_dir', '--gemini-dir')] == ['--gemini_dir=' + str(card)],
            'repair_wrong_profile')
    name = pin['log']
    require(re.fullmatch(r'cli-[0-9]{8}_[0-9]{6}\.log', name), 'repair_log_name')
    log_path = root / 'log' / name
    lock_path = root / 'presence' / (old['sid'] + '.lock')
    tr_path = root / 'brain' / old['sid'] / '.system_generated/logs/transcript.jsonl'

    def identity(path, expected):
        st = path.lstat()
        require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_uid == os.geteuid()
                and not st.st_mode & 0o022 and path == path.resolve(strict=True)
                and (st.st_dev, st.st_ino) == expected, 'repair_changed_file')
        return st.st_size, st.st_mtime_ns, st.st_ctime_ns

    def evidence():
        return (identity(log_path, tuple(old['log'])), identity(tr_path, tuple(old['transcript'])),
                identity(lock_path, (old['lock']['device'], old['lock']['inode'])))

    before = evidence()
    require(before[1][0] == pos['end'], 'repair_transcript_changed')
    log = tail(log_path, dict(device=old['log'][0], inode=old['log'][1]), limit=LOG_MAX_TAIL_LIMIT)
    tr = _pending_transcript(tr_path, tr, old, [a])
    offset = a['log_end'] - log[1]
    end = a['position']['end'] - tr[1]
    require(0 < offset < len(log[2]) and 0 < end < len(tr[2]) and tr[0] == tuple(old['transcript']),
            'repair_anchor_missing')
    event = provenance((*log[:2], log[2][:offset]), old['sid'], (a['kind'], a['trajectory'], a['index']),
                       (*tr[:2], tr[2][:end]))
    require(all(a[k] == v for k, v in event.items()) and receipt(a, (old, pos, log, tr)),
            'repair_receipt_unproven')
    require(before == evidence() and proc == guard.process(leader['pid']), 'repair_evidence_changed')
    policy(guard, ep)


def _receipt_cycle(guard, snapshot, ledger, wire, save, report):
    """Consume an optional manifest-pinned repair plan once per observer generation.

    No pane input or survey dismissal, even if a row is missing or contested.
    Entries not proved here keep their ordinary no-replay protection.
    """
    plan = guard.guard_config.get('agy_receipt_repair')
    if plan is None or getattr(guard, '_agy_receipt_cycle_done', False):
        return False
    if (not isinstance(plan, dict) or not 1 <= len(plan) <= 8
            or not all(isinstance(k, str) and re.fullmatch('[a-f0-9]{64}', k) for k in plan)):
        guard._agy_receipt_cycle_done = True
        report['hold'] = 'invalid_receipt_plan'
        return True
    attempts = ledger['attempts']
    targets = [k for k in plan if k in attempts and attempts[k]['phase'] != 'native_received']
    missing = len(set(plan) - set(attempts))
    confirmed = []
    for key in targets:
        a = attempts[key]
        result = dict(session=a['binding'].get('session'), pane=a['binding'].get('pane_id'))
        report['panels'].append(result)
        try:
            require(sum(t['native']['sid'] == a['native']['sid'] and t['phase'] in
                        ('intent', 'submitted', 'write_unknown') for t in attempts.values()) == 1,
                    'repair_ambiguous_attempt')
            rows = [r for r in snapshot.get('panel_inventory', []) if isinstance(r, dict) and r.get('key') == a['key']]
            require(len(rows) == 1, 'repair_ambiguous_panel')
            _historical_receipt(guard, rows[0], wire, a, plan[key])
            confirmed.append((a, result))
        except Hold as exc:
            result['status'] = str(exc)
        except Exception as exc:
            result['status'] = 'repair_hold_' + type(exc).__name__
    if confirmed:
        for item, _ in confirmed:
            item.update(phase='native_received', received_at=time.time(), sender_proven=False)
        save()
        for _, result in confirmed:
            result['status'] = 'native_received'
    guard._agy_receipt_cycle_done = True
    report['repair_only'] = dict(confirmed=len(confirmed), missing=missing,
                                 already=len(plan) - missing - len(targets),
                                 held=missing + len(targets) - len(confirmed), new_inputs=0)
    return True


def step(guard, snapshot, state, wire):
    path = state / LEDGER
    marker = state / (LEDGER + '.initialized')
    report = snapshot['agy_524'] = dict(panels=[], input_operations=0, native_receipts=0)
    try:
        initialized = marker.exists() or marker.is_symlink()
        if initialized:
            require(path.exists() and not marker.is_symlink() and marker.is_file()
                    and marker.stat().st_size <= 128 and marker.read_bytes() == b'ccc-agy-524-v1\n',
                    'missing_or_invalid_ledger')
        ledger = load(path)
        has_entries = bool(ledger['attempts'] or ledger.get('surveys'))
        if initialized or getattr(guard, 'agy_ledger_required', False):
            require(has_entries, 'missing_attempts')
        if has_entries:
            guard.agy_ledger_required = True
    except Exception:
        report['hold'] = 'ledger_unavailable'
        return
    def mark_initialized():
        # A missing ledger after first use must not look like a new installation.
        if not marker.exists():
            with marker.open('xb') as stream:
                stream.write(b'ccc-agy-524-v1\n')
                stream.flush()
                os.fsync(stream.fileno())
        fd = os.open(state, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def save():
        wire.atomic(path, ledger)
        guard.agy_ledger_required = True
        mark_initialized()

    if has_entries and not marker.exists():
        try:
            mark_initialized()
        except OSError:
            report['hold'] = 'ledger_unavailable'
            return
    try:
        _load_unlinked(guard, state)
    except Exception:
        report['image_store'] = dict(status='read_hold', saved=0)
    if not _receipt_cycle(guard, snapshot, ledger, wire, save, report):
        _normal_cycle(guard, snapshot, wire, ledger, save, report)
    if 'image_store' not in report:
        try:
            report['image_store'] = _save_witnesses(guard, state, wire)
        except Exception:
            report['image_store'] = dict(status='write_hold', saved=0)
    for panel_result in report['panels']:
        if panel_result.get('image_continuity') in ('attested', 'verified_unlinked'):
            saved = (report['image_store']['status'] == 'ok' and report['image_store']['saved'] > 0
                     and 'witness_identity' in panel_result)
            panel_result['witness_saved'] = saved
            if not saved:
                panel_result['attention_required'] = True
    _coverage_attention(report)
    store = report['image_store']
    if store.get('pending') or store['status'] != 'ok':
        report['attention_required'] = max(1, report['attention_required'])
    rows = ledger['attempts'].values()
    report['survey_input_operations'] = sum(a['input_operations'] for a in ledger.get('surveys', {}).values())
    report['input_operations'] = sum(a['input_operations'] for a in rows) + report['survey_input_operations']
    report['native_receipts'] = sum(a['phase'] == 'native_received' for a in rows)
    report['native_observations_without_ack'] = sum(a['phase'] == 'native_observed' for a in rows)
    snapshot['input_operations'] = snapshot.get('input_operations', 0) + report['input_operations']


def _coverage_attention(report):
    """Expose admission gaps even when a panel never reaches the relay check."""
    missing = 0
    for panel in report['panels']:
        status = panel['status']
        if status == 'no_verified_foreground' or status.startswith('agy_image_'):
            missing += 1
            panel['attention_required'] = True
        if (status.startswith(('relay_', 'invalid_relay_')) and status != 'relay_already_recorded'):
            panel['attention_required'] = True
        if panel.get('image_continuity') == 'not_attested':
            # The current path may still work, but a binary replacement is unprotected.
            panel['attention_required'] = True
    report['unverified_foregrounds'] = missing
    report['attention_required'] = sum(bool(p.get('attention_required')) for p in report['panels'])


def _normal_cycle(guard, snapshot, wire, ledger, save, report):
    this_cycle = set()
    for row in snapshot.get('panel_inventory', []):
        if not isinstance(row, dict):
            continue
        terminal = row.get('native_terminal_observation')
        processes = terminal.get('processes') if isinstance(terminal, dict) else None
        result = {'session': row.get('session'), 'pane': row.get('pane_id')}
        agy_binary = guard.guard_config.get('agy_binary')
        has_agy = (isinstance(processes, list) and bool(agy_binary)
                   and any(isinstance(p, dict) and is_agy_executable_path(p.get('executable'), agy_binary) for p in processes))
        missing = (not has_agy and row.get('reported_agent') in (None, 'agy')
                   and isinstance(terminal, dict) and terminal.get('phase') == 'unknown'
                   and terminal.get('reason') == 'native executable path unavailable'
                   and row.get('key') in getattr(guard, '_agy_images', {}))
        if not (has_agy or missing):
            if row.get('reported_agent') == 'agy':
                if (isinstance(terminal, dict) and terminal.get('phase') == 'unknown'
                        and terminal.get('reason') == 'native executable path unavailable'):
                    result['image_continuity'] = 'no_cached_witness'
                report['panels'].append(dict(result, status='no_verified_foreground'))
            continue
        report['panels'].append(result)
        try:
            observer = guard
            if missing:
                observer, row = _recover_image(guard, row, wire)
                _witness_fields(result, row['key'], observer.record, 'verified_unlinked')
            elif getattr(guard, 'native', None) is not None:
                # A missing witness may only disable future unlinked recovery.
                try:
                    _remember_image(guard, row, wire)
                    _witness_fields(result, row['key'], guard._agy_images[row['key']], 'attested')
                except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError,
                        RuntimeError, subprocess.SubprocessError):
                    result['image_continuity'] = 'not_attested'
            result['status'] = panel(observer, row, wire, ledger, save, this_cycle)
        except Hold as exc:
            result['status'] = str(exc)
        except Exception as exc:
            result['status'] = 'evidence_unavailable_' + type(exc).__name__
    _step_cmux_agy(guard, report, wire, ledger, save, this_cycle)


def _cmux_policy_ok(guard, ccc_config, ws_id, sf_id, wire):
    if not (guard.guard_config.get('armed') is True and guard.guard_config.get('agy_524') is True
            and ccc_config.get('mode') == 'armed' and ccc_config.get('global_paused') is False
            and ccc_config.get('agy_enabled', True) is True):
        return False
    if sf_id == wire.PROTECTED_SURFACE:
        return False
    # Never touch Herdr-hosted surfaces from the pure-cmux path.
    if sf_id in ccc_config.get('discovery_excluded_surface_ids', []):
        return False
    if ws_id in ccc_config.get('agy_excluded_workspace_ids', []):
        return False
    for rule in ccc_config.get('workspace_rules', []):
        if rule.get('workspace_id') == ws_id:
            if rule.get('paused', False) is not False or rule.get('enabled', True) is not True:
                return False
            if sf_id in rule.get('excluded_surface_ids', []):
                return False
    return True


def _cmux_run(cmux_bin, args, timeout=6):
    return subprocess.run(
        [str(cmux_bin), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _cmux_discover_agy_surfaces(cmux_bin, agy_binary, ccc_config, wire, *, images=None):
    res = _cmux_run(cmux_bin, ['--json', '--id-format', 'both', 'top', '--all', '--processes'], timeout=8)
    if res.returncode != 0:
        return []
    top = json.loads(res.stdout)
    excluded = set(ccc_config.get('discovery_excluded_surface_ids', []))
    out = []
    surfaces, leaders = [], []
    for win in top.get('windows') or []:
        for ws in win.get('workspaces') or []:
            ws_id = ws.get('id')
            if not ws_id:
                continue
            for pane in ws.get('panes') or []:
                for sf in pane.get('surfaces') or []:
                    sf_id = sf.get('id')
                    surfaces.append(sf_id)
                    if not sf_id or sf_id in excluded or sf_id == wire.PROTECTED_SURFACE:
                        continue
                    fg = sf.get('foreground_pgids') or []
                    if len(fg) != 1 or not isinstance(fg[0], int):
                        continue
                    fg_pid = fg[0]
                    if type(fg_pid) is not int or fg_pid <= 1:
                        continue
                    leaders.append(fg_pid)
                    matches = [p for p in (sf.get('processes') or []) if p.get('pid') == fg_pid]
                    if len(matches) != 1 or matches[0].get('pgid') != fg_pid:
                        continue
                    path = matches[0].get('path')
                    witness = (images or {}).get((ws_id, sf_id))
                    if (is_agy_executable_path(path, agy_binary) or
                            (path in (None, '') and witness and witness['leader']['pid'] == fg_pid)):
                        out.append({'workspace_id': ws_id, 'surface_id': sf_id, 'pid': fg_pid})
    return [i for i in out if surfaces.count(i['surface_id']) == 1 and leaders.count(i['pid']) == 1]


def _cmux_image_pty(guard, wire, item, real):
    """Require a unique foreground process on this original controlling PTY."""
    import ctypes
    pid = item['pid']
    require(real['pid'] == real['pgid'] == pid and real['birth'] == guard.scope.birth(pid)
            and pid != wire.PROTECTED_PID and item['surface_id'] != wire.PROTECTED_SURFACE,
            'agy_image_generation')
    env = real['environment']
    require(env.get('CMUX_WORKSPACE_ID') == item['workspace_id']
            and env.get('CMUX_SURFACE_ID') == item['surface_id']
            and env.get('HERDR_ENV') != '1' and not env.get('HERDR_PANE_ID')
            and not env.get('HERDR_SOCKET_PATH'), 'agy_image_placement')
    tty = wire.native_terminal_name(guard, real)
    require(re.fullmatch('ttys[0-9]+', tty), 'agy_image_pty')
    path = '/dev/' + tty
    st = os.stat(path, follow_symlinks=False)
    require(stat.S_ISCHR(st.st_mode) and wire._pty_node(guard.native, pid, 0)
            == (path, 3, True, st.st_rdev), 'agy_image_pty')
    # PROC_PGRP_ONLY. Do not authorize another PTY reader, even a child.
    pids = (ctypes.c_int * 64)()
    count = guard.native._proc_listpids(2, pid, pids, ctypes.sizeof(pids))
    require(count == ctypes.sizeof(ctypes.c_int) and pids[0] == pid, 'agy_image_group')
    return (tty, st.st_dev, st.st_ino, st.st_rdev, os.getsid(pid))


def _cmux_remember_image(guard, wire, item, real, leader):
    cache = getattr(guard, '_cmux_agy_images', {})
    key = (item['workspace_id'], item['surface_id'])
    if cache.get(key, {}).get('leader') == leader and cache[key]['policy'] == _image_policy(guard):
        return
    pid = item['pid']
    image, path = _image_kernel(pid, deleted=False)
    require(real['executable'] == path == leader['executable'], 'agy_image_changed')
    _image_signature(guard, Path(path), image)
    pty = _cmux_image_pty(guard, wire, item, real)
    store = _image_store(pid, real['argv'])
    require(_image_kernel(pid, deleted=False) == (image, path) and guard.process(pid) == real
            and _cmux_image_pty(guard, wire, item, real) == pty, 'agy_image_changed')
    if len(cache) >= 128 and key not in cache:
        cache.pop(next(iter(cache)))
    cache[key] = dict(leader=dict(leader), image=image, pty=pty, store=store,
                      policy=_image_policy(guard), args=digest(json.dumps(real['argv']).encode()))
    guard._cmux_agy_images = cache


def _cmux_image_check(observer, wire, item, real, identity=None):
    record = observer.record
    require(_cmux_image_pty(observer, wire, item, real) == record['pty'], 'agy_image_placement')
    native_store, _ = _image_store(item['pid'], real['argv'], record['store'])
    if identity is not None:
        pins = {name: [native_store[name]['device'], native_store[name]['inode']]
                for name in ('log', 'transcript')}
        require(dict(native_store, **pins) == identity, 'agy_image_store')
    require(observer.process(item['pid']) == real, 'agy_image_changed')


def _cmux_prompt_echoes(text):
    """Derive exact whole-frame echoes from a verified empty cmux composer."""
    # read-screen uses universal newlines. Preserve the complete original
    # frame, including blank lines, status tray and trailing spaces.
    body = text.rstrip('\n')
    lines = body.split('\n')
    hint = '? for shortcuts'
    require(len(lines) >= 4 and lines[-1].startswith(hint), 'draft_or_unknown')
    lower = len(lines) - 2
    rule = lines[lower].rstrip(' ')
    if _valid_status_tray_plain(lines[lower - 1].rstrip(' ')):
        lower -= 1
        while lower >= 2 and _valid_status_tray_plain(lines[lower].rstrip(' ')):
            lower -= 1
    require(lower >= 2 and RULE.fullmatch(rule)
            and lines[lower].rstrip(' ') == lines[lower - 2].rstrip(' ') == rule
            and lines[lower - 1] == '>', 'draft_or_unknown')
    lines[lower - 1] = '> ' + PROMPT
    full = '\n'.join(lines) + text[len(body):]
    lines[-1] = ' ' * len(hint) + lines[-1][len(hint):]
    return full, '\n'.join(lines) + text[len(body):]


def _cmux_panel(guard, cmux_bin, item, ccc_config, wire, ledger, save, this_cycle, result=None):
    if result is None:
        result = {}
    import ccc_codex_queue as queue
    ws_id, sf_id, pid = item['workspace_id'], item['surface_id'], item['pid']
    require(pid != wire.PROTECTED_PID and sf_id != wire.PROTECTED_SURFACE, 'protected_or_ambiguous')
    key = f'cmux:{ws_id}#{sf_id}'
    binding = {'key': key, 'host': 'cmux', 'cmux_workspace_id': ws_id, 'cmux_surface_id': sf_id}
    extra = _extra_502_eof_prefixes(guard.guard_config)

    agy_binary = guard.guard_config['agy_binary']
    images = getattr(guard, '_cmux_agy_images', {})
    record = images.get((ws_id, sf_id))
    unlinked = False
    try:
        real = guard.process(pid)
    except ValueError as exc:
        if (str(exc) != 'native executable path unavailable' or record is None
                or record['leader']['pid'] != pid):
            raise
        guard = _ImageObserver(guard, record)
        real = guard.process(pid)  # Requires actual ENOENT and the original kernel image.
        unlinked = True
    exe = Path(real['executable'])
    require(is_agy_executable_path(str(exe), agy_binary)
            and _valid_agy_argv0(real['argv'][0], exe, agy_binary), 'other_executable')
    leader = {'pid': pid, 'birth': real['birth'], 'executable': str(exe), 'agent_kind': None}

    def check_surface(config):
        found = _cmux_discover_agy_surfaces(cmux_bin, agy_binary, config, wire, images=images)
        require([v for v in found if v['surface_id'] == sf_id] == [item], 'placement_changed')

    if unlinked:
        require(record['leader'] == leader, 'agy_image_generation')
        check_surface(ccc_config)
        _cmux_image_check(guard, wire, item, real)
        _witness_fields(result, (ws_id, sf_id), record, 'verified_unlinked')
    else:
        require(exe.resolve(strict=True) == exe, 'other_executable')
        _verify_agy_binary(exe, guard.guard_config)
        if getattr(guard, 'native', None) is not None:
            try:
                _cmux_remember_image(guard, wire, item, real, leader)
                _witness_fields(result, (ws_id, sf_id), guard._cmux_agy_images[(ws_id, sf_id)], 'attested')
            except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError,
                    RuntimeError, subprocess.SubprocessError):
                result['image_continuity'] = 'not_attested'

    attempts = ledger['attempts']

    def read_text():
        r = _cmux_run(cmux_bin, ['read-screen', '--workspace', ws_id, '--surface', sf_id, '--lines', '32'], timeout=5)
        require(r.returncode == 0, 'cmux_read_failed')
        return r.stdout

    pending = _open_attempts(attempts)
    if pending:
        def observe_pending():
            observed = native(real, queue.process_writable_files(pid, identities=True),
                              min_offset=_log_floor(pending, key), pending=pending,
                              extra_502_eof_prefixes=extra)
            require(real == guard.process(pid), 'generation_changed')
            if unlinked:
                check_surface(ccc_config)
                _cmux_image_check(guard, wire, item, real, observed[0])
            return observed
        observed = observe_pending()
        current = [a for a in pending if a['native']['sid'] == observed[0]['sid']]
        if current:
            return _resolve_pending(guard, wire, current, observed, leader, binding, save, this_cycle,
                                    lambda: screen_plain(read_text(), extra), observe_pending)

    text1 = read_text()
    survey_mode = False
    try:
        card = screen_plain(text1, extra)
    except Hold as exc:
        if str(exc) == 'draft_or_unknown':
            card = screen_survey_plain(text1, extra)
            if card is not None:
                survey_mode = True
            else:
                raise
        else:
            raise

    require(_cmux_policy_ok(guard, ccc_config, ws_id, sf_id, wire), 'disabled_or_paused')
    identity, position, log, transcript = native(
        real, queue.process_writable_files(pid, identities=True), extra_502_eof_prefixes=extra)
    require(real == guard.process(pid), 'generation_changed')
    if unlinked:
        _cmux_image_check(guard, wire, item, real, identity)
    event = _verified_event(log, identity, card, transcript, extra, leader)
    require(position['step'] + 1 == event['index'], 'old_error_or_native_progress')
    text2 = read_text()
    require(text2 == text1, 'screen_changed')
    ev = dict(event, native=identity, position=position)
    ev_key = event_key(ev)

    def verify_cmux_binding(expected=text1):
        # A durable reservation may outlive a pause, foreground switch or redraw.
        def current_policy():
            current = json.loads(Path(guard.guard_config['ccc_config']).read_bytes())
            require(_cmux_policy_ok(guard, current, ws_id, sf_id, wire), 'disabled_or_paused')
            require(current.get('cmux_path') == ccc_config.get('cmux_path'), 'placement_changed')
            return current

        current_config = current_policy()
        require(real == guard.process(pid), 'generation_changed')
        if not unlinked:
            _verify_agy_binary(exe, guard.guard_config)
        require(_extra_502_eof_prefixes(guard.guard_config) == extra, 'changed_before_write')
        current, pos, active_log, history = native(
            real, queue.process_writable_files(pid, identities=True), extra_502_eof_prefixes=extra)
        require(current == identity and pos == position, 'old_error_or_native_progress')
        require(_verified_event(active_log, current, card, history, extra, leader) == event,
                'old_error_or_native_progress')
        _admit_retry(attempts, ev, history, active_log, guard.guard_config)
        check_surface(current_config)
        if unlinked:
            _cmux_image_check(guard, wire, item, real, current)
        require(read_text() == expected, 'screen_changed')
        require(real == guard.process(pid), 'generation_changed')
        current_policy()

    survey = ledger.get('surveys', {}).get(ev_key)
    if survey is not None:
        require(survey['event'] == ev and survey['target'] == digest(json.dumps(binding, sort_keys=True).encode())
                and survey['params']['pane_id'] == sf_id, 'different_original')
        if not survey_mode:
            require(ev_key not in this_cycle, 'survey_wait_next_cycle')

    if survey_mode:
        surveys = ledger.setdefault('surveys', {})
        if ev_key in surveys:
            return 'survey_already_sent'
        require(ev_key not in attempts, 'already_recorded')
        require(ev_key not in this_cycle and identity['sid'] not in this_cycle, 'session_pending')
        require(not any(a['native']['sid'] == identity['sid'] and a['phase'] in (
            'intent', 'submitted', 'write_unknown') for a in attempts.values()), 'session_pending')
        require(len(attempts) < 2048 and len(surveys) < 2048, 'ledger_full')
        _admit_retry(attempts, ev, transcript, log, guard.guard_config)
        target_hash = digest(json.dumps(binding, sort_keys=True).encode())
        entry = {
            'phase': 'intent', 'intent_id': uuid.uuid4().hex, 'event': ev,
            'frame': digest(text1.encode()), 'target': target_hash,
            'params': {'pane_id': sf_id, 'text': '0', 'keys': []},
            'input_operations': 0, 'wire_requests': 0,
        }
        surveys[ev_key] = entry
        this_cycle.update((ev_key, identity['sid']))
        save()
        verify_cmux_binding()
        entry.update(phase='write_unknown', input_operations=1, wire_requests=1, write_started_at=time.time())
        save()
        verify_cmux_binding()
        r = _cmux_run(cmux_bin, ['send', '--workspace', ws_id, '--surface', sf_id, '0'], timeout=5)
        if r.returncode == 0:
            entry['phase'] = 'submitted'
            save()
            return 'survey_submitted'
        save()
        return 'write_unknown'

    if ev_key in attempts:
        require(wire.retryable_zero_input(attempts[ev_key]), 'already_recorded')
    _admit_retry(attempts, ev, transcript, log, guard.guard_config)
    require(not any(a['native']['sid'] == identity['sid'] and a['phase'] in (
        'intent', 'submitted', 'write_unknown') for a in attempts.values()), 'session_pending')
    require(identity['sid'] not in this_cycle, 'session_pending')
    require(len(attempts) < 2048, 'ledger_full')
    echoes = _cmux_prompt_echoes(text1)
    this_cycle.add(identity['sid'])
    a = dict(ev, key=key, binding=binding, processes=[leader], message=PROMPT, refusals=[],
             phase='intent', intent_id=uuid.uuid4().hex, attempted_at=time.time(),
             input_operations=0, wire_requests=0, input_cas_available=False)
    attempts[ev_key] = a
    save()
    verify_cmux_binding()
    a.update(input_operations=1, wire_requests=1, phase='write_unknown', write_started_at=time.time())
    save()
    verify_cmux_binding()
    r1 = _cmux_run(cmux_bin, ['send', '--workspace', ws_id, '--surface', sf_id, PROMPT], timeout=5)
    if r1.returncode != 0:
        a['host_response'] = {'error': r1.stderr[:120]}
        save()
        return 'write_unknown'
    # A successful send only confirms text delivery to the host. Permit a
    # bounded redraw delay on the unchanged empty frame, never on a new draft.
    # A failed proof leaves the durable UNKNOWN intact, including on restart.
    echo = read_text()
    for delay in (0.05, 0.10):
        if echo != text1:
            break
        time.sleep(delay)
        echo = read_text()
    require(echo in echoes, 'prompt_echo_unconfirmed')
    verify_cmux_binding(echo)
    r2 = _cmux_run(cmux_bin, ['send-key', '--workspace', ws_id, '--surface', sf_id, 'enter'], timeout=5)
    a['response_at'] = time.time()
    a['host_response'] = {'type': 'cmux_ok'} if r2.returncode == 0 else {'error': r2.stderr[:120]}
    a['phase'] = 'submitted' if r2.returncode == 0 else 'write_unknown'
    save()
    return a['phase']


def _step_cmux_agy(guard, report, wire, ledger, save, this_cycle):
    cmux_bin = (guard.guard_config.get('observer') or {}).get('cmux_binary')
    agy_binary = guard.guard_config.get('agy_binary')
    ccc_cfg_path = guard.guard_config.get('ccc_config')
    if not (cmux_bin and agy_binary and ccc_cfg_path and Path(cmux_bin).is_file() and Path(ccc_cfg_path).is_file()):
        return
    try:
        ccc_config = json.loads(Path(ccc_cfg_path).read_bytes())
        items = _cmux_discover_agy_surfaces(cmux_bin, agy_binary, ccc_config, wire,
                                             images=getattr(guard, '_cmux_agy_images', {}))
    except Exception:
        return
    for item in items:
        result = {'session': 'cmux', 'pane': f"{item['workspace_id']}#{item['surface_id']}"}
        report['panels'].append(result)
        try:
            result['status'] = _cmux_panel(guard, cmux_bin, item, ccc_config, wire, ledger, save, this_cycle, result)
        except Hold as exc:
            result['status'] = str(exc)
        except Exception as exc:
            result['status'] = 'evidence_unavailable_' + type(exc).__name__
