"""Direct PDFs: real isolated PostgreSQL storage and authenticated upload endpoints."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch
import test_document_isolation as isolation
from test_correctness import invoke, write, P, function
import documents
from test_uploads import create_job, pdf_bytes, rendered
import upload_jobs as J


class UploadStorageTests(unittest.TestCase):
    setUpClass=classmethod(isolation.DocumentIsolationTests.setUpClass.__func__)
    tearDownClass=classmethod(isolation.DocumentIsolationTests.tearDownClass.__func__)
    setUp=isolation.DocumentIsolationTests.setUp
    stage=isolation.DocumentIsolationTests.stage
    image=isolation.DocumentIsolationTests.image
    select=isolation.DocumentIsolationTests.select
    server=isolation.DocumentIsolationTests.server

    def pending(self):
        run=self.root/('pdf-'+self.run.name);shutil.copytree(self.run,run)
        payload=pdf_bytes();checksum=hashlib.sha256(payload).hexdigest()
        (run/'admitted/test.pdf').write_bytes(payload)
        (run/'input/test.eml').unlink();(run/'input/test.pdf').write_bytes(payload)
        write(run/'receipts/a1_intake.json',{'input':{'kind':'pdf_upload','file':'test.pdf','sha256':checksum}})
        write(run/'receipts/a2_admission.json',{'admitted':[{'file':'test.pdf','sha256':checksum}]})
        write(run/'manifest/email_thread.json',[])
        write(run/'manifest/document_context.json',{'source_type':'pdf_upload','entity':None})
        self.stage('c1_label_chunk.py','--run',run,'--recon',run/'stageB','--out',run/'stageC')
        self.stage('c2_store.py','--run',run,'--chunks',run/'stageC','--case-id','case-a',
                   '--document-id','direct-pdf','--document-name','Direct.pdf','--defer-ready')
        return run,documents.resolve(self.conn,'case-a','direct-pdf',include_pending=True)

    def test_pdf_only_has_no_fabricated_email_or_entity_and_is_hidden_until_verified(self):
        import fingerprint
        before=fingerprint.compute(self.conn)
        run,doc=self.pending()
        with self.assertRaises(documents.SelectionRequired):documents.resolve(self.conn,'case-a','direct-pdf')
        self.stage('c2_verify.py','--run',run,'--chunks',run/'stageC','--pending-case','case-a','--pending-document','direct-pdf')
        verify=json.loads((run/'receipts/c2_verify.json').read_text())
        self.assertEqual(verify['status'],'ok');self.assertEqual((verify['embed_model'],verify['embed_dim']),('hash',384))
        # audit H14: a registered document's sections come from its own printed titles/headers, never a fixed list
        printed={' '.join(str(b.get('block_content','')).split())[:160] for f in (run/'raw/reader1_paddle').glob('p*.json')
                 for b in json.loads(f.read_text())['parsing_res_list'] if b['block_label'] in ('doc_title','header')}
        sections={json.loads(line)['section'] for line in (run/'stageC/chunks.jsonl').read_text().splitlines() if line.strip()}
        self.assertNotIn('Front matter',sections)
        self.assertTrue(sections<=printed|{'section not identified',None},sections-printed)
        self.assertEqual(before,fingerprint.compute(self.conn))
        with self.conn.transaction():documents.ready(self.conn,doc)
        self.assertEqual(documents.resolve(self.conn,'case-a','direct-pdf')['document_id'],'direct-pdf')
        self.assertEqual(self.conn.execute('SELECT kind FROM sources').fetchall(),[('attachment',)])
        self.assertEqual(self.conn.execute('SELECT count(*) FROM messages').fetchone()[0],0)
        self.assertEqual(self.conn.execute('SELECT count(*) FROM chunks WHERE entity IS NOT NULL').fetchone()[0],0)
        self.assertEqual(self.conn.execute('SELECT count(*) FROM chunks WHERE embedding IS NULL OR tsv IS NULL').fetchone()[0],0)
        self.select(self.doc_a);self.assertEqual(before,fingerprint.compute(self.conn))

    def test_failed_pending_check_never_makes_document_visible(self):
        run,doc=self.pending();documents.bind(self.conn,doc)
        self.conn.execute("UPDATE chunks SET text='corrupt fixture'")
        self.stage('c2_verify.py','--run',run,'--chunks',run/'stageC','--pending-case','case-a','--pending-document','direct-pdf',success=False)
        with self.assertRaises(documents.SelectionRequired):documents.resolve(self.conn,'case-a','direct-pdf')
        self.assertEqual(len(documents.catalog(self.conn)),1)

    def test_cached_readers_drive_all_real_stages_and_publish_only_verified_pdf(self):
        import upload_worker as worker
        jobs,job,run=rendered(self.root/('full-'+self.run.name))
        item=job['files'][0]
        paths=['manifest/pages.csv','receipts/a3_render.json','pages/p001.png']
        write(run/'receipts/upload_render_binding.json',{'source_sha256':item['sha256'],'files':{p:J.digest(run/p) for p in paths}})
        # Synthetic reader responses for the synthetic PDF; no cloud service involved.
        write(run/'raw/reader1_paddle/p001.json',{'parsing_res_list':[{'block_id':0,'block_label':'text','block_bbox':[0,0,917,750],'block_content':'REVENUE 100'}]})
        write(run/'raw/reader2_sonnet/p001.json',{'blocks':[{'id':'b1','type':'paragraph','text':'REVENUE 100'}],'tables':[],'figures':[],'printed_page_number':'1'})
        write(run/'raw/reader2_sonnet/p001.meta.json',{'model':'claude-sonnet-5-5','prompt_sha256':J.digest(P/'reader2_prompt.txt'),'stop_reason':'end_turn'})
        old={p:J.digest(p) for p in (run/'raw').rglob('*.json')}
        with patch.dict(os.environ,EMBED_BACKEND='hash',PIPELINE_DSN=self.dsn):
            worker.pipeline(run,job,item,worker.Runner(jobs.root,0))
        doc=documents.resolve(self.conn,job['case_id'],item['document_id'])
        self.assertEqual(doc['run_path'],str(run));self.assertEqual(old,{p:J.digest(p) for p in old})
        receipt=json.loads((run/'receipts/c2_verify.json').read_text());self.assertEqual(receipt['status'],'ok')
        self.assertEqual(json.loads((run/'receipts/a5_reader2_sonnet.json').read_text())['spent_this_run_usd'],0)
        self.assertTrue(worker.existing(job,item))

    def test_http_rejects_budget_settings_and_exposes_only_admitted_bound_preview(self):
        jobs=J.Jobs(self.root/'uploads');job=create_job(jobs)
        # Ready here means only this synthetic job's status; no real pipeline result is fabricated.
        job['files'][0]['pages']=1;jobs.save(job)
        run=jobs.folder(job['id'])/'documents/000'
        preview=run/'raw/local_text/p001.json'
        write(preview,{'source_sha256':job['files'][0]['sha256'],'native_text':'preview','ocr_text':'preview','verification':'UNRECONCILED_PREVIEW'})
        write(run/'receipts/local_extraction.json',{'status':'ok','artifact_sha256':{'p001.json':J.digest(preview)}})
        write(run/'receipts/a2_admission.json',{'status':'held'})
        with self.server() as request:
            self.assertEqual(request('/api/uploads',body={'case_id':'case-a','files':[{'name':'a.pdf','size':10}],'budget':9})[0],400)
            code,result=request('/api/uploads',body={'case_id':'case-a','files':[{'name':'a.pdf','size':10}]})
            self.assertEqual(code,201);self.assertEqual(result['api_budget_usd'],0)
            self.assertEqual(request('/api/uploads/'+result['id']+'/start',body={'reader_budget':10})[0],400)
            self.assertEqual(request('/api/uploads/'+result['id']+'/start',body={})[0],409)
            self.assertEqual(request('/api/uploads?case_id=elsewhere')[1]['jobs'],[])
            path='/api/uploads/'+job['id']+'/files/0/preview'
            self.assertEqual(request(path)[0],409)
            write(run/'receipts/a2_admission.json',{'status':'ok'})
            code,result=request(path);self.assertEqual(code,200);self.assertEqual(result['native_text'],'preview')
            self.assertEqual(request(path+'?page=2')[0],409)
            preview.write_text('{}');self.assertEqual(request(path)[0],409)
