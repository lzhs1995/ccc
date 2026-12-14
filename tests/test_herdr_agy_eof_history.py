"""Synthetic, offline evidence for one exhausted AGY relay request."""
from datetime import datetime, timezone
import importlib.util
import json
from pathlib import Path
import unittest


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


BASE = Path(__file__).resolve().parents[1]
agy = load('agy_for_history', BASE/'integrations/herdr/guard/ccc_herdr_agy.py')
fixture = load('agy_fixture', BASE/'tests/test_herdr_agy.py')
PIN = 'relay: '
TAIL = 'EOF occurred in violation of protocol (_ssl.c:1129), Status: UNAVAILABLE, Details: []'
EOF = agy.EOF_502_PREFIX + PIN + TAIL
OLD = agy.EOF_502_PREFIX + 'connection lost, Status: UNAVAILABLE, Details: []'
GEN = agy.PREFIX + 'generating and executing' + agy.SUFFIX


class ExhaustedTurn(unittest.TestCase):
    def setUp(self):
        self.client = fixture.Agy524()
        self.client.setUp()
        self.addCleanup(self.client.doCleanups)
        self.sid, self.tid = self.client.sid, self.client.tid
        self.card = ('generation_502_eof', self.tid, 30)
        self.lines, self.rows = [], []
        self.start = 1736337600

        def add(at, where, text, level='I'):
            stamp = datetime.fromtimestamp(self.start + at).strftime('%m%d %H:%M:%S')
            self.lines.append(f'{level}{stamp}.100000  301 {where}.go:101] {text}\n')

        def step(n, at, kind, src='SYSTEM', **kw):
            stamp = datetime.fromtimestamp(self.start + at, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
            self.rows.append(dict(step_index=n, created_at=stamp, source=src, type=kind, status='DONE', **kw))

        def pair(at, msg):
            add(at, 'errorreport', msg, 'E')
            add(at, 'errorreport', msg[len(agy.PREFIX):], 'E')

        for verb, name in [('Forwarding', 'conversation_manager'), ('Sending', 'server')]:
            add(0, name, f'{verb} user message to conversation {self.sid} (items=1, media=0)')
        add(0, 'latency_breakdown', self.client.submit.split('] ', 1)[1].rstrip())
        step(10, 0, 'USER_INPUT', 'USER_EXPLICIT')
        pair(2, GEN)
        step(12, 2, 'SYSTEM_MESSAGE')
        pair(4, GEN)
        step(14, 4, 'SYSTEM_MESSAGE')
        pair(6, OLD)
        step(16, 6, 'SYSTEM_MESSAGE')
        step(17, 7, 'GENERIC', 'MODEL')
        pair(8, GEN)
        step(19, 8, 'SYSTEM_MESSAGE')
        add(9, 'machine_generate', 'Run: attempt 1 failed (earlier request), retrying in 1s')
        step(20, 10, 'PLANNER_RESPONSE', 'MODEL')
        step(21, 12, 'SYSTEM_MESSAGE')
        detail = EOF[len(agy.PREFIX+'generating and executing: '):]
        for n in range(1, 9):
            add(10+2*n, 'machine_generate', f'Run: attempt {n} failed ({detail}), retrying in 2s')
            step(21+n, 10+2*n, 'ERROR_MESSAGE', error=f'API error (attempt {n}): {detail}')
        pair(28, EOF)

    def evidence(self, lines=None, rows=None, card=None, sid=None, pins=(PIN,)):
        log = b''.join(x.encode() for x in (self.lines if lines is None else lines))
        transcript = b''.join((json.dumps(r)+'\n').encode() for r in (self.rows if rows is None else rows))
        return agy.provenance((None, 83, log), sid or self.sid, card or self.card, (None, 17, transcript), pins)

    def test_requires_complete_cross_source_run(self):
        proof = self.evidence()
        self.assertEqual(proof['kind'], 'generation_502_eof')
        self.assertEqual(self.evidence(self.lines+['telemetry\n']), proof)
        for i in range(len(self.lines)):
            with self.subTest(log=i):
                if 'earlier request' in self.lines[i]:
                    continue
                with self.assertRaises(agy.Hold):
                    self.evidence(self.lines[:i]+self.lines[i+1:])
        for i in range(len(self.rows)):
            with self.subTest(transcript=i), self.assertRaises(agy.Hold):
                self.evidence(rows=self.rows[:i]+self.rows[i+1:])

    def test_mixed_operations_are_not_proof(self):
        for label, changed in (
                ('past veto', [x.replace('Error 502, Message: connection', 'Error 503, Message: connection') for x in self.lines]),
                ('retry time', [x.replace('retrying in 2s', 'retrying in 20s') for x in self.lines]),
                ('later input', self.lines + self.lines[:3]),
                ('later machine run', self.lines + self.lines[-3:-2]),
                ('later error', self.lines + self.lines[3:5]),
                ('duplicate', self.lines[:-3]+self.lines[-4:]),
                ('new worker', [x.replace('301 machine_generate', '302 machine_generate') for x in self.lines]),
                ('early failure', [x.replace('agent executor error: generating', 'agent executor error: reading') for x in self.lines])):
            with self.subTest(label=label), self.assertRaises(agy.Hold):
                self.evidence(lines=changed)
        for kw in (dict(sid=self.tid), dict(pins=()), dict(card=('generation_502_eof', self.sid, 30)),
                   dict(card=('generation_502_eof', self.tid, 31)), dict(card=('generation', self.tid, 30))):
            with self.subTest(case=kw), self.assertRaises(agy.Hold):
                self.evidence(**kw)
        for i, change in [(-1, dict(error='different')), (-2, dict(source='MODEL')),
                          (-9, dict(type='USER_INPUT')), (-10, dict(status='RUNNING')),
                          (4, dict(status='RUNNING')), (2, dict(content=GEN))]:
            rows = self.rows.copy()
            rows[i] = dict(rows[i], **change)
            with self.subTest(index=i), self.assertRaises(agy.Hold):
                self.evidence(rows=rows)

    def test_two_cycles_one_survey_key_one_continuation(self):
        c = self.client
        c.g.guard_config['agy_502_eof_prefixes'] = [PIN]
        c.log.write_text(''.join(self.lines))
        c.transcript.write_text(''.join(json.dumps(r)+'\n' for r in self.rows))
        red = [fixture.color(1, '⚠ '+EOF.split(' (_ssl')[0]), fixture.color(1, '(_ssl'+EOF.split(' (_ssl')[1]),
               fixture.color(8, 'Error ID: '+self.tid+'-30'), '']
        c.frame = '\r\n'.join(red + c.frame.split('\r\n')[-4:])
        c._survey_transport()
        c.frame = '\r\n'.join(red + [agy.SURVEY_LINE1_RAW, agy.SURVEY_LINE2_RAW, '', c.empty_frame.split('\r\n')[-1]])
        self.assertEqual(c.tick(), 'survey_submitted')
        self.assertEqual(c.tick(), 'survey_pending_no_replay')
        self.assertEqual(c.sends, [])
        c.frame = c.empty_frame
        self.assertEqual(c.tick(), 'submitted')
        self.assertEqual(c.tick(), 'pending_no_replay')
        self.assertEqual(c.sends, [('agent.prompt', agy.PROMPT)])
