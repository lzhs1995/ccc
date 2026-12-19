"""Offline paired AGY tests with real transport admission, no interactive clients."""
from contextlib import ExitStack
import importlib
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid

BASE = Path(__file__).resolve().parents[1] / 'integrations/herdr'


def color(n, line):
    return f'\x1b[0m\x1b[38;5;{n}m{line}\x1b[0m'


class Agy524(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(sys.modules))
        stack.enter_context(patch.object(sys, 'path', [str(BASE/'guard'), str(BASE/'runtime')] + sys.path))
        for key in tuple(sys.modules):
            if key.startswith('ccc_'):
                del sys.modules[key]
        self.m = importlib.import_module('ccc_herdr_agy')
        self.w = importlib.import_module('ccc_herdr_guard')
        self.queue = importlib.import_module('ccc_codex_queue')
        self.home = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.sid, self.tid = str(uuid.uuid4()), str(uuid.uuid4())
        self.root = self.home / 'antigravity-cli'
        self.log = self.root / 'log/cli-20260101_120000.log'
        self.lock = self.root / 'presence' / (self.sid + '.lock')
        self.transcript = self.root / 'brain' / self.sid / '.system_generated/logs/transcript.jsonl'
        for path in [self.log, self.lock, self.transcript]:
            path.parent.mkdir(parents=True)
            path.touch(mode=0o600)
        self.exe = self.home/'agy.real'
        self.exe.touch(mode=0o700)
        st = self.exe.stat()
        self.control = self.home/'config.json'
        self.policy = dict(mode='armed', global_paused=False, discovery_excluded_surface_ids=['s'])
        self.control.write_text(json.dumps(self.policy))
        self.ep = dict(session='lab', socket='/fixture.sock', cmux_surface_id='s', cmux_workspace_id='w')
        self.proc = dict(executable=str(self.exe), birth=[100,2], pid=731)
        self.terminal = dict(phase='program_foreground', binding=dict(terminal_id='terminal',pane_id='p3',key='/fixture.sock#p3'),
                             processes=[self.proc], foreground_pgid=731, tty='fixture', shell_pid=3)
        self.pane = dict(pane_id='p3', workspace_id='wi', tab_id='t1', terminal_id='terminal',
                         agent_session=dict(agent='agy', value=str(uuid.uuid4())))
        self.row = dict(self.ep, key='/fixture.sock#p3', pane_id='p3', terminal_id='terminal',
                        inner_workspace_id='wi', inner_tab_id='t1', server={'pid':123},
                        native_terminal_observation=self.terminal)
        config = dict(armed=True, ccc_config=str(self.control), agy_524=True, agy_binary=str(self.exe),
                      agy_pin=[st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns])
        self.argv = [str(self.exe),'--conversation='+self.sid]
        self.g = SimpleNamespace(config={'endpoints':[self.ep]}, guard_config=config, scope=None,
            cli=lambda *a: {'snapshot':{'panes':[self.pane]}}, process=lambda pid:dict(self.proc,argv=self.argv))
        self.files = {x: dict(device=x.stat().st_dev,inode=x.stat().st_ino) for x in [self.log,self.lock]}
        stack.enter_context(patch.object(self.queue,'process_writable_files',return_value=self.files))
        stack.enter_context(patch.object(self.w,'verify_membership',return_value=None))
        stack.enter_context(patch.object(self.w,'terminal_program_observation',return_value=self.terminal))
        self.transport = self.w.request
        stack.enter_context(patch.object(self.w,'request',self.request))
        self.sends = []
        self.fallback = self.disconnect = self.late = False
        self.error = 'agent executor error: generating and executing: Error 524, Message: , Status: 524 Origin Time-out, Details: []'
        self.submit = ('I0101 12:00:00.010000  100 latency_breakdown.go:168] SEND_USER_CASCADE_MESSAGE_LATENCY '
                       'latency breakdown: map[cascade_id:' + self.sid + ' status:OK trajectory_id:' + self.tid + ' extra:0]\n')
        self.transcript.write_text(json.dumps(dict(step_index=9,type='USER_INPUT'))+'\n')
        self.paint()

    def paint(self, index=10, wrap=False):
        self.log.write_text(self.submit+'E0101 12:02:03.123456    100 errorreport.go:282] '+self.error+'\n')
        line = '⚠ '+self.error
        red = [line] if not wrap else [line[:line.index('-out')+1], line[line.index('-out')+1:]]
        self.frame = '\r\n'.join([color(1,line) for line in red]+[
            color(8,'Error ID: '+self.tid+'-'+str(index)), '',color(8,'─'*60), color(12,'>'),
            color(8,'─'*60), color(8,'? for shortcuts    ')+'\x1b[2mGemini 4 Neon · medium\x1b[0m'])

    def request(self, ep, server, method, params, scope, before_write=None):
        if method == 'pane.read':
            return {'result':{'read':dict(params,text=self.frame,workspace_id='wi',tab_id='t1')}}
        if self.late and (method=='pane.send_input' or not self.fallback):
            self.frame=self.frame.replace('>','> unsent')
        before_write()
        self.assertEqual(params['text'],'任务请继续')
        self.assertEqual(params.get('target',params.get('pane_id')),'p3')
        if method=='agent.prompt' and self.fallback:
            return {'error':{'code':'agent_not_found'}}
        self.sends.append((method,params['text']))
        if self.disconnect:
            raise ConnectionError('disconnected')
        return {'result':{}}

    def tick(self):
        s=dict(panel_inventory=[self.row], input_operations=3)
        self.m.step(self.g,s,self.home,self.w)
        return s['agy_524']['panels'][0]['status']

    def confirm(self, text='任务请继续', *, step=None):
        from datetime import datetime, timezone
        attempts = self.m.load(self.home/self.m.LEDGER)['attempts'].values()
        latest = max(attempts, key=lambda a: a.get('write_started_at', 0), default={})
        when = latest.get('write_started_at', 1) + .25
        if step is None:
            step = latest.get('index', 10) + 1
        self.receipt_clock = datetime.fromtimestamp(when).strftime('%m%d %H:%M:%S.%f')
        self.receipt_submit = self.submit.replace('0101 12:00:00.010000', self.receipt_clock)
        with self.transcript.open('a') as f:
            f.write(json.dumps(dict(step_index=step,type='USER_INPUT',source='USER_EXPLICIT',status='DONE',
                                    created_at=datetime.fromtimestamp(when, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
                                    content='<USER_REQUEST>\n'+text+'\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\n</ADDITIONAL_METADATA>'))+'\n')
        with self.log.open('a') as f:
            f.write(self.receipt_submit)

    def _grow_transcript(self, step=12, amount=600 * 1024):
        with self.transcript.open('a') as f:
            for n in range(0, amount, 8192):
                f.write(json.dumps(dict(step_index=step+n//8192, type='GENERIC', source='MODEL',
                                        status='DONE', content='x'*min(8192, amount-n)))+'\n')

    def test_window_submitted_receipt_after_transcript_growth(self):
        self.assertEqual(self.tick(), 'submitted')
        self.confirm()
        self._grow_transcript()
        self.assertEqual(self.tick(), 'native_received')
        self.tick()
        previous, = self.m.load(self.home/self.m.LEDGER)['attempts'].values()
        self.assertIs(previous['sender_proven'], False)
        self.assertEqual(self.sends, [('agent.prompt', self.m.PROMPT)])

    def test_window_queued_receipt_with_log_and_transcript_growth(self):
        self._queued_fixture()
        self._grow_transcript(step=14)
        size = self.log.stat().st_size
        small = size - len(self.log.read_bytes().splitlines(True)[0])
        with patch.object(self.m, 'LOG_TAIL_LIMIT', small), patch.object(self.m, 'LOG_MAX_TAIL_LIMIT', size):
            self.assertEqual(self.tick(), 'native_received')
        self.assertEqual(len(self.sends), 1)

    def test_window_limit_needs_complete_original_line(self):
        self.assertEqual(self.tick(), 'submitted')
        self.confirm()
        self._grow_transcript()
        size = self.transcript.stat().st_size
        with patch.object(self.m, 'RECEIPT_TRANSCRIPT_LIMIT', size-1, create=True):
            self.assertEqual(self.tick(), 'pending_no_replay')
        with patch.object(self.m, 'RECEIPT_TRANSCRIPT_LIMIT', size, create=True):
            self.assertEqual(self.tick(), 'native_received')
        self.assertEqual(len(self.sends), 1)

    def test_window_rejects_changed_evidence(self):
        self.assertEqual(self.tick(), 'submitted')
        self.confirm()
        self._grow_transcript()
        stable = self.transcript.read_bytes()
        self.transcript.write_bytes(stable.replace(b'USER_INPUT', b'USER_OTHER', 1))
        self.assertEqual(self.tick(), 'pending_no_replay')
        self.transcript.write_bytes(stable)
        old_tail = self.m.tail
        for change in ('pin', 'overlap', 'length'):
            def reread(path, *args, **kwargs):
                pin, start, data = old_tail(path, *args, **kwargs)
                if path == self.transcript and kwargs.get('limit', 0) > 512 * 1024:
                    if change == 'pin':
                        return (pin[0], pin[1]+1), start, data
                    if change == 'overlap':
                        return pin, start, data.replace(b'xxxxxxxx', b'yyyyyyyy')
                    return pin, start, data + b'{}\n'
                return pin, start, data
            with self.subTest(change=change), patch.object(self.m, 'tail', side_effect=reread):
                self.assertNotIn(self.tick(), ('native_observed', 'native_received'))
        self.assertEqual(self.tick(), 'native_received')
        self.assertEqual(len(self.sends), 1)

    def test_window_never_widens_an_unknown_write_or_another_session(self):
        self.disconnect = True
        self.tick()
        self.confirm()
        self._grow_transcript()
        previous, = self.m.load(self.home/self.m.LEDGER)['attempts'].values()
        self.assertEqual(previous['phase'], 'write_unknown')
        submitted = dict(previous, phase='submitted')
        with patch.object(self.m, 'tail', wraps=self.m.tail) as calls:
            self.assertEqual(self.tick(), 'pending_no_replay')
            for field, value in [('sid', str(uuid.uuid4())), ('lock', {}), ('log', [0,0]), ('transcript', [0,0])]:
                other = dict(submitted, native=dict(previous['native'], **{field:value}))
                self.m.native(self.g.process(731), self.files, pending=[other], min_offset=previous['log_end'])
            self.m.native(self.g.process(731), self.files)
            self.assertTrue(all(c.kwargs.get('limit', 0) <= 512 * 1024 for c in calls.call_args_list
                                if c.args[0] == self.transcript))
        self.assertEqual(len(self.sends), 1)

    def test_window_competing_input_inside_wire_interval(self):
        from datetime import datetime, timezone
        start = datetime(2026, 1, 10, 12, tzinfo=timezone.utc).timestamp()+.7
        with patch.object(self.m.time, 'time', return_value=start):
            self.assertEqual(self.tick(), 'submitted')
        self.confirm()
        tr = self.transcript.read_text()
        log = self.log.read_text()
        other = json.loads(tr.splitlines()[-1])
        other.update(step_index=12, created_at=datetime.fromtimestamp(start+.325, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'))
        stamp = datetime.fromtimestamp(start+.325).strftime('%m%d %H:%M:%S.%f')
        for pad in (False, True):
            for side in ('log', 'transcript'):
                self.transcript.write_text(tr + (json.dumps(other)+'\n' if side=='transcript' else ''))
                self.log.write_text(log + (self.submit.replace('0101 12:00:00.010000', stamp) if side=='log' else ''))
                if pad:
                    self._grow_transcript(step=13)
                with self.subTest(pad=pad, side=side):
                    self.assertEqual(self.tick(), 'pending_no_replay')
        other.update(created_at=datetime.fromtimestamp(start+10, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'))
        late = datetime.fromtimestamp(start+10).strftime('%m%d %H:%M:%S.%f')
        self.transcript.write_text(tr + json.dumps(other)+'\n')
        self.log.write_text(log + self.submit.replace('0101 12:00:00.010000', late))
        self._grow_transcript(step=13)
        self.assertEqual(self.tick(), 'native_received')
        self.assertEqual(len(self.sends), 1)

    def test_once_then_receipt(self):
        self.assertEqual(self.tick(),'submitted')
        self.assertEqual(self.tick(),'pending_no_replay')
        self.confirm()
        self.assertEqual(self.tick(),'native_received')
        self.tick()
        self.assertEqual(self.sends,[('agent.prompt','任务请继续')])

    def test_wrapped_summary_fallback_then_next_id(self):
        self.fallback=True
        self.error=self.error.replace('generating and executing','pre-invocation hook: context summarization')
        self.paint(wrap=True)
        with patch.object(self.m.time,'time',return_value=1000):
            self.assertEqual(self.tick(),'submitted')
            self.confirm()
            self.assertEqual(self.tick(),'native_received')
            self.paint(12,True)
            self.assertEqual(self.tick(),'consecutive_524_backoff')
        with patch.object(self.m.time,'time',return_value=1016):
            self.assertEqual(self.tick(),'submitted')
        self.assertEqual(self.sends,[('pane.send_input','任务请继续')]*2)

    def test_whitelist_only(self):
        original=self.error
        for variant in ('503','429','520','timeout','524 later','5240'):
            with self.subTest(variant=variant):
                self.error=original.replace('524',variant)
                self.paint()
                self.assertEqual(self.tick(),'outside_524_allowlist')
        for wrong in [original+' extra',original.replace('generating','reading'),original.replace('[]','[1]'),
                      original.replace('Message: ,','Message: busy,'),original.replace('Time-out','Timeout')]:
            self.error=wrong
            self.paint()
            self.assertEqual(self.tick(),'outside_524_allowlist')
        self.assertFalse(self.sends)

    def test_draft_dialog_quote_and_stale(self):
        for before,after in [('>','> unsent'),('>','>\r\nother'),('>','>  '),('? for shortcuts','esc to cancel'),
                ('? for shortcuts','↑/↓ Navigate · enter Select'),('38;5;1m','38;5;8m'),('⚠ ','> ⚠ '),
                ('-10','-8'),('-10','-20'),('Error ID: ','Error ID: bad'),('Error ID: ','Error ID: \r\nLater '),
                (self.tid,str(uuid.uuid4()))]:
            self.paint()
            self.frame=self.frame.replace(before,after)
            self.tick()
            self.assertFalse(self.sends)
        self.paint()
        self.confirm('请继续')
        self.tick()
        self.assertFalse(self.sends)

    def test_native_mismatch(self):
        orig=self.log.read_text()
        for text in [orig.replace('524','503'),orig.replace(self.tid,str(uuid.uuid4())),orig+self.submit,
                     orig.replace(self.sid,str(uuid.uuid4())),orig[:-3],orig.replace('status:OK','status:NO')]:
            self.log.write_text(text)
            self.tick()
            self.assertFalse(self.sends)
        self.log.write_text(orig)
        self.argv[-1]='--conversation='+str(uuid.uuid4())
        self.assertEqual(self.tick(),'process_conversation_conflict')
        self.assertFalse(self.sends)

    def test_unknown_never_replays_or_claims_different_input(self):
        self.disconnect=True
        self.tick()
        self.assertEqual(self.tick(),'pending_no_replay')
        self.confirm('different')
        self.assertEqual(self.tick(),'pending_no_replay')
        self.assertEqual(len(self.sends),1)

    def test_draft_before_first_or_second_wire(self):
        self.late=True
        self.assertEqual(self.tick(),'draft_or_unknown')
        self.assertFalse(self.sends)
        self.assertFalse(any(a['input_operations'] for a in self.m.load(self.home/self.m.LEDGER)['attempts'].values()))

    def test_draft_before_fallback(self):
        self.fallback=self.late=True
        self.tick()
        self.assertFalse(self.sends)

    def _change_during_reservation(self, method, change):
        self.fallback = method == 'pane.send_input'
        original, changed = self.w.atomic, []

        def atomic(path, value):
            original(path, value)
            for attempt in value['attempts'].values():
                wires = attempt.get('wire_subattempts', [])
                if (wires and wires[-1]['method'] == method and not changed
                        and wires[-1]['phase'] == 'write_unknown' and 'host_response' not in wires[-1]):
                    changed.append(method)
                    change()

        with patch.object(self.w, 'atomic', atomic):
            outcome = self.tick()
        self.assertEqual(changed, [method])
        self.assertFalse(self.sends)
        self.assertNotEqual(outcome, 'submitted')
        attempt, = self.m.load(self.home / self.m.LEDGER)['attempts'].values()
        self.assertEqual(attempt['phase'], 'write_unknown')
        self.assertNotIn('host_response', attempt['wire_subattempts'][-1])
        if self.fallback:
            self.assertEqual(attempt['wire_subattempts'][0]['phase'], 'host_refused')
        self.control.write_text(json.dumps(self.policy))
        self.paint()
        self.assertEqual(self.tick(), 'pending_no_replay')
        self.assertFalse(self.sends)
        return outcome

    def test_pause_after_agent_wire_reservation(self):
        def pause():
            self.control.write_text(json.dumps(dict(self.policy, global_paused=True)))

        self.assertEqual(self._change_during_reservation('agent.prompt', pause), 'disabled_or_paused')

    def test_draft_after_fallback_wire_reservation(self):
        def draft():
            self.frame = self.frame.replace('>', '> unsent')

        self.assertEqual(self._change_during_reservation('pane.send_input', draft), 'draft_or_unknown')

    def test_policy_and_corrupt_ledger(self):
        for field in ({'mode':'read_only'},{'global_paused':True},{'agy_enabled':False},
                      {'discovery_excluded_surface_ids':[]},{'agy_excluded_workspace_ids':['w']},
                      {'workspace_rules':[dict(workspace_id='w',enabled=False)]}):
            self.control.write_text(json.dumps(dict(self.policy,**field)))
            self.tick()
            self.assertFalse(self.sends)
        self.control.write_text(json.dumps(self.policy))
        self.ep['discovered_read_only']=True
        self.tick()
        self.ep['discovered_read_only']=False
        (self.home/self.m.LEDGER).write_text('{}')
        snap=dict(panel_inventory=[self.row],input_operations=3)
        self.m.step(self.g,snap,self.home,self.w)
        self.assertEqual(snap['agy_524']['hold'],'ledger_unavailable')
        self.assertEqual(snap['input_operations'],3)
        self.assertFalse(self.sends)

    def test_restart_and_identical_manual_input_after_unknown(self):
        self.disconnect=True
        self.tick()
        self.confirm()
        del sys.modules['ccc_herdr_agy']
        self.m=importlib.import_module('ccc_herdr_agy')
        self.assertEqual(self.tick(),'native_observed')
        self.tick()
        self.assertEqual(len(self.sends),1)
        a,=self.m.load(self.home/self.m.LEDGER)['attempts'].values()
        self.assertIs(a['sender_proven'],False)

    def test_zero_payload_rechecks_and_backoff(self):
        self.late=True
        with patch.object(self.m.time,'time',return_value=1000):
            self.assertEqual(self.tick(),'draft_or_unknown')
            self.late=False
            self.paint()
            self.assertEqual(self.tick(),'refusal_backoff')
        with patch.object(self.m.time,'time',return_value=1016):
            self.assertEqual(self.tick(),'submitted')
        self.assertEqual(self.tick(),'pending_no_replay')
        a,=self.m.load(self.home/self.m.LEDGER)['attempts'].values()
        self.assertEqual([x['phase'] for x in a['refusals']],['prewrite_refused'])
        self.assertEqual(len(self.sends),1)

    def test_fallback_refused_is_bounded(self):
        self.fallback=self.late=True
        for now in (1000,1016,1047):
            self.paint()
            with patch.object(self.m.time,'time',return_value=now):
                self.assertEqual(self.tick(),'host_refused')
        self.paint()
        self.assertEqual(self.tick(),'refusal_limit')
        self.assertFalse(self.sends)

    def test_manual_exclusion_and_argv0(self):
        self.argv[0]='agy'
        self.control.write_text(json.dumps(dict(self.policy,workspace_rules=[
            dict(workspace_id='w',excluded_surface_ids=['s'])])))
        self.assertEqual(self.tick(),'surface_excluded')
        self.assertFalse(self.sends)
        self.control.write_text(json.dumps(self.policy))
        self.assertEqual(self.tick(),'submitted')

    def test_other_error_after_allowlisted_card(self):
        with self.log.open('a') as f:
            f.write('E0101 12:02:04.123456  100 errorreport.go:282] other error\n')
        self.assertEqual(self.tick(),'no_current_native_524')
        self.assertFalse(self.sends)

    def test_partial_ledger_cannot_break_existing_counters(self):
        self.assertEqual(self.tick(),'submitted')
        path=self.home/self.m.LEDGER
        data=self.m.load(path)
        a,=data['attempts'].values()
        for key in ('input_operations','key','wire_requests','intent_id','binding','position'):
            value=a.pop(key)
            path.write_text(json.dumps(data))
            snap=dict(panel_inventory=[self.row],input_operations=5)
            self.m.step(self.g,snap,self.home,self.w)
            self.assertEqual(snap['agy_524']['hold'],'ledger_unavailable')
            self.assertEqual(snap['input_operations'],5)
            a[key]=value
        self.assertEqual(len(self.sends),1)

    def test_identity_rotation_and_missing_foreground(self):
        self.g.guard_config['agy_pin'][1]+=1
        self.assertEqual(self.tick(),'binary_changed')
        self.g.guard_config['agy_pin'][1]-=1
        self.files[self.log]['inode']+=1
        self.assertEqual(self.tick(),'writer_replaced')
        self.row.update(reported_agent='agy',native_terminal_observation={})
        self.assertEqual(self.tick(),'no_verified_foreground')
        self.assertFalse(self.sends)

    @unittest.skipUnless(sys.platform == 'darwin','Darwin process reader')
    def test_isolated_manager_install_and_once(self):
        import subprocess
        import struct
        self.exe.write_bytes(struct.pack('<8I',0xfeedfacf,0x0100000c,0,2,0,0,0,0))
        instance=self.home/'isolated'
        empty=self.home/'empty'
        empty.mkdir()
        def run(action,*args):
            out=subprocess.run([sys.executable,'-IB',str(BASE/'manage.py'),action,'--instance',
                                str(instance),*args],capture_output=True,text=True,timeout=60)
            self.assertEqual(out.returncode,0,out.stderr)
            return json.loads(out.stdout.splitlines()[-1])
        info=run('install','--herdr','/usr/bin/false','--cmux','/usr/bin/false',
                 '--discovery-root',str(empty),'--agy-524',str(self.exe))
        self.assertFalse(info['armed'])
        self.assertEqual(info['agy_binary'],str(self.exe))
        run('once')
        s=json.loads((instance/'state/status.json').read_bytes())
        self.assertIn('ccc_herdr_agy',s['loaded_dependencies'])
        self.assertEqual(s['agy_524']['input_operations'],0)
        self.assertNotIn('hold', s['agy_524'])
        info = self.exe.stat()  # The Mach-O fixture replaced the empty test stub.
        self.g.guard_config['agy_pin'] = [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]
        self.assertEqual(self.tick(), 'submitted')
        retained = {}
        for name in (self.m.LEDGER, self.m.LEDGER + '.initialized'):
            file = instance / 'state' / name
            retained[file] = (self.home / name).read_bytes()
            file.write_bytes(retained[file])
            file.chmod(0o600)
        self.assertFalse(run('rollback')['active'])
        for file, content in retained.items():
            self.assertEqual(file.read_bytes(), content)

    def test_agent_status_done_allowed_while_working_blocked(self):
        self.pane['agent'] = 'agy'
        self.pane['agent_status'] = 'working'
        self.assertEqual(self.tick(), 'agent_busy')
        self.assertFalse(self.sends)
        self.pane['agent_status'] = 'done'
        self.assertEqual(self.tick(), 'submitted')
        self.assertEqual(self.sends, [('agent.prompt', '任务请继续')])

    def test_telemetry_flooded_log_over_512kb_and_append_tolerant(self):
        noise = 'E0101 12:01:00.000000 71 client.go:148] Post "https://play.googleapis.com/log": dial tcp: no such host\n'
        filler = noise * 6200  # ~650 KB (> 512 KB, < 4 MB)
        err_line = 'E0101 12:02:03.123456    100 errorreport.go:282] ' + self.error + '\n'
        self.log.write_text(self.submit + filler + err_line)
        self.assertEqual(self.tick(), 'submitted')
        # Verify concurrent append to cli-*.log between lstat() and post-read lstat() is tolerated
        orig_lstat = Path.lstat
        calls = {'n': 0}
        def growing_lstat(p):
            st = orig_lstat(p)
            if p == self.log:
                calls['n'] += 1
                if calls['n'] == 2:
                    with p.open('ab') as f:
                        f.write(noise.encode())
                    return orig_lstat(p)
            return st
        with patch.object(Path, 'lstat', growing_lstat):
            _, _, data = self.m.tail(self.log, self.files[self.log], limit=self.m.LOG_TAIL_LIMIT, allow_append=True)
            self.assertTrue(data.endswith(b'\n'))
        # Appending a real submit/error event during read MUST fail closed with unstable_tail
        calls['n'] = 0
        def event_appending_lstat(p):
            st = orig_lstat(p)
            if p == self.log:
                calls['n'] += 1
                if calls['n'] == 2:
                    with p.open('ab') as f:
                        f.write(self.submit.encode())
                    return orig_lstat(p)
            return st
        with patch.object(Path, 'lstat', event_appending_lstat):
            with self.assertRaisesRegex(self.m.Hold, 'unstable_tail'):
                self.m.tail(self.log, self.files[self.log], limit=self.m.LOG_TAIL_LIMIT, allow_append=True)

    def test_consecutive_524_bounded_backoff_and_progress_reset(self):
        now = 2000
        step = 10
        expected_delays = [15, 30, 60, 120, 300, 300]
        # First 524 sends immediately
        with patch.object(self.m.time, 'time', return_value=now):
            self.assertEqual(self.tick(), 'submitted')
        for delay in expected_delays:
            step += 1
            self.confirm(step=step)
            with self.transcript.open('a') as f:
                # SYSTEM_MESSAGE and RUNNING model step MUST NOT reset consecutive backoff
                step += 1
                f.write(json.dumps(dict(step_index=step, type='SYSTEM_MESSAGE', source='SYSTEM', status='DONE',
                                        content='bg notice')) + '\n')
                step += 1
                f.write(json.dumps(dict(step_index=step, type='GENERIC', source='MODEL', status='RUNNING',
                                        content='bg task')) + '\n')
            with patch.object(self.m.time, 'time', return_value=now + 1):
                self.assertEqual(self.tick(), 'native_received')
            step += 1
            self.paint(index=step)
            with patch.object(self.m.time, 'time', return_value=now + delay - 1):
                self.assertEqual(self.tick(), 'consecutive_524_backoff')
            now = now + delay
            with patch.object(self.m.time, 'time', return_value=now):
                self.assertEqual(self.tick(), 'submitted')
        # Now append real progress (MODEL PLANNER_RESPONSE DONE) and verify streak resets to 0
        step += 1
        self.confirm(step=step)
        with patch.object(self.m.time, 'time', return_value=now + 1):
            self.assertEqual(self.tick(), 'native_received')
        step += 1
        with self.transcript.open('a') as f:
            f.write(json.dumps(dict(step_index=step, type='PLANNER_RESPONSE', source='MODEL', status='DONE',
                                    content='progressed')) + '\n')
        step += 1
        self.paint(index=step)
        with patch.object(self.m.time, 'time', return_value=now + 2):
            self.assertEqual(self.tick(), 'submitted')

    def test_question_modal_dialog_refused(self):
        self.frame = '\r\n'.join([
            color(1, '⚠ ' + self.error),
            color(8, 'Error ID: ' + self.tid + '-10'),
            '',
            color(8, '─' * 60),
            'Question 1/1: Proceed with option A?',
            '❯ 1. Yes',
            '  2. No',
            color(8, '↑/↓ Navigate · enter Select · esc Skip'),
        ])
        self.assertEqual(self.tick(), 'busy_or_dialog')
        self.assertFalse(self.sends)

    def test_exited_helper_in_historical_snapshot_does_not_block_recovery(self):
        import os
        from unittest.mock import Mock
        old = dict(pid=801, birth=[101, 0], executable='/bin/sleep', agent_kind=None)
        self.row['native_terminal_observation'] = dict(self.terminal, processes=[old, self.proc])
        def lookup(pid):
            if pid == old['pid']:
                raise RuntimeError('Incomplete native process identity')
            return SimpleNamespace(pid=pid, ppid=731 if pid != 731 else 3, ids=[os.geteuid()],
                start_sec=100 if pid == 731 else 104, start_usec=2 if pid == 731 else 0,
                misc=[0, 731, 0, 109, 731])
        self.g.native_info = Mock(side_effect=lookup)
        self.terminal.update(processes=[self.proc, dict(old, pid=802, birth=[104, 0])])
        with patch.object(self.m, '_child_reads_tty', return_value=False) as stdin:
            self.assertEqual(self.tick(), 'submitted')
            self.confirm()
            self.terminal.update(processes=[self.proc, dict(old, pid=803, birth=[104, 0])])
            self.assertEqual(self.tick(), 'native_received')
            self.assertEqual({args[0][2] for args in stdin.call_args_list}, {802, 803})
        self.assertNotIn(801, [args[0][0] for args in self.g.native_info.call_args_list])
        self.assertEqual(self.sends, [('agent.prompt', '任务请继续')])

    def test_stale_group_cannot_authorize_an_unverified_replacement(self):
        import os
        old = dict(pid=801, birth=[101, 0], executable='/bin/sleep', agent_kind=None)
        self.row['native_terminal_observation'] = dict(self.terminal, processes=[self.proc, old])
        def lookup(pid):
            if pid == 801:
                raise RuntimeError('Incomplete native process identity')
            return SimpleNamespace(pid=pid, ppid=731, ids=[os.geteuid()],
                start_sec=100 if pid == 731 else 102, start_usec=2 if pid == 731 else 0,
                misc=[0, 731, 0, 109, 731])
        self.g.native_info = lookup
        replacement = dict(old, pid=802, birth=[102, 0])
        self.terminal['processes'] = [self.proc, replacement]
        with patch.object(self.m, '_child_reads_tty', return_value=True):
            self.assertEqual(self.tick(), 'child_tty_input_active')
        with patch.object(self.m, '_child_reads_tty', side_effect=[False, True]):
            self.assertEqual(self.tick(), 'child_tty_input_active')
        self.assertFalse(self.sends)
        self.terminal.update(processes=[dict(self.proc, birth=[102, 0])])
        self.assertEqual(self.tick(), 'process_changed')
        self.terminal.update(processes=[self.proc], tty='different')
        self.assertEqual(self.tick(), 'process_changed')
        self.assertFalse(self.sends)

    def test_unknown_with_exited_helper_stays_pending(self):
        self.disconnect = True
        self.tick()
        self.row['native_terminal_observation'] = dict(self.terminal, processes=[self.proc,
            dict(pid=801, birth=[101, 0], executable='/bin/sleep', agent_kind=None)])
        self.assertEqual(self.tick(), 'pending_no_replay')
        self.assertEqual(len(self.sends), 1)

    @unittest.skipUnless(sys.platform == 'darwin', 'Darwin PTY master inventory')
    def test_unique_server_master_requires_complete_unambiguous_inventory(self):
        import os, stat
        native = self.queue
        slave = os.makedev(16, 38)
        master = os.makedev(15, 38)
        dev = SimpleNamespace(st_mode=stat.S_IFCHR | 0o600, st_rdev=master)
        def inventory(pid, flavor, arg, buf, size):
            if buf is None:
                return 16
            buf[0], buf[1] = native._FdInfo(3, 1), native._FdInfo(5, 1)
            return 16
        good = ('/dev/ptmx', 3, True, master)
        other = ('/dev/ptmx', 3, True, os.makedev(15, 39))
        with (patch.object(self.w.os, 'stat', return_value=dev),
              patch.object(native, '_proc_pidinfo', side_effect=inventory)):
            with patch.object(self.w, '_pty_node', side_effect=[other, good]):
                self.assertEqual(self.w._paired_master(native, 10, slave), 5)
            for fds in ([good, good], [other, other], [other, ('/dev/alias', 3, True, master)],
                        [other, ('/dev/ptmx', 1, True, master)], [good, RuntimeError('short')]):
                with patch.object(self.w, '_pty_node', side_effect=fds), self.assertRaises(RuntimeError):
                    self.w._paired_master(native, 10, slave)

    def test_child_stdin_evidence(self):
        import os
        slave = os.makedev(16, 109)
        self.g.native = self.queue
        info = SimpleNamespace(pid=801, ppid=731, ids=[os.geteuid()], start_sec=104,
            start_usec=0, misc=[0, 731, 0, slave, 731])
        self.g.native_info = lambda pid: info
        null = os.stat('/dev/null').st_rdev
        base = ((0, 1), (1, 2))
        def reads():
            return self.m._child_reads_tty(self.g, self.w, 801, 'fixture', slave)
        with (patch.object(self.m, '_fd_inventory', return_value=base),
              patch.object(self.w, '_pty_node', return_value=('/dev/null', 3, True, null))):
            self.assertFalse(reads())
        for fd, flags in ((3, 1), (3, 3), (10, 1)):
            inventory = tuple(sorted((*base, (fd, 1))))
            if fd == 3:
                inventory = (*base, (3, 1))
            with (patch.object(self.m, '_fd_inventory', return_value=inventory),
                  patch.object(self.w, '_pty_node', side_effect=lambda n, pid, current_fd:
                     ('/dev/fixture', flags, True, slave) if current_fd == fd
                     else ('/dev/null', 3, True, null))):
                self.assertTrue(reads())
        with (patch.object(self.m, '_fd_inventory', return_value=(*base, (3, 1))),
              patch.object(self.w, '_pty_node', side_effect=lambda n, pid, fd:
                 ('/dev/tty', 1, True, slave) if fd == 3 else ('/dev/null', 3, True, null))):
            self.assertTrue(reads())
        with (patch.object(self.m, '_fd_inventory', return_value=(*base, (3, 1))),
              patch.object(self.w, '_pty_node', side_effect=lambda n, pid, fd:
                 ('/dev/fixture', 2, True, slave) if fd == 3 else ('/dev/null', 3, True, null))):
            self.assertFalse(reads())
        with (patch.object(self.m, '_fd_inventory', return_value=(*base, (3, 1))),
              patch.object(self.w, '_pty_node', side_effect=lambda n, pid, fd:
                 ('/dev/tty', 1, True, 99) if fd == 3 else ('/dev/null', 3, True, null))):
            with self.assertRaisesRegex(self.m.Hold, 'child_stdin_unknown'):
                reads()
        for inventory in (base + ((3, 8),),):
            with (patch.object(self.m, '_fd_inventory', return_value=inventory),
                  patch.object(self.w, '_pty_node', return_value=('/dev/null', 3, True, null))):
                with self.assertRaisesRegex(self.m.Hold, 'child_stdin_unknown'):
                    reads()
        with (patch.object(self.m, '_fd_inventory', side_effect=[base, base + ((3, 6),)]),
              patch.object(self.w, '_pty_node', return_value=('/dev/null', 3, True, null))):
            with self.assertRaisesRegex(self.m.Hold, 'child_stdin_unknown'):
                reads()
        with (patch.object(self.m, '_fd_inventory', return_value=base),
              patch.object(self.w, '_pty_node', side_effect=RuntimeError('incomplete'))):
            with self.assertRaisesRegex(self.m.Hold, 'child_stdin_unknown'):
                reads()
        changed = SimpleNamespace(pid=801, ppid=731, ids=[os.geteuid()], start_sec=104,
            start_usec=1, misc=[0, 731, 0, slave, 731])
        with (patch.object(self.m, '_fd_inventory', return_value=base),
              patch.object(self.w, '_pty_node', return_value=('/dev/null', 3, True, null)),
              patch.object(self.g, 'native_info', side_effect=[info, changed])):
            with self.assertRaisesRegex(self.m.Hold, 'child_stdin_unknown'):
                reads()

    def test_incomplete_stdin_inventory_blocks(self):
        import ctypes
        class FD(ctypes.Structure):
            _fields_ = [('fd', ctypes.c_int32), ('kind', ctypes.c_uint32)]
        def run(used, items):
            def read(pid, flavor, arg, buf, size):
                if buf is None:
                    return 16
                for index, (fd, kind) in enumerate(items):
                    buf[index] = FD(fd, kind)
                return used
            native = SimpleNamespace(_FdInfo=FD, _proc_pidinfo=read)
            return self.m._stdin_kind(native, 801)
        for used in (0, -1, 5, 272):
            with self.assertRaises(self.m.Hold):
                run(used, [])
        for items in ([(0, 6), (0, 1)], [(0, 6), (-1, 1)]):
            with self.assertRaises(self.m.Hold):
                run(16, items)
        self.assertEqual(run(16, [(1, 1), (0, 6)]), 6)
        self.assertIsNone(run(8, [(1, 1)]))

    def test_mcp_descendants_allowed_and_unrelated_sibling_refused(self):
        import os
        uid = os.geteuid()
        slave = os.makedev(16, 109)
        def info(pid, ppid, sec, usec=0, tdev=slave, tpgid=731):
            return SimpleNamespace(pid=pid, ppid=ppid, ids=[uid], start_sec=sec, start_usec=usec,
                                   misc=[0, 0, 0, tdev, tpgid])
        mcp = dict(executable='/usr/local/bin/node', birth=[101, 0], pid=801, agent_kind=None)
        helper = dict(executable='/bin/sleep', birth=[102, 0], pid=802, agent_kind=None)
        parent_map = {
            731: info(731, 3, 100, 2),
            801: info(801, 731, 101, 0),
            802: info(802, 801, 102, 0),
            803: info(803, 801, 103, 0),
            804: info(804, 731, 90, 0),    # older than leader -> PID reuse!
            805: info(805, 806, 104, 0),   # cycle 805 <-> 806
            806: info(806, 805, 104, 0),
            900: info(900, 50, 103, 0),
            50: info(50, 1, 50, 0),
        }
        self.g.native_info = lambda pid: parent_map[pid]
        self.g.native = self.queue
        kind_pin = patch.object(self.m, '_child_reads_tty', return_value=False)
        kind_pin.start()
        self.addCleanup(kind_pin.stop)
        # Positive: AGY leader + MCP child + helper grandchild (none reading TTY fd 0)
        with patch.object(self.w, '_pty_node', return_value=('/dev/null', 3, True, os.stat('/dev/null').st_rdev)):
            self.terminal['processes'] = [mcp, self.proc, helper]
            self.assertEqual(self.tick(), 'submitted')
            self.assertEqual(self.sends, [('agent.prompt', '任务请继续')])
            # Ledger must still pin only the single AGY leader
            a, = self.m.load(self.home / self.m.LEDGER)['attempts'].values()
            self.assertEqual(a['processes'], [self.proc])
            # Transient grandchild rotation (802 -> 803) must NOT break reconciliation
            self.terminal['processes'] = [mcp, self.proc, dict(helper, pid=803, birth=[103, 0])]
            self.confirm()
            self.assertEqual(self.tick(), 'native_received')
            # Negative 1: unrelated sibling in same pgid must be refused
            self.paint(index=12)
            self.terminal['processes'] = [self.proc, dict(executable='/bin/zsh', birth=[103, 0], pid=900, agent_kind=None)]
            self.assertEqual(self.tick(), 'ambiguous_foreground_group')
            # Negative 2: PID reuse (child older than leader) must be refused
            self.terminal['processes'] = [self.proc, dict(executable='/usr/local/bin/node', birth=[90, 0], pid=804, agent_kind=None)]
            self.assertEqual(self.tick(), 'ambiguous_foreground_group')
            # Negative 3: parent cycle must be refused
            self.terminal['processes'] = [self.proc, dict(executable='/usr/local/bin/node', birth=[104, 0], pid=805, agent_kind=None)]
            self.assertEqual(self.tick(), 'ambiguous_foreground_group')
            # Negative 4: sibling codex/claude must be refused even if descendant
            self.terminal['processes'] = [self.proc, dict(executable='/usr/local/bin/codex', birth=[101, 0], pid=801, agent_kind='codex')]
            self.assertEqual(self.tick(), 'ambiguous_foreground_group')
            # Negative 5: AGY not foreground_pgid leader must be refused
            self.terminal['processes'] = [self.proc]
            self.terminal['foreground_pgid'] = 700
            self.assertEqual(self.tick(), 'protected_or_ambiguous')
            self.terminal['foreground_pgid'] = 731
        # Negative 6: a descendant with readable TTY access must be refused.
        with patch.object(self.m, '_child_reads_tty', return_value=True):
            self.terminal['processes'] = [mcp, self.proc]
            self.assertEqual(self.tick(), 'child_tty_input_active')
        self.assertEqual(len(self.sends), 1)

    @unittest.skipUnless(sys.platform == 'darwin', 'Darwin PTY proof')
    def test_handoff_import_pty_proof_positive_and_negative(self):
        import os, stat as stat_mod
        uid = os.getuid()
        slave = os.makedev(16, 38)
        server_info = {'pid': 24342, 'birth': [200, 0]}
        handoff_argv = ['/opt/homebrew/bin/herdr', 'server', '--handoff-import', '/tmp/herdr-handoff-14996.sock', '14996-1']
        normal_argv = ['/opt/homebrew/bin/herdr', 'server']
        shell_info = SimpleNamespace(pid=41887, ppid=1, ids=[uid], start_sec=100, start_usec=0, misc=[0, 0, 0, slave, 47200])
        agy_info = SimpleNamespace(pid=47200, ppid=41887, ids=[uid], start_sec=150, start_usec=0, misc=[0, 0, 0, slave, 47200])
        ep = {'socket': '/tmp/herdr.sock'}
        procs = [{'pid': 47200, 'birth': [150, 0], 'pgid': 47200, 'executable': str(self.exe)}]

        def make_obs(argv, shell_birth_sec=100):
            sinfo = SimpleNamespace(**{**shell_info.__dict__, 'start_sec': shell_birth_sec})
            return SimpleNamespace(
                native=self.queue,
                guard_config={'agy_binary': str(self.exe)},
                scope=SimpleNamespace(birth=lambda pid: [200, 0] if pid == 24342 else None),
                process=lambda pid: {'pid': 24342, 'birth': [200, 0], 'argv': argv},
                native_info=lambda pid: sinfo if pid == 41887 else agy_info,
            )

        fake_dev = SimpleNamespace(st_mode=stat_mod.S_IFCHR | 0o620, st_rdev=slave)
        with (patch.object(self.w.os, 'stat', return_value=fake_dev),
              patch.object(self.w.os, 'getsid', return_value=41887),
              patch.object(self.w.os, 'getpgid', side_effect=lambda p: 41887 if p == 41887 else 47200),
              patch.object(self.w, '_pty_node', return_value=('/dev/ttys038', 3, True, slave)),
              patch.object(self.w, '_paired_master', return_value=5)):
            proof = self.w._verify_handoff_terminal_ancestry(
                make_obs(handoff_argv), ep, server_info, 41887, 47200, procs, 'ttys038',
            )
            self.assertEqual(proof['master_fd'], 5)
            self.assertEqual(proof['shell_pid'], 41887)
            # Normal non-handoff server must be rejected
            with self.assertRaises(ValueError):
                self.w._verify_handoff_terminal_ancestry(
                    make_obs(normal_argv), ep, server_info, 41887, 47200, procs, 'ttys038',
                )
            # Shell newer than server must be rejected
            with self.assertRaises(ValueError):
                self.w._verify_handoff_terminal_ancestry(
                    make_obs(handoff_argv, shell_birth_sec=250), ep, server_info, 41887, 47200, procs, 'ttys038',
                )
        # Codex leader MUST still require fd 1 on slave PTY (not relaxed like AGY)
        def agy_style_fds(native, pid, fd):
            if pid == 47200 and fd == 1:
                return ('/tmp/cli.log', 2, False, 0)
            return ('/dev/ttys038', 3, True, slave)
        with (patch.object(self.w.os, 'stat', return_value=fake_dev),
              patch.object(self.w.os, 'getsid', return_value=41887),
              patch.object(self.w.os, 'getpgid', side_effect=lambda p: 41887 if p == 41887 else 47200),
              patch.object(self.w, '_pty_node', side_effect=agy_style_fds),
              patch.object(self.w, '_paired_master', return_value=5)):
            proof = self.w._verify_handoff_terminal_ancestry(
                make_obs(handoff_argv), ep, server_info, 41887, 47200, procs, 'ttys038')
            self.assertEqual(proof['master_fd'], 5)
            for non_agy in (
                [{'pid': 47200, 'birth': [150, 0], 'pgid': 47200, 'agent_kind': 'codex', 'executable': '/usr/local/bin/codex'}],
                [{'pid': 47200, 'birth': [150, 0], 'pgid': 47200, 'executable': '/usr/local/bin/other'}],
            ):
                with self.assertRaises(ValueError):
                    self.w._verify_handoff_terminal_ancestry(
                        make_obs(handoff_argv), ep, server_info, 41887, 47200, non_agy, 'ttys038',
                    )

    def test_distinct_sid_in_reused_pane_preserves_previous_unknown(self):
        self.disconnect = True
        self.tick()
        path = self.home / self.m.LEDGER
        attempts = self.m.load(path)['attempts']
        item, = attempts.values()
        self.assertEqual(item['phase'], 'write_unknown')
        item['native']['sid'] = str(uuid.uuid4())
        item['processes'][0]['pid'] += 1
        old_key = self.m.event_key(item)
        self.w.atomic(path, dict(schema='ccc-agy-524-v1', attempts={old_key: item}))
        self.disconnect = False
        self.assertEqual(self.tick(), 'submitted')
        self.assertEqual(self.m.load(path)['attempts'][old_key], item)
        self.assertEqual(self.tick(), 'pending_no_replay')
        self.assertEqual(len(self.sends), 2)

    def test_moved_sid_retires_only_proven_unwritten_intent(self):
        class PowerLoss(BaseException):
            pass
        with patch.object(self.w, 'submit_with_fallback', side_effect=PowerLoss), self.assertRaises(PowerLoss):
            self.tick()
        path = self.home / self.m.LEDGER
        data = self.m.load(path)
        record, = data['attempts'].values()
        record['key'] = record['binding']['key'] = '/fixture.sock#p1'
        record['binding']['pane_id'] = 'p1'
        record['processes'][0]['pid'] += 1
        record['write_started_at'] = 1
        self.w.atomic(path, data)
        self.assertEqual(self.tick(), 'pending_no_replay')
        self.assertEqual(self.m.load(path), data)
        del record['write_started_at']
        self.w.atomic(path, data)
        self.assertEqual(self.tick(), 'recovered_before_write')
        self.assertEqual(self.tick(), 'different_original')
        self.assertFalse(self.sends)
        self.confirm('manual')
        self.paint(12)
        self.assertEqual(self.tick(), 'submitted')
        self.assertEqual(len(self.sends), 1)
        self.assertEqual(len(self.m.load(path)['attempts']), 2)

    def test_reused_terminal_new_sid_retires_only_zero_request_intent(self):
        class PowerLoss(BaseException):
            pass
        with patch.object(self.w, 'submit_with_fallback', side_effect=PowerLoss), self.assertRaises(PowerLoss):
            self.tick()
        path = self.home / self.m.LEDGER
        data = self.m.load(path)
        record, = data['attempts'].values()
        record['native']['sid'] = str(uuid.uuid4())
        record['trajectory'] = str(uuid.uuid4())
        old_key = self.m.event_key(record)
        original_key = next(iter(data['attempts']))
        del data['attempts'][original_key]
        data['attempts'][old_key] = record
        self.w.atomic(path, data)
        self.assertEqual(self.tick(), 'submitted')
        self.assertEqual(self.m.load(path)['attempts'][old_key]['phase'], 'prewrite_refused')
        self.assertEqual(len(self.sends), 1)

    def test_unrelated_pane_intent_is_unchanged(self):
        class PowerLoss(BaseException):
            pass
        with patch.object(self.w, 'submit_with_fallback', side_effect=PowerLoss), self.assertRaises(PowerLoss):
            self.tick()
        path = self.home / self.m.LEDGER
        record, = self.m.load(path)['attempts'].values()
        record['native']['sid'] = str(uuid.uuid4())
        record['key'] = record['binding']['key'] = '/fixture.sock#p1'
        record['binding']['pane_id'] = 'p1'
        other = self.m.event_key(record)
        self.w.atomic(path, dict(schema='ccc-agy-524-v1', attempts={other: record}))
        self.assertEqual(self.tick(), 'submitted')
        self.assertEqual(self.m.load(path)['attempts'][other], record)
        self.assertEqual(len(self.sends), 1)

    def test_stale_unknown_write_is_not_retired_for_new_sid(self):
        self.disconnect = True
        self.tick()
        path = self.home / self.m.LEDGER
        data = self.m.load(path)
        record, = data['attempts'].values()
        record['native']['sid'] = str(uuid.uuid4())
        record['trajectory'] = str(uuid.uuid4())
        old_key = self.m.event_key(record)
        original_key = next(iter(data['attempts']))
        del data['attempts'][original_key]
        data['attempts'][old_key] = record
        self.w.atomic(path, data)
        self.disconnect = False
        self.assertEqual(self.tick(), 'submitted')
        self.assertEqual(self.m.load(path)['attempts'][old_key]['phase'], 'write_unknown')

    def test_missing_adopted_ledger_without_marker_stays_held(self):
        self.g.agy_ledger_required = True
        snap = dict(panel_inventory=[self.row], input_operations=4)
        self.m.step(self.g, snap, self.home, self.w)
        self.assertEqual(snap['agy_524'].get('hold'), 'ledger_unavailable')
        self.assertEqual(snap['input_operations'], 4)
        self.assertFalse(self.sends)
        self.assertFalse((self.home / self.m.LEDGER).exists())

    def test_double_loss_after_first_use_in_same_process(self):
        self.assertEqual(self.tick(), 'submitted')
        for name in (self.m.LEDGER, self.m.LEDGER + '.initialized'):
            (self.home / name).unlink()
        snap = dict(panel_inventory=[self.row])
        self.m.step(self.g, snap, self.home, self.w)
        self.assertEqual(snap['agy_524'].get('hold'), 'ledger_unavailable')
        self.assertEqual(len(self.sends), 1)

    def test_clean_intent_recovers_but_uncertain_write_stays_held(self):
        path = self.home / self.m.LEDGER
        class StopBeforeWrite(BaseException):
            pass
        def end(*args, **kw):
            raise StopBeforeWrite()
        with patch.object(self.w, 'submit_with_fallback', end), self.assertRaises(StopBeforeWrite):
            self.tick()
        data = self.m.load(path)
        item, = data['attempts'].values()
        self.assertEqual(item['phase'], 'intent')
        item['write_started_at'] = 1
        self.w.atomic(path, data)
        self.assertEqual(self.tick(), 'pending_no_replay')
        del item['write_started_at']
        self.w.atomic(path, data)
        self.assertEqual(self.tick(), 'recovered_before_write')
        self.assertEqual(self.tick(), 'refusal_backoff')
        self.assertFalse(self.sends)

    def test_conflicting_secondary_message(self):
        line = 'E0101 12:02:03.123457 100 errorreport.go:282] '
        initial = self.log.read_text()
        secondary = self.error[len(self.m.PREFIX):]
        self.log.write_text(initial + line + secondary.replace('generating and executing',
                            'pre-invocation hook: context summarization') + '\n')
        self.assertEqual(self.tick(), 'no_current_native_524')
        self.assertFalse(self.sends)
        self.log.write_text(initial + line + secondary + '\n')
        self.assertEqual(self.tick(), 'submitted')

    def test_receipt_requires_uninterrupted_submit(self):
        self.assertEqual(self.tick(), 'submitted')
        prefix = self.log.read_text()
        self.confirm()
        fwd = ('I' + self.receipt_clock + '  100 conversation_manager.go:19] Forwarding user message to '
               'conversation ' + self.sid + ' (items=1, media=0)\n')
        send = fwd.replace('conversation_manager.go', 'server.go').replace('Forwarding', 'Sending')
        for intervening in (self.submit.replace('status:OK', 'status:FAILED'),
                            'E0101 12:02:04.000000  100 errorreport.go:1] other error\n',
                            send.replace(self.sid, str(uuid.uuid4())), send + fwd, fwd + fwd):
            self.log.write_text(prefix + intervening + self.receipt_submit)
            self.assertEqual(self.tick(), 'pending_no_replay')
        self.log.write_text(prefix + fwd + send + self.receipt_submit)
        self.assertEqual(self.tick(), 'native_received')
        self.assertEqual(len(self.sends), 1)

    def test_server_sending_zero_tags_preserves_source_and_cardinality(self):
        msg = 'Sending user message to conversation ' + self.sid + ' (items=1, media=0, tags=0)'
        send = 'I0101 12:02:04.000000  100 server.go:19] ' + msg + '\n'
        fwd = send.replace('server.go', 'conversation_manager.go').replace('Sending', 'Forwarding')
        old = send.replace(', tags=0', '')
        for line in (send, old, fwd.replace(', tags=0', ''),
                     send.replace('media=0, tags=0', 'tags=0, media=0')):
            with self.subTest(accepted=line):
                event, = self.m.log_events(line.encode())
                self.assertEqual(event[1:3], ('prefix', ('Sending' if 'Sending' in line else 'Forwarding', self.sid)))
        for line in (fwd, 'E' + send[1:], send.replace('server.go', 'conversation_manager.go'),
                     send.replace('items=1', 'items=2'), send.replace('media=0', 'media=1'),
                     send.replace('tags=0', 'tags=1'), send.replace('tags=0', 'tags=00'),
                     send.replace('tags=0', 'tags=0, tags=0'), send.replace('tags=0', 'tags=0, other=0'),
                     send.replace('items=1, ', ''), send.replace('media=0, ', ''),
                     send.replace(', tags', ',  tags'),
                     send.replace('tags=0', 'tags=0 ')):
            with self.subTest(rejected=line):
                event, = self.m.log_events(line.encode())
                self.assertEqual(event[1], 'veto')

    def test_updated_server_receipt_reconciles_once_without_replay(self):
        self.assertEqual(self.tick(), 'submitted')
        prefix = self.log.read_text()
        self.confirm()
        fwd = ('I' + self.receipt_clock + '  100 conversation_manager.go:19] Forwarding user message to '
               'conversation ' + self.sid + ' (items=1, media=0)\n')
        send = fwd.replace('conversation_manager.go', 'server.go').replace('Forwarding', 'Sending')
        send = send.replace('media=0)', 'media=0, tags=0)')
        for other in (send.replace(self.sid, str(uuid.uuid4())), send + send, send + fwd,
                      send.replace('tags=0', 'tags=1'), fwd.replace('media=0)', 'media=0, tags=0)') + send):
            self.log.write_text(prefix + other + self.receipt_submit)
            self.assertEqual(self.tick(), 'pending_no_replay')
        self.log.write_text(prefix + fwd + send + self.receipt_submit)
        self.assertEqual(self.tick(), 'native_received')
        self.tick()
        self.assertEqual(len(self.sends), 1)

    def test_progress_must_retain_prior_record(self):
        self.assertEqual(self.tick(), 'submitted')
        self.confirm()
        self.assertEqual(self.tick(), 'native_received')
        data = self.m.load(self.home / self.m.LEDGER)['attempts']
        step = dict(step_index=12, type='GENERIC', source='MODEL', status='DONE')
        text = self.transcript.read_text() + json.dumps(step) + '\n'
        for content, expected in ((text, 0), (text.replace('USER_INPUT', 'USER_OTHER', 1), 15)):
            self.transcript.write_text(content)
            proof = self.m.native(dict(argv=self.argv), self.files)
            self.assertEqual(self.m.consecutive_backoff_seconds(data, self.sid, proof[3], proof[1])[0], expected)

    def test_missing_prior_ledger_cannot_issue_another_payload(self):
        self.assertEqual(self.tick(), 'submitted')
        (self.home / self.m.LEDGER).unlink()
        snap = dict(panel_inventory=[self.row], input_operations=3)
        self.m.step(self.g, snap, self.home, self.w)
        self.assertEqual(snap['agy_524'].get('hold'), 'ledger_unavailable')
        self.assertEqual(len(self.sends), 1)

    def test_legacy_ledger_is_marked_without_overwriting_attempts(self):
        self.assertEqual(self.tick(), 'submitted')
        marker = self.home / (self.m.LEDGER + '.initialized')
        marker.unlink()
        path = self.home / self.m.LEDGER
        before = path.stat().st_ino, path.read_bytes()
        self.assertEqual(self.tick(), 'pending_no_replay')
        self.assertTrue(marker.is_file())
        self.assertEqual(before, (path.stat().st_ino, path.read_bytes()))
        self.w.atomic(path, dict(schema='ccc-agy-524-v1', attempts={}))
        snap = dict(panel_inventory=[self.row], input_operations=3)
        self.m.step(self.g, snap, self.home, self.w)
        self.assertEqual(snap['agy_524']['hold'], 'ledger_unavailable')
        self.assertEqual(len(self.sends), 1)

    def sequence_fixture(self, *, burst=False, summary=False):
        from datetime import datetime, timezone, timedelta
        start = datetime(2024, 1, 1, 12, 0, 0)

        def at(seconds):
            return start + timedelta(seconds=seconds)

        def step(index, seconds, kind, source, status='DONE'):
            stamp = at(seconds).astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
            return dict(step_index=index, created_at=stamp, type=kind, source=source, status=status)

        def failure(seconds, stage):
            stamp = at(seconds).strftime('%m%d %H:%M:%S')
            return f'E{stamp}.123456  100 errorreport.go:282] {stage}\n'

        first = self.error
        if summary:
            self.error = first.replace('generating and executing', 'pre-invocation hook: context summarization')
        rows = [step(1, 0, 'USER_INPUT', 'USER_EXPLICIT'), step(2, 10, 'GENERIC', 'MODEL', 'RUNNING'),
                step(4, 30, 'SYSTEM_MESSAGE', 'SYSTEM'), step(5, 31, 'PLANNER_RESPONSE', 'MODEL')]
        errors = [failure(30, first)]
        if burst:
            seconds = (11, 14, 17, 22, 30)
            errors[:0] = [failure(i, first) for i in (11, 14, 17, 22, 26)]
            notices = []
            for n, when in enumerate(seconds, 4):
                notice = step(n, 30, 'SYSTEM_MESSAGE', 'SYSTEM')
                timestamp = at(when).astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
                notice['content'] = (
                    'The following is a <SYSTEM_MESSAGE> not actually sent by the user. '
                    'It is provided by the system as important information to pay attention to.\n\n'
                    '<SYSTEM_MESSAGE>\n[Message] timestamp=' + timestamp + ' sender=system '
                    'priority=MESSAGE_PRIORITY_HIGH content=The subagent test with id "'
                    + str(uuid.uuid4()) + '" encountered an error and has either stopped or failed '
                    'to start execution: ' + first + '\n</SYSTEM_MESSAGE>')
                notices.append(notice)
            rows = rows[:2] + notices + [dict(rows[3], step_index=9)]
        else:
            rows += [step(7, 40, 'SYSTEM_MESSAGE', 'SYSTEM'), step(8, 42, 'GENERIC', 'MODEL')]
            errors.append(failure(40, first))
        errors.append(failure(60, self.error))
        self.paint(rows[-1]['step_index'] + 1, wrap=summary)
        self.write_sequence(rows, errors)
        return rows, errors

    def write_sequence(self, rows, errors):
        self.transcript.write_text(''.join(json.dumps(row) + '\n' for row in rows))
        self.log.write_text(self.submit + ''.join(errors))

    def test_sequence_one_input_then_receipt(self):
        self.sequence_fixture()
        self.assertEqual(self.tick(), 'submitted')
        self.assertEqual(self.tick(), 'pending_no_replay')
        self.confirm()
        self.assertEqual(self.tick(), 'native_received')
        self.tick()
        self.assertEqual(self.sends, [('agent.prompt', '任务请继续')])

    def test_sequence_burst_then_summary_fallback(self):
        self.sequence_fixture(burst=True, summary=True)
        self.fallback = True
        self.assertEqual(self.tick(), 'submitted')
        self.confirm()
        self.assertEqual(self.tick(), 'native_received')
        self.assertEqual(self.sends, [('pane.send_input', '任务请继续')])

    def test_sequence_does_not_cross_veto_submit_or_stale_card(self):
        rows, errors = self.sequence_fixture()
        for change in (errors[0].replace('524', '503'), errors[0].replace('[]', '[1]'),
                       self.submit.replace('status:OK', 'status:NO'), self.submit.replace(self.sid, str(uuid.uuid4())),
                       self.submit.replace(self.tid, str(uuid.uuid4())),
                       'I0101 12:00:36.000000  100 server.go:1] Sending user message to conversation '
                       + self.sid + ' (items=1, media=0)\n'):
            with self.subTest(change=change):
                self.write_sequence(rows, [errors[0], change] + errors[1:])
                self.tick()
                self.assertFalse(self.sends)
        for mismatch in (errors[-1].replace('generating and executing', 'pre-invocation hook: context summarization'),
                         errors[-1].replace('12:01:00', '12:00:41'), errors[1]):
            self.write_sequence(rows, errors[:-1] + [mismatch])
            self.tick()
            self.assertFalse(self.sends)
        self.write_sequence(rows, errors)
        self.frame = self.frame.replace('-9', '-8')
        self.tick()
        self.assertFalse(self.sends)

    def test_sequence_requires_timed_system_wakes_and_completed_model_work(self):
        rows, errors = self.sequence_fixture()
        for n, change in [(0, {'source': 'SYSTEM'}), (0, {'created_at': rows[1]['created_at']}),
                          (1, {'created_at': 'bad'}), (2, {'type': 'GENERIC'}), (2, {'status': 'RUNNING'}),
                          (2, {'source': 'MODEL'}), (2, {'step_index': 3}), (2, {'created_at': rows[3]['created_at']}),
                          (3, {'status': 'RUNNING'}), (3, {'type': 'USER_INPUT'}), (4, {'step_index': 6}),
                          (5, {'status': 'RUNNING'}), (5, {'source': 'USER'}), (5, {'step_index': True})]:
            with self.subTest(row=n, change=change):
                other = list(rows)
                other[n] = dict(rows[n], **change)
                self.write_sequence(other, errors)
                self.tick()
                self.assertFalse(self.sends)
        for subset in (rows[1:], rows[:2] + rows[3:]):
            self.write_sequence(subset, errors)
            self.tick()
            self.assertFalse(self.sends)

    def test_sequence_unmatched_batch_or_early_progress(self):
        rows, errors = self.sequence_fixture(burst=True)
        for old, new in [('sender=system', 'sender=user'), ('524', '503'),
                         ('generating and executing', 'pre-invocation hook: context summarization')]:
            other = list(rows)
            other[3] = dict(rows[3], content=rows[3]['content'].replace(old, new))
            self.write_sequence(other, errors)
            self.tick()
            self.assertFalse(self.sends)
        self.write_sequence(rows, errors[:1] + errors)
        self.tick()
        self.assertFalse(self.sends)
        self.write_sequence(rows, errors[:4] + errors[5:])
        self.tick()
        self.assertFalse(self.sends)
        for notice in rows[2:-1]:
            notice['content'] = 'unrelated message'
        self.write_sequence(rows, errors)
        self.tick()
        self.assertFalse(self.sends)
        rows, errors = self.sequence_fixture()
        rows[-2]['created_at'] = rows[-2]['created_at'].replace('Z', '.010Z')
        rows[-1]['created_at'] = rows[-2]['created_at'].replace('.010', '.050')
        self.write_sequence(rows, errors)
        self.tick()
        self.assertFalse(self.sends)

    def test_sequence_prewrite_draft_and_changed_history(self):
        rows, errors = self.sequence_fixture()
        original = self.request

        def edit(*args, **kwargs):
            if args[2] == 'agent.prompt':
                rows[1]['content'] = 'changed intermediate step'
                self.write_sequence(rows, errors)
            return original(*args, **kwargs)

        with patch.object(self.w, 'request', edit):
            self.assertEqual(self.tick(), 'changed_before_write')
        self.assertFalse(self.sends)
        self.frame = self.frame.replace('>', '> draft')
        self.assertEqual(self.tick(), 'draft_or_unknown')
        self.assertFalse(self.sends)

    def test_sequence_unknown_never_falls_back(self):
        self.sequence_fixture(burst=True)
        self.disconnect = True
        self.tick()
        self.assertEqual(self.tick(), 'pending_no_replay')
        self.confirm('other text')
        self.assertEqual(self.tick(), 'pending_no_replay')
        self.assertEqual(self.sends, [('agent.prompt', '任务请继续')])

    def test_sequence_rejects_unresolved_last_step(self):
        rows, errors = self.sequence_fixture()
        for kind, source, status in [('GENERIC', 'MODEL', 'RUNNING'), ('GENERIC', 'MODEL', 'ERROR'),
                                     ('TOOL_CALL', 'MODEL', 'RUNNING'), ('TOOL_CALL', 'MODEL', 'DONE'),
                                     ('ERROR_MESSAGE', 'SYSTEM', 'DONE'), ('SYSTEM_MESSAGE', 'SYSTEM', 'DONE')]:
            with self.subTest(kind=kind, source=source, status=status):
                self.paint(10)
                self.write_sequence(rows + [dict(rows[-1], step_index=9, type=kind, source=source,
                                                 status=status)], errors)
                with self.assertRaisesRegex(self.m.Hold, '^unproven_524_sequence$'):
                    self.m.candidate(self.g, self.ep, self.row, self.w)
                self.assertFalse(self.sends)

    def test_sequence_rejects_unmatched_system_error_notices(self):
        batch, _ = self.sequence_fixture(burst=True)
        rows, errors = self.sequence_fixture()
        for status in ('503', '524'):
            with self.subTest(status=status):
                notice = dict(batch[2], step_index=8, created_at=rows[-1]['created_at'],
                              content=batch[2]['content'].replace('524', status))
                self.paint(10)
                self.write_sequence(rows[:-1] + [notice, dict(rows[-1], step_index=9)], errors)
                with self.assertRaisesRegex(self.m.Hold, '^unproven_524_sequence$'):
                    self.m.candidate(self.g, self.ep, self.row, self.w)
                self.assertFalse(self.sends)

    def test_sequence_same_second_ambiguous_parent(self):
        rows, errors = self.sequence_fixture(burst=True)
        errors[4] = errors[4].replace('12:00:26', '12:00:30')
        errors[5] = errors[5].replace('.123456', '.999999')
        self.write_sequence(rows, errors)
        self.assertEqual(self.tick(), 'unproven_524_sequence')
        self.assertFalse(self.sends)

    def test_sequence_running_before_next_failure_with_completed_work(self):
        rows, errors = self.sequence_fixture()
        # An interrupted intermediate step may remain RUNNING. A completed
        # MODEL step must still precede the next gap and end the whole chain.
        rows.insert(4, dict(rows[3], step_index=6, type='GENERIC', status='RUNNING'))
        rows[-2]['step_index'] = 8
        rows[-1]['step_index'] = 9
        self.paint(10)
        self.write_sequence(rows, errors)
        self.assertEqual(self.tick(), 'submitted')
        self.assertEqual(self.sends, [('agent.prompt', '任务请继续')])

    def test_status_tray_timer_and_tasks_footer_allowed_and_unsafe_tray_refused(self):
        rule = color(8, '─' * 60)
        timer_row = '  \x1b[0m\x1b[38;5;3m●\x1b[0m [23:00:26] \x1b[0m\x1b[38;5;12m5m timer\x1b[0m \x1b[0m\x1b[38;5;3mrunning\x1b[0m'
        subagent_row = '  \x1b[0m\x1b[38;5;220m●\x1b[0m Agent(self: Judge)\x1b[0m\x1b[38;5;8m · Gemini 4 Neon\x1b[0m'
        card = [color(1, '⚠ ' + self.error), color(8, 'Error ID: ' + self.tid + '-10'), '']
        # Positive 1: timer status tray + · 1 task(s) · /tasks footer layout
        self.frame = '\r\n'.join(card + [
            rule, color(12, '>'), rule, timer_row, rule,
            color(8, '? for shortcuts    ') + '\x1b[2mGemini 4 Neon · medium · 1 task(s) · /tasks\x1b[0m',
        ])
        self.assertEqual(self.m.screen(self.frame), ('generation', self.tid, 10))
        # Positive 2: 1-line status tray with plain footer (no · 1 task(s)) & multi-line subagent tray
        for tray, footer_extra in (
            ([timer_row], ''),
            ([timer_row, subagent_row], ' · 1 task(s) · /tasks · 1 subagent(s)'),
        ):
            frame = '\r\n'.join(card + [
                rule, color(12, '>'), rule, *tray, rule,
                color(8, '? for shortcuts    ') + f'\x1b[2mGemini 4 Neon · medium{footer_extra}\x1b[0m',
            ])
            self.assertEqual(self.m.screen(frame), ('generation', self.tid, 10))
        # Negative 1: draft inside composer above tray MUST still be refused
        draft_frame = '\r\n'.join(card + [
            rule, color(12, '> unsent'), rule, timer_row, rule,
            color(8, '? for shortcuts    ') + '\x1b[2mGemini 4 Neon · medium · 1 task(s) · /tasks\x1b[0m',
        ])
        with self.assertRaisesRegex(self.m.Hold, '^draft_or_unknown$'):
            self.m.screen(draft_frame)
        # Negative 2: uncolored interactive menu OR same-color confirmation prompt inside tray MUST be refused
        for bad_row in (
            '❯ 1. Yes',
            '  \x1b[0m\x1b[38;5;3m●\x1b[0m Confirm destructive action? [y/N]',
            '  \x1b[0m\x1b[38;5;3m●\x1b[0m Waiting for approval',
        ):
            bad_tray = '\r\n'.join(card + [
                rule, color(12, '>'), rule, bad_row, rule,
                color(8, '? for shortcuts    ') + '\x1b[2mGemini 4 Neon · medium · 1 task(s) · /tasks\x1b[0m',
            ])
            with self.assertRaisesRegex(self.m.Hold, '^draft_or_unknown$'):
                self.m.screen(bad_tray)
        # Negative 3: esc to cancel footer with tray MUST be refused
        busy_frame = '\r\n'.join(card + [
            rule, color(12, '>'), rule, timer_row, rule,
            color(8, 'esc to cancel      ') + '\x1b[2mGemini 4 Neon · medium · 1 task(s) · /tasks\x1b[0m',
        ])
        with self.assertRaisesRegex(self.m.Hold, '^busy_or_dialog$'):
            self.m.screen(busy_frame)
        # End-to-end submission works with timer status tray frame
        self.assertEqual(self.tick(), 'submitted')
        self.assertEqual(self.sends, [('agent.prompt', '任务请继续')])

    def test_artifact_banner_above_composer_allowed_and_plain_text_refused(self):
        rule = color(8, '─' * 60)
        card = [color(1, '⚠ ' + self.error), color(8, 'Error ID: ' + self.tid + '-10'), '']
        footer = color(8, '? for shortcuts    ') + '\x1b[2mGemini 4 Neon · medium\x1b[0m'
        for banner in (
            '          \x1b[0m\x1b[1m\x1b[38;5;3m1 artifact · /artifact to review\x1b[0m',
            '          \x1b[0m\x1b[1m\x1b[38;5;3m3 artifacts · /artifact to review\x1b[0m',
        ):
            frame = '\r\n'.join(card + [banner, rule, color(12, '>'), rule, footer])
            self.assertEqual(self.m.screen(frame), ('generation', self.tid, 10))
        # Uncolored or arbitrary text above composer must NOT be skipped
        for bad in (
            '          1 artifact · /artifact to review',
            '  Normal reply text after old error',
        ):
            frame = '\r\n'.join(card + [bad, rule, color(12, '>'), rule, footer])
            with self.assertRaisesRegex(self.m.Hold, '^no_latest_error_id$'):
                self.m.screen(frame)

    def test_telemetry_over_4mb_expands_to_32mb_lookback(self):
        noise = 'E0101 12:01:00.000000 71 client.go:148] Post "https://play.googleapis.com/log": dial tcp: no such host\n'
        # Case 1: ~4.3 MiB of telemetry between submit and 524 (> 4 MiB default tail)
        filler = noise * 43000
        err_line = 'E0101 12:02:03.123456    100 errorreport.go:282] ' + self.error + '\n'
        self.log.write_text(self.submit + filler + err_line)
        self.assertGreater(self.log.stat().st_size, self.m.LOG_TAIL_LIMIT)
        self.assertEqual(self.tick(), 'submitted')
        # Case 2: ~4.5 MiB of telemetry appended AFTER 524 and BEFORE receipt arrives -> receipt MUST still verify!
        with self.log.open('a') as f:
            f.write(noise * 45000)
        self.confirm()
        self.assertEqual(self.tick(), 'native_received')
        self.assertEqual(self.sends, [('agent.prompt', '任务请继续')])

    def test_telemetry_over_4mb_after_524_before_detection_still_submits(self):
        noise = 'E0101 12:03:00.000000 71 client.go:148] Post "https://play.googleapis.com/log": dial tcp: no such host\n'
        err_line = 'E0101 12:02:03.123456    100 errorreport.go:282] ' + self.error + '\n'
        # ~4.5 MiB of telemetry written AFTER the 524 error -> 4 MiB tail has ZERO events!
        self.log.write_text(self.submit + err_line + noise * 45000)
        self.assertGreater(self.log.stat().st_size, self.m.LOG_TAIL_LIMIT)
        self.assertEqual(self.tick(), 'submitted')
        self.assertEqual(self.sends, [('agent.prompt', '任务请继续')])

    def test_config_pinned_502_ssl_eof_allowlist(self):
        prefix = 'relay-proxy: cannot reach upstream.example: '
        msg = (
            'agent executor error: generating and executing: Error 502, '
            f'Message: {prefix}EOF occurred in violation of protocol (_ssl.c:1129), '
            'Status: UNAVAILABLE, Details: []'
        )
        # Wrapped across 3 lines like an 80-col terminal
        rule = '─' * 60
        footer = '? for shortcuts                 Gemini 3.1 Pro · medium'
        card = [
            color(1, '⚠ ' + msg[:70]),
            color(1, msg[70:140]),
            color(1, msg[140:]),
            color(8, f'Error ID: {self.tid}-10'),
            '',
            rule,
            color(12, '>'),
            rule,
            footer,
        ]
        wrapped_frame = '\r\n'.join(card)
        # 1. Default empty config MUST reject 502 SSL EOF
        with self.assertRaisesRegex(self.m.Hold, '^outside_524_allowlist$'):
            self.m.screen(wrapped_frame)
        # 2. Pinned prefix accepts wrapped screen()
        self.assertEqual(
            self.m.screen(wrapped_frame, (prefix,)),
            ('generation_502_eof', self.tid, 10),
        )
        summary = msg.replace('generating and executing', 'pre-invocation hook: context summarization')
        self.assertEqual(self.m.match_allowed(summary, (prefix,)), 'summary_502_eof')
        # 3. Unknown prefix, stage or cause still cannot authorize input.
        for bad_msg in (
            'agent executor error: generating and executing: Error 502, Message: other-relay: EOF occurred in violation of protocol (_ssl.c:1129), Status: UNAVAILABLE, Details: []',
            f'agent executor error: unknown stage: Error 502, Message: {prefix}EOF occurred in violation of protocol (_ssl.c:1129), Status: UNAVAILABLE, Details: []',
            f'agent executor error: generating and executing: Error 502, Message: {prefix}connection reset by peer, Status: UNAVAILABLE, Details: []',
        ):
            bad_frame = '\r\n'.join([
                color(1, '⚠ ' + bad_msg),
                color(8, f'Error ID: {self.tid}-10'),
                '',
                rule,
                color(12, '>'),
                rule,
                footer,
            ])
            with self.assertRaisesRegex(self.m.Hold, '^outside_524_allowlist$'):
                self.m.screen(bad_frame, (prefix,))
        # 4. End-to-end submission + native receipt with guard_config["agy_502_eof_prefixes"]
        self.g.guard_config['agy_502_eof_prefixes'] = [prefix]
        self.frame = wrapped_frame
        self.log.write_text(
            self.submit
            + 'E0101 12:02:03.123456    100 errorreport.go:282] ' + msg + '\n'
            + 'E0101 12:02:03.123500    100 errorreport.go:283] ' + msg[len(self.m.PREFIX):] + '\n'
        )
        self.assertEqual(self.tick(), 'submitted')
        self.confirm()
        self.assertEqual(self.tick(), 'native_received')
        self.assertEqual(self.sends, [('agent.prompt', '任务请继续')])


    def test_word_wrap_space_drop_on_502_and_524_cards(self):
        prefix = 'relay-proxy: cannot reach upstream.example: '
        rule = '─' * 60
        footer = '? for shortcuts                 Gemini 4 Neon · medium'
        # Exact Ink word-wrap where trailing space between "protocol" and "(_ssl.c:1129)" is dropped
        frame_502 = '\r\n'.join([
            color(1, f'⚠ agent executor error: generating and executing: Error 502, Message: {prefix}EOF occurred in violation of protocol'),
            color(1, '(_ssl.c:1129), Status: UNAVAILABLE, Details: []'),
            color(8, f'Error ID: {self.tid}-10'),
            '',
            rule,
            color(12, '>'),
            rule,
            footer,
        ])
        self.assertEqual(
            self.m.screen(frame_502, (prefix,)),
            ('generation_502_eof', self.tid, 10),
        )
        # Mixed word-wrap (' ') + hard-wrap ('') on 524 card
        frame_524 = '\r\n'.join([
            color(1, '⚠ agent executor error: generating and'),
            color(1, 'executing: Error 524, Message: , Status: 524 Origin Time-'),
            color(1, 'out, Details: []'),
            color(8, f'Error ID: {self.tid}-10'),
            '',
            rule,
            color(12, '>'),
            rule,
            footer,
        ])
        self.assertEqual(self.m.screen(frame_524), ('generation', self.tid, 10))

    def test_feedback_survey_dismissal_and_negative_dialogs(self):
        prefix = 'relay-proxy: cannot reach upstream.example: '
        msg = (
            'agent executor error: generating and executing: Error 502, '
            f'Message: {prefix}EOF occurred in violation of protocol (_ssl.c:1129), '
            'Status: UNAVAILABLE, Details: []'
        )
        footer = '? for shortcuts                 Gemini 4 Neon · medium'
        survey_frame = '\r\n'.join([
            color(1, f'⚠ agent executor error: generating and executing: Error 502, Message: {prefix}EOF occurred in violation of protocol'),
            color(1, '(_ssl.c:1129), Status: UNAVAILABLE, Details: []'),
            color(8, f'Error ID: {self.tid}-10'),
            '',
            self.m.SURVEY_LINE1_RAW,
            self.m.SURVEY_LINE2_RAW,
            '',
            footer,
        ])
        self.assertEqual(
            self.m.screen_survey(survey_frame, (prefix,)),
            ('generation_502_eof', self.tid, 10),
        )
        # Unstyled survey or non-allowlisted error MUST NOT match
        bad_survey = survey_frame.replace(self.m.SURVEY_LINE2_RAW, ' [1] Good  [2] Fine  [3] Bad  [0] Skip')
        self.assertIsNone(self.m.screen_survey(bad_survey, (prefix,)))
        self.assertIsNone(self.m.screen_survey(survey_frame))  # default empty prefix rejects 502
        # End-to-end panel() dismisses survey via single '0' key when allowlisted 502 is proven
        self.g.guard_config['agy_502_eof_prefixes'] = [prefix]
        self.frame = survey_frame
        self.log.write_text(
            self.submit
            + 'E0101 12:02:03.123456    100 errorreport.go:282] ' + msg + '\n'
        )
        self._survey_transport()
        self.assertEqual(self.tick(), 'survey_submitted')
        self.assertEqual(self.sent_keys, [{'pane_id': 'p3', 'keys': ['0']}])
        self.assertEqual(self.tick(), 'survey_pending_no_replay')
        self.assertEqual(len(self.sent_keys), 1)
        self.assertFalse(self.sends)

    def test_survey_key_is_not_a_text_paste_and_unknown_writes_never_replay(self):
        def lost():
            raise ConnectionError('missing response')
        self._survey_524(on_key=lost)
        self.assertEqual(self.tick(), 'evidence_unavailable_ConnectionError')
        self.assertEqual(self.sent_keys, [dict(pane_id='p3', keys=['0'])])
        record = self.m.load(self.home/self.m.LEDGER)
        item, = record['surveys'].values()
        self.assertEqual(item['phase'], 'write_unknown')
        self.assertEqual(item['params'], dict(pane_id='p3', text='0', keys=[]))
        self.assertEqual(item['wire_params'], self.sent_keys[0])
        self.assertEqual(self.tick(), 'survey_pending_no_replay')
        for draft in ('0', '00', ' 0', '0  ', 'untouched'):
            self.frame = self.empty_frame.replace('>', '> ' + draft)
            self.assertEqual(self.tick(), 'draft_or_unknown')
        self.assertFalse(self.sends)
        self.assertEqual(len(self.sent_keys), 1)

    def test_survey_legacy_receipts_readable_but_never_resent(self):
        self._survey_524()
        self.assertEqual(self.tick(), 'survey_submitted')
        path = self.home/self.m.LEDGER
        data = self.m.load(path)
        item, = data['surveys'].values()
        self.assertEqual(item.pop('wire_params'), dict(pane_id='p3', keys=['0']))
        path.write_text(json.dumps(data))
        self.assertEqual(self.m.load(path), data)
        self.assertEqual(self.tick(), 'survey_pending_no_replay')
        self.assertEqual(len(self.sent_keys), 1)
        self.assertFalse(self.sends)

    def test_survey_wire_shape_bound_to_pane_and_one_digit(self):
        self._survey_524()
        self.assertEqual(self.tick(), 'survey_submitted')
        path = self.home/self.m.LEDGER
        data = self.m.load(path)
        item, = data['surveys'].values()
        for bad in (None, {}, dict(pane_id='p4', keys=['0']), dict(pane_id='p3', keys=[0]),
                    dict(pane_id='p3', keys=['0', 'enter']), dict(pane_id='p3', keys=['enter']),
                    dict(pane_id='p3', keys=['0'], text='0')):
            with self.subTest(bad=bad):
                item['wire_params'] = bad
                path.write_text(json.dumps(data))
                with self.assertRaisesRegex(self.m.Hold, 'invalid_survey'):
                    self.m.load(path)
        self.assertEqual(len(self.sent_keys), 1)
        self.assertFalse(self.sends)

    def _survey_transport(self, *, on_key=None):
        """Keep real request/admission for writes. The peer and the terminal are synthetic."""
        import os
        import stat
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.sent_keys = []
        self.g.scope = SimpleNamespace(birth=lambda pid: [7, 8])
        self.row['server'].update(socket_device=10, socket_inode=20, birth=[7, 8])
        factory = stack.enter_context(patch.object(self.w.socket, 'socket'))
        peer = factory.return_value.__enter__.return_value
        peer.getsockopt.return_value = (123).to_bytes(4, sys.byteorder, signed=True)
        def send(raw):
            envelope = json.loads(raw)
            self.assertEqual(envelope['method'], 'pane.send_input')
            self.sent_keys.append(envelope['params'])
            ledger = self.m.load(self.home / self.m.LEDGER)
            self.assertFalse(ledger['attempts'])
            item, = ledger['surveys'].values()
            self.assertEqual((item['phase'], item['input_operations'], item['wire_requests']),
                             ('write_unknown', 1, 1))
            self.assertEqual(item.get('wire_params', item['params']), envelope['params'])
            peer.recv.return_value = (json.dumps(dict(id=envelope['id'], result={})) + '\n').encode()
            if on_key:
                on_key()
        peer.sendall.side_effect = send
        fixture = SimpleNamespace(st_mode=stat.S_IFSOCK, st_uid=os.getuid(), st_dev=10, st_ino=20)
        real_lstat = Path.lstat
        stack.enter_context(patch.object(Path, 'lstat', lambda path: fixture if str(path) == '/fixture.sock'
                                         else real_lstat(path)))
        def route(ep, srv, method, params, scope, **kwargs):
            if method == 'pane.send_input':
                return self.transport(ep, srv, method, params, scope, **kwargs)
            return self.request(ep, srv, method, params, scope, **kwargs)
        self.w.request = route
        self.empty_frame = self.frame

    def _survey_524(self, **kwargs):
        self._survey_transport(**kwargs)
        lines = self.frame.split('\r\n')
        self.frame = '\r\n'.join(lines[:3] + [self.m.SURVEY_LINE1_RAW, self.m.SURVEY_LINE2_RAW, '', lines[-1]])

    def test_survey_unknown_restart_and_next_cycle_empty_only(self):
        def disconnect():
            raise ConnectionError('lost reply')
        self._survey_524(on_key=disconnect)
        self.assertEqual(self.tick(), 'evidence_unavailable_ConnectionError')
        self.g = SimpleNamespace(**vars(self.g))
        self.assertEqual(self.tick(), 'survey_pending_no_replay')
        self.assertEqual(len(self.sent_keys), 1)
        self.frame = self.empty_frame.replace('>', '> 0')
        self.assertEqual(self.tick(), 'draft_or_unknown')
        self.assertFalse(self.sends)
        self.frame = self.empty_frame
        self.assertEqual(self.tick(), 'submitted')
        self.confirm()
        self.assertEqual(self.tick(), 'native_received')
        self.assertEqual(self.sends, [('agent.prompt', self.m.PROMPT)])
        self.assertEqual(len(self.sent_keys), 1)

    def test_survey_never_continue_in_same_cycle(self):
        self._survey_524(on_key=lambda: setattr(self, 'frame', self.empty_frame))
        snap = dict(panel_inventory=[self.row, self.row])
        self.m.step(self.g, snap, self.home, self.w)
        self.assertEqual([r['status'] for r in snap['agy_524']['panels']],
                         ['survey_submitted', 'survey_wait_next_cycle'])
        self.assertEqual((snap['input_operations'], snap['agy_524']['native_receipts']), (1, 0))
        self.assertFalse(self.sends)
        self.assertEqual(self.tick(), 'submitted')
        self.assertEqual(self.sends, [('agent.prompt', self.m.PROMPT)])

    def test_survey_pause_during_durable_reservation(self):
        self._survey_524()
        original = self.w.atomic
        def pause(path, value):
            original(path, value)
            if any(s['phase'] == 'write_unknown' for s in value['surveys'].values()):
                self.control.write_text(json.dumps(dict(self.policy, global_paused=True)))
        with patch.object(self.w, 'atomic', pause):
            self.assertEqual(self.tick(), 'disabled_or_paused')
        self.assertFalse(self.sent_keys)
        self.assertFalse(self.sends)

    def test_survey_changed_native_progress_before_write(self):
        self._survey_524()
        original = self.w.atomic
        def advance(path, value):
            original(path, value)
            self.transcript.write_text(json.dumps(dict(step_index=10, type='USER_INPUT')) + '\n')
        with patch.object(self.w, 'atomic', advance):
            self.assertEqual(self.tick(), 'old_error_or_native_progress')
        self.assertFalse(self.sent_keys)

    def test_survey_changed_frame_before_write(self):
        self._survey_524()
        original = self.w.atomic
        def draft(path, value):
            original(path, value)
            self.frame = self.empty_frame.replace('>', '> draft')
        with patch.object(self.w, 'atomic', draft):
            self.assertEqual(self.tick(), 'screen_changed')
        self.assertFalse(self.sent_keys)
        self.assertFalse(self.sends)

    def test_survey_changed_pane_before_write(self):
        self._survey_524()
        original = self.w.atomic
        def replace_pane(path, value):
            original(path, value)
            self.pane['terminal_id'] = 'different'
        with patch.object(self.w, 'atomic', replace_pane):
            self.assertEqual(self.tick(), 'pane_changed')
        self.assertFalse(self.sent_keys)

    def _pending_eof(self, disconnect=False):
        self.g.guard_config['agy_502_eof_prefixes'] = ['relay.example: ']
        self.error = ('agent executor error: generating and executing: Error 502, Message: '
                      'relay.example: EOF occurred in violation of protocol (_ssl.c:1129), '
                      'Status: UNAVAILABLE, Details: []')
        self.paint()
        with self.log.open('a') as stream:
            stream.write('E0101 12:02:03.123500    100 errorreport.go:283] '
                         + self.error[len(self.m.PREFIX):] + '\n')
        self.disconnect = disconnect
        self.tick()
        self.assertEqual(self.sends, [('agent.prompt', '任务请继续')])
        self.g.guard_config.pop('agy_502_eof_prefixes')
        self.assertEqual(self.tick(), 'pending_no_replay')

    def test_removed_eof_prefix_can_reconcile_only(self):
        self._pending_eof()
        self.confirm()
        self.assertEqual(self.tick(), 'native_received')
        self.paint(12)
        self.assertEqual(self.tick(), 'outside_524_allowlist')
        self.assertEqual(len(self.sends), 1)

    def test_changed_eof_prefix_disconnect_stays_observation(self):
        self._pending_eof(disconnect=True)
        self.g.guard_config['agy_502_eof_prefixes'] = ['different.example: ']
        self.confirm()
        self.assertEqual(self.tick(), 'native_observed')
        self.assertEqual(len(self.sends), 1)

    def test_removed_eof_prefix_still_requires_original_and_no_intervening_error(self):
        self._pending_eof()
        original = self.log.read_text()
        self.confirm()
        for changed in (original.replace('1129', '1130'), original + original.splitlines(True)[1],
                        original + original.splitlines(True)[2], original.replace('282]', '281]')):
            self.log.write_text(changed + self.receipt_submit)
            self.assertEqual(self.tick(), 'pending_no_replay')
        self.log.write_text(original + self.receipt_submit)
        self.assertEqual(self.tick(), 'native_received')
        self.assertEqual(len(self.sends), 1)


    def _queued_fixture(self, *, disconnected=False):
        from datetime import datetime, timezone
        base = datetime(2026, 1, 10, 12, tzinfo=timezone.utc).timestamp()

        def row(step, sec, text):
            return json.dumps(dict(step_index=step, type='USER_INPUT', source='USER_EXPLICIT',
                status='DONE', created_at=datetime.fromtimestamp(base+sec, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
                content='<USER_REQUEST>\n'+text+'\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\n</ADDITIONAL_METADATA>'))+'\n'

        def entry(sec, message, level='I'):
            ts = datetime.fromtimestamp(base+sec).strftime('%m%d %H:%M:%S.%f')
            return f'{level}{ts}  100 {message}\n'

        def submit(sec):
            return entry(sec, self.submit.split('  100 ')[1].rstrip())

        def prefix(sec, forward=False):
            name = 'conversation_manager.go:19] Forwarding' if forward else 'server.go:22] Sending'
            return entry(sec, name+' user message to conversation '+self.sid+' (items=1, media=0)')

        self.error = self.error.replace('generating and executing', 'pre-invocation hook: context summarization')
        self.paint()
        self.transcript.write_text(row(9, 0, 'begin'))
        self.log.write_text(submit(.1)+prefix(45.1)+submit(45.2)+prefix(188.1)+submit(188.2)
                            +entry(305.1, 'errorreport.go:282] '+self.error, 'E'))
        self.disconnect = disconnected
        with patch.object(self.m.time, 'time', return_value=base+312.5):
            self.tick()
        self.assertEqual(len(self.sends), 1)
        self.assertEqual(self.tick(), 'pending_no_replay')
        with self.log.open('a') as stream:
            stream.write(prefix(313.1, True)+prefix(313.2)+submit(313.3))
        with self.transcript.open('a') as stream:
            stream.write(row(11, 45, 'earlier one')+row(12, 188, 'earlier two')+row(13, 313, self.m.PROMPT))
        return row, prefix, submit

    def test_queued_prior_inputs_reconcile_after_restart_once(self):
        self._queued_fixture()
        del sys.modules['ccc_herdr_agy']
        self.m = importlib.import_module('ccc_herdr_agy')
        self.assertEqual(self.tick(), 'native_received')
        previous, = self.m.load(self.home/self.m.LEDGER)['attempts'].values()
        self.assertIs(previous['sender_proven'], False)
        self.tick()
        self.assertEqual(self.sends, [('agent.prompt', self.m.PROMPT)])

    def test_queued_unknown_write_kept(self):
        self._queued_fixture(disconnected=True)
        self.assertEqual(self.tick(), 'pending_no_replay')
        self.assertEqual(len(self.sends), 1)

    def test_queued_intervening_rows_never_skipped(self):
        row, prefix, submit = self._queued_fixture()
        before = self.transcript.read_text()
        log = self.log.read_text()
        for replacement in (row(11, 45, self.m.PROMPT), row(11, 46, 'late'), row(11, 313, 'different'),
                            row(11, 45, 'first').replace('DONE', 'RUNNING'),
                            row(11, 45, 'first').replace('USER_INPUT', 'SYSTEM_MESSAGE'),
                            row(11, 45, 'first').replace('USER_EXPLICIT', 'MODEL'),
                            row(11, 45, 'first').replace('created_at', 'no_clock'),
                            row(10, 45, 'duplicate'), '', row(11, 45, 'one')+row(12, 47, 'two')):
            self.transcript.write_text(before.replace(row(11, 45, 'earlier one'), replacement))
            self.assertEqual(self.tick(), 'pending_no_replay')
        for sec in (188, 312, 314):
            self.transcript.write_text(before.replace(row(13, 313, self.m.PROMPT), row(13, sec, self.m.PROMPT)))
            self.assertEqual(self.tick(), 'pending_no_replay')
        self.transcript.write_text(before)
        for other in (log.replace(prefix(45.1), prefix(45.1, True)),
                      log.replace(submit(45.2), submit(45.2).replace(self.tid, str(uuid.uuid4()))),
                      log.replace(submit(45.2), submit(45.2).replace('status:OK', 'status:NO')),
                      log.replace(submit(188.2), submit(188.3)),
                      log.replace(prefix(313.1, True), prefix(313.1, True)+submit(313.15)),
                      log.replace(submit(313.3), submit(314.3)), log.replace(submit(313.3), submit(313.3)*2)):
            self.log.write_text(other)
            self.assertEqual(self.tick(), 'pending_no_replay')
        self.log.write_text(log)
        self.assertEqual(self.tick(), 'native_received')
        self.assertEqual(len(self.sends), 1)

    def test_exact_log_and_transcript_cut(self):
        data = self.log.read_bytes()
        self.log.write_bytes(b'other\n'+data)
        self.assertEqual(self.m.tail(self.log, limit=len(data))[1:], (6, data))
        self.assertEqual(self.m.tail(self.log, limit=len(data)+1)[1:], (6, data))
        self.assertNotIn(self.submit.encode(), self.m.tail(self.log, limit=len(data)-1)[2])
        with patch.object(self.m, 'LOG_TAIL_LIMIT', len(data)), patch.object(self.m, 'LOG_MAX_TAIL_LIMIT', len(data)):
            self.assertEqual(self.tick(), 'submitted')
            self.confirm()
        self.assertEqual(self.tick(), 'native_received')
        self.assertEqual(len(self.sends), 1)

    def test_late_preexisting_inputs_are_not_claimed_as_receipt(self):
        from datetime import datetime, timezone
        start = datetime(2026, 1, 1, 12, 2, 5, tzinfo=timezone.utc).timestamp()
        with patch.object(self.m.time, 'time', return_value=start):
            self.assertEqual(self.tick(), 'submitted')
        attempt, = self.m.load(self.home/self.m.LEDGER)['attempts'].values()
        boundary = self.transcript.read_bytes()
        self.assertEqual(len(boundary), attempt['position']['end'])
        self.assertEqual(self.m.digest(boundary.splitlines()[-1]), attempt['position']['last'])
        self.confirm()
        with self.log.open('rb') as stream:
            original = stream.read()[:attempt['log_end']]
        def submitted(when):
            local = datetime.fromtimestamp(when).strftime('%m%d %H:%M:%S.%f')
            return self.submit.replace('0101 12:00:00.010000', local).encode()
        self.log.write_bytes(original + submitted(start + 1.1))
        item = json.loads(self.transcript.read_bytes()[len(boundary):])
        for seconds, result in ((-60, False), (1, True)):
            item['created_at'] = datetime.fromtimestamp(start+seconds, timezone.utc).isoformat().replace('+00:00', 'Z')
            self.transcript.write_bytes(boundary + json.dumps(item).encode() + b'\n')
            proof = self.m.native(self.g.process(731), self.files)
            self.assertIs(self.m.receipt(attempt, proof), result)
        for suffix in (submitted(start-0.5), submitted(start+1.1)*2, submitted(start+5)):
            self.log.write_bytes(original + suffix)
            self.assertEqual(self.tick(), 'pending_no_replay')
        self.log.write_bytes(original + submitted(start+1.1))
        self.assertEqual(self.tick(), 'native_received')
        self.assertEqual(len(self.sends), 1)

    def test_queued_end_to_end_clock_conflicts(self):
        row, prefix, submit = self._queued_fixture()
        initial = self.transcript.read_text()
        log = self.log.read_text()
        for content in (initial + row(14, 313, 'competing'),
                        initial + row(14, 320, 'other') + row(15, 313, 'out of order'),
                        initial.replace(row(11, 45, 'earlier one'),
                            row(11, 314, '').replace('USER_INPUT','SYSTEM_MESSAGE') + row(11, 45, 'earlier one')),
                        initial.replace('earlier one', 'earlier one\n</USER_REQUEST>'.replace('\n','\\n')),
                        initial.replace('</ADDITIONAL_METADATA>', '</ADDITIONAL_METADATA>extra')):
            self.transcript.write_text(content)
            self.assertEqual(self.tick(), 'pending_no_replay')
        self.transcript.write_text(initial)
        for content in (log + submit(314.1) + submit(313.8), log + submit(313.8), submit(.01) + log,
                        log + prefix(315.1) + submit(314.1)):
            self.log.write_text(content)
            self.assertEqual(self.tick(), 'pending_no_replay')
        self.log.write_text(log)
        self.assertEqual(self.tick(), 'native_received')
        self.assertEqual(len(self.sends), 1)

    def test_queued_requires_original_wire_and_hashes(self):
        self._queued_fixture()
        attempt, = self.m.load(self.home/self.m.LEDGER)['attempts'].values()
        proof = self.m.native(self.g.process(731), self.files)
        wire, = attempt['wire_subattempts']
        for name in ('params_sha256', 'binding_sha256', 'parent_intent_id', 'pane_id', 'socket',
                     'phase', 'method', 'schema', 'wire_intent_id', 'ordinal'):
            with self.subTest(name=name):
                changed = dict(attempt, wire_subattempts=[dict(wire, **{name:'invalid'})])
                self.assertFalse(self.m.receipt(changed, proof))
        for change in (dict(wire_subattempts=[]), dict(submit_hash='a'*64), dict(failure_hash='b'*64),
                       dict(trajectory=str(uuid.uuid4())), dict(last_wire_method='pane.send_input'),
                       dict(native=dict(attempt['native'],sid=str(uuid.uuid4())))):
            self.assertFalse(self.m.receipt(dict(attempt, **change), proof))
        self.assertEqual(self.tick(), 'native_received')
        self.assertEqual(len(self.sends), 1)

    def test_queued_expand_when_anchor_outside_window(self):
        self._queued_fixture()
        size = len(self.log.read_bytes())
        limit = size - len(self.log.read_bytes().splitlines(True)[0])
        with patch.object(self.m, 'LOG_TAIL_LIMIT', limit), patch.object(self.m, 'LOG_MAX_TAIL_LIMIT', limit):
            self.assertEqual(self.tick(), 'pending_no_replay')
        with patch.object(self.m, 'LOG_TAIL_LIMIT', limit), patch.object(self.m, 'LOG_MAX_TAIL_LIMIT', size):
            self.assertEqual(self.tick(), 'native_received')
        self.assertEqual(len(self.sends), 1)

    def test_direct_receipt_requires_one_complete_timed_request(self):
        from datetime import datetime, timezone
        start = datetime(2026, 1, 10, 12, tzinfo=timezone.utc).timestamp() + .5
        with patch.object(self.m.time, 'time', return_value=start):
            self.assertEqual(self.tick(), 'submitted')
        a, = self.m.load(self.home/self.m.LEDGER)['attempts'].values()
        t0, l0 = self.transcript.read_bytes(), self.log.read_bytes()
        self.confirm()
        msg = json.loads(self.transcript.read_bytes()[len(t0):])
        def sample(before, after, *, extra='', missing=False, duplicate=False, direct=a):
            item = dict(msg, content=msg['content']+extra)
            item.pop('created_at', None)
            if not missing:
                item['created_at'] = datetime.fromtimestamp(start+before, timezone.utc).isoformat().replace('+00:00','Z')
            self.transcript.write_bytes(t0 + json.dumps(item).encode() + b'\n')
            timecode = datetime.fromtimestamp(start+after).strftime('%m%d %H:%M:%S.%f')
            entry = self.submit.replace('0101 12:00:00.010000', timecode).encode()
            self.log.write_bytes(l0 + entry * (2 if duplicate else 1))
            return self.m.receipt(direct, self.m.native(self.g.process(731), self.files))
        for scenario in [dict(missing=True), dict(duplicate=True,missing=True),
                         dict(extra='\n<USER_REQUEST>\nother\n</USER_REQUEST>'),
                         dict(extra='\nmore'),dict(duplicate=True)]:
            with self.subTest(case=scenario):
                self.assertFalse(sample(.1, .2, **scenario))
        for left, right in ((-.4,.2),(.2,-.1),(3600,3600)):
            with self.subTest(offset=(left,right)):
                self.assertFalse(sample(left, right))
        wire, = a['wire_subattempts']
        for field in ('binding_sha256','params_sha256'):
            other = dict(a, wire_subattempts=[dict(wire, **{field:'a'*64})])
            self.assertFalse(sample(.1,.2,direct=other))
        self.assertTrue(sample(.1,.2))
        self.assertEqual(self.tick(),'native_received')
        self.assertEqual(len(self.sends),1)

    def test_queued_extra_request_after_metadata_held(self):
        self._queued_fixture()
        before = self.transcript.read_text().splitlines(True)
        row = json.loads(before[-1])
        row['content'] += '\n<USER_REQUEST>\nother\n</USER_REQUEST>'
        self.transcript.write_text(''.join(before[:-1]) + json.dumps(row) + '\n')
        self.assertEqual(self.tick(), 'pending_no_replay')
        self.transcript.write_text(''.join(before))
        self.assertEqual(self.tick(), 'native_received')
        self.assertEqual(len(self.sends), 1)

    def test_no_pending_expand_for_direct_input(self):
        log = self.log.read_bytes()
        self.log.write_bytes(b'header\n' + log)
        self.assertEqual(self.tick(), 'submitted')
        self.confirm()
        size = self.log.stat().st_size - 7
        with patch.object(self.m, 'LOG_TAIL_LIMIT', size), patch.object(self.m, 'tail', wraps=self.m.tail) as calls:
            self.assertEqual(self.tick(), 'native_received')
            self.assertEqual([c.kwargs['limit'] for c in calls.call_args_list if c.args[0]==self.log], [size])

    def test_direct_and_queued_integer_second_utc_boundary(self):
        # Received at whole-second precision, after a fractional write in the previous second.
        for stamp, start, response, delta in [
                ('2026-01-10T12:00:07Z', .886924, 1.303548, 1.310206),
                ('2026-01-10T12:00:07Z', .525001, 1.041585, 1.060000)]:
            from datetime import datetime, timezone
            base = datetime(2026, 1, 10, 12, 0, 6, tzinfo=timezone.utc).timestamp()
            window = (base + start, base + response + 2)
            self.assertTrue(self.m._receipt_timing(dict(created_at=stamp), [base+delta], window))
            self.assertFalse(self.m._receipt_timing(dict(created_at=stamp), [base+.1], window))
            self.assertFalse(self.m._receipt_timing(dict(created_at=stamp), [base+delta+3600], window))

    def test_direct_system_wake_and_duplicate_steps(self):
        self.assertEqual(self.tick(), 'submitted')
        before = self.transcript.read_text()
        self.confirm(step=12)
        row = self.transcript.read_text()[len(before):]
        wake = dict(step_index=11, type='SYSTEM_MESSAGE', source='SYSTEM', status='DONE')
        for fields in (dict(step_index=12), dict(source='USER_EXPLICIT'), dict(status='RUNNING')):
            self.transcript.write_text(before+json.dumps(dict(wake, **fields))+'\n'+row)
            self.assertEqual(self.tick(), 'pending_no_replay')
        self.transcript.write_text(before+json.dumps(wake)+'\n'+row)
        self.assertEqual(self.tick(), 'native_received')
        self.assertEqual(len(self.sends), 1)

    def test_direct_complete_tags_and_wire_fields(self):
        self.assertEqual(self.tick(), 'submitted')
        before = self.transcript.read_bytes()
        self.confirm()
        item = json.loads(self.transcript.read_bytes()[len(before):])
        for content in (item['content'].replace('</ADDITIONAL_METADATA>', ''),
                        item['content']+'\n<ADDITIONAL_METADATA>\n</ADDITIONAL_METADATA>',
                        item['content'].replace('</USER_REQUEST>', '</USER_REQUEST></USER_REQUEST>'),
                        item['content']+'\n<USER_REQUEST>\nsecond\n</USER_REQUEST>'):
            self.transcript.write_bytes(before+json.dumps(dict(item, content=content)).encode()+b'\n')
            self.assertEqual(self.tick(), 'pending_no_replay')
        self.transcript.write_bytes(before+json.dumps(item).encode()+b'\n')
        proof = self.m.native(self.g.process(731), self.files)
        attempt, = self.m.load(self.home/self.m.LEDGER)['attempts'].values()
        wire, = attempt['wire_subattempts']
        for name in ('binding_sha256','params_sha256','pane_id','socket','schema','ordinal',
                     'method','phase','parent_intent_id','created_at','response_at'):
            with self.subTest(name=name):
                bad = dict(attempt, wire_subattempts=[dict(wire, **{name:'invalid'})])
                self.assertFalse(self.m.receipt(bad, proof))
        self.assertEqual(self.tick(), 'native_received')
        self.assertEqual(len(self.sends), 1)

    def test_receipt_queued_human_turns_and_supersession(self):
        # A later prompt alone cannot account for a preceding human input.
        self.assertEqual(self.tick(), 'submitted')
        self.confirm('manual reply')
        self.confirm(step=12)
        self.assertEqual(self.tick(), 'pending_no_replay')
        self.assertEqual(len(self.sends), 1)

    def test_pending_attempt_superseded_by_human_and_model_turn(self):
        from datetime import datetime, timezone
        start = datetime(2026, 1, 10, 12, tzinfo=timezone.utc).timestamp()
        with patch.object(self.m.time, 'time', return_value=start):
            self.assertEqual(self.tick(), 'submitted')
        original, log = self.transcript.read_text(), self.log.read_text()
        def utc(seconds):
            return datetime.fromtimestamp(start+seconds, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        def submitted(seconds):
            local = datetime.fromtimestamp(start+seconds).strftime('%m%d %H:%M:%S.%f')
            return self.submit.replace('0101 12:00:00.010000', local)
        reply = dict(step_index=11, type='USER_INPUT', source='USER_EXPLICIT', status='DONE',
                     content='<USER_REQUEST>\nmanual reply\n</USER_REQUEST>', created_at=utc(30))
        model = dict(step_index=12, type='PLANNER_RESPONSE', source='MODEL', status='DONE', created_at=utc(31))
        def exercise(rows, suffix):
            self.transcript.write_text(original+''.join(json.dumps(r)+'\n' for r in rows))
            self.log.write_text(log+suffix)
            return self.tick()
        valid = submitted(30.1)
        for later in ['', submitted(1), valid.replace(self.tid, str(uuid.uuid4())), valid*2,
                      valid.replace('status:OK', 'status:FAILED') + valid]:
            self.assertEqual(exercise([reply,model],later), 'pending_no_replay')
        for rows in ([reply], [dict(reply, created_at=utc(1)),model], [reply,dict(model, created_at=utc(25))],
                     [reply,dict(model, status='RUNNING')], [reply,dict(model, step_index=11)],
                     [dict(reply,content='<USER_REQUEST>\n任务请继续\n</USER_REQUEST>'),model],
                     [dict(reply,content='<USER_REQUEST>\nmanual reply'),model],
                     [reply,model,dict(reply,step_index=13)]):
            self.assertEqual(exercise(rows, valid),'pending_no_replay')
        self.assertEqual(exercise([reply,dict(model, content='x'*600000),dict(model, step_index=13)], valid),
                         'pending_no_replay')
        self.assertEqual(exercise([reply,model],valid),'native_observed')
        record, = self.m.load(self.home/self.m.LEDGER)['attempts'].values()
        self.assertTrue(record['superseded_by_human'])
        self.assertFalse(record['sender_proven'])
        snapshot = dict(panel_inventory=[self.row])
        self.m.step(self.g, snapshot, self.home, self.w)
        self.assertEqual(snapshot['agy_524']['native_receipts'], 0)
        self.assertEqual(snapshot['agy_524']['native_observations_without_ack'], 1)
        self.assertEqual(len(self.sends), 1)

if __name__ == '__main__':
    unittest.main()
