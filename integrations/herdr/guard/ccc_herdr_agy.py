"""Two AGY 524 errors only, in authenticated Herdr panes. Never select by title."""
from __future__ import annotations

import hashlib
import itertools
import json
import math
import os
from pathlib import Path
import re
import stat
import time
import uuid

PROMPT = '任务请继续'
LEDGER = 'herdr-agy-input-ledger.json'
LOG_TAIL_LIMIT = 4 * 1024 * 1024
LOG_MAX_TAIL_LIMIT = 32 * 1024 * 1024
LOG_APPEND_DELTA_LIMIT = 256 * 1024
CONSECUTIVE_BACKOFF = (15, 30, 60, 120, 300)
PREFIX = 'agent executor error: '
SUFFIX = ': Error 524, Message: , Status: 524 Origin Time-out, Details: []'
ALLOWED = {PREFIX + stage + SUFFIX: name for name, stage in (
    ('summary', 'pre-invocation hook: context summarization'),
    ('generation', 'generating and executing'))}
ALLOWED_KINDS = frozenset(ALLOWED.values()) | {'generation_502_eof'}
EOF_502_PREFIX = PREFIX + 'generating and executing: Error 502, Message: '
EOF_502_TAIL = re.compile(
    r'EOF occurred in violation of protocol \(_ssl\.c:[0-9]+\), Status: UNAVAILABLE, Details: \[\]'
)


def _extra_502_eof_prefixes(guard_config):
    raw = (guard_config or {}).get('agy_502_eof_prefixes')
    if not raw:
        return ()
    require(isinstance(raw, (list, tuple)), 'invalid_agy_502_eof_prefixes')
    out = []
    for item in raw:
        require(isinstance(item, str) and item and '\n' not in item
                and '\r' not in item and ',' not in item, 'invalid_agy_502_eof_prefixes')
        out.append(item)
    return tuple(out)


def match_allowed(text, extra_502_eof_prefixes=()):
    if text in ALLOWED:
        return ALLOWED[text]
    if extra_502_eof_prefixes and text.startswith(EOF_502_PREFIX):
        rest = text[len(EOF_502_PREFIX):]
        for prefix in extra_502_eof_prefixes:
            if prefix and rest.startswith(prefix) and EOF_502_TAIL.fullmatch(rest[len(prefix):]):
                return 'generation_502_eof'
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
SURVEY_LINE1_RAW = " \x1b[0m\x1b[1mHow's the CLI experience so far? Help us improve:\x1b[0m"
SURVEY_LINE2_RAW = ' \x1b[0m\x1b[38;5;12m[1] Good  [2] Fine  [3] Bad  [0] Skip\x1b[0m'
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


def _match_wrapped_card(raw_seg, clean_seg, extra_502_eof_prefixes=()):
    """Match an allowlisted error card across hard column wraps ('') and Ink word wraps (' ')."""
    joined = ''.join(clean_seg)[2:]
    kind = match_allowed(joined, extra_502_eof_prefixes)
    if kind is not None:
        return kind
    if len(clean_seg) > 1:
        kind = match_allowed(''.join(SGR.sub('', x) for x in raw_seg)[2:], extra_502_eof_prefixes)
        if kind is not None:
            return kind
        if len(clean_seg) <= 7:
            for seps in itertools.product(('', ' '), repeat=len(clean_seg) - 1):
                if not any(seps):
                    continue
                parts = [clean_seg[0]]
                for sep, chunk in zip(seps, clean_seg[1:]):
                    parts.append(sep)
                    parts.append(chunk)
                kind = match_allowed(''.join(parts)[2:], extra_502_eof_prefixes)
                if kind is not None:
                    return kind
    return None


def _parse_error_card_above(raw, lines, end_idx, extra_502_eof_prefixes=()):
    i = end_idx
    if i >= 0 and ARTIFACT_BANNER_RAW.fullmatch(raw[i]):
        i -= 1
    while i >= 0 and not lines[i]:
        i -= 1
    m = ID.fullmatch(lines[i]) if i >= 1 else None
    require(m and raw[i].startswith('\x1b[0m\x1b[38;5;8mError ID: '), 'no_latest_error_id')
    for j in range(i - 1, max(-1, i - 9), -1):
        require(raw[j].startswith('\x1b[0m\x1b[38;5;1m'), 'untrusted_error_card')
        if lines[j].startswith('⚠ '):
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


def tail(path, held=None, limit=512 * 1024, *, allow_append=False):
    before = path.lstat()
    require(stat.S_ISREG(before.st_mode) and before.st_uid == os.geteuid()
            and not before.st_mode & 0o022 and path.resolve(strict=True) == path,
            'unsafe_evidence_path')
    if held is not None:
        require(held == dict(device=before.st_dev, inode=before.st_ino), 'writer_replaced')
    with path.open('rb') as f:
        require(os.path.samestat(os.fstat(f.fileno()), before), 'descriptor_changed')
        offset = max(0, before.st_size - limit)
        f.seek(offset)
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
    if offset:
        require(b'\n' in data, 'unstable_tail')
        pos = data.index(b'\n') + 1
        offset += pos
        data = data[pos:]
    return (before.st_dev, before.st_ino), offset, data


def log_events(data, offset=0, extra_502_eof_prefixes=()):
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
                             r') [(]items=1, media=0[)]', msg)
            expected_source = {'Forwarding': 'conversation_manager.go', 'Sending': 'server.go'}
            if m and level == 'I' and where == expected_source[m[1]]:
                yield offset, 'prefix', (m[1], m[2]), None
            else:
                yield offset, 'veto', None, None
        elif msg.startswith('agent executor error'):
            kind = match_allowed(msg, extra_502_eof_prefixes) if (level == 'E' and where == 'errorreport.go') else None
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


def provenance(log, sid, card, transcript=None, extra_502_eof_prefixes=()):
    kind, trajectory, index = card
    _, offset, data = log
    events = list(log_events(data, offset, extra_502_eof_prefixes))
    latest = len(events) - 1
    require(latest > 0 and events[latest][1:3] == ('error', kind), 'no_current_native_524')
    submit = latest - 1
    while submit >= 0 and events[submit][1] == 'error':
        submit -= 1
    require(submit >= 0 and events[submit][1:3] == ('submit', (sid, trajectory)),
            'no_current_native_524')
    proof = dict(trajectory=trajectory, index=index, kind=kind, log_end=events[-1][0],
                 failure_hash=events[-1][3], submit_hash=events[submit][3])
    if latest > submit + 1:
        try:
            proof['sequence_hash'] = _progress_between_failures(
                log, transcript, events[submit:], index, extra_502_eof_prefixes)
        except Hold:
            raise
        except (TypeError, ValueError, OverflowError, OSError) as exc:
            raise Hold('unproven_524_sequence') from exc
    return proof


def native(process, files, *, min_offset=None, extra_502_eof_prefixes=()):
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
    if off > 0:
        # Telemetry spam can push either the preceding submit, the 524 error
        # itself, or a pending attempt's log_end behind the 4 MiB tail. Expand
        # once up to 32 MiB when needed; native() only runs on active 524/pending panes.
        need_expand = (min_offset is not None and off >= min_offset)
        if not need_expand and min_offset is None:
            tail_events = list(log_events(log_data, off, extra_502_eof_prefixes))
            need_expand = not any(k == 'submit' for _, k, _, _ in tail_events)
        if need_expand:
            exp_pin, off, log_data = tail(log, files[log], limit=LOG_MAX_TAIL_LIMIT, allow_append=True)
            require(exp_pin == log_pin, 'writer_replaced')
    pin, start, data = tail(transcript)
    item = json.loads(data.splitlines()[-1])
    require(type(item.get('step_index')) is int, 'missing_native_step')
    identity = dict(sid=sid, log=list(log_pin), transcript=list(pin), lock=files[lock])
    position = dict(step=item['step_index'], end=start+len(data), last=digest(data.splitlines()[-1]))
    return identity, position, (log_pin, off, log_data), (pin, start, data)


def receipt(attempt, proof, extra_502_eof_prefixes=()):
    """Check the first subsequent typed request and its native trajectory."""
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
    prefix = '<USER_REQUEST>\n' + PROMPT + '\n</USER_REQUEST>'
    matched_first = False
    matched_queued = False
    seen_other_user = False
    for raw in data[pos0:].splitlines():
        item = json.loads(raw)
        if item.get('type') in ('SYSTEM_MESSAGE', 'CHECKPOINT'):
            continue
        text = item.get('content')
        is_explicit = (item.get('type') == 'USER_INPUT' and item.get('source') == 'USER_EXPLICIT'
                       and item.get('status') == 'DONE' and item['step_index'] > attempt['index']
                       and isinstance(text, str))
        if is_explicit and (text == prefix or text.startswith(prefix + '\n<ADDITIONAL_METADATA>\n')):
            if not seen_other_user:
                matched_first = True
            else:
                matched_queued = True
            break
        if is_explicit:
            seen_other_user = True
            continue
        if not seen_other_user:
            return False
    if not (matched_first or matched_queued):
        return False
    _, off, log_bytes = log
    if off >= attempt['log_end']:
        return False
    events = list(log_events(log_bytes, off, extra_502_eof_prefixes))
    if not any(end == attempt['log_end'] and h == attempt['failure_hash']
               for end, _, _, h in events):
        return False
    if matched_queued:
        return any(end > attempt['log_end'] and kind == 'submit'
                   and value == (identity['sid'], attempt['trajectory'])
                   for end, kind, value, _ in events)
    prefixes = []
    for end, kind, value, _ in events:
        if end <= attempt['log_end']:
            continue
        if kind == 'prefix' and value[1] == identity['sid']:
            prefixes.append(value[0])
            if prefixes not in (['Forwarding'], ['Forwarding', 'Sending'], ['Sending']):
                return False
            continue
        return kind == 'submit' and value == (identity['sid'], attempt['trajectory'])
    return False


def superseded(attempt, proof):
    """Return True if a newer explicit human turn + completed model turn superseded this pending attempt."""
    identity, pos, _, transcript = proof
    if identity != attempt['native'] or pos['end'] <= attempt['position']['end']:
        return False
    _, offset, data = transcript
    pos0 = attempt['position']['end'] - offset
    if pos0 <= 0 or data[pos0-1:pos0] != b'\n':
        return False
    prior = data[:pos0].splitlines()
    if not prior or digest(prior[-1]) != attempt['position']['last']:
        return False
    seen_user = False
    for raw in data[pos0:].splitlines():
        item = json.loads(raw)
        if (item.get('type') == 'USER_INPUT' and item.get('source') == 'USER_EXPLICIT'
                and item.get('status') == 'DONE' and item['step_index'] > attempt['index']):
            seen_user = True
        elif (seen_user and item.get('source') == 'MODEL'
                and item.get('type') in ('PLANNER_RESPONSE', 'GENERIC')
                and item.get('status') == 'DONE'):
            return True
    return False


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


def _try_dismiss_survey(guard, endpoint, row, wire):
    """Safely skip AGY's exact 2-line CLI experience survey when blocking an allowlisted error."""
    extra = _extra_502_eof_prefixes(guard.guard_config)
    text = _raw_pane_read(guard, endpoint, row, wire)
    card = screen_survey(text, extra)
    if card is None:
        return False
    policy(guard, endpoint)
    identity, position, log, transcript = observation(guard, endpoint, row, wire)
    event = provenance(log, identity['sid'], card, transcript, extra)
    if position['step'] + 1 != event['index']:
        return False
    if screen_survey(_raw_pane_read(guard, endpoint, row, wire), extra) != card:
        return False
    wire.request(endpoint, row['server'], 'pane.send_input',
                 {'pane_id': row['pane_id'], 'text': '0', 'keys': []}, guard.scope)
    return True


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
    agys = [p for p in processes if p.get('executable') == agy_binary]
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
                    and other.get('executable') != agy_binary, 'ambiguous_foreground_group')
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


def observation(guard, endpoint, row, wire, *, reconciling=False, min_log_offset=None):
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
    require(exe == Path(guard.guard_config['agy_binary']) and exe.resolve(strict=True) == exe
            and real['birth'] == proc['birth'] and str(exe) == proc['executable']
            and (argv0 in ('agy', 'agy.real') or
                 (Path(argv0).is_absolute() and Path(argv0).resolve(strict=True) == exe)),
            'other_executable')
    info = exe.stat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid in (os.geteuid(), 0) and not info.st_mode & 0o022
            and [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns] == guard.guard_config['agy_pin'],
            'binary_changed')
    proof = native(real, queue.process_writable_files(proc['pid'], identities=True),
                   min_offset=min_log_offset,
                   extra_502_eof_prefixes=_extra_502_eof_prefixes(guard.guard_config))
    require(real == guard.process(proc['pid']), 'generation_changed')
    # A stale Herdr display SID can outlive a CLI. Only the unique current
    # presence lock, active log, argv and foreground process may establish identity.
    if not reconciling:
        require(pane.get('agent_status') in ('unknown', 'idle', 'done', None), 'agent_busy')
    return proof


def _candidate_with_transcript(guard, endpoint, row, wire):
    card = card_read(guard, endpoint, row, wire)
    identity, position, log, transcript = observation(guard, endpoint, row, wire)
    event = provenance(log, identity['sid'], card, transcript,
                       _extra_502_eof_prefixes(guard.guard_config))
    require(position['step'] + 1 == event['index'], 'old_error_or_native_progress')
    require(card_read(guard, endpoint, row, wire) == card, 'screen_changed')
    return dict(event, native=identity, position=position), transcript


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


def consecutive_backoff_seconds(attempts, sid, transcript, current_pos):
    """Bounded consecutive-524 backoff per session; only proven MODEL progress resets."""
    prior = [
        a for a in attempts.values()
        if a['native']['sid'] == sid
        and a['phase'] in ('submitted', 'write_unknown', 'native_received', 'native_observed')
    ]
    if not prior:
        return 0, 0.0
    def anchor(a):
        return a.get('write_started_at') if isinstance(a.get('write_started_at'), (int, float)) else a['attempted_at']
    prior.sort(key=lambda a: (anchor(a), a['index']), reverse=True)
    streak = 0
    next_end = current_pos['end']
    pin_list = list(transcript[0])
    for item in prior:
        same_file = item['native']['transcript'] == pin_list
        if not same_file:
            streak = min(len(CONSECUTIVE_BACKOFF), len(prior))
            break
        if has_real_progress(transcript, item['position']['end'], next_end, previous=item['position']):
            break
        streak += 1
        next_end = item['position']['end']
    if streak == 0:
        return 0, 0.0
    delay = CONSECUTIVE_BACKOFF[min(streak - 1, len(CONSECUTIVE_BACKOFF) - 1)]
    return delay, anchor(prior[0])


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


def panel(guard, row, wire, ledger, save):
    ep = wire.endpoint_for(guard.config, row['session'])
    leader = _snapshot_leader(row['native_terminal_observation'], guard.guard_config.get('agy_binary'))
    attempts = ledger['attempts']
    # A crash before the first request can leave an unwritten intent on a
    # retired pane. Resolve it by SID, without transferring any write authority.
    pending = [a for a in attempts.values() if a['phase'] == 'intent' or (
        a['key'] == row['key'] and a['phase'] in ('submitted', 'write_unknown'))]
    if pending:
        pending_floor = min((a['log_end'] for a in pending
                             if a.get('key') == row['key'] and isinstance(a.get('log_end'), int)),
                            default=None)
        observed = observation(guard, ep, row, wire, reconciling=True,
                               min_log_offset=pending_floor)
        # A reused pane cannot acknowledge a different conversation. Its old
        # attempt remains in the ledger and still blocks the original SID.
        pending = [a for a in pending if a['native']['sid'] == observed[0]['sid']]
        retired = [a for a in attempts.values()
                   if a['key'] == row['key'] and a['native']['sid'] != observed[0]['sid']
                   and proven_unwritten(a)]
        for item in retired:
            item['phase'] = 'prewrite_refused'
        if retired:
            save()
    if pending:
        require(len(pending) == 1, 'ambiguous_pending')
        previous = pending[0]
        if proven_unwritten(previous):
            previous['phase'] = 'prewrite_refused'
            save()
            return 'recovered_before_write'
        if (previous['phase'] in ('submitted', 'write_unknown') and previous.get('input_operations') == 1
                and previous['binding'] == dict(row['native_terminal_observation']['binding'], socket=ep['socket'])
                and previous['processes'] == [leader]):
            if receipt(previous, observed, _extra_502_eof_prefixes(guard.guard_config)):
                accepted = previous['phase'] == 'submitted' and wire.single_input_wire_proven(previous)
                # The CLI transcript does not echo the sender's request ID. An identical
                # manual reply after a disconnect is an observation, never delivery proof.
                previous.update(phase='native_received' if accepted else 'native_observed',
                                received_at=time.time(), sender_proven=False)
                save()
                return previous['phase']
            if superseded(previous, observed):
                previous.update(phase='native_observed', received_at=time.time(),
                                sender_proven=False, superseded_by_human=True)
                save()
                return 'native_observed'
        return 'pending_no_replay'
    try:
        ev, transcript = _candidate_with_transcript(guard, ep, row, wire)
    except Hold as exc:
        if str(exc) == 'draft_or_unknown' and _try_dismiss_survey(guard, ep, row, wire):
            return 'survey_dismissed'
        raise
    key = event_key(ev)
    policy(guard, ep)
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
    else:
        delay, last_at = consecutive_backoff_seconds(attempts, ev['native']['sid'], transcript, ev['position'])
        if delay > 0:
            require(time.time() >= last_at + delay, 'consecutive_524_backoff')
    require(not any(a['native']['sid'] == ev['native']['sid'] and a['phase'] in (
        'intent', 'submitted', 'write_unknown') for a in attempts.values()), 'session_pending')
    require(len(attempts) < 2048, 'ledger_full')
    terminal = row['native_terminal_observation']
    a = dict(ev, key=row['key'], binding=dict(terminal['binding'], socket=ep['socket']),
             processes=[leader], message=PROMPT, refusals=history,
             phase='intent', intent_id=uuid.uuid4().hex, attempted_at=time.time(),
             input_operations=0, wire_requests=0, input_cas_available=False)
    attempts[key] = a
    save()

    def revalidate():
        require(candidate(guard, ep, row, wire) == ev, 'changed_before_write')
        policy(guard, ep)

    def before():
        revalidate()
        a.update(input_operations=1, wire_requests=1, phase='write_unknown', write_started_at=time.time())
        save()

    try:
        response = wire.submit_with_fallback(ep, row['server'], row['pane_id'], PROMPT,
                                              guard.scope, a, save, before, revalidate)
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
        if initialized or getattr(guard, 'agy_ledger_required', False):
            require(bool(ledger['attempts']), 'missing_attempts')
        if ledger['attempts']:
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

    if ledger['attempts'] and not marker.exists():
        try:
            mark_initialized()
        except OSError:
            report['hold'] = 'ledger_unavailable'
            return
    for row in snapshot.get('panel_inventory', []):
        if not isinstance(row, dict):
            continue
        terminal = row.get('native_terminal_observation')
        processes = terminal.get('processes') if isinstance(terminal, dict) else None
        result = {'session': row.get('session'), 'pane': row.get('pane_id')}
        agy_binary = guard.guard_config.get('agy_binary')
        has_agy = (isinstance(processes, list) and bool(agy_binary)
                   and any(isinstance(p, dict) and p.get('executable') == agy_binary for p in processes))
        if not has_agy:
            if row.get('reported_agent') == 'agy':
                report['panels'].append(dict(result, status='no_verified_foreground'))
            continue
        report['panels'].append(result)
        try:
            result['status'] = panel(guard, row, wire, ledger, save)
        except Hold as exc:
            result['status'] = str(exc)
        except Exception as exc:
            result['status'] = 'evidence_unavailable_' + type(exc).__name__
    rows = ledger['attempts'].values()
    report['input_operations'] = sum(a['input_operations'] for a in rows)
    report['native_receipts'] = sum(a['phase'] == 'native_received' for a in rows)
    report['native_observations_without_ack'] = sum(a['phase'] == 'native_observed' for a in rows)
    snapshot['input_operations'] = snapshot.get('input_operations', 0) + report['input_operations']
