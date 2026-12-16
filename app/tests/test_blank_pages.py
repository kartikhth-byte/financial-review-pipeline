"""Genuine blank pages need independent pixel proof; empty model failures do not."""
import csv
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
import uuid
from test_correctness import P,write,invoke
from reader_validation import valid_paddle,valid_claude,paddle_page,claude_page,blank_page_proof
import test_postgres_correctness as pgtests

EMPTY_PADDLE={'parsing_res_list':[]}
EMPTY_CLAUDE={'blocks':[],'tables':[],'figures':[],'printed_page_number':None}


def pdf_pages(texts):
    objects=[b'<< /Type /Catalog /Pages 2 0 R >>',
             ('<< /Type /Pages /Kids ['+' '.join(f'{4+2*i} 0 R' for i in range(len(texts)))+f'] /Count {len(texts)} >>').encode(),
             b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>']
    for i,text in enumerate(texts):
        content=f'BT /F1 18 Tf 20 100 Td ({text}) Tj ET'.encode() if text else b''
        objects.extend([f'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 180 140] /Resources << /Font << /F1 3 0 R >> >> /Contents {5+2*i} 0 R >>'.encode(),
                        f'<< /Length {len(content)} >>\nstream\n'.encode()+content+b'\nendstream'])
    data=b'%PDF-1.4\n';offsets=[]
    for n,obj in enumerate(objects,1):
        offsets.append(len(data));data+=f'{n} 0 obj\n'.encode()+obj+b'\nendobj\n'
    xref=len(data);size=len(objects)+1
    data+=f'xref\n0 {size}\n0000000000 65535 f \n'.encode()+b''.join(f'{off:010d} 00000 n \n'.encode() for off in offsets)
    return data+f'trailer\n<< /Size {size} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n'.encode()


def blank_run(run,texts=('',)):
    for d in ('input','admitted','manifest','receipts','raw','logs'):(run/d).mkdir(parents=True,exist_ok=True)
    source=pdf_pages(texts);sha=hashlib.sha256(source).hexdigest()
    (run/'input/source.pdf').write_bytes(source);(run/'admitted/source.pdf').write_bytes(source)
    write(run/'receipts/a1_intake.json',{'status':'ok','input':{'kind':'pdf_upload','file':'source.pdf','sha256':sha}})
    write(run/'receipts/a2_admission.json',{'status':'ok','admitted':[{'file':'source.pdf','sha256':sha}],'scanner':'synthetic admission fixture'})
    write(run/'manifest/email_thread.json',[]);write(run/'manifest/document_context.json',{'source_type':'pdf_upload','entity':None})
    result=invoke('a3_render.py',run=run)
    if result.returncode:raise AssertionError(result.stdout+result.stderr)
    for page,text in enumerate(texts,1):
        paddle=EMPTY_PADDLE if not text else {'parsing_res_list':[{'block_id':0,'block_label':'text','block_bbox':[0,0,750,584],'block_content':text}]}
        claude=EMPTY_CLAUDE if not text else {'blocks':[{'id':'b1','type':'paragraph','text':text}],'tables':[],'figures':[],'printed_page_number':str(page)}
        write(run/f'raw/reader1_paddle/p{page:03d}.json',paddle);write(run/f'raw/reader2_sonnet/p{page:03d}.json',claude)
        write(run/f'raw/reader2_sonnet/p{page:03d}.meta.json',{'model':'claude-sonnet-5-5','prompt_sha256':hashlib.sha256((P/'reader2_prompt.txt').read_bytes()).hexdigest(),'stop_reason':'end_turn'})
    return run


def reader_stages(test,run):
    settings={'READER2_BUDGET_USD':'0','READER2_OUT':'reader2_sonnet','READER2_STAGE':'a5_reader2_sonnet','READER2_MODEL':'claude-sonnet-5-5','READER2_PAGES':''}
    for script,args in [('a4_run_paddle.py',['--cached-only']),('a5_reader2_claude.py',[])]:
        result=invoke(script,*args,run=run,env=settings)
        test.assertEqual(result.returncode,0,result.stdout+result.stderr)
    for script,args in [('b1_reconcile.py',['--run',run,'--out',run/'stageB']),
                        ('b2_arithmetic.py',['--out',run/'stageB']),
                        ('b3_ink_coverage.py',['--run',run,'--pages',run/'pages','--out',run/'stageB/ink']),
                        ('c1_label_chunk.py',['--run',run,'--recon',run/'stageB','--out',run/'stageC'])]:
        result=invoke(script,*args,run=run)
        test.assertEqual(result.returncode,0,result.stdout+result.stderr)


class BlankPageTests(unittest.TestCase):
    def setUp(self):self.tmp=tempfile.TemporaryDirectory();self.run=blank_run(Path(self.tmp.name))
    def tearDown(self):self.tmp.cleanup()

    def test_empty_outputs_require_pixel_bound_proof(self):
        self.assertFalse(valid_paddle(EMPTY_PADDLE));self.assertFalse(valid_claude(EMPTY_CLAUDE))
        self.assertTrue(paddle_page(EMPTY_PADDLE,self.run,1));self.assertTrue(claude_page(EMPTY_CLAUDE,self.run,1))
        proof=blank_page_proof(self.run,1);self.assertEqual(proof['method'],'all_rgb_pixels_exactly_white')
        self.assertFalse(paddle_page({},self.run,1));self.assertFalse(claude_page({'blocks':[]},self.run,1))
        self.assertFalse(paddle_page(EMPTY_PADDLE,self.run,2))

    def test_blank_page_cannot_publish_an_invented_printed_label(self):
        for label in ('999',999,' ',False):
            with self.subTest(label=label):self.assertFalse(claude_page({**EMPTY_CLAUDE,'printed_page_number':label},self.run,1))

    def test_blank_cached_readers_complete_all_local_extraction_stages_at_zero(self):
        before={p:p.read_bytes() for p in (self.run/'raw').rglob('*.json')}
        reader_stages(self,self.run)
        self.assertTrue(all(p.read_bytes()==data for p,data in before.items()))
        receipt=json.loads((self.run/'receipts/a4_reader1.json').read_text());self.assertEqual(len(receipt['blank_page_proofs']),1)
        receipt=json.loads((self.run/'receipts/a5_reader2_sonnet.json').read_text());self.assertEqual(receipt['spent_this_run_usd'],0)
        self.assertEqual((self.run/'stageC/chunks.jsonl').read_text(),'')

    def test_fresh_empty_reader_results_use_pixel_proof_with_fake_sdks(self):
        # Exercise the actual fresh-result branches without importing either
        # real SDK client. The positive budget is virtual fixture accounting.
        for path in (self.run/'raw').rglob('*.json'):path.unlink()
        fake=Path(self.tmp.name)/'fake_sdks';fake.mkdir()
        (fake/'paddleocr.py').write_text('''import json
from pathlib import Path
class Result:
    def save_to_json(self,save_path): (Path(save_path)/'native.json').write_text(json.dumps({'parsing_res_list':[]}))
    def save_to_markdown(self,save_path): pass
class PaddleOCRVL:
    def __init__(self,**kwargs): pass
    def predict(self,path): return [Result()]
''')
        (fake/'anthropic.py').write_text('''import json,types,os
from pathlib import Path
class Usage:
    input_tokens=100
    output_tokens=20
    def model_dump(self): return {'input_tokens':self.input_tokens,'output_tokens':self.output_tokens}
class Response:
    model='claude-sonnet-5-5'
    stop_reason='end_turn'
    usage=Usage()
    content=[types.SimpleNamespace(type='text',text=json.dumps({'blocks':[],'tables':[],'figures':[],'printed_page_number':None}))]
    def model_dump_json(self): return json.dumps({'synthetic':True})
class Anthropic:
    def __init__(self,**kwargs): self.messages=self
    def count_tokens(self,**kwargs): return types.SimpleNamespace(input_tokens=100)
    def create(self,**kwargs):
        Path(os.environ['FAKE_CLAUDE_USED']).write_text('synthetic only')
        return Response()
''')
        marker=Path(self.tmp.name)/'fake_used'
        env={'PYTHONPATH':str(fake),'ANTHROPIC_API_KEY':'synthetic-not-a-key','READER2_BUDGET_USD':'1',
             'READER2_OUT':'reader2_sonnet','READER2_STAGE':'a5_reader2_sonnet','READER2_MODEL':'claude-sonnet-5-5',
             'READER2_PAGES':'','FAKE_CLAUDE_USED':str(marker)}
        for script in ('a4_run_paddle.py','a5_reader2_claude.py'):
            result=invoke(script,run=self.run,env=env);self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertEqual(marker.read_text(),'synthetic only')
        self.assertEqual(json.loads((self.run/'raw/reader1_paddle/p001.json').read_text()),EMPTY_PADDLE)
        self.assertEqual(json.loads((self.run/'raw/reader2_sonnet/p001.json').read_text()),EMPTY_CLAUDE)
        # Resume via real command paths at zero; fake modules are no longer needed.
        reader_stages(self,self.run)

    def test_nonwhite_pixel_rejected_even_with_updated_manifest_hash(self):
        from PIL import Image
        path=self.run/'pages/p001.png'
        with Image.open(path) as opened:image=opened.convert('RGB')
        image.putpixel((0,0),(254,255,255));image.save(path)
        with (self.run/'manifest/pages.csv').open() as stream:reader=csv.DictReader(stream);fields=reader.fieldnames;rows=list(reader)
        rows[0]['upright_sha256']=hashlib.sha256(path.read_bytes()).hexdigest()
        rows[0]['upright_pixel_sha256']=hashlib.sha256(f'{image.width}x{image.height}:'.encode()+image.tobytes()).hexdigest()
        with (self.run/'manifest/pages.csv').open('w') as stream:writer=csv.DictWriter(stream,fieldnames=fields);writer.writeheader();writer.writerows(rows)
        self.assertFalse(paddle_page(EMPTY_PADDLE,self.run,1));self.assertFalse(claude_page(EMPTY_CLAUDE,self.run,1))

    def test_changed_source_or_render_hash_cannot_prove_blank(self):
        source=self.run/'admitted/source.pdf';original=source.read_bytes();source.write_bytes(original+b'changed')
        self.assertIsNone(blank_page_proof(self.run,1));source.write_bytes(original)
        path=self.run/'pages/p001.png';path.write_bytes(path.read_bytes()+b'changed')
        self.assertIsNone(blank_page_proof(self.run,1))

    def test_nonblank_missing_transcription_still_stops_cached_readers(self):
        other=blank_run(Path(self.tmp.name)/'nonblank',('Text must not disappear',))
        self.assertFalse(paddle_page(EMPTY_PADDLE,other,1));self.assertFalse(claude_page(EMPTY_CLAUDE,other,1))
        write(other/'raw/reader1_paddle/p001.json',EMPTY_PADDLE)
        result=invoke('a4_run_paddle.py','--cached-only',run=other)
        self.assertNotEqual(result.returncode,0)


class BlankStorageTests(unittest.TestCase):
    setUpClass=classmethod(pgtests.PostgresTests.setUpClass.__func__)
    tearDownClass=classmethod(pgtests.PostgresTests.tearDownClass.__func__)
    def test_mixed_text_and_blank_pages_remain_in_database(self):
        run=blank_run(self.root/uuid.uuid4().hex,('Revenue was 100.', ''))
        reader_stages(self,run)
        for script in ('c2_store.py','c2_verify.py'):
            result=invoke(script,'--run',run,'--chunks',run/'stageC',env={'PIPELINE_DSN':self.dsn,'EMBED_BACKEND':'hash'})
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertEqual(self.conn.execute('SELECT page FROM pages ORDER BY page').fetchall(),[(1,),(2,)])
        self.assertEqual(self.conn.execute('SELECT count(*) FROM chunks WHERE page=2').fetchone()[0],0)
        self.assertEqual(json.loads((run/'receipts/c2_verify.json').read_text())['status'],'ok')
