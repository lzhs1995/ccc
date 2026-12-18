"""Offline fixtures for the two AGY card readers and native Sending records."""
import importlib.util
import itertools
from pathlib import Path
import unittest


SOURCE = Path(__file__).resolve().parents[1] / 'integrations/herdr/guard/ccc_herdr_agy.py'
SPEC = importlib.util.spec_from_file_location('agy_layout', SOURCE)
agy = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(agy)
TID = '11111111-2222-3333-4444-555555555552'
LABEL = f'Error ID: {TID}-10'
PIN = 'relay-proxy: cannot reach upstream.example: '
EOF = (agy.EOF_502_PREFIX + PIN + 'EOF occurred in violation of protocol '
       '(_ssl.c:1129), Status: UNAVAILABLE, Details: []')
GEN = agy.PREFIX + 'generating and executing' + agy.SUFFIX


def frame(rows, labels=(LABEL,), prompt='>'):
    def color(n, line):
        return f'\x1b[0m\x1b[38;5;{n}m{line}\x1b[0m'
    rule = '─' * 40
    return '\r\n'.join([*(color(1, s) for s in rows), *(color(8, s) for s in labels),
                        '', rule, color(12, prompt), rule, '? for shortcuts   Gemini 4 Neon · medium'])


class Layout(unittest.TestCase):
    def check(self, text, expected=None, pins=(PIN,)):
        for read in (agy.screen, agy.screen_plain):
            with self.subTest(reader=read.__name__):
                screen = text if read is agy.screen else agy.SGR.sub('', text)
                if expected:
                    self.assertEqual(read(screen, pins), (expected, TID, 10))
                else:
                    with self.assertRaises(agy.Hold):
                        read(screen, pins)

    def test_indented_mixed_breaks_and_wrapped_id(self):
        for msg, kind in agy.ALLOWED.items():
            text = msg.replace('executor error', 'executor   error').replace('Message: ,', 'Message:,')
            text = text.replace('Origin Time-out', 'Origin   Time-out')
            self.check(frame(['  ⚠   ' + text[:13], '  ' + text[13:text.index('Error')],
                              '   ' + text[text.index('Error'):-17], '  ' + text[-17:]],
                             ['  Error   ID:  ', '   ' + TID[:19], '  ' + TID[19:] + '-10']), kind)
        self.check(frame(['⚠ ' + EOF[:75], '  ' + EOF[75:].split(' protocol')[0],
                          '  protocol   (_ssl.c:1129), Status: UNAVAILABLE, Details: []'],
                         [LABEL[:23], '  ' + LABEL[23:]]), 'generation_502_eof')

    def test_bounds_truncation_draft_and_menu(self):
        rows = ['⚠ ' + GEN[:15]] + ['  ' + GEN[i:i + 15] for i in range(15, 105, 15)] + [GEN[105:]]
        self.check(frame(rows), 'generation')
        self.check(frame(rows[:-1] + [rows[-1][:-1], ']']))
        for msg in [GEN[:-1], GEN + ' later', GEN.replace('524', '502'), GEN.replace('524', '503'),
                    GEN.replace('524', '52 4'), GEN.replace('Time-out', 'Time out'),
                    GEN.replace('Message: ,', 'Message: 0,'), GEN.replace('Origin ', 'Origin\t'),
                    GEN.replace('Origin ', 'Origin\u200b'), GEN.replace('and', 'AND')]:
            self.check(frame(['⚠ ' + msg]))
        for labels in ([LABEL, 'other'], [LABEL, '0'], [LABEL[:13], '', LABEL[13:]],
                       [LABEL[:13], LABEL[13:23], LABEL[23:33], LABEL[33:]],
                       [LABEL[:23] + ' ' + LABEL[23:]], [LABEL[:-2] + '01'], [LABEL + ' queued']):
            self.check(frame(rows, labels))
        for prompt in ('> 0', '> draft', '>\r\ntext', '1. OK'):
            self.check(frame(rows, prompt=prompt))
        self.check(frame(rows).replace('? for shortcuts', 'esc to cancel'))
        self.check(frame(['⚠ ' + GEN[:70], '', GEN[70:]]))
        self.check(frame(['> ⚠ ' + GEN]))

    def test_ink_colors_required_on_every_herdr_fragment(self):
        for code in (1, 8):
            text = frame(['⚠ ' + GEN[:60], '  ' + GEN[60:]], [LABEL[:25], LABEL[25:]])
            marker = f'\x1b[38;5;{code}m'
            start, end = text.rsplit(marker, 1)
            with self.assertRaises(agy.Hold):
                agy.screen(start + '\x1b[38;5;3m' + end)
            with self.assertRaises(agy.Hold):
                agy.screen(start + marker + '\x1b[0m\x1b[38;5;3m' + end)

    def test_pin_is_literal_and_unique(self):
        self.check(frame(['⚠ ' + EOF]), pins=())
        self.check(frame(['⚠ ' + EOF.replace('cannot reach', 'cannot  reach')]))
        self.check(frame(['⚠ ' + EOF.replace('EOF occurred', 'EOF happened')]))
        self.check(frame(['⚠ ' + EOF.replace('UNAVAILABLE', 'NOT_FOUND')]))
        self.check(frame(['⚠ ' + EOF.replace('upstream.example', 'other.example')]))
        left, right = EOF.split('upstream.example')
        self.check(frame(['⚠ ' + left.rstrip(), '  upstream.example' + right]),
                   pins=(PIN, PIN.replace('reach ', 'reach')))

    def test_sending_field_order_and_closed_zero_counts(self):
        def event(body, forwarding=False):
            origin, verb = ('conversation_manager', 'Forwarding') if forwarding else ('server', 'Sending')
            data = (f'I0101 12:02:04.000000  100 {origin}.go:19] {verb} user message to '
                    f'conversation {TID} ({body})\n').encode()
            record, = agy.log_events(data)
            return record[1:3]

        for keys in [('items=1', 'media=0'), ('items=1', 'media=0', 'tags=0')]:
            for fields in itertools.permutations(keys):
                self.assertEqual(event(', '.join(fields)), ('prefix', ('Sending', TID)))
        self.assertEqual(event('images=0, media=0, files=0, tags=0, items=1, attachments=0'),
                         ('prefix', ('Sending', TID)))
        for bad in ('media=0', 'media=1', 'items=0', 'items=1', 'tags=0, tags=0', 'tags=0, tags=1',
                    'items=01', 'images=1', 'attachments=01', 'files=0, files=0', 'other=0',
                    'request_id=0', 'trace_id=0', 'mode=0', 'queued=0', 'tags=-0', 'tags=０', 'tags=0 '):
            with self.subTest(field=bad):
                self.assertEqual(event('items=1, media=0, ' + bad), ('veto', None))
        self.assertEqual(event('media=0, items=1', forwarding=True), ('veto', None))
        self.assertEqual(event('items=1, media=0, files=0', forwarding=True), ('veto', None))

    def test_screen_tolerance_never_reaches_native_errors(self):
        for msg in (GEN.replace('Message: ,', 'Message:,'), EOF.replace('EOF occurred', 'EOF   occurred')):
            data = ('E0101 12:02:03.123456    100 errorreport.go:282] ' + msg + '\n').encode()
            record, = agy.log_events(data, extra_502_eof_prefixes=(PIN,))
            self.assertEqual(record[1], 'veto')


if __name__ == '__main__':
    unittest.main()
