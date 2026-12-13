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

    def confirm(self, text='任务请继续'):
        with self.transcript.open('a') as f:
            f.write(json.dumps(dict(step_index=11,type='USER_INPUT',source='USER_EXPLICIT',status='DONE',
                                    content='<USER_REQUEST>\n'+text+'\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\n'))+'\n')
        with self.log.open('a') as f:
            f.write(self.submit)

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
        self.assertFalse(run('rollback')['active'])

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
            with self.transcript.open('a') as f:
                f.write(json.dumps(dict(step_index=step, type='USER_INPUT', source='USER_EXPLICIT', status='DONE',
                                        content='<USER_REQUEST>\n任务请继续\n</USER_REQUEST>')) + '\n')
                # SYSTEM_MESSAGE and RUNNING model step MUST NOT reset consecutive backoff
                step += 1
                f.write(json.dumps(dict(step_index=step, type='SYSTEM_MESSAGE', source='SYSTEM', status='DONE',
                                        content='bg notice')) + '\n')
                step += 1
                f.write(json.dumps(dict(step_index=step, type='GENERIC', source='MODEL', status='RUNNING',
                                        content='bg task')) + '\n')
            with self.log.open('a') as f:
                f.write(self.submit)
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
        with self.transcript.open('a') as f:
            f.write(json.dumps(dict(step_index=step, type='USER_INPUT', source='USER_EXPLICIT', status='DONE',
                                    content='<USER_REQUEST>\n任务请继续\n</USER_REQUEST>')) + '\n')
        with self.log.open('a') as f:
            f.write(self.submit)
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
        # Positive: AGY leader + MCP child + helper grandchild (none reading TTY fd 0)
        with patch.object(self.w, '_pty_node', return_value=('/dev/null', 3, True, 0)):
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
        # Negative 6: descendant reading TTY fd 0 must be refused (child_tty_input_active)
        with patch.object(self.w, '_pty_node', return_value=('/dev/fixture', 3, True, slave)):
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
        procs = [{'pid': 47200, 'birth': [150, 0], 'pgid': 47200}]

        def make_obs(argv, shell_birth_sec=100):
            sinfo = SimpleNamespace(**{**shell_info.__dict__, 'start_sec': shell_birth_sec})
            return SimpleNamespace(
                native=self.queue,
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
            codex_procs = [{'pid': 47200, 'birth': [150, 0], 'pgid': 47200, 'agent_kind': 'codex'}]
            with self.assertRaises(ValueError):
                self.w._verify_handoff_terminal_ancestry(
                    make_obs(handoff_argv), ep, server_info, 41887, 47200, codex_procs, 'ttys038',
                )

if __name__ == '__main__':
    unittest.main()
