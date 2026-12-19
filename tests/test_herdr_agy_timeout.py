"""Slow upstream 524 responses must not consume the next cooldown."""
from datetime import datetime
import json
from pathlib import Path
import unittest
from unittest.mock import patch
import test_herdr_agy as fixture


class SlowFailure(unittest.TestCase):
    start = 1797600000

    def setUp(self):
        f = self.f = fixture.Agy524('runTest')
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.home = patch.object(Path, 'home', return_value=f.home)
        self.home.start()
        self.addCleanup(self.home.stop)

    def prepare(self, *, card=True, summary=False):
        f = self.f
        if card:
            root = f.home / 'example/profile/antigravity-cli'
            f.g.guard_config['agy_relay'] = dict(profile=str(root), log=str(f.home/'relay.jsonl'),
                transport_prefix='test: ', route_prefix='route: ', id_separator=' / ')
            root.parent.mkdir(parents=True)
            f.root.rename(root)
            for name in ('log', 'lock', 'transcript'):
                setattr(f, name, root / getattr(f, name).relative_to(f.root))
            f.root = root
            f.argv.insert(1, '--gemini_dir=' + str(root.parent))
            f.files.clear()
            for p in (f.lock, f.log):
                f.files[p] = dict(device=p.stat().st_dev, inode=p.stat().st_ino)
        if summary:
            f.error = f.error.replace('generating and executing', 'pre-invocation hook: context summarization')
            f.paint()
        self.assertEqual(self.tick(0), 'submitted')
        f.confirm(step=11)
        self.assertEqual(self.tick(1), 'native_received')
        self.failure(12, 304)

    def failure(self, index, elapsed):
        f = self.f
        f.paint(index)
        stamp = datetime.fromtimestamp(self.start + elapsed).strftime('%m%d %H:%M:%S.%f')
        f.log.write_text(f.log.read_text().replace('0101 12:02:03.123456', stamp))

    def tick(self, seconds):
        with patch.object(self.f.m.time, 'time', return_value=self.start + seconds):
            return self.f.tick()

    def test_wait_starts_after_generation_timeout(self):
        self.prepare()
        for t in (305, 312, 318):
            self.assertEqual(self.tick(t), 'consecutive_524_backoff')
        self.assertEqual(len(self.f.sends), 1)
        self.assertEqual(self.tick(325), 'submitted')
        self.assertEqual(self.tick(326), 'pending_no_replay')
        self.assertEqual(len(self.f.sends), 2)

    def test_summary_uses_same_wait(self):
        self.prepare(summary=True)
        self.assertEqual(self.tick(305), 'consecutive_524_backoff')
        self.assertEqual(self.tick(325), 'submitted')

    def test_other_store_keeps_existing_timing(self):
        self.prepare(card=False)
        self.assertEqual(self.tick(305), 'submitted')

    def test_only_model_done_resets_even_after_long_wait(self):
        self.prepare()
        with self.f.transcript.open('a') as fp:
            print(json.dumps(dict(step_index=12, type='GENERIC', source='MODEL', status='DONE')), file=fp)
        self.failure(13, 304)
        self.assertEqual(self.tick(305), 'submitted')

    def test_backoff_grows_for_new_errors_without_progress(self):
        self.prepare()
        when = 304
        for offset, delay in enumerate((15, 30, 60, 120, 300, 300)):
            self.assertEqual(self.tick(when + delay - 1), 'consecutive_524_backoff')
            sent = when + delay + min(delay//3, 30) + 1
            self.assertEqual(self.tick(sent), 'submitted')
            self.f.confirm(step=13+2*offset)
            self.assertEqual(self.tick(sent+1), 'native_received')
            when = sent + 302
            self.failure(14+2*offset, when)

    def test_ambiguous_clock_never_shortens_existing_cooldown(self):
        self.prepare()
        with patch.object(self.f.m, '_logged_at', side_effect=ValueError('ambiguous_log_clock')):
            self.assertEqual(self.tick(12), 'consecutive_524_backoff')
            self.assertEqual(self.tick(306), 'submitted')

    def test_different_failures_spread_within_cap_and_stay_stable(self):
        self.prepare()
        f = self.f
        ev, _, log = f.m._candidate_with_transcript(f.g, f.ep, f.row, f.w)
        def sample(idx, at):
            with patch.object(f.m.time, 'time', return_value=self.start + at):
                return f.m._retry_deadline(dict(ev, index=idx), log, self.start, 300, f.root)
        offsets = {sample(i, 306) - self.start - 604 for i in range(12, 60)}
        self.assertTrue(0 <= min(offsets) < max(offsets) <= 30)
        self.assertEqual(sample(12, 308), sample(12, 400))
        eof = dict(ev, kind='generation_502_eof')
        with patch.object(f.m.time, 'time', return_value=self.start+305):
            self.assertEqual(f.m._retry_deadline(eof, log, self.start, 300, f.root), sample(12, 305))

    def test_exact_deadline_survives_reloading_old_ledger(self):
        import importlib
        import sys
        self.prepare()
        f = self.f
        ev, _, _ = f.m._candidate_with_transcript(f.g, f.ep, f.row, f.w)
        due = 304 + 15 + int(f.m.event_key(ev)[:8], 16) % 6
        initial = (f.home/f.m.LEDGER).read_bytes()
        self.assertEqual(self.tick(due - .001), 'consecutive_524_backoff')
        del sys.modules['ccc_herdr_agy']
        f.m = importlib.import_module('ccc_herdr_agy')
        self.assertEqual(self.tick(due - .001), 'consecutive_524_backoff')
        self.assertEqual((f.home/f.m.LEDGER).read_bytes(), initial)
        self.assertEqual(self.tick(due), 'submitted')
        self.assertEqual(self.tick(due + .001), 'pending_no_replay')
        self.assertEqual(len(f.sends), 2)

    def test_eof_then_524_keeps_shared_streak(self):
        f = self.f
        generation = f.error
        f.g.guard_config['agy_502_eof_prefixes'] = ['relay.example: ']
        f.error = (f.m.EOF_502_PREFIX + 'relay.example: EOF occurred in violation of protocol '
                   '(_ssl.c:1129), Status: UNAVAILABLE, Details: []')
        f.paint()
        self.prepare()
        f.error = generation
        self.failure(12, 304)
        self.assertEqual(self.tick(305), 'consecutive_524_backoff')
        self.assertEqual(self.tick(325), 'submitted')
        self.assertEqual(len(f.sends), 2)

    def test_cooldown_ignores_changed_presence_and_other_hosts(self):
        self.prepare()
        f = self.f
        ev, _, log = f.m._candidate_with_transcript(f.g, f.ep, f.row, f.w)
        with patch.object(f.m.time, 'time', return_value=self.start+305):
            bad = dict(ev, native=dict(ev['native'], lock={'device': 0, 'inode': 0}))
            self.assertEqual(f.m._retry_deadline(bad, log, self.start, 15, f.root), self.start + 15)
            self.assertEqual(f.m._retry_deadline(ev, log, self.start, 0, f.root), self.start)
            self.assertEqual(f.m._retry_deadline(ev, log, self.start+305, 15, f.root), self.start + 320)
