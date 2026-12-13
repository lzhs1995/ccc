"""Exercise the real service loop using only synthetic in-memory collaborators."""
import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch


SOURCE = Path(__file__).resolve().parents[1] / 'integrations/herdr/guard/ccc_herdr_production187.py'


class CycleTimingTests(unittest.TestCase):
    def simulate(self, costs, fail=None, reject_publish=False, agy=False):
        spec = importlib.util.spec_from_file_location('timing_fixture', SOURCE)
        prod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(prod)
        now = 100.0
        reports, calls = [], []
        self.calls = calls

        def step(name):
            nonlocal now
            calls.append(name)
            now += costs[len(reports)].get(name, 0)
            if name == fail:
                raise ValueError('fixture detail')

        def capture(state):
            step('capture')
            return {'mode': 'armed', 'codex_failed_turn_attribution': {'failed_turns': 3}}

        def recheck():
            step('recheck')
            if reject_publish and calls.count('recheck') == 7:
                raise RuntimeError('stop before publishing')

        def sleep(seconds):
            self.assertEqual(seconds, reports[-1]['cycle_metrics']['next_poll_in_seconds'])
            if len(reports) == len(costs):
                raise StopIteration

        root = SOURCE.parent
        config = {'agy_524': agy, 'observer': {'dependency_manifest_sha256': ''}, 'state': '.',
                  'original_stores': {'lock_identity': 'fixture'}}
        fake = {
            'ccc_herdr_agy': NS(step=lambda guard, *a: (
                setattr(self, 'ledger_required', getattr(guard, 'agy_ledger_required', None)), step('agy'))),
            'ccc_guard_scope': NS(birth=lambda pid: 0),
            'ccc_herdr_exit_context': NS(ExitContextMonitor=lambda *a, **kw: NS(
                tick=lambda *a, **kw: step('exit_context'))),
            'ccc_original_host_service': NS(OriginalHostedService=lambda *a, **kw: NS(
                tick=lambda *a: step('hosted_exit'))),
            'ccc_compact_runtime': NS(libraries=lambda: (), control_locks=None),
            'ccc_recovery_progress_runtime': NS(ProgressMonitor=lambda *a: NS(
                tick=lambda *a, **kw: step('progress'))),
        }
        paired = NS(verify_pair=lambda cfg: step('preflight'), loaded_origins=lambda m: {})
        transport = NS(request=None, build_guard_class=lambda orig: orig,
                       step=lambda *a: step('claude'), atomic=lambda path, data: reports.append(data))
        codex = NS(build_guard_class=lambda orig: lambda cfg: NS(capture=capture),
                   step=lambda *a: step('codex'))
        prod.time = NS(monotonic=lambda: now, time=lambda: -1000, sleep=sleep)
        prod.verify_release = lambda *a: ({}, config)
        prod.load_dependencies = lambda *a: (paired, root, {'files': {}, 'mac': ''}, {},
                                             NS(Observer=None), transport, codex, {})
        prod.OriginalOwner = Mock()
        prod.OriginalOwner.return_value.__enter__ = Mock(return_value=NS(recheck=recheck))
        prod.OriginalOwner.return_value.__exit__ = Mock(return_value=False)
        prod.verify_activation = lambda *a: {'old_guard': {'pid': 0}, 'ledger_preimages': {
            'herdr-agy-input-ledger.json': {'exists': True}} if agy else {}}
        prod.publish_first_adoption = lambda *a: None
        prod.pinned = lambda *a: ''
        with patch.dict(sys.modules, fake):
            try:
                prod.serve(root, root, '', root, '', once=len(costs) == 1)
            except StopIteration:
                self.assertEqual(len(reports), len(costs))
        return reports

    def test_agy_is_optional_and_follows_codex(self):
        result, = self.simulate([{'agy': 0.25}], agy=True)
        self.assertIs(self.ledger_required, True)
        self.assertLess(self.calls.index('codex'), self.calls.index('agy'))
        self.assertLess(self.calls.index('agy'), self.calls.index('progress'))
        self.assertEqual(result['cycle_metrics']['recent_five_stage_timings'][0]['stage_seconds']['agy'], 0.25)

    def test_slow_step_preserves_cadence_and_attribution(self):
        result, = self.simulate([{'capture': 2, 'codex': 470, 'progress': 3.98}])
        self.assertEqual(self.calls, ['recheck', 'preflight', 'capture', 'recheck', 'claude',
                                      'recheck', 'codex', 'recheck', 'exit_context', 'recheck',
                                      'hosted_exit', 'recheck', 'progress', 'recheck'])
        m = result['cycle_metrics']
        row, = m['recent_five_stage_timings']
        self.assertEqual(row['slowest_stage'], 'codex')
        self.assertIsNone(row['failed_stage'])
        self.assertAlmostEqual(m['elapsed_seconds'], 475.98)
        self.assertAlmostEqual(sum(row['stage_seconds'].values()), m['elapsed_seconds'])
        self.assertEqual(m['next_poll_in_seconds'], 0.25)
        self.assertEqual(result['failed_turn_attribution']['failed_turns'], 3)

    def test_each_held_step_identified_with_no_replay(self):
        for name in ('preflight', 'capture', 'claude', 'codex', 'exit_context', 'hosted_exit', 'progress'):
            with self.subTest(name=name):
                result, = self.simulate([{name: 2.25}], fail=name)
                m = result['cycle_metrics']
                row, = m['recent_five_stage_timings']
                self.assertTrue(m['observation_held'])
                self.assertIsNone(result['failed_turn_attribution']['failed_turns'])
                self.assertEqual(row['failed_stage'], name)
                self.assertEqual(row['stage_seconds'][name], 2.25)
                self.assertNotIn('fixture detail', json.dumps(m))
                self.assertEqual(self.calls.count(name), 1)
                self.assertEqual(self.calls[-2:], [name, 'recheck'])

    def test_five_cycles_aligned_with_elapsed(self):
        reports = self.simulate([{'capture': i / 4} for i in range(1, 7)])
        self.assertEqual(len(reports), 6)
        for i, result in enumerate(reports, 1):
            m = result['cycle_metrics']
            expected = [j / 4 for j in range(max(1, i - 4), i + 1)]
            self.assertEqual(m['recent_five_elapsed_seconds'], expected)
            self.assertEqual([s['stage_seconds']['capture'] for s in m['recent_five_stage_timings']], expected)
            self.assertEqual(m['next_poll_in_seconds'], 5 - i / 4)

    def test_ownership_failure_outside_cycle_still_propagates(self):
        with self.assertRaisesRegex(RuntimeError, 'stop before publishing'):
            self.simulate([{}], reject_publish=True)


if __name__ == '__main__':
    unittest.main()
