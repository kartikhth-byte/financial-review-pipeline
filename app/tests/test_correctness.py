"""Offline regression tests. Synthetic inputs only; no API or live demo database."""
import ast
import csv
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
from email.message import EmailMessage
from decimal import Decimal

ROOT = Path(__file__).resolve().parents[1]
P = ROOT/'pipeline'
sys.path.insert(0, str(P))
import lib_read as L
import verification as V
from text_chunking import group_blocks
from reader_validation import valid_claude, valid_paddle
from mail_body import body_text
import storage_contract as SC


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


def invoke(script, *args, run=None, env=None):
    settings = {**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'}
    settings.pop('ANTHROPIC_API_KEY', None)
    if run: settings['PIPELINE_RUN'] = str(run)
    if env: settings.update(env)
    return subprocess.run([sys.executable, str(P/script), *map(str,args)], env=settings, capture_output=True, text=True, timeout=45)


def function(name, file, namespace):
    tree = ast.parse((P/file).read_text())
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    exec(compile(ast.Module(body=[node], type_ignores=[]), file, 'exec'), namespace)
    return namespace[name]


def fixture(run):
    (run/'manifest').mkdir(parents=True, exist_ok=True)
    (run/'manifest/pages.csv').write_text('page,status,rotation_applied,orientation_flag\n1,ok,0,clear\n')
    write(run/'manifest/email_thread.json', [])
    write(run/'manifest/document_context.json', {'source_type':'fixture','entity':None})
    for stage in ('a4_reader1','a5_reader2_sonnet'):
        write(run/f'receipts/{stage}.json', {'status':'ok'})
    r1 = {'parsing_res_list': [
        {'block_id':0, 'block_label':'table', 'block_bbox':[0,0,100,100], 'block_content':'<table><tr><th>Item</th><th>2025</th><th>Extra</th></tr><tr><td>Alpha</td><td>10</td><td>11</td></tr><tr><td>Beta</td><td>20</td><td>21</td></tr><tr><td>Total</td><td>30</td><td>32</td></tr></table>'},
        {'block_id':1, 'block_label':'chart', 'block_bbox':[0,100,100,150], 'block_content':'Unique chart figure 777'},
        {'block_id':2, 'block_label':'text', 'block_bbox':[0,150,100,200], 'block_content':'The balance was $500; x < 5 and y > 3.'}]}
    r2 = {'blocks':[{'id':'b1', 'type':'paragraph', 'text':'The balance was 900.'}, {'id':'b2', 'type':'paragraph', 'text':'IMPORTANT'}],
          'tables':[{'columns':[{'col_id':'c1','header_path':['2025']}], 'rows':[{'row_id':x,'label':label} for x,label in [('a','Alpha'),('u','Unknown'),('t','Total')]],
                     'cells':[{'row_id':x,'col_id':'c1','raw':value} for x,value in [('a','10'),('u',None),('t','30')]]}], 'figures':[]}
    write(run/'raw/reader1_paddle/p001.json', r1); write(run/'raw/reader2_sonnet/p001.json',r2)
    return r1, r2


class ExtractionTests(unittest.TestCase):
    def test_source_symbols_preserved(self):
        text = 'USD $500; x < 5 and y > 3; ref_A* #2 `value`'
        self.assertEqual(L.source_text(text), text)
        self.assertNotEqual(L.norm_cell('$5'), L.norm_cell('5'))

    def test_negative_cells_are_body(self):
        table = L.html_tables('<table><tr><th>Item</th><th>Year</th></tr><tr><td>Loss</td><td>-5</td></tr><tr><td>Total</td><td>(5)</td></tr></table>')[0]
        self.assertEqual(table['rows'][0]['label'], 'Loss')
        self.assertTrue(L.is_num('−5'))

    def test_prose_row_is_not_a_header(self):
        text = 'This paragraph explains why expected losses cannot be reliably quantified.'
        table = L.html_tables(f'<table><tr><td>ELPS</td><td>{text}</td></tr><tr><td>Other</td><td>Text.</td></tr></table>')[0]
        self.assertIn(text, table['rows'][0]['cells'])

    def test_labels_keep_country_prefix(self):
        key = function('key', 'b1_reconcile.py', {'L': L, 're': __import__('re')})
        self.assertNotEqual(key('UK Sales'), key('US Sales'))

    def test_readers_reject_empty_schema(self):
        for d in ({}, {'blocks':[]}, {'blocks':[], 'tables':[], 'figures':[]}): self.assertFalse(valid_claude(d))
        self.assertFalse(valid_paddle({'parsing_res_list':[]}))
        self.assertFalse(valid_claude({'blocks':[{}],'tables':[],'figures':[]}))

    def test_reader_table_and_figure_pointers_omit_inline_text(self):
        table = {'block_id':'b1', 'columns':[{'col_id':'c1'}], 'rows':[{'row_id':'r1'}],
                 'cells':[{'row_id':'r1','col_id':'c1','raw':'12'}]}
        data = {'blocks':[{'id':'b1','type':'table'},{'id':'b2','type':'figure'}],
                'tables':[table], 'figures':[{'block_id':'b2','datapoints':[{'label':'Revenue','raw_value':'12'}]}]}
        self.assertTrue(valid_claude(data))
        data['figures']=[]
        self.assertFalse(valid_claude(data))

    def test_complete_does_not_accept_empty_cached_page(self):
        with tempfile.TemporaryDirectory() as t:
            path = Path(t); write(path/'p001.json', {'blocks':[]}); write(path/'p001.meta.json',{'model':'test','prompt_sha256':'test','stop_reason':'end_turn'})
            namespace={'json':json,'OUT':path,'MODEL':'test','PROMPT_HASH':'test','usable':lambda data,name:valid_claude(data)}
            function('metadata','a5_reader2_claude.py',namespace)
            complete = function('complete','a5_reader2_claude.py',namespace)
            self.assertFalse(complete('p001'))

    def test_reconcile_and_chunk_conserve_reader_extras_and_confidence(self):
        with tempfile.TemporaryDirectory() as t:
            run = Path(t); fixture(run)
            for script,args in [('b1_reconcile.py', ['--run',run,'--out',run/'stageB']), ('c1_label_chunk.py',['--run',run,'--recon',run/'stageB','--out',run/'stageC'])]:
                result=invoke(script,*args); self.assertEqual(result.returncode,0,result.stderr)
            cells=[json.loads(l) for l in (run/'stageB/canonical/cells.jsonl').read_text().splitlines()]
            self.assertIn('Beta',{c['row_label'] for c in cells})
            self.assertTrue(any(c.get('value') == '11' for c in cells))
            self.assertEqual(next(c for c in cells if c['row_label']=='Unknown')['status'],'disagree_unresolved')
            chunks=[json.loads(l) for l in (run/'stageC/chunks.jsonl').read_text().splitlines()]
            text='\n'.join(c['text'] for c in chunks)
            for expected in ('777','IMPORTANT','$500','x < 5 and y > 3'): self.assertIn(expected,text)
            self.assertEqual(next(c for c in chunks if '$500' in c['text'])['verification'],'UNRESOLVED')
            summary=json.loads((run/'stageC/chunk_summary.json').read_text())
            self.assertEqual(summary['units_missing'],0); self.assertEqual(summary['units_duplicated'],0)

    def test_reconciliation_rejects_incomplete_cached_page_despite_ok_receipt(self):
        with tempfile.TemporaryDirectory() as t:
            run=Path(t);fixture(run)
            data=json.loads((run/'raw/reader2_sonnet/p001.json').read_text())
            data['blocks'][0].pop('text')
            write(run/'raw/reader2_sonnet/p001.json',data)
            r=invoke('b1_reconcile.py','--run',run,'--out',run/'stageB')
            self.assertNotEqual(r.returncode,0)
            receipt=json.loads((run/'receipts/b1_reconcile.json').read_text())
            self.assertEqual(receipt['invalid'],{'raw/reader2_sonnet':[1]})
            self.assertFalse((run/'stageB/canonical/cells.jsonl').exists())

    def test_all_months_and_column_units(self):
        labels=function('col_labels','c1_label_chunk.py',{'re':__import__('re')})
        self.assertEqual(labels('30 June 2025')['period'],'30 june 2025')
        unit=function('unit_of','c1_label_chunk.py',{})
        self.assertEqual(unit({'columns':['Percent %']}),'percent')


class ParagraphTests(unittest.TestCase):
    def blocks(self, first='The contract requires the', second='supplier to pay the balance.'):
        a={'page':1,'block_id':1,'label':'text','text':first,'bbox':[0,80,100,100],'status':'agreed'}
        b={'page':2,'block_id':2,'label':'text','text':second,'bbox':[0,0,100,20],'status':'agreed'}
        blocks={1:[a],2:[b]}; layout={p:[{'block_id':x['block_id'],'block_label':x['label']} for x in v] for p,v in blocks.items()}
        return blocks,layout

    def test_continuation_stays_together_with_both_locations(self):
        blocks,layout=self.blocks(); groups=group_blocks(blocks,[1,2],{1:'A',2:'A'},layout)
        self.assertEqual(len(groups),1); self.assertEqual([b['page'] for b in groups[0]],[1,2])

    def test_finished_paragraph_is_not_joined(self):
        blocks,layout=self.blocks(first='This is complete.'); self.assertEqual(len(group_blocks(blocks,[1,2],{1:'A',2:'A'},layout)),2)

    def test_heading_section_gap_table_and_uppercase_prevent_join(self):
        for variant in ('heading','section','table','uppercase'):
            with self.subTest(variant=variant):
                blocks,layout=self.blocks(); sections={1:'A',2:'A'}
                if variant=='heading': blocks[2][0]['label']='paragraph_title'
                if variant=='section': sections[2]='B'
                if variant=='table': layout[1].append({'block_id':3,'block_label':'table'})
                if variant=='uppercase': blocks[2][0]['text']='Supplier contract starts here.'
                self.assertEqual(len(group_blocks(blocks,[1,2],sections,layout)),2)

    def test_furniture_does_not_interrupt_continuation_or_disappear(self):
        blocks,layout=self.blocks(); footer={'page':1,'block_id':9,'label':'footer','text':'Page 1','bbox':[]}
        blocks[1].append(footer);layout[1].append({'block_id':9,'block_label':'footer'})
        groups=group_blocks(blocks,[1,2],{1:'A',2:'A'},layout)
        self.assertEqual([b['page'] for b in groups[0]],[1,2]);self.assertEqual(sum(map(len,groups)),3)

    def test_large_continuation_is_not_cut_at_soft_limit(self):
        blocks,layout=self.blocks(first='word '*400)
        self.assertEqual(len(group_blocks(blocks,[1,2],{1:'A',2:'A'},layout)),1)

    def test_c1_emits_one_continuation_with_page_tagged_locations(self):
        with tempfile.TemporaryDirectory() as t:
            run=Path(t);fixture(run)
            (run/'manifest/pages.csv').write_text('page,status,rotation_applied,orientation_flag\n1,ok,0,clear\n2,ok,0,clear\n')
            for page,text in [(1,'The contract requires the'),(2,'supplier to pay the balance.')]:
                write(run/f'raw/reader1_paddle/p{page:03d}.json',{'parsing_res_list':[{'block_id':0,'block_label':'text','block_bbox':[0,0,100,100],'block_content':text}]})
                write(run/f'raw/reader2_sonnet/p{page:03d}.json',{'blocks':[{'id':'b','type':'paragraph','text':text}],'tables':[],'figures':[]})
            for script,args in [('b1_reconcile.py',['--run',run,'--out',run/'stageB']),('c1_label_chunk.py',['--run',run,'--recon',run/'stageB','--out',run/'stageC'])]:
                r=invoke(script,*args);self.assertEqual(r.returncode,0,r.stderr)
            chunks=[json.loads(l) for l in (run/'stageC/chunks.jsonl').read_text().splitlines()]
            self.assertEqual(len(chunks),1);self.assertEqual(chunks[0]['pages'],[1,2])
            self.assertEqual([loc['page'] for loc in chunks[0]['locations']],[1,2])
            self.assertEqual(chunks[0]['source_units'],['p001_b0','p002_b0'])



class FakeCursor:
    def __init__(self, rows): self.rows=rows
    def fetchone(self): return self.rows[0] if self.rows else None
    def fetchall(self): return self.rows
    def __iter__(self): return iter(self.rows)


class FakeDB:
    def __init__(self): self.cells={}; self.chunks={}; self.messages={}; self.pages=set()
    def execute(self, sql, args=()):
        sid=args[0] if args else ''
        if 'FROM cells WHERE cell_id=' in sql: row=self.cells.get(sid)
        elif 'FROM chunks WHERE chunk_id=' in sql: row=self.chunks.get(sid)
        elif 'FROM messages WHERE msg_key=' in sql: row=(self.messages[sid],) if sid in self.messages else None
        elif sql == 'SELECT count(*), min(page), max(page) FROM pages': row=(len(self.pages), min(self.pages, default=None), max(self.pages, default=None))
        else: raise AssertionError(sql)
        return FakeCursor([row] if row else [])


def numval(v):
    try:
        s=str(v).replace(',','').replace('£','').replace('%','').replace('−','-')
        if s.startswith('(') and s.endswith(')'): s='-'+s[1:-1]
        return Decimal(s)
    except Exception: return None


class VerificationTests(unittest.TestCase):
    def setUp(self): self.db=FakeDB();self.db.cells['c1']=('12','GBP million','two_readers')
    def answer(self, value='12', unit='GBP million', sid='c1', kind='reported', statement=None):
        statement=statement or f'The balance is {value} {unit}.'
        return {'answer':statement,'claims':[{'statement':statement,'value':value,'unit':unit,'kind':kind,'sources':[sid]}], 'abstained':False}
    def check(self,a,calcs=None): return V.verify(a,self.db,calcs or {},numval)[0]
    def test_valid_cell_passes(self): self.assertTrue(self.check(self.answer()))
    def test_unresolved_suffix_fails(self):
        self.db.cells['c1']=('12','GBP million','UNRESOLVED+arithmetic');self.assertFalse(self.check(self.answer()))
    def test_row_chunk_cannot_hide_unresolved_cell(self):
        self.db.cells['c1']=('12','GBP million','UNRESOLVED')
        self.db.chunks['row']=('Balance 12',['c1'],{'kind':'table_row'})
        self.assertFalse(self.check(self.answer(sid='row')))
    def test_disagreed_text_fails(self):
        self.db.chunks['text']=('Balance 12',[],{'verification':'UNRESOLVED'})
        self.assertFalse(self.check(self.answer(sid='text')))
    def test_substring_number_rejected(self):
        self.db.messages['M1']='The year is 2012.'
        self.assertFalse(self.check(self.answer(sid='M1')))
    def test_scale_and_currency_mismatch_rejected(self):
        for unit in ('GBP billion','GBP thousand','USD million','percent'):
            self.assertFalse(self.check(self.answer(unit=unit)),unit)
    def test_qualitative_numeric_bypass_rejected(self):
        self.assertFalse(self.check(self.answer(kind='qualitative',value=None,statement='Balance 999.')))
    def test_unchecked_answer_prose_rejected(self):
        a=self.answer();a['answer']='The balance is 999 GBP million.';self.assertFalse(self.check(a))
    def test_additional_number_in_statement_rejected(self):
        self.assertFalse(self.check(self.answer(statement='Balance 12, loss 999.')))
    def test_unverified_calculator_rejected(self):
        self.assertFalse(self.check(self.answer(sid='calc1',kind='calculated'),{'calc1':{'result':'12','inputs':{'x':{'literal':'12'}}}}))
    def test_empty_abstention_is_not_verified(self): self.assertFalse(self.check({'answer':'Unknown','claims':[],'abstained':True}))
    def test_single_reader_note_survives_suffix(self):
        self.db.cells['c1']=('12','GBP million','single_reader+arithmetic')
        ok,results=V.verify(self.answer(),self.db,{},numval);self.assertTrue(ok);self.assertTrue(results[0]['notes'])
    def test_supported_decrease_words(self):
        self.db.messages['M1']='Income decreased by 0.9%.'
        self.assertTrue(self.check(self.answer(value='-0.9',unit='percent',sid='M1')))

    def test_text_unit_scale_and_missing_declaration_fail(self):
        self.db.messages['M1']='The balance was £12 million.'
        self.assertFalse(self.check(self.answer(sid='M1',unit='GBP billion')))
        a=self.answer();a['claims'][0]['unit']=None
        self.assertFalse(self.check(a))



class IntakeTests(unittest.TestCase):
    def mail(self, body='Hello'):
        m=EmailMessage();m['From']='a@example.invalid';m['To']='b@example.invalid';m['Date']='Mon, 14 Dec 2026 12:00:00 +0530';m['Message-ID']='<test@example.invalid>';m['Subject']='Test';m.set_content(body)
        m.add_attachment(b'fake PDF',maintype='application',subtype='pdf',filename='test.pdf');return m
    def run_intake(self,m):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);run=Path(tmp.name);(run/'input').mkdir();(run/'input/test.eml').write_bytes(m if isinstance(m,bytes) else m.as_bytes())
        result=invoke('a1_intake.py',run=run);return run,result,json.loads((run/'receipts/a1_intake.json').read_text())
    def test_html_only_and_stub_alternative(self):
        for plain in ('View in browser','Read HTML version'):
            m=self.mail(plain);m.get_payload()[0].add_alternative('<p>Deadline: 17 December.</p>',subtype='html')
            run,r,rc=self.run_intake(m);self.assertEqual(r.returncode,0,r.stderr);self.assertIn('Deadline',json.loads((run/'manifest/email_thread.json').read_text())[0]['body'])
    def test_nested_email_fails_explicitly(self):
        m=self.mail();n=EmailMessage();n.set_content('Nested');m.add_attachment(n,filename='nested.eml')
        # Round 2 (audit L5): a nested email is parsed as its own message, linked to its MIME part, never staged as empty bytes
        run,r,rc=self.run_intake(m);self.assertEqual(r.returncode,0,r.stderr)
        thread=json.loads((run/'manifest/email_thread.json').read_text())
        nested=[t for t in thread if t['source']=='nested_email'];self.assertEqual(len(nested),1);self.assertEqual(nested[0]['body'],'Nested')
        parts=json.loads((run/'manifest/mime_parts.json').read_text())
        self.assertTrue(any(p['role']=='nested_email' and p['outcome']=='parsed_as_nested_email' for p in parts))
        self.assertFalse(any(a.get('bytes')==0 for a in rc['attachments']))
    def test_invalid_date_has_failed_receipt(self):
        raw=self.mail().as_bytes().replace(b'Date: Mon, 14 Dec 2026 12:00:00 +0530',b'Date: invalid')
        # Round 2 (audit H3/H4): an unreadable date never stops the run; it is kept raw, flagged, and never invented
        run,r,rc=self.run_intake(raw);self.assertEqual(r.returncode,0,r.stderr);self.assertEqual(rc['status'],'ok')
        top=json.loads((run/'manifest/email_thread.json').read_text())[0]
        self.assertEqual((top['sent'],top['sent_raw'],top['sent_status']),(None,'invalid','unparsed'))
        self.assertTrue(any(p['kind']=='date' for p in rc['problems']))
    def test_unparsed_quote_not_attributed_to_top_sender(self):
        # Round 2 (audit H2/L2): Gmail-style quotes are split; the quote is never attributed to the top sender
        run,r,rc=self.run_intake(self.mail('Hello\nOn Sunday, old@example.invalid wrote:\n> Old request'))
        self.assertEqual(r.returncode,0,r.stderr)
        thread=sorted(json.loads((run/'manifest/email_thread.json').read_text()),key=lambda m:m['position_in_file'])
        self.assertEqual(len(thread),2);self.assertNotIn('Old request',thread[0]['body'])
        self.assertEqual(thread[1]['body'],'Old request');self.assertIn('old@example.invalid',thread[1]['from'])
        self.assertEqual(thread[1]['sent_status'],'unparsed')
    def test_equal_dates_keep_top_message_latest(self):
        m=self.mail('Current\n-----Original Message-----\nFrom: old@example.invalid\nSent: 14 December 2026 12:00 IST\nSubject: Old\n\nPrior')
        run,r,rc=self.run_intake(m);self.assertEqual(r.returncode,0,r.stderr)
        thread=json.loads((run/'manifest/email_thread.json').read_text());self.assertEqual(thread[-1]['body'],'Current');self.assertTrue(thread[-1]['is_latest'])


class BoundaryTests(unittest.TestCase):
    def test_tool_payload_is_valid_and_traceable(self):
        payload=function('tool_payload','ask.py',{'json':json})
        out=payload({'text':'x'*21000});self.assertTrue(out['truncated']);self.assertLess(len(json.dumps(out)),20000)
    def test_blank_ink_page_has_receipt(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as t:
            run=Path(t);fixture(run);(run/'pages').mkdir();Image.new('RGB',(100,100),'white').save(run/'pages/p001.png')
            write(run/'raw/reader1_paddle/p001.json',{'parsing_res_list':[]})
            r=invoke('b3_ink_coverage.py','--run',run,'--pages',run/'pages','--out',run/'ink');self.assertEqual(r.returncode,0,r.stderr)
            self.assertEqual(json.loads((run/'receipts/b3_ink_coverage.json').read_text())['status'],'ok')
    def test_incomplete_answers_cannot_report_complete(self):
        with tempfile.TemporaryDirectory() as t:
            run=Path(t);write(run/'answers/Q1.json',{'question':'Only one','status':'VERIFIED'});(run/'receipts').mkdir()
            r=invoke('c3_receipt.py',run);self.assertNotEqual(r.returncode,0);self.assertTrue(json.loads((run/'receipts/c3_answers.json').read_text())['missing'])
    def test_held_answers_not_every_stage_passed(self):
        with tempfile.TemporaryDirectory() as t:
            run=Path(t);write(run/'receipts/c2_verify.json',{'status':'ok'});write(run/'receipts/c3_answers.json',{'status':'held'})
            r=invoke('evidence.py','--run',run);self.assertEqual(r.returncode,0,r.stderr);self.assertNotIn('every stage passed',(run/'EVIDENCE.md').read_text())
    def test_page_image_mismatch_is_rejected(self):
        from PIL import Image
        from source_images import page_image
        with tempfile.TemporaryDirectory() as t:
            run=Path(t);(run/'pages').mkdir();im=Image.new('RGB',(20,20),'white');im.save(run/'pages/p001.png')
            with self.assertRaisesRegex(ValueError,'pixel hash'):page_image(run,{1:{'upright_pixel_sha256':'wrong'}},None,1)
            digest=hashlib.sha256(b'20x20:'+im.tobytes()).hexdigest();self.assertEqual(page_image(run,{1:{'upright_pixel_sha256':digest}},None,1)[0].size,(20,20))
    def test_schema_checks_detect_missing_and_modified_records(self):
        expected={'pages':(['page','section'],[(1,'A')])}
        for rows in ([],[(1,'B')],[(1,'A'),(2,'B')]):
            conn=types.SimpleNamespace(execute=lambda sql,rows=rows:FakeCursor(rows))
            self.assertFalse(SC.valid(SC.verify_records(conn,expected)))
        conn=types.SimpleNamespace(execute=lambda sql:FakeCursor([(1,'A')]))
        self.assertTrue(SC.valid(SC.verify_records(conn,expected)))


    def test_cached_halves_are_not_full_page_completion(self):
        do_page=function('do_page','a5_reader2_claude.py',{'D':{'pages':Path('/unused')},'sha256_file':lambda p:'expected',
            'complete':lambda name:name.endswith(('_top','_bottom')),'recover':lambda name:None})
        self.assertEqual(do_page({'page':'1','upright_sha256':'expected'}),('p001','split_requires_review'))

    def test_independent_ocr_failure_is_not_classified_as_graphic(self):
        from PIL import Image, ImageDraw
        with tempfile.TemporaryDirectory() as t:
            run=Path(t);fixture(run);(run/'pages').mkdir();(run/'bin').mkdir()
            image=Image.new('RGB',(400,400),'white');draw=ImageDraw.Draw(image)
            for y in range(30,200,12):
                for x in range(30,220,12):draw.rectangle((x,y,x+5,y+7),fill='black')
            image.save(run/'pages/p001.png');write(run/'raw/reader1_paddle/p001.json',{'parsing_res_list':[]})
            executable=run/'bin/tesseract';executable.write_text('#!/bin/sh\necho synthetic_ocr_failure >&2\nexit 7\n');executable.chmod(0o700)
            r=invoke('b3_ink_coverage.py','--run',run,'--pages',run/'pages','--out',run/'ink',env={'PATH':str(run/'bin')+os.pathsep+os.environ['PATH']})
            self.assertNotEqual(r.returncode,0);rc=json.loads((run/'receipts/b3_ink_coverage.json').read_text())
            self.assertEqual(rc['status'],'failed');self.assertEqual(rc['returncode'],7)

if __name__=='__main__': unittest.main()
