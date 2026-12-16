"""Goal completion is a read-only observation. It never permits new input."""
from datetime import datetime, timezone
import hashlib
import json
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from tests import test_cmux_native_http_floor as fixtures


class GoalCompletionTests(unittest.TestCase):
    def setUp(self):
        f = self.f = fixtures.OuterRetry()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.new = str(uuid4())
        self.gid = str(uuid4())
        self.old = f.path.read_bytes()
        self.t = f.at + .4
        self.ts = datetime.fromtimestamp(self.t, timezone.utc).isoformat()
        self.rows = [
            ('event_msg', dict(type='thread_goal_updated', threadId=f.sid,
                               goal=dict(threadId=f.sid, status='active'))),
            ('event_msg', dict(type='task_started', turn_id=self.new, root_turn_id=self.new,
                                turn_attribution=dict(turn_id=self.new, turn_trigger='goal', root_turn_id=self.new))),
            ('response_item', dict(type='message', role='user', internal_chat_message_metadata_passthrough=dict(
                turn_id=self.new, content_item_kinds=['goal.internal_context']))),
            ('event_msg', dict(type='task_complete', turn_id=self.new, root_turn_id=self.new)),
        ]
        def pin(path):
            return dict(path=str(path), device=path.stat().st_dev, inode=path.stat().st_ino)
        self.db = f.home/'goals_1.sqlite'
        self.db.touch()
        self.provider = f.home/'state_5.sqlite'
        self.provider.touch()
        self.proof = dict(kind='goal_blocked', goal_id=self.gid, goal_status='blocked', session_id=f.sid,
                          turn_id=f.tid, error=f.turn['error'], pid=101, process_start=100, birth=[100, 1],
                          at=f.at, model_provider='fixture', proof_source='native_failed_eof_v1',
                          goal_revision_ms=int(f.at*1000), goal_database=pin(self.db), provider_database=pin(self.provider),
                          writer=dict(pid=101, birth=[100, 1], lock=pin(f.lock)),
                          native_evidence=dict(path=str(f.path), identity={k: v for k, v in pin(f.path).items() if k!='path'},
                                               snapshot=f.queue.task_snapshot(f.path, f.sid)))
        self.goal = dict(session_id=f.sid, goal_id=self.gid, status='complete', updated_at_ms=int(self.t*1000))
        f.enter_context(patch.object(f.goal, 'goal_state_for_turn', return_value=self.goal))
        f.enter_context(patch.object(f.goal, '_read_provider', return_value='fixture'))
        f.enter_context(patch.object(f.goal, '_db_root', return_value=f.home))
        rt=f.runtime
        rt.send_attempt_id=str(uuid4())
        rt.send_started_at=f.at + .05
        rt.send_io_started_at=f.at + .08
        rt.send_completed_at=f.at + .1
        rt.delivery_status='unknown'
        rt.codex_input_phase='goal_native_acknowledged'
        rt.codex_goal_proof=self.proof
        rt.codex_goal_resume=True
        rt.codex_sent_turn_key=rt.codex_observed_turn_key=f.owner._goal_turn_key(self.proof)
        identity=f.owner._codex_input_identity(f.target,self.proof,goal=True)
        binding=dict(attempt_id=rt.send_attempt_id,turn_key=rt.codex_sent_turn_key,identity=identity)
        rt.codex_goal_diagnostics=dict(**binding, observation=dict(command='/goal resume',enter_rpc_invoked=False),
            retained_submit=dict(**binding, version=1, status='enter_acknowledged', intent_at=f.at+.2,
                                 completed_at=f.at+.3,frame_sha256='a'*64))
        f.owner._save_delivery=Mock()
        f.owner._event_target=Mock(return_value=f.target)
        f.owner._record_observation=Mock()
        f.owner._current_blocked_goal=Mock(return_value=None)

    def written(self):
        f=self.f
        f.path.write_bytes(self.old+b''.join((json.dumps(dict(type=k,payload=p,timestamp=self.ts))+'\n').encode()
                                          for k,p in self.rows))
        self.turn=dict(f.turn,**f.queue.task_snapshot(f.path,f.sid))
        f.owner.codex_queue_recovery.current_turn.return_value=self.turn
        return self.turn

    def observe(self):
        f=self.f
        return f.goal.completed_goal_observation(f.target, self.proof, self.turn, f.at+.2)

    def test_success_keeps_transport_unknown_and_persists_once(self):
        f=self.f
        self.written()
        state=f.watch.ScreenState('idle',message_kind='codex')
        for _ in range(2):
            self.assertTrue(f.owner._reconcile_codex_delivery('SURFACE',f.runtime,state))
        item=f.runtime.codex_goal_diagnostics['native_completion']
        self.assertEqual(item['turn_id'],self.new)
        self.assertEqual(item['attempt_id'],f.runtime.send_attempt_id)
        self.assertEqual(item['goal_id'],self.gid)
        self.assertFalse(item['delivery_attributed'])
        self.assertEqual(f.runtime.delivery_status,'unknown')
        self.assertEqual(f.runtime.send_count,0)
        f.owner._save_delivery.assert_called_once()
        for key in ('active','started','context','complete'):
            anchor=item[key]
            data=f.path.read_bytes()[anchor['offset']:anchor['end']]
            self.assertEqual(hashlib.sha256(data).hexdigest(),anchor['sha256'])

    def test_wrong_or_unconfirmed_attempt_never_gets_completion(self):
        f=self.f
        self.written()
        rt=f.runtime
        for change in [dict(attempt_id='drift'),dict(status='enter_intent'),dict(status='outcome_unknown'),
                       dict(identity={}),dict(turn_key='another'),dict(intent_at=f.at+2)]:
            with self.subTest(change=change), patch.dict(rt.codex_goal_diagnostics['retained_submit'],change):
                f.owner._reconcile_codex_delivery('SURFACE',rt,f.watch.ScreenState('idle',message_kind='codex'))
                self.assertNotIn('native_completion',rt.codex_goal_diagnostics)
        f.owner._save_delivery.assert_not_called()

    def test_other_turn_or_input_cannot_confirm_completion(self):
        for step in [('event_msg',dict(type='user_message')), ('event_msg',dict(type='turn_aborted')),
                     ('response_item',dict(type='message',role='user')), self.rows[0], self.rows[1],self.rows[2]]:
            with self.subTest(step=step):
                self.rows.insert(-1,step)
                self.written()
                self.assertIsNone(self.observe())
                self.rows.pop(-2)
        with patch.dict(self.rows[1][1]['turn_attribution'],turn_trigger='user'):
            self.written()
            self.assertIsNone(self.observe())
        with patch.dict(self.rows[0][1],isSidechain=True):
            self.written()
            self.assertIsNone(self.observe())
        with patch.dict(self.rows[-1][1],error=dict(message='still failing')):
            self.written()
            self.assertIsNone(self.observe())

    def test_identity_revision_and_boundary_drift_are_refused(self):
        f=self.f
        self.written()
        self.assertIsNotNone(self.observe())
        for field,value in [('pid',102),('birth',[100,2]),('session_id',str(uuid4())),('model_provider','other')]:
            with patch.dict(self.turn,{field:value}):
                self.assertIsNone(self.observe())
        for change in [dict(goal_id=str(uuid4())),dict(status='active'),dict(updated_at_ms=int(f.at*1000))]:
            with patch.dict(self.goal,change):
                self.assertIsNone(self.observe())
        with patch.dict(self.proof['writer']['lock'],inode=0):
            self.assertIsNone(self.observe())
        with patch.dict(self.proof['provider_database'],inode=0):
            self.assertIsNone(self.observe())
        # Only change the failure. A random thread or turn UUID can contain 429 too.
        banner = b'last status: 429 Too Many Requests'
        status = b'"http_status_code": 429'
        self.assertEqual((self.old.count(banner), self.old.count(status)), (1, 1))
        self.old = self.old.replace(banner, banner.replace(b'429', b'503')).replace(
            status, status.replace(b'429', b'503'))
        self.written()
        self.assertIsNone(self.observe())
