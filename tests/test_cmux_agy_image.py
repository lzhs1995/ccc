"""Offline tests for unlinked AGY on a native cmux surface."""
from contextlib import ExitStack
from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'integrations/herdr/guard/ccc_herdr_agy.py'
spec = importlib.util.spec_from_file_location('_cmux_apy_image', SOURCE)
agy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agy)


class CmuxImage(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.home = Path(self.stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.exe = self.home/'agy.real'
        self.exe.touch(mode=0o700)
        st = self.exe.stat()
        self.cmux = self.home/'cmux'
        self.cmux.touch()
        self.ws, self.sf, self.sid, self.tid = [str(uuid.uuid4()) for _ in range(4)]
        self.cfg = self.home/'config.json'
        self.cfg.write_text(json.dumps(dict(mode='armed', global_paused=False)))
        root = self.home/'antigravity-cli'
        self.tr = root/'brain'/self.sid/'.system_generated/logs/transcript.jsonl'
        self.lock = root/'presence'/(self.sid+'.lock')
        self.log = root/'log/cli-20261215_100000.log'
        for path in (self.lock, self.tr, self.log):
            path.parent.mkdir(parents=True)
            path.touch(mode=0o600)
        self.files = {p: dict(device=p.stat().st_dev, inode=p.stat().st_ino) for p in (self.lock,self.log)}
        self.tr.write_text(json.dumps(dict(step_index=9,type='USER_INPUT'))+'\n')
        error = agy.PREFIX + 'generating and executing' + agy.SUFFIX
        self.submit = ('I1215 10:00:00.000000  100 latency_breakdown.go:168] SEND_USER_CASCADE_MESSAGE_LATENCY '
                       f'latency breakdown: map[cascade_id:{self.sid} status:OK trajectory_id:{self.tid} extra:0]\n')
        self.log.write_text(self.submit + 'E1215 10:01:00.000000 100 errorreport.go:282] '+error+'\n')
        self.empty = '\n'.join(['⚠ '+error, f'Error ID: {self.tid}-10', '', '─'*50, '>', '─'*50,
                               '? for shortcuts                 Gemini 4 Neon · medium'])
        self.frame = self.empty.replace('\n>\n', '\n> draft\n')
        self.sent = []
        self.after_text = None
        self.pid = 7345
        self.tty_device = 222
        self.group_size = 1
        self.member = dict(pid=self.pid, pgid=self.pid, path=str(self.exe))
        self.surface = dict(id=self.sf, foreground_pgids=[self.pid], processes=[self.member])
        self.pane = dict(surfaces=[self.surface])
        self.workspace = dict(id=self.ws, panes=[self.pane])
        self.top = dict(windows=[dict(workspaces=[self.workspace])])
        self.birth = [100,2]
        self.argv = [str(self.exe),'--conversation='+self.sid]
        self.env = dict(CMUX_WORKSPACE_ID=self.ws, CMUX_SURFACE_ID=self.sf)
        self.image = (1, 2, b'key', 'b'*40)
        self.deleted = False
        self.guard = SimpleNamespace(
            guard_config=dict(armed=True, agy_524=True, agy_binary=str(self.exe),
                              agy_pin=[st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns],
                              ccc_config=str(self.cfg), observer=dict(cmux_binary=str(self.cmux))),
            scope=SimpleNamespace(birth=lambda pid: list(self.birth), arguments=lambda pid:(self.argv, self.env)),
            process=self.process, native=SimpleNamespace(_proc_listpids=self.listpids),
            native_info=lambda pid:SimpleNamespace(pid=pid,ids=[os.geteuid()],misc=[0,pid,0,222,pid],
                                                   start_sec=100,start_usec=2,ppid=3))
        self.wire = SimpleNamespace(PROTECTED_PID=0,PROTECTED_SURFACE='protected',
             native_terminal_name=lambda *a:'ttys018', _pty_node=lambda *a:('/dev/ttys018',3,True,self.tty_device),
             atomic=lambda p,d:(p.write_text(json.dumps(d)),p.chmod(0o600)),
             single_input_wire_proven=lambda a:a['input_operations']==1 and a['wire_requests']==1,
             retryable_zero_input=lambda a:False)
        self.stack.enter_context(patch('ccc_codex_queue.process_writable_files',return_value=self.files))
        self.stack.enter_context(patch.object(agy,'_cmux_run',self.run_cmux))
        self.stack.enter_context(patch.object(agy,'_image_kernel',self.kernel))
        self.sign = self.stack.enter_context(patch.object(agy,'_image_signature'))
        original = os.stat
        def fake_stat(path,*args,**kwargs):
            if str(path)=='/dev/ttys018':
                return SimpleNamespace(st_mode=stat.S_IFCHR,st_rdev=self.tty_device,st_dev=1,st_ino=90)
            return original(path,*args,**kwargs)
        self.stack.enter_context(patch.object(os,'stat',fake_stat))
        self.stack.enter_context(patch.object(os,'getsid',return_value=11))

    def listpids(self,kind,pid,buffer,limit):
        self.assertEqual((kind,pid),(2,self.pid))
        buffer[0] = self.pid
        return self.group_size*4

    def kernel(self,pid,*,deleted):
        self.assertEqual((self.pid,self.deleted),(pid,deleted))
        return self.image, None if deleted else str(self.exe)

    def process(self,pid):
        if self.deleted:
            raise ValueError('native executable path unavailable')
        return dict(pid=pid,pgid=pid,birth=list(self.birth),executable=str(self.exe),
                    environment=self.env,argv=self.argv,agent_kind=None)

    def run_cmux(self,bin,args,timeout=6):
        if args[0]=='--json':
            return SimpleNamespace(returncode=0,stdout=json.dumps(self.top))
        self.assertEqual(args[1:5],['--workspace',self.ws,'--surface',self.sf])
        if args[0]=='read-screen':
            return SimpleNamespace(returncode=0,stdout=self.frame)
        self.assertIn(args[0], ('send','send-key'))
        self.sent.append(args[-1])
        if args[-1]==agy.PROMPT:
            self.frame=self.empty.replace('\n>\n','\n> '+agy.PROMPT+'\n')
            if self.after_text:
                self.after_text()
        return SimpleNamespace(returncode=0,stderr='')

    def tick(self):
        snapshot = dict(panel_inventory=[])
        agy.step(self.guard,snapshot,self.home,self.wire)
        return [p['status'] for p in snapshot['agy_524']['panels']]

    def unlink(self):
        self.assertEqual(self.tick(), ['draft_or_unknown'])
        self.assertEqual(self.sign.call_count,1)
        self.deleted=True
        self.exe.unlink()
        self.member['path']=None
        self.frame=self.empty

    def test_deleted_image_receives_once(self):
        self.unlink()
        self.assertEqual(self.tick(), ['submitted'])
        self.assertEqual(self.tick(), ['pending_no_replay'])
        attempt, = agy.load(self.home/agy.LEDGER)['attempts'].values()
        at=attempt['write_started_at']+.25
        with self.tr.open('a') as f:
            f.write(json.dumps(dict(step_index=11,type='USER_INPUT',source='USER_EXPLICIT',status='DONE',
                    created_at=datetime.fromtimestamp(at,timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
                    content='<USER_REQUEST>\n'+agy.PROMPT+'\n</USER_REQUEST>'))+'\n')
        with self.log.open('a') as f:
            f.write(self.submit.replace('1215 10:00:00.000000',datetime.fromtimestamp(at).strftime('%m%d %H:%M:%S.%f')))
        self.assertEqual(self.tick(), ['native_received'])
        self.frame=self.empty
        self.tick()
        self.assertEqual(self.sent,[agy.PROMPT,'enter'])

    def test_unverified_signature_never_grants_deleted_image(self):
        self.sign.side_effect=agy.Hold('agy_image_signature')
        self.unlink()
        self.assertEqual(self.tick(),[])
        self.assertFalse(self.sent)

    def test_duplicate_surface_group_and_workspaces(self):
        self.unlink()
        self.pane['surfaces'].append(self.surface)
        self.assertEqual(self.tick(),[])
        self.pane['surfaces'].pop()
        self.group_size=2
        self.assertEqual(self.tick(),['agy_image_group'])
        self.group_size=1
        self.workspace['id']='another'
        self.assertEqual(self.tick(),[])
        self.assertFalse(self.sent)

    def test_herdr_or_other_surface_is_not_attributed(self):
        self.unlink()
        self.env['HERDR_ENV']='1'
        self.assertEqual(self.tick(),['agy_image_placement'])
        del self.env['HERDR_ENV']
        self.env['CMUX_SURFACE_ID']='other'
        self.assertEqual(self.tick(),['agy_image_placement'])
        self.assertFalse(self.sent)

    def test_process_reuse_or_new_image_is_refused(self):
        self.unlink()
        self.birth=[101,3]
        self.assertEqual(self.tick(),['agy_image_generation'])
        self.birth=[100,2]
        self.image=(1,2,b'changed','b'*40)
        self.assertEqual(self.tick(),['agy_image_changed'])
        self.assertFalse(self.sent)

    def test_pty_change_between_text_and_enter_leaves_unknown(self):
        self.unlink()
        self.after_text = lambda:setattr(self,'tty_device',223)
        self.assertEqual(self.tick(),['agy_image_placement'])
        self.tty_device=222
        self.assertEqual(self.tick(),['pending_no_replay'])
        self.assertEqual(self.sent,[agy.PROMPT])

    def test_surface_reassigned_before_enter(self):
        self.unlink()
        self.after_text = lambda:self.workspace.update(id='other')
        self.assertEqual(self.tick(),['placement_changed'])
        self.assertEqual(self.sent,[agy.PROMPT])

    def test_transcript_and_lock_must_be_continuous(self):
        self.unlink()
        self.tr.write_text('{}\n')
        self.assertEqual(self.tick(), ['agy_image_anchor'])
        self.files[self.lock]['inode']+=1
        self.assertEqual(self.tick(), ['agy_image_store'])
        self.assertFalse(self.sent)

    def test_stale_path_draft_or_disabled(self):
        self.unlink()
        self.member['path']=str(self.exe)
        self.frame=self.frame.replace('\n>\n','\n> 0\n')
        self.assertEqual(self.tick(),['draft_or_unknown'])
        self.frame=self.empty
        self.cfg.write_text(json.dumps(dict(mode='armed',global_paused=True)))
        self.assertEqual(self.tick(),['disabled_or_paused'])
        self.assertFalse(self.sent)


if __name__=='__main__':
    unittest.main()
