import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import patch

HERDR = Path(__file__).resolve().parents[1] / 'integrations/herdr'
with patch.object(sys, 'path', [str(HERDR / 'guard'), *sys.path]):
    import ccc_herdr_codex as codex
    import ccc_herdr_guard as transport


class ForegroundTests(TestCase):
    def setUp(self):
        self.binary = Path(__file__).resolve()
        self.endpoint = dict(socket='sock', session='test', cmux_workspace_id='outer', cmux_surface_id='surface')
        self.pane = dict(agent=None, agent_session=None, pane_id='w1:p1', workspace_id='w1',
                         tab_id='w1:t1', terminal_id='t1')
        self.env = dict(HERDR_ENV='1', HERDR_SOCKET_PATH='sock', HERDR_PANE_ID='w1:p1',
                        HERDR_WORKSPACE_ID='w1', HERDR_TAB_ID='w1:t1', HERDR_SESSION='test',
                        CMUX_WORKSPACE_ID='outer', CMUX_SURFACE_ID='surface')
        self.current = dict(pid=501, birth=[100, 4], pgid=501, tty='ttys009', argv=['codex'], agent_kind='codex',
                            executable=str(self.binary), environment=self.env)

    def select(self, processes=None, pane=None, pgid=501):
        return transport._select_herdr_foreground(processes or [self.current], self.endpoint,
            pane or self.pane, pgid, codex_binary=self.binary)

    def test_single_current_native_codex(self):
        self.assertIs(self.current, self.select())
        with self.assertRaises(RuntimeError):
            transport._select_herdr_foreground([self.current],self.endpoint,self.pane,501)

    def test_labelled_codex_still_works_with_wrapper(self):
        self.assertIs(self.current, self.select([self.current, {'agent_kind': None}], dict(self.pane, agent='codex')))

    def test_ambiguous_foreground_and_alien_placement(self):
        for agents in ([self.current, {'agent_kind': None}], [self.current, self.current],
                       [dict(self.current, executable='/tmp/codex')], [dict(self.current, agent_kind=None)],
                       [dict(self.current, agent_kind='claude')], [dict(self.current, pgid=150)]):
            with self.subTest(agents=agents), self.assertRaises(RuntimeError):
                self.select(agents)
        for key in self.env:
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                self.select([dict(self.current, environment=dict(self.env, **{key:'another'}))])

    def test_other_label_session_or_missing_terminal_refused(self):
        for pane in (dict(self.pane, agent='grok'), dict(self.pane, agent='claude'),
                     dict(self.pane, agent_session={'agent':'grok'}), dict(self.pane, terminal_id='')):
            with self.subTest(pane=pane), self.assertRaises(RuntimeError):
                self.select(pane=pane)

    def moved(self, pane=None, *, env=None, snapshot=None, proc=None, binary=True):
        pane = pane or dict(self.pane, agent='codex', tab_id='w1:t2')
        snap = snapshot or dict(version='0.9.5', protocol=22, panes=[pane],
                                tabs=[dict(workspace_id='w1', tab_id='w1:t2')])
        client = dict(proc or self.current, environment=env or self.env)
        view = dict(pane_id='w1:p1', foreground_process_group_id=501,
                    foreground_processes=[dict(pid=501)])
        guard = object.__new__(transport.build_guard_class(object))
        guard.guard_config = {'codex_binary': str(self.binary) if binary else None}
        guard.cli = lambda *args: {'process_info': view}
        guard.scope = object()
        guard.process = lambda pid: dict(client)
        guard.native_info = lambda pid: SimpleNamespace(ppid=20)
        with (patch.object(transport, 'request', return_value={'result': {'snapshot': snap}}),
              patch.object(transport, 'native_terminal_name', return_value='ttys009'),
              patch.object(transport, '_extract_resume_id', return_value=None)):
            return guard.foreground(self.endpoint, pane, {'pid': 20})

    def test_tab_move_preserves_foreground_and_attempt_generation(self):
        for label in (None, 'codex'):
            pane = dict(self.pane, agent=label, tab_id='w1:t2')
            current = self.moved(pane)
            self.assertEqual(current['environment']['HERDR_TAB_ID'], 'w1:t1')
            self.assertEqual(current['codex_tab_move']['current'], 'w1:t2')
            server = {'pid': 20}
            before = transport.generation(self.endpoint, self.pane, self.current, server)
            after = transport.generation(self.endpoint, pane, current, server)
            self.assertEqual(before, after)
            for phase in ('submitted', 'write_unknown', 'receipt_unknown'):
                attempt = dict(phase=phase, binding=before, input_operations=1)
                self.assertTrue(transport.same_generation(attempt, after))
                self.assertFalse(transport.retryable_zero_input(attempt))

    def test_tab_move_rejects_unrelated_changes(self):
        for key in self.env:
            with self.subTest(key=key), self.assertRaises((ValueError, RuntimeError)):
                self.moved(env=dict(self.env, **{key: 'other'}))
        for tab in ('w2:t1', 'w1:t', 'w1:t1:more'):
            with self.subTest(tab=tab), self.assertRaises((ValueError, RuntimeError)):
                self.moved(env=dict(self.env, HERDR_TAB_ID=tab))
        for change in (dict(executable='/tmp/not-the-client'), dict(pgid=502), dict(agent_kind='claude')):
            with self.subTest(change=change), self.assertRaises((ValueError, RuntimeError)):
                self.moved(proc=dict(self.current, **change))
        with self.assertRaises((ValueError, RuntimeError)):
            self.moved(binary=False)
        with self.assertRaises((ValueError, RuntimeError)):
            self.moved(env=dict(self.env, HERDR_ENV='0'))

    def test_tab_move_rejects_ambiguous_snapshot(self):
        pane = dict(self.pane, agent='codex', tab_id='w1:t2')
        snap = dict(version='0.9.5', protocol=22, panes=[pane],
                    tabs=[dict(workspace_id='w1', tab_id='w1:t2')])
        for change in (dict(protocol=23), dict(tabs=[]), dict(panes=[pane, pane]),
                       dict(panes=[pane, dict(pane, pane_id='w1:p2')]),
                       dict(panes=[dict(pane, terminal_id='another')]),
                       dict(panes=[dict(pane, tab_id='w1:t3')]),
                       dict(panes=[dict(pane, agent='claude')])):
            with self.subTest(change=change), self.assertRaises((ValueError, RuntimeError)):
                self.moved(snapshot=dict(snap, **change))

    def test_tab_move_requires_selected_native_sid(self):
        sid = '11111111-1111-4111-8111-111111111111'
        session = dict(agent='codex', kind='id', source='herdr:codex', value=sid)
        pane = dict(self.pane, agent='codex', tab_id='w1:t2', agent_session=session)
        current = self.moved(pane, binary=False)
        turn = dict(session_id=sid, pid=501, birth=[100, 4], transcript_path='/tmp/example',
                    native_selection_source='independent_optional_legacy_reader')
        codex._verify_moved_thread(current, turn)
        for change in (dict(session_id='22222222-2222-4222-8222-222222222222'),
                       dict(native_selection_source=None), dict(pid=502), dict(birth=[100, 5])):
            with self.subTest(change=change), self.assertRaises(ValueError):
                codex._verify_moved_thread(current, dict(turn, **change))
        with self.assertRaises(ValueError):
            codex._verify_moved_thread(dict(current, native_resume_id='different'), turn)

    def test_labelled_final_check_refuses_tab_changed_after_screen_read(self):
        self.pane = dict(self.pane, agent='codex')
        with self.assertRaises(ValueError):
            self.verify([self.pane, dict(self.pane, tab_id='w1:t2')], [self.current] * 2)

    def test_moved_null_snapshot_is_local_failure(self):
        for envelope in (None, {'result': None}, {'result': {'snapshot': None}}):
            with self.subTest(envelope=envelope), patch.object(transport, 'request', return_value=envelope):
                with self.assertRaises(ValueError):
                    transport._moved_codex(SimpleNamespace(guard_config={'codex_binary': str(self.binary)}, scope=None),
                        self.endpoint, dict(self.pane, agent='codex', tab_id='w1:t2'), {}, [self.current], 501)

    def test_moved_pending_attempt_survives_unavailable_reader(self):
        for phase in ('submitted', 'write_unknown', 'receipt_unknown'):
            for route in ('continue', 'goal_resume'):
                with self.subTest(phase=phase, route=route), tempfile.TemporaryDirectory() as tmp:
                    self.check_pending_move(Path(tmp), phase, route)

    def check_pending_move(self, state, phase, route):
        with patch.object(sys, 'path', [str(HERDR/'observer'), *sys.path]):
            import ccc_herdr_observer as observer
        server = {'pid': 20}
        pane = dict(self.pane, agent='codex', tab_id='w1:t2')
        proc = self.moved(pane)
        bound = transport.generation(self.endpoint, self.pane, self.current, server)
        cls = codex.build_guard_class(observer.Observer)
        guard = object.__new__(cls)
        guard.config = {'endpoints': [self.endpoint]}
        guard.guard_config = {'armed': True}
        guard.sources = 1
        guard.server = lambda *args: server
        guard.cmux_membership = lambda *args: {}
        guard.cli = lambda _, args: ({'snapshot': dict(version='0.9.5', protocol=22, panes=[pane])}
                                       if args[0] == 'api' else {'text': ''})
        cache_key = (self.endpoint['socket'], pane['pane_id'])
        guard.codex_sources = {cache_key: {'turn': {'session_id': 'stale'}}}
        key = observer.target_key(*cache_key)
        path = state/'herdr-codex-input-ledger.json'
        attempt = dict(phase=phase, binding=bound, key=key, input_operations=1, attempted_at=1,
                       route=route, source={'turn': dict(pid=501, birth=[100, 4], session_id='before'), 'goal': {}})
        path.write_text(json.dumps({'attempts': {'original': attempt}}))
        recovery = SimpleNamespace(ACTIVE={}, same_session=None)
        with (patch.dict(sys.modules, {'ccc_encrypted_recovery': recovery}),
              patch.object(guard, 'foreground', return_value=proc) as foreground,
              patch.object(codex, '_read_selected', return_value=({'kind': 'unknown'}, {'status': 'unknown'})),
              patch.object(codex, 'statusline_maintenance'), patch.object(codex, 'compact_store', return_value={}),
              patch.object(codex, 'receipt', wraps=codex.receipt) as receive,
              patch.object(transport, 'submit_with_fallback') as send):
            if route == 'continue':
                receive.return_value = None
            snapshot = observer.Observer.capture(guard, state)
            row, = snapshot['agents']
            self.assertTrue(row['process_bound'])
            self.assertFalse(row['native_reader_available'])
            self.assertFalse(row['continuation_eligible'])
            self.assertEqual(foreground.call_count, 2)
            self.assertNotIn(cache_key, guard.codex_sources)
            codex.step(guard, snapshot, state)
            receive.assert_called_once()
            if route == 'goal_resume':
                self.assertIsNone(receive.call_args.kwargs['current_proof'])
            self.assertTrue(row['attention_required'])
            self.assertEqual(row['submit_phase'], 'pending')
            self.assertEqual(json.loads(path.read_bytes())['attempts']['original']['phase'], phase)
            guard.codex_sources[cache_key] = {'turn': {'session_id': 'before'}, 'goal': {}}
            receive.return_value = {'sha256': 'verified'}
            codex.step(guard, snapshot, state)
            saved, = json.loads(path.read_bytes())['attempts'].values()
            self.assertEqual(saved['phase'], 'native_goal_resumed' if route == 'goal_resume' else 'native_received')
            self.assertNotIn('attention_required', saved)
            self.assertEqual(saved['input_operations'], 1)
            send.assert_not_called()

    def test_discovery_keeps_identity_and_refusals_local_to_pane(self):
        guards = transport.build_guard_class(object)
        instance = object.__new__(guards)
        instance._capture_process_cache={}
        instance.config={'endpoints':[self.endpoint]}
        instance.servers={'test':{}}
        instance.scope=None
        instance.pane_snapshots={}
        shell = dict(self.pane, pane_id='w1:p2')
        other = dict(self.pane, agent='grok', pane_id='w1:p3')
        snap={'protocol':22,'version':'0.9.5','panes':[self.pane,shell,other]}

        def foreground(endpoint,pane,server):
            if pane['pane_id']==shell['pane_id']:
                raise RuntimeError('shell')
            return self.select(pane=pane)

        instance.foreground=foreground
        with (patch.object(transport,'request',return_value={'result':{'snapshot':snap}}),
              patch.object(sys,'path',[str(HERDR/'observer'),*sys.path])):
            capture=instance.cli('test',['api','snapshot'])['snapshot']
            self.assertEqual(['codex',None,'grok'],[p['agent'] for p in capture['panes']])
            self.assertEqual([None,None,'grok'],[p['agent'] for p in instance.pane_snapshots['test']['panes']])
            instance._capture_process_cache=None
            self.assertIs(snap,instance.cli('test',['api','snapshot'])['snapshot'])

    def verify(self, panes, currents, screen=('› Ask Codex to do anything\n  GPT-example'), turns=None):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        state=Path(folder.name)
        config=state/'config.json'
        config.write_text(json.dumps({'mode':'armed','global_paused':False}))
        snapshots=iter(panes)
        observations=iter(currents)
        turn={'turn_id':'first'}
        def cli(_,args):
            if args==['api','snapshot']:
                return {'snapshot':{'panes':[next(snapshots)]}}
            return {'text':screen}
        guard=SimpleNamespace(cli=cli,foreground=lambda *args:next(observations),
                              guard_config={'ccc_config':str(config)})
        with (patch.object(transport,'verify_membership'), patch.object(codex,'request_attempts',return_value=[]),
              patch.object(codex,'read_current',side_effect=turns or [(turn,{}),(turn,{})]),
              patch.object(codex,'native_admission',return_value=(True,None,'http_503'))):
            return codex.verify_original(guard,self.endpoint,self.pane,self.current,{},dict(turn=turn,goal={}),state)

    def test_final_check_revalidates_same_generation_and_turn(self):
        self.assertEqual('armed',self.verify([self.pane,self.pane],[self.current,self.current])['mode'])
        for field,val in [('pid',1001),('birth',[123,0]),('pgid',1099),('tty','new'),
                          ('argv',['a']),('environment',{}),('executable','/tmp/codex')]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.verify([self.pane,self.pane],[self.current,dict(self.current,**{field:val})])
        with self.assertRaises(ValueError):
            self.verify([self.pane,self.pane],[self.current,self.current],turns=[({'turn_id':'first'},{}),({}, {})])

    def test_relabelled_terminal_or_draft_blocks_input(self):
        for update in (dict(agent='claude'),dict(terminal_id='other'),dict(agent_session={'agent':'grok'})):
            with self.subTest(update=update),self.assertRaises(ValueError):
                self.verify([self.pane,dict(self.pane,**update)],[self.current,self.current])
        with self.assertRaises(ValueError):
            self.verify([self.pane],[self.current],screen='› unfinished')


if __name__=='__main__':
    main()
