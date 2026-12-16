"""Regression tests for the independent Round 2 Phase 1 review (findings F01-F15, H16).

Each test reproduces the reviewer's failing case with synthetic input built here, and fails on
the reviewed code. Text-layer tests drive build_chunks/classify with constructed pages, so they
need neither Tesseract nor a database.
"""
import email.policy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from email.message import EmailMessage
from pathlib import Path

PIPE = Path(__file__).resolve().parents[1] / 'pipeline'
sys.path.insert(0, str(PIPE)); sys.path.insert(0, str(Path(__file__).resolve().parent))
import email_thread as E  # noqa: E402
import t1_text_layer as T  # noqa: E402


def mail(body='TOP', html=False, headers=None):
    m = EmailMessage(policy=email.policy.default)
    h = {'From': 'Alice <alice@example.test>', 'To': 'Bob <bob@example.test>', 'Subject': 'Review', 'Date': 'Tue, 10 Feb 2026 12:30:00 +0000'}
    h.update(headers or {})
    for k, v in h.items():
        if v is not None: m[k] = v
    m.set_content(body, subtype='html' if html else 'plain')
    return m


def by_position(raw):
    return sorted(E.parse_email(raw)['messages'], key=lambda m: m['position_in_file'])


class EmailFindings(unittest.TestCase):
    def test_F02_second_independent_text_body_is_kept_and_reported(self):
        m = mail('Main body TOP'); m.make_mixed()
        extra = EmailMessage(); extra.set_content('SECOND_BODY important additional decision'); m.attach(extra)
        r = E.parse_email(m.as_bytes())
        self.assertIn('SECOND_BODY important additional decision', r['messages'][0]['body'])
        outcomes = {p['part']: p['outcome'] for p in r['parts'] if p['role'] == 'body_plain'}
        self.assertEqual(sorted(outcomes.values()), ['appended_to_top_message', 'used_as_body'])

    def test_F02_alternative_formats_are_not_appended_twice(self):
        m = mail('Same words in plain'); m.add_alternative('<p>Same <b>words</b> in plain</p>', subtype='html')
        r = E.parse_email(m.as_bytes())
        self.assertEqual(r['messages'][0]['body'], 'Same words in plain')
        self.assertIn('alternative_body_not_used', {p['outcome'] for p in r['parts']})

    def test_F06_ambiguous_dates_are_never_converted(self):
        for raw in ('03/04/2026 10:00 +0000', '02/09/2026 3:12 PM -0500', '09.02.2026 10:00 +0100'):
            with self.subTest(raw=raw):
                d = E.parse_date(raw)
                self.assertEqual((d['status'], d['utc']), ('date_ambiguous', None)); self.assertEqual(len(d['readings']), 2)
        d = E.parse_date('9 February 2026 10:00 CST')
        self.assertEqual((d['status'], d['utc']), ('timezone_ambiguous', None)); self.assertGreaterEqual(len(d['candidates_utc']), 2)
        self.assertEqual(E.parse_date('13/04/2026 10:00 +0000')['utc'], '2026-04-13T10:00:00+00:00')  # unambiguous stays exact
        self.assertEqual(E.parse_date('9 February 2026 10:00 +2500')['status'], 'unparsed')  # impossible offset, no exception

    def test_F07_attribution_without_quote_is_not_a_new_sender(self):
        body = ('TOP\n\nTraining example follows:\nOn Mon, 9 Feb 2026 at 10:00 +0000, Bob <bob@example.test> wrote:\n'
                'This is ALICE_TEXT, not a quoted email.')
        r = E.parse_email(mail(body).as_bytes())
        self.assertEqual(len(r['messages']), 1); self.assertIn('ALICE_TEXT', r['messages'][0]['body'])
        self.assertTrue(any(p['kind'] == 'thread' for p in r['problems']))

    def test_F07_inline_reply_keeps_both_quotes_with_the_quoted_sender(self):
        body = ('TOP\n\nOn Mon, 9 Feb 2026 at 10:00 +0000, Bob <bob@example.test> wrote:\n> BOB_ONE\nALICE_ONE\n> BOB_TWO\nALICE_TWO')
        msgs = by_position(mail(body).as_bytes())
        self.assertEqual(len(msgs), 2)
        self.assertIn('ALICE_ONE', msgs[0]['body']); self.assertIn('ALICE_TWO', msgs[0]['body'])
        self.assertIn('BOB_ONE', msgs[1]['body']); self.assertIn('BOB_TWO', msgs[1]['body']); self.assertIn('bob@example.test', msgs[1]['from'])

    def test_F08_nested_emails_are_parsed_once_and_their_attachments_registered(self):
        inner = mail('INNER'); inner.add_attachment(b'%PDF-1.4 inner\n%%EOF', maintype='application', subtype='pdf', filename='inner.pdf')
        middle = mail('MIDDLE'); middle.add_attachment(inner)
        top = mail('TOP'); top.add_attachment(middle)
        r = E.parse_email(top.as_bytes())
        bodies = Counter(m['body'] for m in r['messages'])
        self.assertEqual(bodies, Counter({'TOP': 1, 'MIDDLE': 1, 'INNER': 1}))
        self.assertEqual([(a['filename'], a['outcome']) for a in r['attachments']], [('inner.pdf', 'staged')])

    def test_F09_malformed_mime_and_non_email_are_refused(self):
        with self.assertRaises(E.NotAnEmail):
            E.parse_email(b'From: a@example.test\nMIME-Version: 1.0\nContent-Type: multipart/mixed; boundary="absent"\n\nBODY\n')
        for raw in (b'ARBITRARY text, not an email.\n', b'NOT_AN_EMAIL \x00\xff\n'):
            with self.assertRaises(E.NotAnEmail): E.parse_email(raw)

    def test_F09_intake_stage_refuses_with_a_reason(self):
        tmp = Path(tempfile.mkdtemp()); (tmp / 'input').mkdir(); (tmp / 'input/x.eml').write_bytes(b'just some text\n')
        code = subprocess.call([sys.executable, str(PIPE / 'a1_intake.py')], env={**os.environ, 'PIPELINE_RUN': str(tmp)}, stdout=subprocess.DEVNULL)
        rc = json.loads((tmp / 'receipts/a1_intake.json').read_text())
        self.assertNotEqual(code, 0); self.assertEqual(rc['status'], 'failed'); self.assertEqual(rc['reason_code'], 'not_a_usable_email')

    def test_F10_body_after_header_block_without_blank_line_is_not_swallowed(self):
        body = 'TOP\n\nFrom: Bob <bob@example.test>\nSent: 9 February 2026 10:00 +0000\nTo: Alice\nSubject: older\nBODY_LINE_ONE\nBODY_LINE_TWO'
        msgs = by_position(mail(body).as_bytes())
        self.assertEqual(msgs[1]['subject'], 'older'); self.assertEqual(msgs[1]['body'], 'BODY_LINE_ONE\nBODY_LINE_TWO')

    def test_F10_wrapped_address_lists_still_join(self):
        body = 'TOP\n\nFrom: Bob <bob@example.test>\nSent: 9 February 2026 10:00 +0000\nTo: Alice <a@example.test>,\n Carol <c@example.test>\nSubject: s\n\nOLD'
        msgs = by_position(mail(body).as_bytes())
        self.assertIn('c@example.test', msgs[1]['to']); self.assertEqual(msgs[1]['body'], 'OLD')

    def test_F13_reply_to_is_kept(self):
        r = E.parse_email(mail('x', headers={'Reply-To': 'owner@example.test'}).as_bytes())
        self.assertEqual(r['messages'][0]['reply_to'], 'owner@example.test')

    def test_F15_inline_html_inside_a_quote_does_not_add_quote_marks(self):
        html = '<p>TOP</p><div>On Mon, 9 Feb 2026 at 10:00 +0000, Bob &lt;bob@example.test&gt; wrote:<blockquote><p>OLD <b>bold words</b> after</p></blockquote></div>'
        msgs = by_position(mail(html, html=True).as_bytes())
        self.assertEqual(msgs[1]['body'], 'OLD bold words after')


def word(text, x, y, h=10):
    return {'text': text, 'x0': x, 'y0': y, 'x1': x + max(len(text) * 6, 12), 'y1': y + h}


def page(words, ocr_nums=(), ocr_only=(), cls='text_layer'):
    lines = T.lines_from(list(words))
    return {'info': {'class': cls, 'reason': None, 'text_layer_words_found_by_ocr': 1.0}, 'lines': lines,
            'ocr_only': list(ocr_only), 'ocr_nums': [dict(o) for o in ocr_nums], 'size': (595, 842), 'printed': None}


def ocr_at(text, cell_word):
    s = T.RENDER_SCALE
    return {'n': T.norm_num(text), 'text': text, 'used': False,
            'box': (cell_word['x0'] * s, cell_word['y0'] * s, cell_word['x1'] * s, cell_word['y1'] * s)}


class TextLayerFindings(unittest.TestCase):
    def test_F05_one_ocr_reading_confirms_at_most_one_cell_at_its_own_position(self):
        v1, v2 = word('100', 320, 100), word('100', 320, 120)
        words = [word('Revenue', 50, 100), v1, word('500', 420, 100), word('Expense', 50, 120), v2, word('600', 420, 120)]
        _, cells, _, _ = T.build_chunks({1: page(words, [ocr_at('100', v1)])}, 'Doc')
        hundreds = {c['row_label']: c for c in cells if c['value'] == '100'}
        self.assertTrue(hundreds['Revenue']['verification'].startswith('two_readers'))
        self.assertTrue(hundreds['Expense']['verification'].startswith('single_reader'))
        self.assertIsNone(hundreds['Expense']['r2'])

    def test_F05_a_matching_number_elsewhere_on_the_page_confirms_nothing(self):
        v = word('100', 320, 100)
        words = [word('Revenue', 50, 100), v, word('500', 420, 100), word('Expense', 50, 120), word('7', 320, 120), word('8', 420, 120)]
        elsewhere = ocr_at('100', word('100', 320, 600))
        _, cells, _, _ = T.build_chunks({1: page(words, [elsewhere])}, 'Doc')
        self.assertTrue(all(c['verification'].startswith('single_reader') for c in cells))

    def test_conservation_gate_catches_text_dropped_after_ids_are_assigned(self):
        words = [word('Revenue', 50, 100), word('100', 320, 100), word('500', 420, 100), word('Expense', 50, 120), word('7', 320, 120), word('8', 420, 120)]
        good = T.build_chunks({1: page(words)}, 'Doc')[3]
        self.assertTrue(T.conservation_ok(good))
        original = T.build_table
        def drop_labels(*a, **k):
            t = original(*a, **k)
            for r in t['rows']: r['label'] = ''
            return t
        T.build_table = drop_labels
        try:
            bad = T.build_chunks({1: page(words)}, 'Doc')[3]
        finally:
            T.build_table = original
        self.assertGreater(bad['units_text_not_in_chunk'], 0); self.assertFalse(T.conservation_ok(bad))

    def test_F04_value_symbol_and_mixed_currency_table(self):
        self.assertEqual(T.cell_unit('€8,765', '2024', 'Domestic USD Europe EUR', 'in thousands'), ('EUR thousand', 'value symbol'))
        self.assertEqual(T.cell_unit('(2,345)', '2025', 'Domestic USD Europe EUR', 'in thousands'),
                         ('thousand', 'table names several currencies; this value has no symbol'))
        self.assertEqual(T.cell_unit('1,206', '2023/24 £000', 'Staff costs', ''), ('GBP thousand', 'column header'))
        self.assertEqual(T.cell_unit('42', 'Total', 'Results ₹ crore', '')[0], 'INR crore')

    def test_F04_scale_line_above_the_table_reaches_the_cells(self):
        words = [word('Results in thousands', 50, 60), word('2025', 320, 80), word('2024', 420, 80),
                 word('Revenue', 50, 100), word('$12,345', 320, 100), word('€8,765', 420, 100),
                 word('Expenses', 50, 120), word('(2,345)', 320, 120), word('(1,234)', 420, 120)]
        _, cells, _, _ = T.build_chunks({1: page(words)}, 'Doc')
        units = {c['value']: c['unit'] for c in cells}
        # No country was printed. Keep scale without inventing supported ISO currency.
        self.assertEqual(units['$12,345'], '$ thousand'); self.assertEqual(units['€8,765'], 'EUR thousand')
        self.assertEqual(T.cell_unit('US$12,345', '2025', 'Results', 'in thousands')[0], 'USD thousand')
        self.assertTrue(all(u and 'thousand' in u for u in units.values()))

    def test_F03_period_in_row_label_wins_and_charts_are_marked_uncertain(self):
        words = [word('Rate of giving 2021/22 to target', 50, 60),
                 word('2022/23', 50, 100), word('10.9', 320, 100), word('2023/24', 50, 120), word('3.5', 320, 120),
                 word('Target 2023/24', 50, 140), word('3.9', 320, 140)]
        _, cells, _, _ = T.build_chunks({1: page(words)}, 'Doc')
        got = {c['value']: (c['period'], c['period_basis']) for c in cells}
        self.assertEqual(got, {'10.9': ('2022/23', 'row label'), '3.5': ('2023/24', 'row label'), '3.9': ('2023/24', 'row label')})
        self.assertTrue(all(c['association'].startswith('uncertain') and c['verification'].startswith('layout_uncertain') for c in cells))

    def test_F01_one_printed_word_on_a_page_without_text_layer_routes_to_ocr(self):
        stamp = [{'text': 'APPROVED', 'conf': 91.0, 'line': ('1', '1', '1'), 'x0': 100, 'y0': 100, 'x1': 300, 'y1': 140}]
        got = T.classify(1, {'rotation_applied': '0'}, [], '', (595, 842), stamp)
        self.assertEqual(got['info']['class'], 'needs_ocr')
        self.assertEqual(T.classify(1, {'rotation_applied': '0'}, [], '', (595, 842), [])['info']['class'], 'no_text')

    def test_F01_a_lone_confident_word_missing_from_the_text_layer_is_kept(self):
        native = [word('Board', 50, 100), word('minutes', 100, 100)]
        stamp = [{'text': 'APPROVED', 'conf': 92.0, 'line': ('1', '2', '1'), 'x0': 900, 'y0': 900, 'x1': 1200, 'y1': 960}]
        got = T.classify(1, {'rotation_applied': '0'}, native, 'Board minutes ' * 3, (595, 842), stamp)
        self.assertEqual([o['text'] for o in got['ocr_only']], ['APPROVED'])

    def test_F11_page_x_of_y_is_page_x(self):
        for text, want in (('Page 2 of 18', '2'), ('Page 18 of 18', '18'), ('7 / 18', '7'), ('Annual Report 2023/24 15', '15')):
            with self.subTest(text=text): self.assertEqual(T.label_from_furniture([{'text': text}]), want)

    def test_F12_paragraph_continues_across_three_pages(self):
        pages = {n: page([word(w, 50 + i * 70, 300) for i, w in enumerate(t.split())])
                 for n, t in ((1, 'This sentence continues'), (2, 'over the following'), (3, 'third page here.'))}
        chunks = T.build_chunks(pages, 'Doc')[0]
        self.assertEqual([c['pages'] for c in chunks if c['kind'] == 'text_section'], [[1, 2, 3]])


class LabelFinding(unittest.TestCase):
    def test_H16_registered_documents_get_no_fixed_scope_or_measure_vocabulary(self):
        from test_correctness import function
        labels = function('col_labels', 'c1_label_chunk.py', {'re': __import__('re')})
        self.assertEqual(labels('Core department 2024-25 Outturn restated', True), {'period': '2024-25', 'restated': True})
        self.assertEqual(labels('Group 2023/24', True), {'period': '2023/24'})
        legacy = labels('Core department 2024-25 Outturn')
        self.assertEqual((legacy['scope'], legacy['period']), ('core', '2024-25'))


class LongNameFinding(unittest.TestCase):
    def test_C10_long_attachment_names_are_shortened_for_storage_keeping_the_extension(self):
        import process_email as P
        long = 'x' * 260 + '.pdf'
        short = P.display_name(long)
        self.assertEqual(len(short), 240); self.assertTrue(short.endswith('….pdf'))
        self.assertEqual(P.display_name('report.pdf'), 'report.pdf'); self.assertEqual(P.display_name('  '), 'attachment')


class AdmissionFinding(unittest.TestCase):
    """F14 / re-review R01. Mail scanning flags the email file whenever something inside it matches.
    The email's alert is cleared only when the email rescanned with exactly the flagged attachments
    removed is explicitly clean. Equal signature names alone never clear it."""
    MARK = 'EICAR-LIKE-TEST-MARK'

    def admit(self, body, attachments):
        from test_clamav_admission import write, invoke, fake_clamav
        import upload_jobs as J
        root = Path(tempfile.mkdtemp()); run = root / 'email'; (run / 'input').mkdir(parents=True); (run / 'staging').mkdir()
        m = mail(body)
        for name, data in attachments:
            m.add_attachment(data, subtype='plain', filename=name, cte='7bit')
        eml = run / 'input/thread.eml'; eml.write_bytes(m.as_bytes())
        staged = []  # staged exactly as intake does: the decoded bytes of each attachment part
        for n, part in enumerate((q for q in m.walk() if q.get_filename()), 1):
            p = run / f'staging/{n:03d}_{part.get_filename()}'; p.write_bytes(part.get_payload(decode=True)); staged.append(p)
        write(run / 'receipts/a1_intake.json', {'status': 'ok', 'input': {'file': eml.name, 'kind': 'email', 'sha256': J.digest(eml)},
                                                'attachments': [{'staged_as': p.name, 'sha256': J.digest(p)} for p in staged]})
        invoke('a2_scan.py', run=run, env={**fake_clamav(root), 'TEST_CLAM_CONTENT': self.MARK})
        return json.loads((run / 'receipts/a2_admission.json').read_text())

    def test_attachment_only_alert_is_cleared_by_a_clean_residual_scan(self):
        rc = self.admit('clean body', [('good.txt', 'quarterly numbers'), ('bad.txt', self.MARK)])
        self.assertEqual(rc['status'], 'ok')
        self.assertEqual([a['file'] for a in rc['admitted']], ['001_good.txt'])
        self.assertEqual([q['file'] for q in rc['quarantined']], ['002_bad.txt'])
        email_verdict = next(v for v in rc['verdicts'] if v['file'] == 'thread.eml')
        self.assertEqual((email_verdict['residual_scan'], email_verdict['explained_by']), ('OK', ['002_bad.txt']))

    def test_flagged_attachment_that_is_not_in_the_email_cannot_clear_it(self):
        """The staged file does not match any part of the email, so nothing is removed for the residual scan."""
        from test_clamav_admission import write, invoke, fake_clamav
        import upload_jobs as J
        root = Path(tempfile.mkdtemp()); run = root / 'email'; (run / 'input').mkdir(parents=True); (run / 'staging').mkdir()
        m = mail('clean body'); m.add_attachment(b'harmless bytes', maintype='application', subtype='octet-stream', filename='a.bin')
        eml = run / 'input/thread.eml'; eml.write_bytes(m.as_bytes())
        staged = run / 'staging/001_a.bin'; staged.write_bytes(self.MARK.encode())
        write(run / 'receipts/a1_intake.json', {'status': 'ok', 'input': {'file': eml.name, 'kind': 'email', 'sha256': J.digest(eml)},
                                                'attachments': [{'staged_as': staged.name, 'sha256': J.digest(staged)}]})
        invoke('a2_scan.py', run=run, env={**fake_clamav(root), 'TEST_CLAM_CONTENT': self.MARK, 'TEST_CLAM_INFECTED': 'thread.eml'})
        rc = json.loads((run / 'receipts/a2_admission.json').read_text())
        self.assertEqual(rc['status'], 'held')

    def test_body_with_the_same_bytes_as_a_flagged_attachment_still_holds(self):
        """Re-review N01: the attachment carries exactly the body's bytes. Removing parts by hash used to remove the
        body too, so the residual scan came back clean and the infected body was published."""
        body = 'body carries ' + self.MARK
        rc = self.admit(body, [('bad.txt', body + '\n')])
        self.assertEqual(rc['status'], 'held')
        email_verdict = next(v for v in rc['verdicts'] if v['file'] == 'thread.eml')
        self.assertFalse(email_verdict.get('clean'))

    def test_body_only_alert_holds_everything(self):
        rc = self.admit('body carries ' + self.MARK, [('good.txt', 'quarterly numbers')])
        self.assertEqual(rc['status'], 'held'); self.assertEqual(rc['reason_code'], 'quarantined')

    def test_same_signature_in_body_and_attachment_still_holds(self):
        rc = self.admit('body carries ' + self.MARK, [('bad.txt', self.MARK)])
        self.assertEqual(rc['status'], 'held')
        email_verdict = next(v for v in rc['verdicts'] if v['file'] == 'thread.eml')
        self.assertFalse(email_verdict['clean']); self.assertNotIn('explained_by', email_verdict)


class RereviewEmailDates(unittest.TestCase):
    """Re-review R05 and R06."""
    def order(self, dates):
        msgs = [{'position_in_file': i, 'date': E.parse_date(d)} for i, d in enumerate(dates)]
        E.order_thread(msgs, [])
        return [m['chronological_order'] for m in msgs], msgs

    def test_R05_undated_top_message_is_last_in_chronology(self):
        order, msgs = self.order(['', 'Mon, 9 Feb 2026 10:00:00 +0000'])
        self.assertEqual(order, [2, 1]); self.assertTrue(msgs[0]['is_latest'])
        self.assertIn('top of the file is the latest', msgs[0]['order_basis'])

    def test_R05_several_undated_messages_keep_file_order(self):
        self.assertEqual(self.order(['', '', 'Mon, 9 Feb 2026 10:00:00 +0000'])[0], [3, 2, 1])
        self.assertEqual(self.order(['Tue, 10 Feb 2026 10:00:00 +0000', '', 'Sun, 8 Feb 2026 10:00:00 +0000'])[0], [3, 2, 1])
        self.assertEqual(self.order(['', 'Mon, 9 Feb 2026 10:00:00 +0000', '03/04/2026 10:00 +0000', 'Sat, 7 Feb 2026 10:00:00 +0000'])[0], [4, 3, 2, 1])
        self.assertEqual(self.order(['', '', ''])[0], [3, 2, 1])

    def test_R05_whole_email_thread_order(self):
        body = 'TOP\n\nFrom: Bob <bob@example.test>\nSent: Mon, 9 Feb 2026 10:00:00 +0000\nTo: Alice\nSubject: older\n\nOLD'
        msgs = E.parse_email(mail(body, headers={'Date': None}).as_bytes())['messages']
        top = next(m for m in msgs if m['position_in_file'] == 0); old = next(m for m in msgs if m['position_in_file'] == 1)
        self.assertGreater(top['chronological_order'], old['chronological_order']); self.assertTrue(top['is_latest'])

    def test_R06_offset_limit_applies_on_both_parse_paths(self):
        for raw in ('Tue, 10 Feb 2026 10:00:00 +1500', '10 February 2026 10:00 +1500', 'Tue, 10 Feb 2026 10:00:00 -1401',
                    'Tue, 10 Feb 2026 10:00:00 +0560', '10 February 2026 10:00 +05:60'):
            with self.subTest(raw=raw):
                d = E.parse_date(raw)
                self.assertEqual((d['status'], d['utc']), ('unparsed', None)); self.assertIn('impossible UTC offset', d['reason'])
        for raw, utc in (('Tue, 10 Feb 2026 10:00:00 +1400', '2026-02-09T20:00:00+00:00'), ('Tue, 10 Feb 2026 10:00:00 -1400', '2026-02-11T00:00:00+00:00'),
                         ('10 February 2026 10:00 +14:00', '2026-02-09T20:00:00+00:00')):
            with self.subTest(raw=raw):
                self.assertEqual(E.parse_date(raw)['utc'], utc)


class RereviewTextLayer(unittest.TestCase):
    """Re-review R02 (uncertainty survives) and R04 (OCR from an adjacent row)."""
    def rows(self, ocr_on):
        rev, exp = word('100', 320, 100), word('100', 320, 112)
        words = [word('Revenue', 50, 100), rev, word('500', 420, 100), word('Expense', 50, 112), exp, word('600', 420, 112)]
        _, cells, _, _ = T.build_chunks({1: page(words, [ocr_at('100', {'Revenue': rev, 'Expense': exp}[ocr_on])])}, 'Doc')
        return {c['row_label']: c for c in cells if c['value'] == '100'}

    def test_R04_ocr_reading_of_the_lower_row_confirms_only_the_lower_row(self):
        got = self.rows('Expense')
        self.assertIsNone(got['Revenue']['r2']); self.assertTrue(got['Revenue']['verification'].startswith('single_reader'))
        self.assertEqual(got['Expense']['r2'], '100'); self.assertTrue(got['Expense']['verification'].startswith('two_readers'))

    def test_R04_ocr_reading_of_the_upper_row_confirms_only_the_upper_row(self):
        got = self.rows('Revenue')
        self.assertEqual(got['Revenue']['r2'], '100'); self.assertIsNone(got['Expense']['r2'])

    def test_R04_adjacent_columns_with_the_same_narrow_value_pair_by_position(self):
        """Only the page-wide nearest-first pairing gets this right: both cells are inside the reading's window."""
        a, b = word('5', 320, 100), word('5', 335, 100)
        words = [word('Notes', 50, 100), a, b, word('Other', 50, 120), word('7', 320, 120), word('8', 335, 120)]
        _, cells, _, _ = T.build_chunks({1: page(words, [ocr_at('5', b)])}, 'Doc')
        fives = sorted((c for c in cells if c['value'] == '5'), key=lambda c: c['bbox_pt'][0])
        self.assertEqual([c['r2'] for c in fives], [None, '5'])

    def test_R04_an_ocr_misread_of_the_next_row_confirms_nothing(self):
        """OCR read the lower row's 700 as 100. That reading lies outside the upper row's band, so 100 stays unconfirmed."""
        rev, exp = word('100', 320, 100), word('700', 320, 112)
        words = [word('Revenue', 50, 100), rev, word('500', 420, 100), word('Expense', 50, 112), exp, word('600', 420, 112)]
        _, cells, _, _ = T.build_chunks({1: page(words, [ocr_at('100', exp)])}, 'Doc')
        self.assertIsNone(next(c for c in cells if c['value'] == '100')['r2'])

    def test_R04_two_readings_two_rows_each_confirmed_once(self):
        rev, exp = word('100', 320, 100), word('100', 320, 112)
        words = [word('Revenue', 50, 100), rev, word('500', 420, 100), word('Expense', 50, 112), exp, word('600', 420, 112)]
        _, cells, _, _ = T.build_chunks({1: page(words, [ocr_at('100', exp), ocr_at('100', rev)])}, 'Doc')
        self.assertTrue(all(c['r2'] for c in cells if c['value'] == '100'))

    def loose(self, with_ocr):
        v1, v2, v3 = word('10.9', 320, 100), word('3.5', 320, 120), word('3.9', 320, 140)
        words = [word('2022/23', 50, 100), v1, word('2023/24', 50, 120), v2, word('Target 2023/24', 50, 140), v3]
        ocr = [ocr_at('10.9', v1), ocr_at('3.5', v2), ocr_at('3.9', v3)] if with_ocr else []
        return T.build_chunks({1: page(words, ocr)}, 'Doc')

    def test_R02_loose_layout_is_marked_uncertain_with_and_without_ocr(self):
        for with_ocr in (True, False):
            with self.subTest(with_ocr=with_ocr):
                chunks, cells, _, _ = self.loose(with_ocr)
                self.assertTrue(cells and all(c['verification'].startswith('layout_uncertain') for c in cells))
                rows = [c for c in chunks if c['kind'] == 'table_row']
                self.assertTrue(rows and all(c['verification'].startswith('layout_uncertain') for c in rows))

    def test_R02_association_is_a_stored_column(self):
        from storage_contract import CELL_COLS
        self.assertIn('association', CELL_COLS)

    def test_R02_verifier_holds_a_claim_on_a_layout_uncertain_cell_or_row(self):
        from test_correctness import FakeDB, numval
        import verification as V
        db = FakeDB()
        db.cells['p041_t1_r1_v0'] = ('81.8%', 'percent', 'layout_uncertain: single_reader; OCR did not read this value at this position')
        db.cells['ok'] = ('81.8%', 'percent', 'two_readers: text layer + OCR read the same value at the same position')
        db.chunks['row'] = ('performance | value 1: 81.8%', ['ok'], {'verification': 'layout_uncertain: single_reader; row/column meaning comes from a loose layout', 'pages': [41]})
        def answer(sid):
            st = 'The reported performance was 81.8%.'
            return {'answer': st, 'abstained': False, 'claims': [{'statement': st, 'kind': 'reported', 'value': '81.8%', 'unit': 'percent', 'sources': [sid]}]}
        for sid in ('p041_t1_r1_v0', 'row'):
            with self.subTest(sid=sid):
                ok, checks = V.verify(answer(sid), db, {}, numval)
                self.assertFalse(ok); self.assertTrue(any('loose layout' in p for p in checks[0]['problems']))
        self.assertTrue(V.verify(answer('ok'), db, {}, numval)[0])


class NoteReferences(unittest.TestCase):
    """'Dividend income  6  (12,476)', where 6 points to note 6 (Tiangong, Langley, the dev email). Decided from the
    column, in any language."""
    def table(self, ref_head, refs, amount_head='2024', amounts=None, x=300):
        cells = []
        for i, r in enumerate(refs):
            y = 100 + 20 * i
            cells.append({'cell_id': f'n{i}', 'table': 'T1', 'col_index': 1, 'row_index': i, 'value': r, 'col_header': ref_head,
                          'unit': None, 'period': None, 'bbox_pt': [x, y, x + 12, y + 10]})
            a = (amounts or ['408,137', '(12,476)', '4,769', '843', '1,183'])[i % 5]
            cells.append({'cell_id': f'a{i}', 'table': 'T1', 'col_index': 2, 'row_index': i, 'value': a, 'col_header': amount_head,
                          'unit': None, 'period': None, 'bbox_pt': [400, y, 440, y + 10]})
        return cells

    def marked(self, cells):
        """Values taken out of the amounts: note references (headed Note) or undecided references (unheaded)."""
        T.mark_note_references(cells)
        return [c['value'] for c in cells if c.get('structure_source') in ('note_reference', 'possible_reference')]

    def test_headed_in_english_and_other_languages(self):
        for head in ('Note', 'Notes', 'Anhang', 'Nota', '附註', 'Ref.'):
            with self.subTest(head=head):
                self.assertEqual(self.marked(self.table(head, ['5', '6', '23'])), ['5', '6', '23'])

    def test_unheaded_plain_decimal_and_lettered_references(self):
        """Unheaded: position does not tell a note from a count (re-review M11), so they are held, not called notes."""
        cells = self.table(None, ['5', '6', '9'])
        self.assertEqual(self.marked(cells), ['5', '6', '9'])
        self.assertEqual({c['structure_source'] for c in cells if c['col_index'] == 1}, {'possible_reference'})
        self.assertTrue(all(c['association'].startswith('uncertain') for c in cells if c['col_index'] == 1))
        self.assertEqual(self.marked(self.table('', ['3.2', '3.10', '12.1'])), ['3.2', '3.10', '12.1'])
        cells = self.table('8(c) 8(c) 8(a)', ['8(c)', '6', '14a', '(ii)'])
        self.assertEqual(self.marked(cells), ['8(c)', '6', '14a', '(ii)'])
        self.assertEqual(cells[2]['col_header'], 'Note'); self.assertEqual(cells[2]['header_as_read'], '8(c) 8(c) 8(a)')

    def test_small_values_under_a_period_or_unit_header_are_amounts(self):
        self.assertEqual(self.marked(self.table('2023', ['5', '6', '9'])), [])
        self.assertEqual(self.marked(self.table("RMB'000", ['5', '6', '9'])), [])
        self.assertEqual(self.marked(self.table('%', ['1.08', '14.6', '84.3'])), [])
        self.assertEqual(self.marked(self.table('Number of other departures agreed', ['1', '3', '16'], amounts=['£25,000'] * 5)), [])
        self.assertEqual(self.marked(self.table('Price per share Highest (HKD)', ['1.84', '1.56'])), [])
        self.assertEqual(self.marked(self.table('Group Note', ['5', '6'])), ['5', '6'])

    def test_a_column_with_any_amount_or_nothing_to_its_right_is_not_a_note_column(self):
        self.assertEqual(self.marked(self.table(None, ['5', '1,200', '9'])), [])
        alone = [c for c in self.table(None, ['5', '6', '9']) if c['col_index'] == 1]
        self.assertEqual(self.marked(alone), [])

    def test_bracketed_negatives_are_amounts_not_references(self):
        self.assertFalse(any(T._reference(v) for v in ('(891)', '(41)', '(5)', '(1,472)')))
        self.assertTrue(all(T._reference(v) for v in ('(ii)', '(b)', '8(c)', '27(c)', '33(b)(ii)', '14a', '3.2')))
        self.assertEqual(self.marked(self.table(None, ['(5)', '(41)', '(9)'])), [])

    def test_small_shares_next_to_small_comparatives_are_not_references(self):
        """As on the ANDRITZ report: 'Pulp & Paper  25  (32)', order intake share this year and last."""
        self.assertEqual(self.marked(self.table(None, ['25', '20', '41'], amounts=['(32)', '(21)', '(34)', '(13)', '(9)'])), [])

    def test_one_unheaded_number_is_not_enough(self):
        self.assertEqual(self.marked(self.table(None, ['5'])), [])
        self.assertEqual(self.marked(self.table('Note', ['5'])), ['5'])

    def test_note_numbers_in_sentences_are_text_not_cells(self):
        """'set out in note 6' stays part of the sentence's text chunk; only a note column in a table is marked."""
        def sentence(text, x, y):
            out = []
            for w in text.split(): out.append(word(w, x, y)); x = out[-1]['x1'] + 4
            return out
        words = sentence('Further details of the borrowings are set out in note 6 to the financial statements.', 50, 40)
        for i, (lab, n, a, b) in enumerate([('Revenue', '5', '1,200', '1,100'), ('Dividends', '6', '(800)', '(750)'), ('Borrowings', '29', '400', '350')]):
            y = 100 + 20 * i; words += [word(lab, 50, y), word(n, 260, y), word(a, 320, y), word(b, 420, y)]
        words += sentence('Note 6 explains the dividends, of which 3 were paid in 2024.', 50, 180)
        chunks, cells, _, _ = T.build_chunks({1: page(words)}, 'Doc', None)
        self.assertEqual({c['value'] for c in cells if c.get('structure_source') in ('note_reference', 'possible_reference')}, {'5', '6', '29'})
        self.assertFalse([c for c in cells if c['value'] == '3' or (c.get('row_label') or '').startswith(('Further', 'Note 6'))])
        prose = ' '.join(c['text'] for c in chunks)
        self.assertIn('set out in note 6', prose); self.assertIn('of which 3 were paid', prose)

    def test_a_number_the_model_reads_as_part_of_a_label_stays_held(self):
        cells = self.table(None, ['1', '2'])
        cells[0]['structure_source'] = 'table_model_label'
        self.assertEqual(self.marked(cells), ['2'])
        self.assertEqual(cells[0]['structure_source'], 'table_model_label')

    def test_amounts_are_never_marked(self):
        cells = self.table('Note', ['5', '6'])
        T.mark_note_references(cells)
        self.assertFalse(any(c.get('structure_source') == 'note_reference' for c in cells if c['col_index'] == 2))


class CroppedPageCoordinates(unittest.TestCase):
    def test_word_boxes_are_measured_from_the_crop_box(self):
        """As on the Tiangong report: an A4 page cropped out of a larger sheet. The page image shows the crop box,
        so a word's box must be measured from it, not from the sheet."""
        import pypdfium2 as pdfium
        sys.path.insert(0, str(Path(__file__).resolve().parent)); from test_process_email import text_pdf
        pdf = text_pdf([[(123.5, 125.6, 'Revenue 4,832,036', 12)]])
        pdf = pdf.replace(b'/MediaBox [0 0 595 842]', b'/MediaBox [0 0 595 842] /CropBox [23.5 25.6 571.5 842]')
        page = pdfium.PdfDocument(pdf)[0]
        words, _, size = T.page_words(page)
        self.assertEqual([round(v, 1) for v in size], [548.0, 816.4])
        first = words[0]
        self.assertAlmostEqual(first['x0'], 100.0, delta=1.5)
        uncropped, _, _ = T.page_words(pdfium.PdfDocument(text_pdf([[(123.5, 125.6, 'Revenue 4,832,036', 12)]]))[0])
        self.assertAlmostEqual(first['y0'], uncropped[0]['y0'], delta=0.01)
        self.assertAlmostEqual(first['x0'], uncropped[0]['x0'] - 23.5, delta=0.01)


class LooseLayoutRule(unittest.TestCase):
    """Patch 0005: only amounts in row labels make a table loose; ordinary tables are not held."""
    def test_unit_labels_are_not_numbers(self):
        """The label rule must not redefine the module's unit-label pattern (a collision found while building 0005)."""
        for w in ('(£000)', '£000', "$'000", '£m'):
            with self.subTest(w=w): self.assertTrue(T.UNIT_MARK.match(w))

    def test_label_words_that_are_not_amounts(self):
        for w in ('(£000)', '£000', 'O2', 'IR35', '25th', 'landfill2', '1,2,3', '15.', '2.1.25', '12', '2023/24', '(M3'):
            with self.subTest(w=w): self.assertFalse(T.label_amount(w, 0))

    def test_label_words_that_are_amounts(self):
        for w in ('£2.4m', '1,234', '2.5', '45%', '£60,001', '90–98%'):
            with self.subTest(w=w): self.assertTrue(T.label_amount(w, 0))

    def test_a_series_of_bands_is_a_label_but_a_lone_range_is_not(self):
        self.assertFalse(T.label_amount('£0–£10,000', 4)); self.assertFalse(T.label_amount('55–60', 2))
        self.assertTrue(T.label_amount('90–98%', 1))

    def cells(self, labels, values_per_row=3):
        words = []
        for i, label in enumerate(labels):
            y = 100 + 20 * i
            x = 50
            for part in label.split():
                words.append(word(part, x, y)); x += 6 * len(part) + 6
            words += [word(f'{i + 1},{k}00', 300 + 80 * k, y) for k in range(values_per_row)]
        return T.build_chunks({1: page(words)}, 'Doc')[1]

    def test_ordinary_table_with_identifiers_and_footnotes_is_not_loose(self):
        cells = self.cells(['Scope 1 emissions', 'Scope 2 emissions', 'Waste to landfill2', 'Electricity (£000)'])
        self.assertTrue(cells and not any(c['association'].startswith('uncertain') for c in cells))

    def test_band_table_is_not_loose(self):
        cells = self.cells(['£0–£10,000', '£10,001–£25,000', '£25,001–£50,000', '£50,001–£100,000'])
        self.assertTrue(cells and not any(c['association'].startswith('uncertain') for c in cells))

    def test_amount_in_a_label_still_makes_the_table_loose(self):
        cells = self.cells(['Donations £2.4m', 'Legacies £4.8m', 'Other income', 'Grants'])
        self.assertTrue(cells and all(c['verification'].startswith('layout_uncertain') for c in cells))


def dcell(text, row, col, box, **flags):
    return {'text': text, 'row': row, 'row_end': row + 1, 'col': col, 'col_end': col + 1, 'column_header': flags.get('ch', False),
            'row_header': flags.get('rh', False), 'row_section': False, 'bbox': box}


def around(w, pad=1.0):
    return [w['x0'] - pad, w['y0'] - pad, w['x1'] + pad, w['y1'] + pad]


class StructureReader(unittest.TestCase):
    """Patch 0005: the table model (Docling, stage t0_layout) as a second reader of rows and columns."""
    def run_page(self, words, layout_page, ocr=()):
        return T.build_chunks({1: page(words, list(ocr))}, 'Doc', {'pages': {'1': layout_page}})

    def test_agreement_confirms_the_layout_reading(self):
        h1, h2 = word('2024', 320, 80), word('2023', 420, 80)
        rows = [(word('Revenue', 50, 100), word('1,200', 320, 100), word('1,100', 420, 100)),
                (word('Expenses', 50, 120), word('(800)', 320, 120), word('(750)', 420, 120))]
        words = [h1, h2] + [w for r in rows for w in r]
        cells = [dcell('', 0, 0, None, ch=True), dcell('2024', 0, 1, around(h1), ch=True), dcell('2023', 0, 2, around(h2), ch=True)]
        for i, (lab, a, b) in enumerate(rows, 1):
            cells += [dcell(lab['text'], i, 0, around(lab), rh=True), dcell(a['text'], i, 1, around(a)), dcell(b['text'], i, 2, around(b))]
        chunks, out, _, _ = self.run_page(words, {'tables': [{'id': 'L1', 'bbox': [40, 70, 480, 140], 'rows': 3, 'cols': 3, 'cells': cells}], 'pictures': []})
        self.assertEqual({c['structure_source'] for c in out}, {'both'})
        self.assertTrue(all(c['association'].startswith('confirmed') and not c['verification'].startswith(('layout_uncertain', 'single_reader: row')) for c in out))

    def test_band_labels_read_as_values_are_corrected_by_the_table_model(self):
        """Our layout reading takes '£60,001 – £70,000 25 25' as four values; the model makes the band the row label."""
        h1, h2 = word('2023/24', 320, 80), word('2022/23', 420, 80)
        words = [h1, h2]; cells = [dcell('2023/24', 0, 1, around(h1), ch=True), dcell('2022/23', 0, 2, around(h2), ch=True)]
        for i, (lo, hi, a, b) in enumerate([('£60,001', '£70,000', '25', '25'), ('£70,001', '£80,000', '16', '14'), ('£80,001', '£90,000', '4', '7')], 1):
            y = 80 + 20 * i
            wl, wd, wh, wa, wb = word(lo, 50, y), word('–', 100, y), word(hi, 115, y), word(a, 320, y), word(b, 420, y)
            words += [wl, wd, wh, wa, wb]
            cells += [dcell(f'{lo} - {hi}', i, 0, [wl['x0'] - 1, y - 1, wh['x1'] + 1, y + 11], rh=True), dcell(a, i, 1, around(wa)), dcell(b, i, 2, around(wb))]
        chunks, out, _, summary = self.run_page(words, {'tables': [{'id': 'L1', 'bbox': [40, 70, 480, 150], 'rows': 4, 'cols': 3, 'cells': cells}], 'pictures': []})
        counts = {c['value']: c for c in out if c['value'] == '16'}
        c16 = counts['16']
        self.assertEqual((c16['row_label'], c16['col_header']), ('£70,001 - £80,000', '2023/24'))
        self.assertTrue(c16['verification'].startswith('single_reader: row and column from the table model'))
        bands = [c for c in out if c['value'].startswith('£')]
        self.assertTrue(bands and all(c['verification'].startswith('layout_uncertain') for c in bands))
        self.assertTrue(all('part of a row or column label' in c['association'] for c in bands))
        self.assertTrue(T.conservation_ok(summary))
        row = next(c for c in chunks if c['kind'] == 'table_row' and '16' in c['text'])
        self.assertIn('row per the table model: £70,001 - £80,000', row['text'])

    def test_side_by_side_tables_take_their_own_rows_and_columns(self):
        """As on A2 p45: our layout reading put one row of the left table and one row of the right table together."""
        def ours(cid, value, x, y, ri, ci, label):
            return {'cell_id': cid, 'value': value, 'table': 't1', 'row_index': ri, 'col_index': ci, 'row_label': label, 'col_header': None,
                    'unit': None, 'unit_basis': None, 'period': None, 'period_basis': None, 'restated': False, 'association': 'table layout',
                    'column_alignment': 'by_x_position', 'bbox_pt': [x, y, x + 20, y + 10]}
        cells = [ours('a', '127.8', 150, 100, 0, 0, 'Grant Acquisitions'), ours('b', '7.6', 420, 100, 0, 1, 'Grant Acquisitions'),
                 ours('c', '8.2', 150, 120, 1, 0, 'Donations Support'), ours('d', '50.2', 420, 120, 1, 1, 'Donations Support')]
        def side(tid, x_label, x_value, rows):
            out = [dcell('2023/24', 0, 1, [x_value - 1, 79, x_value + 21, 91], ch=True)]
            for i, (lab, v, y) in enumerate(rows, 1):
                out += [dcell(lab, i, 0, [x_label - 1, y - 1, x_label + 60, y + 11], rh=True), dcell(v, i, 1, [x_value - 1, y - 1, x_value + 21, y + 11])]
            return {'id': tid, 'bbox': [x_label - 5, 75, x_value + 25, 135], 'rows': 3, 'cols': 2, 'cells': out}
        layout = {'tables': [side('L1', 50, 150, [('Grant', '127.8', 100), ('Donations', '8.2', 120)]),
                             side('L2', 300, 420, [('Acquisitions', '7.6', 100), ('Support', '50.2', 120)])], 'pictures': []}
        T.merge_layout([{'cells': cells}], layout)
        got = {c['value']: (c['row_label'], c['col_header'], c['structure_source']) for c in cells}
        self.assertEqual(got['7.6'], ('Acquisitions', '2023/24', 'table_model'))
        self.assertEqual(got['127.8'], ('Grant', '2023/24', 'table_model'))
        self.assertEqual(got['50.2'][0], 'Support')

    def test_rows_agree_but_columns_differ_takes_the_model_columns(self):
        """Same rows, but our reading put a value one column to the left (a common two-level-header slip)."""
        def ours(cid, value, x, y, ri, ci):
            return {'cell_id': cid, 'value': value, 'table': 't1', 'row_index': ri, 'col_index': ci, 'row_label': 'Gas', 'col_header': None,
                    'unit': None, 'unit_basis': None, 'period': None, 'period_basis': None, 'restated': False, 'association': 'table layout',
                    'column_alignment': 'by_x_position', 'bbox_pt': [x, y, x + 20, y + 10]}
        cells = [ours('a', '2,450', 200, 100, 0, 0), ours('b', '2,506', 300, 100, 0, 0), ours('c', '1', 200, 120, 1, 0), ours('d', '0', 300, 120, 1, 1)]
        for c in cells[2:]: c['row_label'] = 'Fuel oil'
        layout = {'tables': [{'id': 'L1', 'bbox': [40, 70, 400, 140], 'rows': 3, 'cols': 3, 'cells': [
            dcell('2019/20', 0, 1, [199, 79, 221, 91], ch=True), dcell('2020/21', 0, 2, [299, 79, 321, 91], ch=True),
            dcell('Gas', 1, 0, [49, 99, 90, 111], rh=True), dcell('2,450', 1, 1, [199, 99, 221, 111]), dcell('2,506', 1, 2, [299, 99, 321, 111]),
            dcell('Fuel oil', 2, 0, [49, 119, 90, 131], rh=True), dcell('1', 2, 1, [199, 119, 221, 131]), dcell('0', 2, 2, [299, 119, 321, 131])]}],
            'pictures': []}
        T.merge_layout([{'cells': cells}], layout)
        got = {c['value']: (c['col_header'], c['structure_source']) for c in cells}
        self.assertEqual(got['2,506'], ('2020/21', 'table_model')); self.assertEqual(got['2,450'], ('2019/20', 'table_model'))

    def ours_cell(self, cid, value, x, y, ri, ci, label, head):
        return {'cell_id': cid, 'value': value, 'table': 't1', 'row_index': ri, 'col_index': ci, 'row_label': label, 'col_header': head,
                'unit': None, 'unit_basis': None, 'period': None, 'period_basis': None, 'restated': False, 'association': 'table layout',
                'column_alignment': 'by_x_position', 'bbox_pt': [x, y, x + 20, y + 10]}

    def test_stacked_tables_take_the_nearest_header_inside_the_model_table(self):
        """As on A2 p85 / A3 p92: two stacked tables; the model reads one table, the lower block has its own header row."""
        cells = [self.ours_cell('a', '4,828', 300, 100, 0, 0, 'International', 'Total 2023/24'),
                 self.ours_cell('b', '4,412', 300, 160, 0, 0, 'International', 'Total 2022/23 restated')]
        cells[1]['table'] = 't2'
        layout = {'tables': [{'id': 'L1', 'bbox': [40, 70, 400, 180], 'rows': 4, 'cols': 2, 'cells': [
            dcell('Total 2023/24', 0, 1, [299, 79, 341, 91], ch=True),
            dcell('International', 1, 0, [49, 99, 120, 111], rh=True), dcell('4,828', 1, 1, [299, 99, 321, 111]),
            dcell('Total 2022/23 restated', 2, 1, [299, 129, 361, 141]),
            dcell('International', 3, 0, [49, 159, 120, 171], rh=True), dcell('4,412', 3, 1, [299, 159, 321, 171])]}], 'pictures': []}
        T.merge_layout([{'cells': cells}], layout)
        self.assertEqual((cells[1]['structure_source'], cells[1]['col_header']), ('both', 'Total 2022/23 restated'))
        self.assertEqual(cells[0]['structure_source'], 'both')

    def test_readers_disagreeing_on_the_period_hold_the_value(self):
        cells = [self.ours_cell('a', '45,105', 300, 100, 0, 0, 'Research Costs', 'Total 2023/24')]
        layout = {'tables': [{'id': 'L1', 'bbox': [40, 70, 400, 120], 'rows': 2, 'cols': 2, 'cells': [
            dcell('Total 2024/25', 0, 1, [299, 79, 341, 91], ch=True), dcell('Research', 1, 0, [49, 99, 120, 111], rh=True),
            dcell('45,105', 1, 1, [299, 99, 321, 111])]}], 'pictures': []}
        T.merge_layout([{'cells': cells}], layout)
        self.assertEqual(cells[0]['structure_source'], 'period_conflict'); self.assertTrue(cells[0]['association'].startswith('uncertain'))

    def test_a_jumbled_header_of_ours_is_not_evidence_of_a_period_conflict(self):
        """Our reading merged two column headers ('2023/24 2022/23 Total'); the model's single header is used, with a note."""
        cells = [self.ours_cell('a', '(317)', 300, 100, 0, 0, 'Cash in hand', '2023/24 2022/23 Total deposits in hand £000')]
        layout = {'tables': [{'id': 'L1', 'bbox': [40, 70, 400, 120], 'rows': 2, 'cols': 2, 'cells': [
            dcell('2023/24 Total £000', 0, 1, [299, 79, 341, 91], ch=True), dcell('Cash in hand', 1, 0, [49, 99, 120, 111], rh=True),
            dcell('(317)', 1, 1, [299, 99, 321, 111])]}], 'pictures': []}
        T.merge_layout([{'cells': cells}], layout)
        self.assertEqual((cells[0]['structure_source'], cells[0]['col_header']), ('table_model', '2023/24 Total £000'))

    def test_value_inside_an_overlapping_larger_cell_matches_its_own_cell(self):
        """As on A3 p64: a large model cell overlaps the value; the cell whose text is the value is the match."""
        cells = [self.ours_cell('a', '172.8', 210, 512, 0, 0, 'Total Board', 'Mr Robin Oldham 2.9 Mr Patrick Plant')]
        layout = {'tables': [{'id': 'L1', 'bbox': [40, 70, 550, 535], 'rows': 30, 'cols': 2, 'cells': [
            dcell('Total 2024/25 £000', 0, 1, [209, 79, 241, 91], ch=True),
            dcell('Notes on remuneration', 5, 1, [200, 300, 400, 530]),
            dcell('Total Board and Committee', 29, 0, [55, 509, 167, 530], rh=True), dcell('172.8', 29, 1, [209, 511, 234, 523])]}], 'pictures': []}
        T.merge_layout([{'cells': cells}], layout)
        self.assertEqual(cells[0]['structure_model']['row'], 29); self.assertEqual(cells[0]['row_label'], 'Total Board and Committee')

    def test_agreed_header_with_a_swallowed_value_keeps_only_its_words(self):
        cells = [self.ours_cell('a', '25,363', 300, 100, 0, 0, 'Current', "Total €'000 31,224")]
        layout = {'tables': [{'id': 'L1', 'bbox': [40, 70, 400, 120], 'rows': 2, 'cols': 2, 'cells': [
            dcell("Total €'000 31,224", 0, 1, [299, 79, 341, 91], ch=True), dcell('Current', 1, 0, [49, 99, 120, 111], rh=True),
            dcell('25,363', 1, 1, [299, 99, 321, 111])]}], 'pictures': []}
        T.merge_layout([{'cells': cells}], layout)
        self.assertEqual((cells[0]['structure_source'], cells[0]['col_header'], cells[0]['header_as_read']), ('both', "Total €'000", "Total €'000 31,224"))

    def test_years_and_clean_headers(self):
        self.assertEqual(T._years('2023/24'), {2023, 2024}); self.assertEqual(T._years('At 1 April 2023'), {2023})
        self.assertTrue(T._clean_header('Total 2022/23 restated £000'))
        self.assertFalse(T._clean_header('2023/24 2022/23 Total deposits in hand £000'))
        self.assertFalse(T._clean_header('Customs as a taxable emolument. Remuneration 2024/25'))

    def test_dash_cells_are_not_part_of_the_model_row_label(self):
        cells = [self.ours_cell('a', '413', 300, 100, 0, 1, 'Charge for year', '16,958 19,024')]
        layout = {'tables': [{'id': 'L1', 'bbox': [40, 70, 400, 120], 'rows': 2, 'cols': 4, 'cells': [
            dcell('Computer Equipment', 0, 3, [299, 79, 341, 91], ch=True), dcell('Charge for year', 1, 0, [49, 99, 120, 111], rh=True),
            dcell('–', 1, 1, [150, 99, 160, 111]), dcell('-', 1, 2, [220, 99, 230, 111]), dcell('413', 1, 3, [299, 99, 321, 111])]}], 'pictures': []}
        T.merge_layout([{'cells': cells}], layout)
        self.assertEqual((cells[0]['row_label'], cells[0]['col_header'], cells[0]['structure_source']), ('Charge for year', 'Computer Equipment', 'table_model'))

    def test_model_without_a_label_keeps_ours(self):
        cells = [self.ours_cell('a', '67', 300, 100, 0, 1, 'Net gains on investments', None)]
        layout = {'tables': [{'id': 'L1', 'bbox': [40, 70, 400, 120], 'rows': 2, 'cols': 2, 'cells': [
            dcell('Unrestricted Funds', 0, 1, [299, 79, 341, 91], ch=True), dcell('67', 1, 1, [299, 99, 321, 111])]}], 'pictures': []}
        T.merge_layout([{'cells': cells}], layout)
        self.assertEqual((cells[0]['row_label'], cells[0]['col_header']), ('Net gains on investments', 'Unrestricted Funds'))

    def test_same_meaning_compares_words_strictly(self):
        self.assertFalse(T._same_meaning('Grant', 'Grant Acquisitions')); self.assertTrue(T._same_meaning('Gas', 'Gas'))
        self.assertTrue(T._same_meaning('Chair’s and Chief Executive’s', "Chair's and Chief Executive's"))
        self.assertFalse(T._same_meaning('2019/20', '3,734')); self.assertTrue(T._same_meaning(None, None))

    def chart(self, kind):
        v1, v2 = word('81.8%', 320, 100), word('18.2%', 420, 100)
        words = [word('performance', 50, 100), word('within', 110, 100), v1, v2, word('Other', 50, 120), word('7.1', 320, 120)]
        _, out, _, _ = self.run_page(words, {'tables': [], 'pictures': [{'id': 'F1', 'bbox': [40, 90, 480, 135], 'class': kind, 'confidence': 0.99}]})
        return out

    def test_pie_and_line_chart_values_are_held(self):
        for kind in ('pie_chart', 'line_chart'):
            with self.subTest(kind=kind):
                out = self.chart(kind)
                self.assertTrue(out and all(c['verification'].startswith('layout_uncertain') for c in out))

    def test_bar_chart_data_labels_on_the_line_of_their_category_are_readable(self):
        y = lambda i: 100 + 20 * i
        words = []
        for i, (lab, v) in enumerate([('2022/23', '3.47'), ('2023/24', '3.49'), ('2024/25', '3.51'), ('Target', '4.00')]):
            words += [word(lab, 50, y(i)), word(v, 320, y(i))]
        _, out, _, _ = self.run_page(words, {'tables': [], 'pictures': [{'id': 'F1', 'bbox': [40, 90, 480, 185], 'class': 'bar_chart', 'confidence': 0.9}]})
        self.assertTrue(out and all(c['structure_source'] == 'chart_label' for c in out))
        self.assertTrue(all(c['verification'].startswith('single_reader: chart data label') for c in out))

    def test_verifier_treats_table_model_structure_as_a_note_not_a_hold(self):
        from test_correctness import FakeDB, numval
        import verification as V
        db = FakeDB()
        db.cells['c'] = ('16', None, 'single_reader: row and column from the table model only; digits confirmed by OCR at this position')
        ans = {'answer': 'The count was 16.', 'abstained': False,
               'claims': [{'statement': 'The count was 16.', 'kind': 'reported', 'value': '16', 'unit': None, 'sources': ['c']}]}
        ok, checks = V.verify(ans, db, {}, numval)
        self.assertTrue(ok, checks); self.assertTrue(checks[0]['notes'])

    def test_without_the_structure_reader_the_layout_reading_is_used(self):
        words = [word('Revenue', 50, 100), word('1,200', 320, 100), word('1,100', 420, 100), word('Expenses', 50, 120), word('800', 320, 120), word('750', 420, 120)]
        _, out, _, _ = T.build_chunks({1: page(words)}, 'Doc')
        self.assertTrue(all(c.get('structure_source') is None for c in out))

    def test_stage_records_unavailable_when_docling_is_missing(self):
        run = Path(tempfile.mkdtemp()); (run / 'receipts').mkdir(); (run / 'admitted').mkdir(); (run / 'models').mkdir()
        pdf = run / 'admitted/source.pdf'; pdf.write_bytes(b'%PDF-1.4\n%%EOF')
        import hashlib
        (run / 'receipts/a2_admission.json').write_text(json.dumps({'admitted': [{'file': 'source.pdf', 'sha256': hashlib.sha256(pdf.read_bytes()).hexdigest()}]}))
        code = subprocess.call([sys.executable, str(PIPE / 't0_layout.py'), '--run', str(run), '--models', str(run / 'models')],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        rc = json.loads((run / 'receipts/t0_layout.json').read_text())
        try:
            import docling  # noqa: F401
            self.skipTest('Docling is installed for this interpreter')
        except ImportError:
            pass
        self.assertEqual((code, rc['status']), (4, 'unavailable')); self.assertIn('not installed', rc['reason'])

    def test_scanned_documents_skip_the_structure_reader(self):
        import process_email as P
        import pypdfium2 as pdfium
        run = Path(tempfile.mkdtemp()); (run / 'receipts').mkdir(); (run / 'admitted').mkdir()
        doc = pdfium.PdfDocument.new(); doc.new_page(595, 842); doc.new_page(595, 842); doc.save(str(run / 'admitted/source.pdf'))
        os.environ['DOCLING_PY'] = '/nonexistent/python'; os.environ['DOCLING_MODELS'] = '/nonexistent'
        try:
            rc = P.layout_reader(run, run / 'logs')
        finally:
            os.environ.pop('DOCLING_PY'); os.environ.pop('DOCLING_MODELS')
        self.assertEqual((rc['status'], rc['pages_with_text_layer'], rc['pages']), ('skipped', 0, 2))
        self.assertIn('scanned document', rc['reason'])

    def test_case_outcome_says_when_the_structure_reader_is_not_configured(self):
        import process_email as P
        run = Path(tempfile.mkdtemp()); (run / 'receipts').mkdir(); (run / 'admitted').mkdir()
        import pypdfium2 as pdfium
        doc = pdfium.PdfDocument.new(); page = doc.new_page(595, 842)
        doc.save(str(run / 'admitted/source.pdf'))
        old = {k: os.environ.pop(k, None) for k in ('DOCLING_PY', 'DOCLING_MODELS')}
        real, P.text_layer_pages = P.text_layer_pages, (lambda pdf: (1, 1))
        try:
            rc = P.layout_reader(run, run / 'logs')
        finally:
            P.text_layer_pages = real
            for k, v in old.items():
                if v is not None: os.environ[k] = v
        self.assertEqual(rc['status'], 'unavailable'); self.assertIn('DOCLING_PY', rc['reason'])


class ArithmeticCheck(unittest.TestCase):
    """Patch 0008: printed totals that add up as an independent check of a table's grouping."""
    def test_amount_parsing(self):
        self.assertEqual(T._amount('(1,234)'), (-1234.0, 0)); self.assertEqual(T._amount('–'), (0.0, 0))
        self.assertEqual(T._amount('12.5'), (12.5, 1)); self.assertIsNone(T._amount('abc')); self.assertIsNone(T._amount('(12'))

    def test_sums_in_columns_and_rows_with_rounding(self):
        grid = {(0, 0): (1.2, 1), (1, 0): (2.3, 1), (2, 0): (3.4, 1), (3, 0): (6.9, 1), (0, 1): (5.0, 0), (0, 2): (3.0, 0), (0, 3): (9.0, 0)}
        ok = T.sums_that_hold(grid)
        self.assertEqual(ok[(3, 0)], {'column'}); self.assertIn('column', ok[(0, 0)])
        self.assertNotIn((0, 3), ok)  # 5 + 3 = 8, not 9

    def test_small_coincidences_do_not_count(self):
        self.assertEqual(T.sums_that_hold({(0, 0): (1.0, 0), (1, 0): (1.0, 0), (2, 0): (2.0, 0)}), {})

    def ours(self, cid, value, y, ri, ci, label):
        return {'cell_id': cid, 'value': value, 'table': 't1', 'row_index': ri, 'col_index': ci, 'row_label': label, 'col_header': 'Junk 1,234',
                'unit': None, 'unit_basis': None, 'period': None, 'period_basis': None, 'restated': False, 'association': 'table layout',
                'column_alignment': 'by_x_position', 'bbox_pt': [300, y, 320, y + 10]}

    def model(self, rows, header, col=1, split=False):
        cells = [dcell(header, 0, col, [299, 79, 341, 91], ch=True)]
        for i, (label, value, y) in enumerate(rows, 1):
            c = col + 1 if split and i == 2 else col
            cells += [dcell(label, i, 0, [49, y - 1, 120, y + 11], rh=True), dcell(value, i, c, [299, y - 1, 321, y + 11])]
        return {'tables': [{'id': 'L1', 'bbox': [40, 70, 400, 200], 'rows': len(rows) + 1, 'cols': 3, 'cells': cells}], 'pictures': []}

    def test_model_reading_whose_totals_add_up_is_checked_by_arithmetic(self):
        rows = [('Gas', '100', 100), ('Oil', '250', 120), ('Fleet', '50', 140), ('Total', '400', 160)]
        cells = [self.ours(f'c{i}', v, y, i, 0, lab) for i, (lab, v, y) in enumerate(rows)]
        T.merge_layout([{'cells': cells}], self.model(rows, '2024/25 £000'))
        self.assertTrue(all(c['structure_source'] == 'table_model_arithmetic' for c in cells))

    def test_totals_that_add_up_only_in_our_reading_hold_the_value(self):
        rows = [('Gas', '100', 100), ('Oil', '250', 120), ('Fleet', '50', 140), ('Total', '400', 160)]
        cells = [self.ours(f'c{i}', v, y, i, 0, lab) for i, (lab, v, y) in enumerate(rows)]
        T.merge_layout([{'cells': cells}], self.model(rows, '2024/25 £000', split=True))
        self.assertTrue(any(c['structure_source'] == 'arithmetic_conflict' for c in cells))
        self.assertTrue(all(c['association'].startswith('uncertain') for c in cells if c['structure_source'] == 'arithmetic_conflict'))

    def test_model_table_ending_before_the_total_is_not_a_conflict(self):
        rows = [('Gas', '100', 100), ('Oil', '250', 120), ('Fleet', '50', 140), ('Total', '400', 160)]
        cells = [self.ours(f'c{i}', v, y, i, 0, lab) for i, (lab, v, y) in enumerate(rows)]
        T.merge_layout([{'cells': cells}], self.model(rows[:3], '2024/25 £000'))
        self.assertFalse(any(c.get('structure_source') == 'arithmetic_conflict' for c in cells))


class RecoveredTables(unittest.TestCase):
    """Patch 0009: tables the table model read but the layout reading did not become table values (with a note)."""
    def page_with_model_table(self, header='2024 £000', values=('100', '250', '350')):
        words = [word('Short', 50, 100), word(values[0], 320, 100), word('Long', 50, 120), word(values[1], 320, 120),
                 word('Total', 50, 140), word(values[2], 320, 140)]
        cells = [dcell(header, 0, 1, [319, 79, 361, 91], ch=True)]
        for i, (lab, v, y) in enumerate([('Short', values[0], 100), ('Long', values[1], 120), ('Total', values[2], 140)], 1):
            cells += [dcell(lab, i, 0, [49, y - 1, 90, y + 11], rh=True), dcell(v, i, 1, [319, y - 1, 341, y + 11])]
        layout = {'pages': {'1': {'tables': [{'id': 'L1', 'bbox': [40, 70, 400, 160], 'rows': 4, 'cols': 2, 'cells': cells}], 'pictures': []}}}
        return words, layout

    def test_values_in_a_model_only_table_become_table_values_with_a_note(self):
        words, layout = self.page_with_model_table()
        real = T.find_tables
        T.find_tables = lambda bands: []  # the layout reading sees no table on this page
        try:
            chunks, cells, _, summary = T.build_chunks({1: page(words)}, 'Doc', layout)
        finally:
            T.find_tables = real
        got = {c['value']: (c['row_label'], c['col_header'], c['structure_source']) for c in cells}
        self.assertEqual(got['250'], ('Long', '2024 £000', 'model_table_arithmetic'))
        self.assertTrue(all(c['verification'].startswith('single_reader: table read by the table model only') for c in cells))
        self.assertTrue(T.conservation_ok(summary))
        self.assertTrue(any(c['kind'] == 'table_row' and '250' in c['text'] for c in chunks))

    def test_no_totals_means_a_plain_note(self):
        words, layout = self.page_with_model_table(values=('100', '250', '999'))
        real = T.find_tables; T.find_tables = lambda bands: []
        try:
            _, cells, _, _ = T.build_chunks({1: page(words)}, 'Doc', layout)
        finally:
            T.find_tables = real
        self.assertTrue(all(c['structure_source'] == 'model_table' for c in cells))

    def test_a_header_naming_two_periods_holds_the_value(self):
        words, layout = self.page_with_model_table(header='2014/15 £000 2022/23 £000')
        real = T.find_tables; T.find_tables = lambda bands: []
        try:
            _, cells, _, _ = T.build_chunks({1: page(words)}, 'Doc', layout)
        finally:
            T.find_tables = real
        self.assertTrue(cells and all(c['structure_source'] == 'ambiguous_period' and c['verification'].startswith('layout_uncertain') for c in cells))
        self.assertFalse(T._several_periods('Total 2023/24 £000')); self.assertTrue(T._several_periods('2023/24 2022/23 Total'))

    def test_a_header_that_swallowed_values_holds_the_value(self):
        words, layout = self.page_with_model_table(header='Buildings £000s 458,172 16,665')
        real = T.find_tables; T.find_tables = lambda bands: []
        try:
            _, cells, _, _ = T.build_chunks({1: page(words)}, 'Doc', layout)
        finally:
            T.find_tables = real
        self.assertTrue(cells and all(c['verification'].startswith('layout_uncertain') for c in cells))
        self.assertFalse(T._polluted_header('2023/24 £000')); self.assertTrue(T._polluted_header('Total 1,234 2023/24'))


class RereviewNullDateCitation(unittest.TestCase):
    """Re-review R03: citing a stored message whose date or subject is NULL is checked, not crashed."""
    @classmethod
    def setUpClass(cls):
        cls.bin = Path(os.environ.get('PG_TEST_BIN', '/opt/homebrew/opt/postgresql@16/bin'))
        if not (cls.bin / 'initdb').exists(): raise unittest.SkipTest('Set PG_TEST_BIN to installed PostgreSQL')
        cls.tmp = tempfile.TemporaryDirectory(prefix='rereview_r03_', dir='/tmp'); root = Path(cls.tmp.name)
        cls.data, sock = root / 'pg', root / 'sock'; sock.mkdir()
        def run(*args):
            result=subprocess.run(list(map(str,args)),capture_output=True,timeout=60,text=True,env={**os.environ,'LC_ALL':'C'})
            if result.returncode:raise RuntimeError(result.stderr or result.stdout)
            return result
        port=49152+(root.stat().st_ino%16000)
        run(cls.bin / 'initdb', '-D', cls.data, '-A', 'trust', '-U', 'postgres', '-E', 'UTF8', '--no-locale')
        run(cls.bin / 'pg_ctl', '-D', cls.data, '-l', root / 'pg.log', '-o', f"-k {sock} -p {port} -c listen_addresses=''", '-w', 'start')
        import psycopg
        cls.conn = psycopg.connect(f'host={sock} port={port} user=postgres dbname=postgres', autocommit=True)
        cls.conn.execute('CREATE TABLE cells (cell_id text PRIMARY KEY, value text, unit text, verification text, col_header text, row_label text, period text)')
        cls.conn.execute('CREATE TABLE chunks (chunk_id text PRIMARY KEY, text text, source_units jsonb, metadata jsonb)')
        cls.conn.execute('CREATE TABLE messages (msg_key text PRIMARY KEY, message_id text, sent timestamptz, sender text, recipient text, subject text, body text, is_latest boolean, chrono int)')
        cls.conn.execute("INSERT INTO messages VALUES ('M1','m1',NULL,'Alice','Bob','Review','TOP_SENTINEL approved the budget of 4,500',true,2), ('M2','m2',NULL,'Bob','Alice',NULL,'OLD question',false,1)")

    @classmethod
    def tearDownClass(cls):
        cls.conn.close(); subprocess.run([str(cls.bin / 'pg_ctl'), '-D', str(cls.data), '-m', 'fast', '-w', 'stop'], capture_output=True); cls.tmp.cleanup()

    def test_R03_message_with_null_date_and_subject_is_verifiable(self):
        import verification as V
        from test_correctness import numval
        for sid, statement in (('M1', 'Alice approved the budget of 4,500.'), ('M2', 'Bob asked a question.')):
            with self.subTest(sid=sid):
                ans = {'answer': statement, 'abstained': False, 'claims': [{'statement': statement, 'kind': 'qualitative', 'sources': [sid]}]}
                ok, checks = V.verify(ans, self.conn, {}, numval)
                self.assertFalse(any('malformed' in p or 'does not exist' in p for p in checks[0]['problems']), checks)
        # the message text itself must reach the check: a number from the undated message is supported, a different one is not
        good = {'answer': 'The approved budget was 4,500.', 'abstained': False,
                'claims': [{'statement': 'The approved budget was 4,500.', 'kind': 'reported', 'value': '4,500', 'unit': None, 'sources': ['M1']}]}
        bad = json.loads(json.dumps(good).replace('4,500', '9,900'))
        self.assertTrue(V.verify(good, self.conn, {}, numval)[0], V.verify(good, self.conn, {}, numval)[1])
        self.assertFalse(V.verify(bad, self.conn, {}, numval)[0])


if __name__ == '__main__':
    unittest.main()
