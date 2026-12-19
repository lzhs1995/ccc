"""Exercise both delivery loops with synthetic relay records and no real clients."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import sys
import unittest
from unittest.mock import patch

import test_cmux_agy_image as cmux
import test_herdr_agy as herdr
from test_herdr_agy_layout import frame


WHEN = 1797600000
REQUEST = '0123456789abcdef' * 2
GEN = 'generating and executing'
SUMMARY = 'pre-invocation hook: context summarization'
LEGACY = 'relay: 连接 upstream.example 失败：'
PHASES = ('client_body_read', 'clash_preflight', 'proxy_connect_tunnel', 'clash_route_check',
          'tls_handshake', 'request_send', 'response_headers')


def stamp(when):
    return datetime.fromtimestamp(when).strftime('%m%d %H:%M:%S.%f')


def terminal(when):
    return datetime.fromtimestamp(when, timezone.utc).strftime('%Y-%m-%dT%H:%M:%S%z')


@contextmanager
def client(host, stage, failure):
    cls = cmux.CmuxImage if host == 'cmux' else herdr.Agy524
    f = cls('runTest')
    with patch.object(sys, 'path', [str(herdr.BASE/'runtime')] + sys.path), patch('time.time', return_value=WHEN+1):
        try:
            f.setUp()
            if host == 'cmux':
                f.m = cmux.agy
                f.transcript = f.tr
                f.config = f.guard.guard_config
            else:
                f.pid = f.proc['pid']
                f.config = f.g.guard_config
            f.argv.insert(1, '--gemini_dir=' + str(f.home))
            f.relay = f.home/'relay.jsonl'
            f.relay.touch(mode=0o600)
            (f.home/'.relay.lock').touch(mode=0o600)
            r = dict(log=str(f.relay), profile=str(f.log.parent.parent),
                     transport_prefix='relay: 上游 upstream.example 出错，', id_separator='，请求编号 ',
                     route_prefix='relay: 连接暂不可见，请求编号 ')
            f.config.update(agy_relay=r, agy_502_eof_prefixes=[LEGACY])
            if failure == 'closed':
                detail = LEGACY + 'Remote end closed connection without response'
            else:
                route = failure == 'route'
                name = 'RouteError' if route else 'RemoteDisconnected'
                path = PHASES[:4] if route else PHASES
                record = dict(diagnostic_version=4, request_id=REQUEST, pid=f.pid, method='POST',
                              model='gemini-4-neon', op='streamGenerateContent', mode='sse',
                              relay_auto_retry=False, response_source='local_relay', status_source='local_relay',
                              status=502, error_class=name, error=name, terminal_phase=path[-1],
                              route_reason='connection_not_visible' if route else 'verified',
                              timings_ms={k: 1000 for k in path}, route_elapsed_ms=3000,
                              started_at=terminal(WHEN-len(path)), t=terminal(WHEN), ms=1000*len(path))
                if not route:
                    record['route'] = 'test → relay'
                f.relay.write_text(json.dumps(record) + '\n')
                detail = (r['route_prefix'] if route else r['transport_prefix'] + name + r['id_separator']) + REQUEST
            error = f'agent executor error: {stage}: Error 502, Message: {detail}, Status: UNAVAILABLE, Details: []'
            # The numeric logger field is deliberately different from the foreground PID.
            f.submit = 'I' + stamp(WHEN-30) + f.submit[21:]
            f.log.write_text(f.submit + f'E{stamp(WHEN)}  100 errorreport.go:271] {error}\n')
            wrapped = error.replace('Error 502', 'Error\n502').replace('upstream.example', 'upstream.\nexample')
            wrapped = wrapped.replace('编号 ', '编\n号 ').replace(REQUEST, REQUEST[:12]+'\n'+REQUEST[12:])
            f.frame = frame(('⚠ '+wrapped).splitlines(), [f'Error ID: {f.tid}-10'])
            if host == 'cmux':
                f.empty = f.frame = f.m.SGR.sub('', f.frame).replace('\r\n', '\n')
            yield f
        finally:
            f.doCleanups()


def tick(f):
    result = f.tick()
    if isinstance(result, list):
        result, = result
    return result


def confirm(f):
    at = WHEN + 1.25
    with f.transcript.open('a') as fp:
        print(json.dumps(dict(step_index=11, type='USER_INPUT', source='USER_EXPLICIT', status='DONE',
                              created_at=datetime.fromtimestamp(at, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
                              content='<USER_REQUEST>\n任务请继续\n</USER_REQUEST>')), file=fp)
    with f.log.open('a') as fp:
        fp.write('I' + stamp(at) + f.submit[21:])


class RelayDelivery(unittest.TestCase):
    def round_trip(self, host, stage):
        for failure in ('closed', 'transport', 'route'):
            with self.subTest(failure=failure), client(host, stage, failure) as f:
                self.assertEqual(tick(f), 'submitted')
                self.assertEqual(tick(f), 'pending_no_replay')
                entry, = f.m.load(f.home/f.m.LEDGER)['attempts'].values()
                kind = 'generation' if stage == GEN else 'summary'
                self.assertEqual(entry['kind'], kind)
                self.assertEqual(entry['failure_kind'], kind+'_502_'+failure)
                # Loss of the external diagnostic after submission cannot erase native receipt evidence.
                f.relay.unlink()
                confirm(f)
                self.assertEqual(tick(f), 'native_received')
                if host == 'cmux':
                    f.frame = f.empty
                tick(f)
                if host == 'cmux':
                    self.assertEqual(f.sent, ['任务请继续', 'enter'])
                else:
                    self.assertEqual(f.sends, [('agent.prompt', '任务请继续')])

    def test_herdr_generation(self):
        self.round_trip('herdr', GEN)

    def test_herdr_summary(self):
        self.round_trip('herdr', SUMMARY)

    def test_cmux_generation(self):
        self.round_trip('cmux', GEN)

    def test_cmux_summary(self):
        self.round_trip('cmux', SUMMARY)

    def test_draft_is_untouched(self):
        for host in ('herdr', 'cmux'):
            with self.subTest(host=host), client(host, SUMMARY, 'route') as f:
                draft = f.frame = f.frame.replace('>', '> draft')
                self.assertEqual(tick(f), 'draft_or_unknown')
                self.assertEqual(f.frame, draft)
                self.assertFalse(f.sent if host == 'cmux' else f.sends)

    def test_same_category_different_request_id_is_not_a_match(self):
        for host in ('herdr', 'cmux'):
            with self.subTest(host=host), client(host, GEN, 'transport') as f:
                other = 'a'*32
                f.log.write_text(f.log.read_text().replace(REQUEST, other))
                original = f.relay.read_text()
                f.relay.write_text(original + original.replace(REQUEST, other))
                self.assertNotEqual(tick(f), 'submitted')
                self.assertFalse(f.sent if host == 'cmux' else f.sends)

    def test_herdr_rechecks_at_wire_boundary(self):
        with client('herdr', GEN, 'transport') as f:
            original = f.w.request
            def revoke(ep, server, method, params, scope, before_write=None):
                if method == 'agent.prompt':
                    f.relay.unlink()
                return original(ep, server, method, params, scope, before_write)
            with patch.object(f.w, 'request', revoke):
                self.assertNotEqual(tick(f), 'submitted')
            self.assertFalse(f.relay.exists())
            self.assertFalse(f.sends)

    def test_cmux_rechecks_before_enter(self):
        with client('cmux', SUMMARY, 'route') as f:
            f.after_text = f.relay.unlink
            self.assertNotEqual(tick(f), 'submitted')
            self.assertEqual(tick(f), 'pending_no_replay')
            self.assertEqual(f.sent, ['任务请继续'])


class RelayLimits(unittest.TestCase):
    def test_rotations_global_uniqueness_and_pins(self):
        with client('herdr', GEN, 'transport') as f:
            line = f.relay.read_text()
            for n in (1, 2, 3):
                with self.subTest(rotation=n):
                    other = f.home / ('relay.jsonl.' + str(n))
                    f.relay.replace(other)
                    f.relay.touch(mode=0o600)
                    f.relay.write_text('{}\n')
                    self.assertEqual(f.m._relay_record(f.relay, REQUEST)[0]['request_id'], REQUEST)
                    for duplicate in (line, line.replace(REQUEST, r'\u0030' + REQUEST[1:])):
                        f.relay.write_text(duplicate)
                        self.assertEqual(tick(f), 'relay_duplicate_id')
                    other.replace(f.relay)
            f.relay.write_text(line.rstrip())
            self.assertEqual(tick(f), 'relay_incomplete')
            f.relay.write_text(line.replace('{', '{"pid": 0, ', 1))
            self.assertEqual(tick(f), 'relay_duplicate_key')
            f.relay.write_text(line)
            link = f.home / 'relay.jsonl.3'
            link.symlink_to(f.relay)
            self.assertEqual(tick(f), 'relay_file')
            link.unlink()
            self.assertFalse(f.sends)
            self.assertEqual(tick(f), 'submitted')

    def test_route_limit_persists_through_reload_and_resets_only_on_model_done(self):
        with client('herdr', GEN, 'route') as f:
            record = json.loads(f.relay.read_text())
            error = f.log.read_text().split('errorreport.go:271] ')[1].strip()
            original = f.submit
            f.submit = 'I0101 12:00:00.010000' + original[21:]
            def fail(index, n, at):
                ident = f'{n:032x}'
                f.error = error.replace(REQUEST, ident)
                f.paint(index)
                f.log.write_text(f.log.read_text().replace('0101 12:02:03.123456', stamp(at)).replace(
                    '0101 12:00:00.010000', stamp(at-10)))
                f.relay.write_text(json.dumps(dict(record, request_id=ident, t=terminal(at),
                                                   started_at=terminal(at-4))) + '\n')
            for n in range(4):
                at = WHEN + n*400
                fail(10+n*2, n, at)
                with patch('time.time', return_value=at+331):
                    if n == 3:
                        self.assertEqual(tick(f), 'relay_route_limit')
                        self.assertEqual(len(f.sends), 3)
                        break
                    self.assertEqual(tick(f), 'submitted')
                    f.confirm()
                    self.assertEqual(tick(f), 'native_received')
                    ledger = f.m.load(f.home / f.m.LEDGER)
                    self.assertEqual(len(ledger['attempts']), n+1)
            with f.transcript.open('a') as out:
                print(json.dumps(dict(step_index=16, type='GENERIC', source='MODEL', status='DONE')), file=out)
            fail(17, 4, at+335)
            with patch('time.time', return_value=at+336):
                self.assertEqual(tick(f), 'submitted')
            self.assertEqual(len(f.sends), 4)

    def test_v1_ledger_shape_and_receipt_without_config(self):
        with client('herdr', SUMMARY, 'transport') as f:
            self.assertEqual(tick(f), 'submitted')
            path = f.home / f.m.LEDGER
            ledger = json.loads(path.read_text())
            self.assertEqual(ledger['schema'], 'ccc-agy-524-v1')
            a, = ledger['attempts'].values()
            self.assertEqual(a['kind'], 'summary')
            self.assertEqual(a['failure_kind'], 'summary_502_transport')
            f.config.pop('agy_relay')
            confirm(f)
            self.assertEqual(tick(f), 'native_received')
            a, = f.m.load(path)['attempts'].values()
            self.assertEqual(a['phase'], 'native_received')
            self.assertEqual(len(f.sends), 1)

    def test_transport_boundary_and_sleep(self):
        with client('herdr', SUMMARY, 'transport') as f:
            row = json.loads(f.relay.read_text())
            for change in (dict(pid=8888), dict(status_source='upstream'), dict(response_source='upstream'),
                           dict(method='GET'), dict(kind='tool'), dict(op='listModels'), dict(relay_auto_retry=True),
                           dict(status=503), dict(route_reason='unknown'), dict(terminal_phase='response_body'),
                           dict(client_closed=True), dict(upstream_status=502), dict(bytes=1), dict(client_bytes=False),
                           dict(body_state='interrupted'), dict(provider_request_id='x'), dict(upstream_bytes=1),
                           dict(error_class='SSLCertVerificationError'), dict(t=terminal(WHEN+10)),
                           dict(timings_ms=dict(row['timings_ms'], first_body_byte=None)), dict(ms=1000000)):
                with self.subTest(change=change):
                    f.relay.write_text(json.dumps(dict(row, **change)) + '\n')
                    self.assertTrue(tick(f).startswith('relay_'))
            self.assertFalse(f.sends)
            f.relay.write_text(json.dumps(dict(row, started_at=terminal(WHEN-1236))) + '\n')
            self.assertEqual(tick(f), 'submitted')

    def test_all_numbered_transport_classes_are_literal(self):
        with client('herdr', GEN, 'transport') as f:
            cfg = f.m._extra_502_eof_prefixes(f.config)
            msg = f.log.read_text().split('errorreport.go:271] ')[1].strip()
            for name in ('RemoteDisconnected', 'ConnectionResetError', 'ConnectionAbortedError',
                         'BrokenPipeError', 'TimeoutError', 'timeout', 'SSLEOFError'):
                self.assertEqual(f.m.match_allowed(msg.replace('RemoteDisconnected', name), cfg),
                                 ('generation_502_transport', name, REQUEST))
            for other in ('SSLError', 'Timeout', 'RouteError', 'HTTPError', 'TimeoutError,more'):
                self.assertIsNone(f.m.match_allowed(msg.replace('RemoteDisconnected', other), cfg))
            for other in (REQUEST.upper(), REQUEST[1:], REQUEST + 'f'):
                self.assertIsNone(f.m.match_allowed(msg.replace(REQUEST, other), cfg))

    def test_route_rejects_non_transient_and_post_tls(self):
        with client('cmux', SUMMARY, 'route') as f:
            row = json.loads(f.relay.read_text())
            for reason in ('forbidden_chain', 'leaf_mismatch', 'unknown', 'verified', None):
                f.relay.write_text(json.dumps(dict(row, route_reason=reason)) + '\n')
                self.assertEqual(tick(f), 'relay_route_denied')
            for key in PHASES[4:]:
                f.relay.write_text(json.dumps(dict(row, timings_ms=dict(row['timings_ms'], **{key: 0}))) + '\n')
                self.assertEqual(tick(f), 'relay_phase_mismatch')
            self.assertFalse(f.sent)
            f.relay.write_text(json.dumps(dict(row, op='generateContent', route_reason='controller_timeout')) + '\n')
            self.assertEqual(tick(f), 'submitted')
