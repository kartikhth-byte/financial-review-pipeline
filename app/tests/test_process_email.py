"""End to end on synthetic emails: 0..N attachments, IDs qualified by email and document (audit H7, H9, H12, H13, L30, L31).

Runs the real stages (intake, admission with a synthetic scanner, render, text layer + Tesseract
check, storage, independent verification) against a disposable PostgreSQL. No model calls.
"""
import email.policy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from email.message import EmailMessage
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PIPE = ROOT / 'pipeline'
sys.path.insert(0, str(PIPE)); sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_uploads import fake_clamav  # noqa: E402


def text_pdf(pages):
    """A small, valid text PDF. pages: list of [(x, y_from_top, text, size)]."""
    objs = ['<< /Type /Catalog /Pages 2 0 R >>', None, '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>']
    kids = []
    for lines in pages:
        ops = ['BT']
        for x, y, text, size in lines:
            esc = text.replace('\\', '\\\\').replace('(', '\\(').replace(')', '\\)')
            ops.append(f'/F1 {size} Tf 1 0 0 1 {x} {842 - y} Tm ({esc}) Tj')
        ops.append('ET')
        stream = '\n'.join(ops).encode('latin-1')
        objs.append(f'<< /Length {len(stream)} >>\nstream\n' + stream.decode('latin-1') + '\nendstream')
        objs.append(f'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R >> >> /Contents {len(objs)} 0 R >>')
        kids.append(len(objs))
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {len(kids)} >>"
    out = bytearray(b'%PDF-1.4\n'); offsets = []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out)); out += f'{i} 0 obj\n{o}\nendobj\n'.encode('latin-1')
    xref = len(out)
    out += f'xref\n0 {len(objs) + 1}\n0000000000 65535 f \n'.encode() + b''.join(f'{o:010d} 00000 n \n'.encode() for o in offsets)
    out += f'trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n'.encode()
    return bytes(out)


def report(name, year, revenue, cost):
    body = [(60, 80, f'{name} Annual Report {year}', 20), (60, 120, 'Financial review', 16),
            (60, 150, f'Revenue for the year was described in the table below and the cost of the', 11),
            (60, 165, 'incident is shown separately in the same table for comparison purposes.', 11),
            (330, 220, str(year), 11), (430, 220, str(year - 1), 11), (330, 235, '£000', 11), (430, 235, '£000', 11),
            (60, 255, 'Revenue', 11), (330, 255, revenue, 11), (430, 255, '9,876', 11),
            (60, 275, 'Incident cost', 11), (330, 275, cost, 11), (430, 275, '-', 11),
            (60, 295, 'Total', 11), (330, 295, '15,000', 11), (430, 295, '9,876', 11)]
    return text_pdf([body, [(60, 80, 'Notes', 16), (60, 110, f'Page two of the {name} report has narrative text only.', 11)]])


def mail(subject, body, attachments):
    m = EmailMessage(policy=email.policy.default)
    m['From'] = 'Ana Silva <ana@example.org>'; m['To'] = 'Ben Ode <ben@example.org>'; m['Subject'] = subject
    m['Date'] = 'Tue, 10 Feb 2026 09:00:00 +0100'; m['Message-ID'] = f'<{subject.replace(" ", "")}@example.org>'
    m.set_content(body)
    for name, data, ctype in attachments:
        main, sub = ctype.split('/'); m.add_attachment(data, maintype=main, subtype=sub, filename=name)
    return m.as_bytes()


class ProcessEmail(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bin = Path(os.environ.get('PG_TEST_BIN', '/opt/homebrew/opt/postgresql@16/bin'))
        if not (cls.bin / 'initdb').exists(): raise unittest.SkipTest('Set PG_TEST_BIN to installed PostgreSQL with pgvector')
        if not shutil.which('tesseract'): raise unittest.SkipTest('Tesseract is required')
        cls.tmp = tempfile.TemporaryDirectory(prefix='process_email_', dir='/tmp'); cls.root = Path(cls.tmp.name)
        cls.sock = cls.root / 'sock'; cls.sock.mkdir()
        def run(*args):
            result=subprocess.run(list(map(str,args)),capture_output=True,timeout=60,text=True,env={**os.environ,'LC_ALL':'C'})
            if result.returncode:raise RuntimeError(result.stderr or result.stdout)
            return result
        port=49152+(cls.root.stat().st_ino%16000)
        run(cls.bin / 'initdb', '-D', cls.root / 'pg', '-A', 'trust', '-U', 'postgres', '-E', 'UTF8', '--no-locale')
        run(cls.bin / 'pg_ctl', '-D', cls.root / 'pg', '-l', cls.root / 'pg.log', '-o', f"-k {cls.sock} -p {port} -c listen_addresses=''", '-w', 'start')
        cls.env = {**os.environ, **fake_clamav(cls.root), 'PIPELINE_DSN': f'host={cls.sock} port={port} user=postgres dbname=postgres',
                   'EMBED_BACKEND': 'hash', 'EMBED_DIM': '384'}
        for k in ('ANTHROPIC_API_KEY', 'PIPELINE_CASE_ID', 'PIPELINE_DOCUMENT_ID', 'PIPELINE_DOCUMENT_IDS'): cls.env.pop(k, None)
        cls.stop = lambda: run(cls.bin / 'pg_ctl', '-D', cls.root / 'pg', '-m', 'fast', '-w', 'stop')

    @classmethod
    def tearDownClass(cls):
        cls.stop(); cls.tmp.cleanup()

    def process(self, raw, name, env=None):
        path = self.root / f'{name}.eml'; path.write_bytes(raw)
        r = subprocess.run([sys.executable, str(PIPE / 'process_email.py'), '--eml', str(path), '--root', str(self.root / 'runs'), '--workers', '1'],
                           env={**self.env, **(env or {})}, capture_output=True, text=True, timeout=900)
        receipts = sorted((self.root / 'runs').glob('*/receipts/process_email.json'), key=lambda p: p.stat().st_mtime)
        return r, json.loads(receipts[-1].read_text())

    def connect(self):
        import psycopg
        return psycopg.connect(self.env['PIPELINE_DSN'], autocommit=True)

    def test_two_emails_with_colliding_pages_stay_separate(self):
        a = mail('Alpha review', 'Please compare the two reports.\n\nOn Mon, 9 Feb 2026 at 17:00 -0500, Ben Ode <ben@example.org> wrote:\n> Sending both files.',
                 [('north.pdf', report('North', 2025, '12,345', '2,655'), 'application/pdf'),
                  ('south.pdf', report('South', 2025, '54,321', '1,111'), 'application/pdf'),
                  ('north copy.pdf', report('North', 2025, '12,345', '2,655'), 'application/pdf'),
                  ('budget.xlsx', b'PK\x03\x04synthetic', 'application/vnd.ms-excel')])
        r, rc = self.process(a, 'alpha')
        self.assertEqual(rc['status'], 'ok', r.stdout + r.stderr)
        docs = {d['name']: d for d in rc['documents']}
        self.assertEqual(docs['north.pdf']['status'], 'ready'); self.assertEqual(docs['south.pdf']['status'], 'ready')
        self.assertEqual(docs['north copy.pdf']['status'], 'not_read'); self.assertIn('same bytes', docs['north copy.pdf']['reason'])
        self.assertEqual(docs['budget.xlsx']['status'], 'not_read'); self.assertIn('not a valid Office document', docs['budget.xlsx']['reason'])
        self.assertEqual(docs['Email thread: Alpha review']['messages'], 2)
        self.assertEqual(rc['unexplained'], [])
        self.assertTrue(all(p['outcome'] for p in rc['mime_parts']))
        case = rc['case_id']
        # both documents have page 1 cells; each lives in its own namespace under the same case
        import documents, multi_document
        with self.connect() as conn:
            north = documents.resolve(conn, case, docs['north.pdf']['document_id'])
            south = documents.resolve(conn, case, docs['south.pdf']['document_id'])
            values = {}
            for d in (north, south):
                values[d['document_name']] = {r[0] for r in conn.execute(f"SELECT value FROM {d['schema_name']}.cells WHERE page=1")}
            self.assertIn('12,345', values['north.pdf']); self.assertNotIn('12,345', values['south.pdf'])
            self.assertIn('54,321', values['south.pdf'])
            unit = conn.execute(f"SELECT unit, verification FROM {north['schema_name']}.cells WHERE value='12,345'").fetchone()
            self.assertEqual(unit[0], 'GBP thousand'); self.assertTrue(unit[1].startswith('two_readers'))
            multi_document.bind(conn, multi_document.resolve(conn, case, [north['document_id'], south['document_id'], 'thread']))
            ids = [r[0] for r in conn.execute("SELECT cell_id FROM cells WHERE value IN ('12,345','54,321')")]
            self.assertEqual(len(ids), 2)
            self.assertTrue(all(i.startswith(case + '/') and '::p001_' in i for i in ids))
            self.assertEqual(len({i.split('::')[0] for i in ids}), 2)
        # a second email with the same page and message numbers does not touch the first
        b = mail('Beta review', 'Different email, one report.', [('north.pdf', report('North', 2026, '22,222', '3,000'), 'application/pdf')])
        r2, rc2 = self.process(b, 'beta')
        self.assertEqual(rc2['status'], 'ok', r2.stdout + r2.stderr); self.assertNotEqual(rc2['case_id'], case)
        with self.connect() as conn:
            north = documents.resolve(conn, case, docs['north.pdf']['document_id'])
            self.assertIn('12,345', {r[0] for r in conn.execute(f"SELECT value FROM {north['schema_name']}.cells WHERE page=1")})
            thread = documents.resolve(conn, case, 'thread')
            self.assertEqual(conn.execute(f"SELECT count(*) FROM {thread['schema_name']}.messages").fetchone()[0], 2)
        # re-running the first email changes nothing and stays ok
        r3, rc3 = self.process(a, 'alpha')
        self.assertEqual(rc3['status'], 'ok', r3.stdout + r3.stderr)

    def test_proof_storage_and_idempotent_checkpoint_on_postgres(self):
        from admin.screen import screen, selected_screen, record_answer, ensure_case_proof
        import multi_document
        r, rc = self.process(mail('Audit', 'Examine this report.',
                             [('report.pdf',report('Proof',2025,'12,345','2,655'),'application/pdf')]),'proof')
        self.assertEqual(rc['status'],'ok',r.stdout+r.stderr)
        cid=rc['case_id']
        case=self.root/'runs'/cid
        with self.connect() as conn:
            docs=multi_document.resolve(conn,cid,[d['document_id'] for d in rc['documents']])
            multi_document.bind(conn,docs)
            self.assertFalse(selected_screen(conn)['red'])
            ensure_case_proof(conn,docs)
            rec=dict(checkpoint_id='q',steps_log=[],truncations=[dict(reason='page budget')])
            from unittest.mock import patch
            with patch('admin.screen.examine',side_effect=AssertionError('must not reread case')):
                record_answer(conn,rec)
                record_answer(conn,rec)
            self.assertEqual(conn.execute("SELECT count(*) FROM pipeline_catalog.truncations WHERE case_id=%s",
                                         [cid]).fetchone()[0],1)
            schema=next(d['schema_name'] for d in docs if d['document_id']!='thread')
            conn.execute(f"DELETE FROM {schema}.cells WHERE value='12,345'")
            conn.execute(f"UPDATE {schema}.chunks SET text='changed' WHERE kind='text_section'")
            audited=selected_screen(conn)
            self.assertEqual({r['stage'] for r in audited['rows'] if r['red']},{'storage'})
            self.assertTrue({'cells records','chunks records'} <= {r['item_kind'] for r in audited['rows'] if r['red']})
            with self.assertRaisesRegex(ValueError,'unexplained loss'):
                ensure_case_proof(conn,docs)

    def test_email_with_no_attachments_is_stored_and_searchable(self):
        r, rc = self.process(mail('Discussion only', 'No files, just a decision: we go with option B.', []), 'talk')
        self.assertEqual(rc['status'], 'ok', r.stdout + r.stderr)
        self.assertEqual([d['status'] for d in rc['documents']], ['ready'])
        import documents
        with self.connect() as conn:
            t = documents.resolve(conn, rc['case_id'], 'thread')
            body = conn.execute(f"SELECT text FROM {t['schema_name']}.chunks").fetchone()[0]
            self.assertIn('option B', body)

    def test_message_without_a_usable_date_is_returned_by_the_thread_tool(self):
        raw = mail('Dates', 'Reply on top.\n\nOn Mon, 9 Feb 2026 at 10:12, Ben Ode <ben@example.org> wrote:\n> No zone on this one.', [])
        r, rc = self.process(raw, 'dates')
        self.assertEqual(rc['status'], 'ok', r.stdout + r.stderr)
        code = ('import json,tools;from datetime import datetime,timezone;t=tools.get_email_thread(document_id="thread");'
                'u=lambda s:s and datetime.fromisoformat(s).astimezone(timezone.utc).isoformat();'
                'print(json.dumps([(m["msg_key"],u(m["sent"]),m["sent_note"] is not None,m["is_latest"]) for m in t["messages"]]))')
        env = {**self.env, 'PIPELINE_CASE_ID': rc['case_id'], 'PIPELINE_DOCUMENT_IDS': '["thread"]'}
        out = subprocess.run([sys.executable, '-c', code], cwd=PIPE, env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(out.returncode, 0, out.stderr)
        msgs = json.loads(out.stdout.strip().splitlines()[-1])
        self.assertEqual(msgs, [['M1', None, True, False], ['M2', '2026-02-10T08:00:00+00:00', False, True]])

    def test_scanned_page_routes_document_to_ocr_readers_and_says_so(self):
        from PIL import Image, ImageDraw
        im = Image.new('RGB', (1240, 1754), 'white'); dr = ImageDraw.Draw(im)
        for k in range(12): dr.text((120, 150 + 40 * k), f'Scanned line {k} with printed words only', fill='black')
        im = im.resize((2480, 3508)); scan = self.root / 'scan.pdf'; im.save(scan, 'PDF', resolution=300)
        r, rc = self.process(mail('Scan', 'Scanned file attached.', [('scan.pdf', scan.read_bytes(), 'application/pdf')]), 'scan')
        doc = next(d for d in rc['documents'] if d['name'] == 'scan.pdf')
        self.assertEqual(doc['status'], 'awaiting_ocr_readers', r.stdout + r.stderr)
        self.assertEqual(doc['pages_needing_ocr'], [1]); self.assertIn('not run', doc['reason'])
        self.assertEqual(rc['status'], 'partial')

    def test_mixed_document_publishes_text_pages_and_leaves_scanned_pages_waiting(self):
        """As in real accounts with a scanned, signed auditor's report appended: text pages are read now."""
        from PIL import Image, ImageDraw
        import pypdfium2 as pdfium
        text = self.root / 'text.pdf'; text.write_bytes(text_pdf([[(72, 100, 'Statement of financial position for the year', 12), (72, 130, 'Cash at bank and in hand 4,250', 11), (72, 150, 'Total assets of the company 9,800', 11)]]))
        im = Image.new('RGB', (1240, 1754), 'white'); dr = ImageDraw.Draw(im)
        for k in range(12): dr.text((120, 150 + 40 * k), f'Auditor signature line {k} printed words only', fill='black')
        im = im.resize((2480, 3508)); scan = self.root / 'scanpage.pdf'; im.save(scan, 'PDF', resolution=300)
        merged = pdfium.PdfDocument.new()
        for src in (text, scan):
            d = pdfium.PdfDocument(str(src)); merged.import_pages(d); d.close()
        mixed = self.root / 'mixed.pdf'; merged.save(str(mixed))
        r, rc = self.process(mail('Mixed', 'Accounts with signed report.', [('mixed.pdf', mixed.read_bytes(), 'application/pdf')]), 'mixed')
        doc = next(d for d in rc['documents'] if d['name'] == 'mixed.pdf')
        self.assertEqual(doc['status'], 'ready_except_scanned_pages', r.stdout + r.stderr)
        self.assertEqual(doc['pages_awaiting_ocr'], [2]); self.assertIn('not run', doc['reason'])
        self.assertGreater(doc['chunks'], 0); self.assertEqual(rc['status'], 'partial')


    def test_office_text_and_image_attachments_are_read_or_listed(self):
        """Excel, Word, PowerPoint and CSV are read from the file itself; a logo is listed; a full-size picture waits
        for the OCR readers like a scanned page; old binary Office files are listed with what to do."""
        from PIL import Image, ImageDraw
        import office_fixtures as F
        logo = self.root / 'logo.png'; Image.new('RGB', (180, 60), 'navy').save(logo)
        photo = self.root / 'photo.png'; im = Image.new('RGB', (1240, 900), 'white'); d = ImageDraw.Draw(im)
        for k in range(8): d.text((60, 60 + 40 * k), f'Photographed invoice line {k}', fill='black')
        im.save(photo)
        raw = mail('Pack', 'Board pack attached.', [
            ('budget.xlsx', F.xlsx_bytes(), 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'),
            ('paper.docx', F.docx_bytes(), 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'),
            ('deck.pptx', F.pptx_bytes(), 'application/vnd.openxmlformats-officedocument.presentationml.presentation'),
            ('costs.csv', b'Item,2025,2024\nRent,"1,200",1100\nRates,300,290\n', 'text/csv'),
            ('renamed_workbook.bin', F.xlsx_bytes('Renamed file without an extension'), 'application/octet-stream'),
            ('logo.png', logo.read_bytes(), 'image/png'), ('invoice.png', photo.read_bytes(), 'image/png'),
            ('old.xls', b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1' + b'\x00' * 600, 'application/vnd.ms-excel')])
        r, rc = self.process(raw, 'pack')
        docs = {d['name']: d for d in rc['documents']}
        for name in ('budget.xlsx', 'paper.docx', 'deck.pptx', 'costs.csv', 'renamed_workbook.bin'):
            self.assertEqual(docs[name]['status'], 'ready', f"{name}: {docs[name].get('reason')}\n{r.stdout}{r.stderr}")
        self.assertIn('formula result', docs['budget.xlsx']['reason'])
        self.assertEqual(docs['budget.xlsx']['parts'], ['Budget', 'Hidden workings (hidden)'])
        self.assertEqual(docs['logo.png']['status'], 'not_read'); self.assertIn('180 x 60 px', docs['logo.png']['reason'])
        self.assertEqual(docs['invoice.png']['status'], 'awaiting_ocr_readers'); self.assertIn('not run', docs['invoice.png']['reason'])
        self.assertEqual(docs['old.xls']['status'], 'not_read'); self.assertIn('.docx, .xlsx or .pptx', docs['old.xls']['reason'])
        self.assertEqual(rc['unexplained'], []); self.assertEqual(rc['status'], 'partial')
        import documents
        with self.connect() as conn:
            def cell(doc, value):
                d = documents.resolve(conn, rc['case_id'], docs[doc]['document_id'])
                return conn.execute(f"SELECT row_label, col_header, unit, period, verification FROM {d['schema_name']}.cells WHERE value=%s", (value,)).fetchall()
            self.assertEqual(cell('budget.xlsx', '125,000'), [('Staff costs', 'Year ended 31 March 2025', None, '31 March 2025',
                                                             'native: value read from the spreadsheet cell; cell Budget!B4')])
            self.assertEqual(cell('budget.xlsx', '7777')[0][0], 'Reserve')
            self.assertEqual(cell('paper.docx', '398.2')[0][:4], ('Closing liability', '2025 £m', 'GBP million', '2025'))
            self.assertEqual(cell('deck.pptx', '342')[0][:3], ('Q3', 'Revenue £k', 'GBP thousand'))
            self.assertEqual(cell('costs.csv', '1,200')[0][:2], ('Rent', '2025'))
            d = documents.resolve(conn, rc['case_id'], docs['paper.docx']['document_id'])
            text = ' '.join(x[0] for x in conn.execute(f"SELECT text FROM {d['schema_name']}.chunks"))
            for words in ('higher gilt yields', 'set out in note 6', 'Confidential draft', 'Prepared by the finance team'): self.assertIn(words, text)
            d = documents.resolve(conn, rc['case_id'], docs['deck.pptx']['document_id'])
            self.assertIn('one-off licence sale', ' '.join(x[0] for x in conn.execute(f"SELECT text FROM {d['schema_name']}.chunks")))

    def test_an_infected_nested_message_body_holds_the_email(self):
        """Re-review M01: the mail scanner may not decode a nested message's body inside the email file; every
        body that will be published is scanned on its own, so its alert holds the email."""
        mark = 'X5O-TEST-MARKER-NESTED'
        inner = EmailMessage(policy=email.policy.default); inner['Subject'] = 'Inner'; inner['From'] = 'a@example.org'
        inner['Date'] = 'Mon, 9 Feb 2026 09:00:00 +0000'; inner.set_content('nested body ' + mark, cte='base64')
        outer = EmailMessage(policy=email.policy.default); outer['From'] = 'Ana Silva <ana@example.org>'; outer['To'] = 'ben@example.org'
        outer['Subject'] = 'Nested'; outer['Date'] = 'Tue, 10 Feb 2026 09:00:00 +0100'; outer['Message-ID'] = '<nested@example.org>'
        outer.set_content('Clean covering note.'); outer.add_attachment(inner)
        outer.add_attachment(('attachment ' + mark).encode(), maintype='application', subtype='octet-stream', filename='bad.bin')
        self.assertNotIn(mark.encode(), outer.as_bytes())
        r, rc = self.process(outer.as_bytes(), 'nested_body', env={'TEST_CLAM_CONTENT': mark})
        self.assertEqual(rc['status'], 'held', r.stdout + r.stderr)
        screen=json.loads((self.root/'runs'/rc['case_id']/'receipts/stage_counts.json').read_text())
        self.assertEqual(screen['red'],0,screen['rows'])
        self.assertTrue(any(r['stage']=='admission' and r['item_kind']=='stage outcome'
                            and r['n_held']==1 and r['items'][0]['reason'] for r in screen['rows']))
        self.assertEqual([d for d in rc['documents'] if d.get('status') == 'ready'], [])

    def test_damaged_office_file_fails_with_its_reason(self):
        import office_fixtures as F
        data = F.docx_bytes(); broken = data.replace(b'word/document.xml', b'word/documenX.xml', 1)
        import io, zipfile
        src = zipfile.ZipFile(io.BytesIO(F.xlsx_bytes())); out = io.BytesIO()
        with zipfile.ZipFile(out, 'w') as z:
            for item in src.infolist(): z.writestr(item, b'<not xml' if item.filename == 'xl/workbook.xml' else src.read(item))
        r, rc = self.process(mail('Broken', 'Two damaged files.', [('paper.docx', broken, 'application/octet-stream'),
                                                                   ('book.xlsx', out.getvalue(), 'application/octet-stream')]), 'broken')
        docs = {d['name']: d for d in rc['documents']}
        self.assertEqual(docs['paper.docx']['status'], 'failed'); self.assertIn('could not be read as docx', docs['paper.docx']['reason'])
        self.assertEqual(docs['book.xlsx']['status'], 'failed'); self.assertIn('could not be read as xlsx', docs['book.xlsx']['reason'])
        self.assertEqual(rc['unexplained'], []); self.assertEqual(rc['status'], 'partial')


    def test_native_outlook_attachments_are_scanned_stored_and_scoped(self):
        from recon_msg import native_message
        from hashlib import sha256
        raw=native_message()
        path=self.root/'fresh.msg'
        path.write_bytes(raw)
        result=subprocess.run([sys.executable,str(PIPE/'process_email.py'),'--eml',str(path),
                               '--root',str(self.root/'outlook'),'--workers','1'],
                              capture_output=True,text=True,env={**self.env,'PIPELINE_CASE_PROOF':'1'},timeout=90)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        case=self.root/'outlook'/('email-'+sha256(raw).hexdigest()[:24])
        read=lambda file:json.loads((case/file).read_text())
        receipt=read('receipts/process_email.json')
        self.assertEqual(receipt['status'],'ok',receipt['documents'])
        self.assertEqual(receipt['email']['sha256'],sha256(raw).hexdigest())
        self.assertEqual(read('receipts/stage_counts.json')['red'],0)
        self.assertEqual(receipt['unexplained'],[])
        self.assertEqual(len(read('receipts/a2_admission.json')['admitted']),2)
        files=receipt['documents'][1:]
        self.assertEqual([x['name'] for x in files],['sales.txt']*2)
        self.assertEqual(len({x['carrier_message'] for x in files}),2)
        self.assertEqual(len({x['document_id'] for x in files}),2)
        self.assertEqual(receipt['documents'][0]['messages'],2)
        for doc in files:
            rows=(case/doc['run']/'stageC/chunks.jsonl').read_text().splitlines()
            self.assertTrue(rows)
            for row in map(json.loads,rows):
                self.assertEqual(row['carrier_message'],doc['carrier_message'])
                self.assertEqual(row['document_id'],doc['document_id'])
                self.assertEqual(row['filename'],doc['name'])

    def test_nested_zip_independent_dispositions_and_admin_loss(self):
        from io import BytesIO
        from zipfile import ZipFile,ZIP_DEFLATED,ZIP_STORED
        def archive(items,compression):
            buf=BytesIO()
            with ZipFile(buf,'w',compression=compression) as z:
                for name,content in items:z.writestr(name,content)
            return buf.getvalue()
        for compression in [ZIP_DEFLATED,ZIP_STORED]:
            label='archive'+str(compression)
            nested=archive([('document',report(label,2026,'100','40')),('more.txt',b'Review details')],compression)
            raw=mail(label,'Please examine the documents.',[('folder.zip',archive([('inner.zip',nested)],compression),'application/zip')])
            result,receipt=self.process(raw,label,{'PIPELINE_CASE_PROOF':'1'})
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)
            self.assertEqual(receipt['status'],'ok',receipt)
            self.assertEqual([d['status'] for d in receipt['documents']],['ready','expanded','expanded','ready','ready'])
            self.assertEqual(len(receipt['documents'][-1]['archive_path']),2)
            case=self.root/'runs'/receipt['case_id']
            admission=json.loads((case/'receipts/a2_admission.json').read_text())
            self.assertEqual(len(admission['admitted']),4)
            from admin.proof import compare
            from admin.inventory import archive_inventory
            from mail_containers import envelope
            intake=json.loads((case/'receipts/a1_intake.json').read_text())
            intake['attachments'].pop()
            rows=[]
            archive_inventory(lambda *args:rows.append(compare(*args)),envelope(raw),intake)
            self.assertTrue(any(r['red'] for r in rows))

    def test_archive_quarantine_blocks_clean_descendants(self):
        from io import BytesIO
        from zipfile import ZipFile
        buf=BytesIO()
        with ZipFile(buf,'w') as z:z.writestr('clean.txt',b'Do not index this text')
        _,rc=self.process(mail('Check archive','Read files.',[('suspect.zip',buf.getvalue(),'application/zip')]),
                          'zip-hold',{'TEST_CLAM_INFECTED':'suspect.zip'})
        by_name={d['name']:d for d in rc['documents']}
        self.assertEqual(by_name['suspect.zip']['status'],'quarantined')
        self.assertEqual(by_name['clean.txt']['status'],'not_read')
        self.assertIn('containing archive',by_name['clean.txt']['reason'])
        self.assertNotIn('run',by_name['clean.txt'])
        self.assertEqual(rc['status'],'partial')

    def test_encrypted_pdf_has_visible_refusal(self):
        from io import BytesIO
        from reportlab.pdfgen.canvas import Canvas
        f=BytesIO()
        c=Canvas(f,encrypt='fixture-only')
        c.drawString(50,100,'Private');c.showPage();c.save()
        result,rc=self.process(mail('Restricted','Check.',[('private.pdf',f.getvalue(),'application/pdf')]),'locked')
        doc=rc['documents'][-1]
        self.assertNotEqual(doc['status'],'ready')
        self.assertTrue(doc['reason'])
        self.assertEqual(rc['status'],'partial')


if __name__ == '__main__':
    unittest.main()
