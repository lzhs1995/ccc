"""Two AGY 524 errors only, in authenticated Herdr panes. Never select by title."""
from __future__ import annotations

import hashlib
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
LOG_APPEND_DELTA_LIMIT = 256 * 1024
CONSECUTIVE_BACKOFF = (15, 30, 60, 120, 300)
PREFIX = 'agent executor error: '
SUFFIX = ': Error 524, Message: , Status: 524 Origin Time-out, Details: []'
ALLOWED = {PREFIX + stage + SUFFIX: name for name, stage in (
    ('summary', 'pre-invocation hook: context summarization'),
    ('generation', 'generating and executing'))}
SGR = re.compile(r'\x1b\[[0-9;]*m')
UUID = r'[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}'
HEADER = re.compile(r'([IEWF])\d{4} \d\d:\d\d:\d\d\.\d{6}\s+\d+ ([a-z_]+\.go):\d+\] (.*)')
ID = re.compile(r'Error ID: (' + UUID + r')-([1-9][0-9]{0,9})')
RULE = re.compile(r'─{12,}')
FOOTER = re.compile(r'\? for shortcuts +(?:Gemini|Claude|GPT)[ -][\w .+()/\-]+ · [\w -]+(?: · 周配额 [^\r\n]+)?')


class Hold(ValueError):
    pass


def require(value, reason):
    if not value:
        raise Hold(reason)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def screen(text):
    """Only the last complete red card immediately before an empty idle editor."""
    raw = text.replace('\r\n', '\n').rstrip('\n').split('\n')
    lines = [SGR.sub('', line).rstrip(' ') for line in raw]
    require(len(lines) >= 6 and FOOTER.fullmatch(lines[-1]), 'busy_or_dialog')
    require(RULE.fullmatch(lines[-2]) and lines[-4] == lines[-2]
            and raw[-3] == '\x1b[0m\x1b[38;5;12m>\x1b[0m', 'draft_or_unknown')
    i = len(lines) - 5
    while i >= 0 and not lines[i]:
        i -= 1
    m = ID.fullmatch(lines[i]) if i >= 1 else None
    require(m and raw[i].startswith('\x1b[0m\x1b[38;5;8mError ID: '), 'no_latest_error_id')
    for j in range(i - 1, max(-1, i - 9), -1):
        require(raw[j].startswith('\x1b[0m\x1b[38;5;1m'), 'untrusted_error_card')
        if lines[j].startswith('⚠ '):
            joined = ''.join(lines[j:i])[2:]
            for literal, kind in ALLOWED.items():
                if joined == literal or (len(lines[j:i]) > 1 and
                        ''.join(SGR.sub('', x) for x in raw[j:i])[2:] == literal):
                    return kind, m[1], int(m[2])
            break
    raise Hold('outside_524_allowlist')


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
                require(not any(log_events(extra, cursor)), 'unstable_tail')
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


def log_events(data, offset=0):
    for line in data.splitlines(keepends=True):
        offset += len(line)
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
            yield offset, 'veto', None, None
        elif msg.startswith('agent executor error'):
            if level == 'E' and where == 'errorreport.go' and msg in ALLOWED:
                yield offset, 'error', ALLOWED[msg], digest(line)
            else:
                yield offset, 'veto', None, None
        elif where == 'errorreport.go' and level in ('E', 'F'):
            # A second line duplicates the same failure without the executor prefix.
            if PREFIX + msg not in ALLOWED:
                yield offset, 'veto', None, None


def provenance(log, sid, card):
    kind, trajectory, index = card
    _, offset, data = log
    events = list(log_events(data, offset))
    require(len(events) >= 2 and events[-2][1:3] == ('submit', (sid, trajectory))
            and events[-1][1:3] == ('error', kind), 'no_current_native_524')
    return dict(trajectory=trajectory, index=index, kind=kind, log_end=events[-1][0],
                failure_hash=events[-1][3], submit_hash=events[-2][3])


def native(process, files):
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
    pin, start, data = tail(transcript)
    item = json.loads(data.splitlines()[-1])
    require(type(item.get('step_index')) is int, 'missing_native_step')
    identity = dict(sid=sid, log=list(log_pin), transcript=list(pin), lock=files[lock])
    position = dict(step=item['step_index'], end=start+len(data), last=digest(data.splitlines()[-1]))
    return identity, position, (log_pin, off, log_data), (pin, start, data)


def receipt(attempt, proof):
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
    for raw in data[pos0:].splitlines():
        item = json.loads(raw)
        if item.get('type') == 'SYSTEM_MESSAGE':
            continue
        text = item.get('content')
        if (item.get('type') != 'USER_INPUT' or item.get('source') != 'USER_EXPLICIT'
                or item.get('status') != 'DONE' or item['step_index'] <= attempt['index']
                or not isinstance(text, str) or not (text == prefix or
                text.startswith(prefix + '\n<ADDITIONAL_METADATA>\n'))):
            return False
        _, off, log_bytes = log
        if off >= attempt['log_end']:
            return False
        events = list(log_events(log_bytes, off))
        if not any(end == attempt['log_end'] and h == attempt['failure_hash']
                   for end, _, _, h in events):
            return False
        first = next((v for end, k, v, h in events if end > attempt['log_end']
                      and k in ('submit', 'error')), None)
        return first == (identity['sid'], attempt['trajectory'])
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


def card_read(guard, endpoint, row, wire):
    params = dict(pane_id=row['pane_id'], source='recent', lines=24, format='ansi', strip_ansi=False)
    response = wire.request(endpoint, row['server'], 'pane.read', params, guard.scope)
    data = response['result']['read']
    require('error' not in response and data['pane_id'] == row['pane_id']
            and data['tab_id'] == row['inner_tab_id'] and data['workspace_id'] == row['inner_workspace_id']
            and data['source'] == 'recent' and data['format'] == 'ansi', 'pane_read_changed')
    return screen(data['text'])


def _child_reads_tty(guard, wire, pid, tty, slave):
    """Return True if a descendant process has fd 0 open readable on the controlling PTY."""
    native_mod = getattr(guard, 'native', None)
    pty_node = getattr(wire, '_pty_node', None)
    if not (tty and native_mod is not None and callable(pty_node)):
        return False
    try:
        path, flags, is_chr, dev = pty_node(native_mod, pid, 0)
    except Exception:
        return False
    return is_chr and path == '/dev/' + tty and dev == slave and flags in (1, 3)


def select_agy_process(guard, terminal, agy_binary, wire=None):
    """Return the sole AGY foreground group leader when all siblings are verified descendants."""
    if not (isinstance(terminal, dict) and agy_binary):
        raise Hold('no_verified_foreground')
    processes = terminal.get('processes')
    fg_pgid = terminal.get('foreground_pgid')
    if not isinstance(processes, list) or not processes or type(fg_pgid) is not int or fg_pgid <= 0:
        raise Hold('no_verified_foreground')
    agys = [p for p in processes if isinstance(p, dict) and p.get('executable') == agy_binary]
    require(len(agys) == 1, 'no_verified_foreground')
    leader = agys[0]
    leader_pid = leader.get('pid')
    leader_birth = leader.get('birth')
    require(type(leader_pid) is int and leader_pid == fg_pgid, 'protected_or_ambiguous')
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


def observation(guard, endpoint, row, wire, *, reconciling=False):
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
    prev_proc = select_agy_process(guard, prev, agy_binary, wire)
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
    proof = native(real, queue.process_writable_files(proc['pid'], identities=True))
    require(real == guard.process(proc['pid']), 'generation_changed')
    # A stale Herdr display SID can outlive a CLI. Only the unique current
    # presence lock, active log, argv and foreground process may establish identity.
    if not reconciling:
        require(pane.get('agent_status') in ('unknown', 'idle', 'done', None), 'agent_busy')
    return proof


def _candidate_with_transcript(guard, endpoint, row, wire):
    card = card_read(guard, endpoint, row, wire)
    identity, position, log, transcript = observation(guard, endpoint, row, wire)
    event = provenance(log, identity['sid'], card)
    require(position['step'] + 1 == event['index'], 'old_error_or_native_progress')
    require(card_read(guard, endpoint, row, wire) == card, 'screen_changed')
    return dict(event, native=identity, position=position), transcript


def candidate(guard, endpoint, row, wire):
    return _candidate_with_transcript(guard, endpoint, row, wire)[0]


def has_real_progress(transcript, start_end, end_end):
    """Return True only if the same-file transcript window proves a DONE MODEL step."""
    if end_end <= start_end:
        return False
    _, offset, data = transcript
    # Fail closed if the start offset fell outside the bounded verified tail.
    if start_end < offset:
        return False
    rel_start = start_end - offset
    rel_end = min(len(data), end_end - offset)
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
        if same_file and has_real_progress(transcript, item['position']['end'], next_end):
            break
        streak += 1
        if same_file:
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
            and a['kind'] in ALLOWED.values() and a['log_end'] > 0 and a['position']['end'] > 0
            and all(re.fullmatch('[a-f0-9]{64}', x) for x in
                    (a['submit_hash'], a['failure_hash'], a['position']['last']))
            and event_key(a) == key, 'invalid_attempt')


def event_key(ev):
    return digest((ev['native']['sid'] + '/' + ev['trajectory'] + '/' + str(ev['index'])).encode())


def panel(guard, row, wire, ledger, save):
    ep = wire.endpoint_for(guard.config, row['session'])
    leader = select_agy_process(guard, row['native_terminal_observation'], guard.guard_config.get('agy_binary'), wire)
    attempts = ledger['attempts']
    pending = [a for a in attempts.values() if a['key'] == row['key']
               and a['phase'] in ('intent', 'submitted', 'write_unknown')]
    if pending:
        require(len(pending) == 1, 'ambiguous_pending')
        previous = pending[0]
        observed = observation(guard, ep, row, wire, reconciling=True)
        if (previous['phase'] in ('submitted', 'write_unknown') and previous.get('input_operations') == 1
                and previous['binding'] == dict(row['native_terminal_observation']['binding'], socket=ep['socket'])
                and previous['processes'] == [leader]
                and receipt(previous, observed)):
            accepted = previous['phase'] == 'submitted' and wire.single_input_wire_proven(previous)
            # The CLI transcript does not echo the sender's request ID. An identical
            # manual reply after a disconnect is an observation, never delivery proof.
            previous.update(phase='native_received' if accepted else 'native_observed',
                            received_at=time.time(), sender_proven=False)
            save()
            return previous['phase']
        return 'pending_no_replay'
    ev, transcript = _candidate_with_transcript(guard, ep, row, wire)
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
    report = snapshot['agy_524'] = dict(panels=[], input_operations=0, native_receipts=0)
    try:
        ledger = load(path)
    except Exception:
        report['hold'] = 'ledger_unavailable'
        return
    def save():
        wire.atomic(path, ledger)
        fd = os.open(state, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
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
