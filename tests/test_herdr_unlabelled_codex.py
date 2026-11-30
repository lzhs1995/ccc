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
