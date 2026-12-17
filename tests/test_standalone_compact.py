"""Synthetic standalone Codex screens, original native failures and a local ledger."""
import ctypes
import json
import sqlite3
import textwrap
from contextlib import closing
from datetime import datetime, timezone
import unittest
from unittest.mock import Mock, patch

import ccc_guard_scope
import ccc_codex_goal
import ccc_codex_queue as queue
import ccc_provider_retry as retry
import cmux_codex_watch as core
from tests import test_public_cmux_429 as base
from tests.test_codex_status_chrome import visible_text
from tests.test_compact_proxy_dns import card, LAST
from tests.test_watch import grid_payload


class StandaloneCompact(unittest.TestCase):
    setUp = base.PublicCmuxRetryTests.setUp
    start = base.PublicCmuxRetryTests.start
    cycle = base.PublicCmuxRetryTests.cycle
    assert_count = base.PublicCmuxRetryTests.assert_count

    def screen(self, message, *, queue=False, draft='', goal=False, **kwargs):
        rows = textwrap.wrap('■ ' + message, 100) if message else []
        if queue:
            rows.extend(['', '• Queued follow-up inputs', '  ↳ ' + core.MESSAGE,
                         '  alt + up to edit last queued message'])
        payload = grid_payload(rows, composer='busy' if draft else 'placeholder', **kwargs)
        grid = payload['render_grid']
        if goal:
            footer = next(s for s in grid['row_spans'] if s['text'].startswith('gpt-'))
            footer.update(text='gpt-6-astra · Goal stalled (/goal resume)', cell_width=43)
            grid['row_spans'] = [s for s in grid['row_spans'] if s['text'] != 'Plan mode']
        if draft:
            entry = next(s for s in grid['row_spans'] if s['text'] == 'real user input')
            width = len(draft) * (2 if draft == core.MESSAGE else 1)
            entry.update(text=draft, cell_width=width)
            grid['cursor']['column'] = 2 + width
        self.client.payload = payload
        self.client.text = visible_text(payload)

    def setup_route(self, route='plain', message=None):
        self.message = message or card()
        self.turn['error'] = {'message': self.message, 'codex_error_info': 'other'}
        base.PublicCmuxRetryTests.prepare(self, route)
        self.screen(self.message, goal=route == 'goal', queue=route == 'queue')
        self.goal = self.start(patch.object(ccc_codex_goal, 'blocked_goal', return_value=dict(
            self.turn, kind='goal_blocked', goal_id='goal', at=self.turn['at'] + 9)))
        self.client.resume_codex_goal = lambda *a, **kw: core.CmuxClient.resume_codex_goal(self.client, *a, **kw)
        self.client._control_rpc = Mock(side_effect=self.rpc)

    def rpc(self, method, args):
        if method == 'surface.send_text':
            self.screen(self.message, goal=True, draft=args['text'])
        return {}

    def edit(self, *_):
        self.assert_count(0)
        self.screen(self.message, draft=core.MESSAGE)

    def until_ready(self):
        self.now = self.turn['at'] + 298.9
        self.cycle()
        self.assert_count(0)
        self.assertEqual(self.runtime.provider_retry_status['retry_at'], self.turn['at'] + 299)
        self.assertFalse(self.client.sent)
        self.client._control_rpc.assert_not_called()
        self.probe.assert_not_called()
        self.daemon._provider_retry = retry.ProviderRetryStore(self.db, clock=lambda: self.now, jitter=lambda: 0)
        self.now = self.turn['at'] + 299

    def test_plain_uses_exact_original_deadline_once(self):
        self.setup_route()
        self.until_ready()
        self.cycle()
        self.cycle()
        self.assertEqual([x[-1] for x in self.client.sent], [core.MESSAGE])
        self.assert_count(1)

    def test_goal_uses_native_time_and_rechecks_after_paste(self):
        self.setup_route('goal')
        self.until_ready()
        self.cycle()
        self.assertEqual([x.args[0] for x in self.client._control_rpc.call_args_list],
                         ['surface.send_text', 'surface.send_key'])
        self.assert_count(1)
        self.assertFalse(self.client.sent)

    def test_queue_only_reserves_on_enter(self):
        self.setup_route('queue')
        self.until_ready()
        self.client.edit_codex_queued_prompt.assert_not_called()
        self.cycle()
        self.cycle()
        self.client.edit_codex_queued_prompt.assert_called_once()
        self.client.send_key.assert_called_once_with('workspace-uuid', 'surface-uuid', 'enter')
        self.assert_count(1)
        self.assertFalse(self.client.sent)

    def test_plain_missing_native_or_conflicting_proof(self):
        self.setup_route()
        self.now += 400
        for t in [None, {'kind': 'unknown'}, dict(self.turn, model_provider=''), dict(self.turn, signature=[]),
                  dict(self.turn, error={'message': card(duration='4m58s')}),
                  dict(self.turn, error={'message': card(LAST.replace('demo-paid', 'other'))}),
                  dict(self.turn, error={'message': card(), 'codexErrorInfo': {'httpConnectionFailed': {'httpStatusCode': 429}}})]:
            self.recovery.current_turn.return_value = t
            self.cycle()
            self.assertFalse(self.client.sent)

    def test_screen_is_required(self):
        self.setup_route()
        self.now += 400
        for text in ['', card()[:-1], card() + ' quoted', card(LAST.replace('/v1/responses', '/V1/Responses'))]:
            self.screen(text)
            self.cycle()
            self.assertFalse(self.client.sent)

    def test_goal_no_legacy_fallback(self):
        self.setup_route('goal')
        self.now += 400
        for g in (dict(self.goal.return_value, session_id='changed'),
                  dict(self.goal.return_value, error={'message': card(duration='4m58s')}), None):
            self.goal.return_value = g
            self.cycle()
        self.client._control_rpc.assert_not_called()
        self.assertFalse(self.client.sent)

    def test_goal_changes_after_paste(self):
        self.setup_route('goal')
        self.now += 400
        def changed(method, args):
            self.recovery.current_turn.return_value = dict(self.turn, turn_id='new')
            return self.rpc(method, args)
        self.client._control_rpc.side_effect = changed
        self.cycle()
        self.client._control_rpc.assert_called_once()
        self.assert_count(1)
        self.assertEqual(self.runtime.delivery_status, 'unknown')

    def test_queue_loses_card_after_edit(self):
        self.setup_route('queue')
        self.now += 400
        self.client.edit_codex_queued_prompt.side_effect = lambda *_: self.screen('', draft=core.MESSAGE)
        self.cycle()
        self.client.edit_codex_queued_prompt.assert_called_once()
        self.client.send_key.assert_not_called()
        self.assert_count(0)
        self.screen(card(), draft=core.MESSAGE)
        self.cycle()
        self.client.send_key.assert_called_once()
        self.assert_count(1)

    def test_darwin_placement_uses_official_argv_names_only(self):
        def decode(name):
            data = bytes(ctypes.c_int(1)) + b'/app/codex\0\0/app/' + name.encode() + b'\0'
            return queue._process_placement_args(data + b'CMUX_SURFACE_ID=S\0CMUX_WORKSPACE_ID=W\0\0')
        for name in ('codex', 'codex-aarch64-apple-darwin', 'codex-x86_64-apple-darwin'):
            self.assertEqual(decode(name), {'CMUX_SURFACE_ID': 'S', 'CMUX_WORKSPACE_ID': 'W'})
        for name in ('codex-wrapper', 'codex-aarch64-apple-darwin-extra', 'Codex', 'codex-x86_64-linux', 'node'):
            self.assertIsNone(decode(name))

    def test_original_writer_without_turn_error_log(self):
        self.setup_route('goal')
        self.goal.return_value = None
        self.now += 400
        sid, gid = self.turn['session_id'], '33333333-3333-4333-8333-333333333333'
        lock = self.root / 'thread-writer-locks' / (sid + '.lock')
        path = self.root / 'sessions' / ('rollout-' + sid + '.jsonl')
        database = self.root / 'goals_1.sqlite'
        lock.parent.mkdir()
        lock.touch()
        path.parent.mkdir()
        at = datetime.fromtimestamp(self.turn['at'], timezone.utc)
        events = [dict(type='session_meta', payload=dict(id=sid, model_provider='example')),
                  dict(type='event_msg', timestamp=at.isoformat(), payload=dict(
                      type='task_complete', turn_id=self.turn['turn_id'], error=self.turn['error']))]
        path.write_text(''.join(json.dumps(e) + '\n' for e in events))
        self.turn.update(queue.task_snapshot(path, sid), transcript_path=str(path), birth=[42, 21])
        target = {'surface_id': 'surface-uuid', 'workspace_id': 'workspace-uuid'}
        process = dict(birth=[42, 21], surface_id='surface-uuid', environment_workspace_id='workspace-uuid')
        self.start(patch.object(ccc_guard_scope, 'process', return_value=process))
        with closing(sqlite3.connect(database)) as db:
            db.execute('CREATE TABLE thread_goals (thread_id,goal_id,status,updated_at_ms)')
            files = {p: dict(device=p.stat().st_dev, inode=p.stat().st_ino) for p in (lock, database, path)}
            self.start(patch.object(queue, 'process_writable_files', return_value=files))
            for status, offset in [('paused', -1), ('blocked', -1001), ('blocked', 1), ('blocked', -1)]:
                db.execute('DELETE FROM thread_goals')
                db.execute('INSERT INTO thread_goals VALUES (?,?,?,?)',
                           (sid, gid, status, round(self.turn['at']*1000) + offset))
                db.commit()
                self.assertEqual(bool(queue.compact_blocked_goal(target, self.turn)),
                                 status == 'blocked' and offset == -1)
            for k in ('session_id', 'turn_id', 'birth', 'model_provider'):
                self.assertIsNone(queue.compact_blocked_goal(target, dict(self.turn, **{k: 'changed'})))
            for f in (lock, database, path):
                identity = files.pop(f)
                self.assertIsNone(queue.compact_blocked_goal(target, self.turn))
                files[f] = identity
            self.cycle()
            self.assertEqual(self.client._control_rpc.call_count, 2)
            self.assert_count(1)
            with path.open('a') as f:
                f.write(json.dumps(dict(type='event_msg', timestamp=at.isoformat(),
                                        payload=dict(type='user_message'))) + '\n')
            self.assertIsNone(queue.compact_blocked_goal(target, self.turn))

    def test_official_goal_hint_is_only_allowed_for_our_draft(self):
        self.setup_route('goal')
        self.screen(card(), draft='/goal resume', goal=True)
        grid = self.client.payload['render_grid']
        grid['full'] = True
        row, width = grid['cursor']['row'], grid['columns']
        footer = next(s for s in grid['row_spans'] if s['text'].startswith('gpt-'))
        footer.update(text='gpt-5.4 default · /project · Goal stalled (/goal resume)')
        hint = base.span(row - 2, 0, '› resume')
        grid['row_spans'] += [base.span(i, 0, '─' * width) for i in (row - 1, row + 1)] + [hint]
        def valid():
            current = core.Grid.from_rpc(self.client.payload, 'surface-uuid')
            return core._compact_visible(current, queue.compact_card(card()), draft='/goal resume', goal=True)
        self.assertTrue(valid())
        hint['text'] = '› resume other'
        self.assertFalse(valid())
        hint['text'] = '› resume'
        grid['cursor']['column'] -= 1
        self.assertFalse(valid())

    def test_plain_post_persistence_change_cancels_without_reservation(self):
        self.setup_route()
        self.until_ready()
        save = self.daemon.save
        def changed(*args, **kwargs):
            save(*args, **kwargs)
            self.recovery.current_turn.return_value = dict(self.turn, model_provider='other')
        with patch.object(self.daemon, 'save', side_effect=changed):
            self.cycle()
        self.assertEqual(self.runtime.delivery_status, 'cancelled')
        self.assertFalse(self.client.sent)
        self.assert_count(0)

    def test_plain_pause_during_final_ledger_check(self):
        self.setup_route()
        self.now += 400
        check = self.daemon._compact_budget
        def pause(*args, **kwargs):
            decision = check(*args, **kwargs)
            if kwargs.get('reserve'):
                config = json.loads(self.daemon.config_path.read_bytes())
                config['global_paused'] = True
                core.atomic_write_json(self.daemon.config_path, config)
            return decision
        with patch.object(self.daemon, '_compact_budget', side_effect=pause):
            self.cycle()
        self.assertEqual(self.runtime.delivery_status, 'cancelled')
        self.assertFalse(self.client.sent)

    def test_queue_to_plain_or_goal_cannot_reuse_reservation(self):
        self.setup_route('queue')
        self.now += 400
        self.cycle()
        self.client.send_key.assert_called_once()
        self.daemon._provider_retry = retry.ProviderRetryStore(self.db, clock=lambda: self.now)
        for goal in (False, True):
            self.now += 500
            self.screen(card(), goal=goal)
            self.cycle()
        self.client._control_rpc.assert_not_called()
        self.assertFalse(self.client.sent)
        self.assert_count(1)

    def test_existing_server_floor_and_unknown_delivery_hold(self):
        self.setup_route()
        self.now += 400
        with self.daemon._provider_retry.transaction() as db:
            db.execute('INSERT INTO server_floors VALUES (?,?)', ('example', self.now + 45))
        self.cycle()
        self.assertEqual(self.runtime.provider_retry_status['retry_at'], self.now + 45)
        self.assert_count(0)
        self.now += 46
        for status in ('sending', 'unknown'):
            self.runtime.delivery_status = status
            self.cycle()
            self.assertFalse(self.client.sent)
            self.assertEqual(self.runtime.delivery_status, status)
        self.assert_count(0)
