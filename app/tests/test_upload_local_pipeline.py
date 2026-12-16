"""Direct-upload acceptance checks. All documents and databases are temporary."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from test_correctness import P, write
import test_process_email as email_cases
from test_uploads import rendered
import upload_jobs as jobs
import upload_worker as worker


class UploadStorage(unittest.TestCase):
    setUpClass = classmethod(email_cases.ProcessEmail.setUpClass.__func__)
    tearDownClass = classmethod(email_cases.ProcessEmail.tearDownClass.__func__)

    def test_new_text_and_image_pdf_stored_separately_without_remote_readers(self):
        from PIL import Image, ImageDraw, ImageFont
        import psycopg
        from psycopg import sql
        import documents
        text = email_cases.text_pdf([[(60,80,'Balance sheet and notes for the year ended 2032',15),
                                      (60,130,'Cash on hand at the end of this year',11),(360,130,'12,345',11)]])
        image = Image.new('RGB',(2480,3508),'white')
        draw = ImageDraw.Draw(image)
        for i in range(4):
            draw.text((200,300+140*i),f'Pension expense was 98,765 line {i}',fill='black',
                      font=ImageFont.load_default(size=72))
        contents = io.BytesIO()
        image.save(contents, format='PDF', resolution=300)
        files = [('Statement.pdf',text),('Pensions.pdf',contents.getvalue())]
        queue = jobs.Jobs(self.root/'uploads')
        job = queue.create('case-upload',[dict(name=n,size=len(b)) for n,b in files],'Direct uploads')
        for i,(_,body) in enumerate(files):
            queue.receive(job['id'],i,io.BytesIO(body),len(body))
        queue.submit(job['id'])
        caps=('SLICE_BUDGET_USD','RUN_BUDGET_USD','OCR_BUDGET_USD','ANSWER_BUDGET_USD',
              'READER2_BUDGET_USD','READER_BUDGET_USD','BATCH_READER_BUDGET_USD')
        ledger=self.root/'never_written.jsonl'
        with patch.dict(os.environ,self.env,clear=True), patch.object(jobs.subprocess,'Popen',wraps=subprocess.Popen) as launch:
            os.environ.update({key:'0' for key in caps}, SLICE_LEDGER=str(ledger))
            child=queue.launch(job['id'])
            env=launch.call_args.kwargs['env']
            self.assertEqual({key:env[key] for key in caps},{key:'0' for key in caps})
            self.assertNotIn('SLICE_LEDGER',env)
            self.assertEqual(child.wait(timeout=120),0)
        self.assertFalse(ledger.exists())
        self.assertFalse((queue.root/'reader_budget.jsonl').exists())
        result=queue.get(job['id'])
        self.assertEqual(result['status'],'ready',result)
        self.assertEqual(result['api_budget_usd'],0)
        with psycopg.connect(self.env['PIPELINE_DSN'],autocommit=True) as conn:
            for i, expected in enumerate(('12,345','98,765')):
                item=result['files'][i]
                self.assertEqual(item['status'],'ready')
                doc=documents.resolve(conn,'case-upload',item['document_id'])
                run=Path(doc['run_path'])
                self.assertFalse((run/'raw/reader1_paddle').exists())
                self.assertFalse((run/'raw/paid_ocr').exists())
                receipt=json.loads((run/'receipts/t1_text_layer.json').read_text())
                self.assertEqual(receipt['paid_ocr_pages'],[])
                self.assertEqual(receipt['local_ocr_pages'],[1] if i else [])
                self.assertEqual(json.loads((run/'receipts/c2_verify.json').read_text())['status'],'ok')
                chunks=conn.execute(sql.SQL('SELECT text FROM {}.chunks WHERE tsv IS NOT NULL AND embedding IS NOT NULL')
                                    .format(sql.Identifier(doc['schema_name']))).fetchall()
                joined=' '.join(t for t, in chunks)
                self.assertIn(expected,joined)
                self.assertNotIn(('98,765','12,345')[i],joined)


class Boundaries(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)

    def test_reader_has_no_service_credentials_and_no_spending(self):
        from process_email import stage
        fake={key:'fake' for key in ('ANTHROPIC_API_KEY','DATALAB_API_KEY','RUNPOD_API_KEY',
                                       'UI_TOKEN','JUPYTER_TOKEN','PADDLE_JUPYTER_TOKEN','OTHER_SECRET')}
        with patch.dict(os.environ,**fake,OCR_BUDGET_USD='1',SLICE_BUDGET_USD='1',PIPELINE_LOCAL_OCR='1'):
            _,_,run=rendered(self.root)
            out=self.root/'variables'
            script='import os,json,sys;open(sys.argv[1],"w").write(json.dumps(sorted(os.environ)))'
            self.assertEqual(stage('t1_text_layer',[sys.executable,'-c',script,str(out)],run,run/'logs'),0)
            self.assertFalse(set(fake).intersection(json.loads(out.read_text())))
            with patch.object(worker.subprocess,'run',return_value=Mock(returncode=0,stdout='',stderr='')) as call:
                with self.assertRaises(worker.Blocked):
                    worker.scan(run/'input/source.pdf',run)
                self.assertFalse(set(fake).intersection(call.call_args.kwargs['env']))
            proc=Mock();proc.wait.return_value=0
            with patch.object(worker.subprocess,'Popen',return_value=proc) as launch,patch.dict(
                    os.environ,READER2_BUDGET_USD='50'):
                worker.Runner(self.root,0).run(run,'a5_reader2_sonnet',['unused'])
                self.assertEqual(launch.call_args.kwargs['env']['READER2_BUDGET_USD'],'0')

    def test_managed_import_is_bound_to_render_and_only_pending_pages(self):
        import managed_ocr
        _,job,run=rendered(self.root)
        write(run/'receipts/t1_text_layer.json',dict(status='needs_ocr',needs_ocr_pages=[1]))
        output=run/'receipts/example.json'
        def scripted(run,pages,case_id):
            self.assertEqual(case_id,job['case_id'])
            pages[1]['info']['class']='paid_ocr'
            pages[1]['ocr_only']=[dict(text='Total 39',bbox_px=[0,0,30,30],min_conf=None)]
            return []
        with patch.object(managed_ocr,'escalate',side_effect=scripted):
            managed_ocr.read_rejected(run,job['case_id'],output)
        pages={1:{'info':{'class':'needs_ocr'}}}
        self.assertEqual(managed_ocr.apply_readings(run,pages,output),[])
        self.assertEqual(pages[1]['ocr_only'][0]['text'],'Total 39')
        with self.assertRaises(ValueError):managed_ocr.apply_readings(run,pages,output)
        pages[1]['info']['class']='needs_ocr'
        (run/'pages/p001.png').write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError,'manifest'):managed_ocr.apply_readings(run,pages,output)

    def test_cached_reader_dependency_change_reopens_review(self):
        from test_correctness import invoke
        sys.path.insert(0,str(P.parent/'scripts'))
        self.addCleanup(sys.path.pop,0)
        from review_upload_ink import record
        _,job,run=rendered(self.root)
        png=run/'pages/p001.png'
        write(run/'receipts/upload_render_binding.json',{'files':{'pages/p001.png':jobs.digest(png)}})
        write(run/'raw/reader1_paddle/p001.json',{'parsing_res_list':[]})
        second=run/'raw/reader2_sonnet/p001.json'
        write(second,{'blocks':[],'tables':[],'figures':[]})
        reviews=run/'receipts/upload_ink_reviews.json'
        write(reviews,{'regions':[]})
        def measure():
            result=invoke('b3_ink_coverage.py','--run',run,'--pages',run/'pages','--out',run/'stageB/ink',
                          '--reviews',reviews,run=run)
            return result.returncode,json.loads((run/'receipts/b3_ink_coverage.json').read_text())
        self.assertEqual(measure()[0],1)
        record(run,1,'Synthetic review, initial reading')
        self.assertEqual(measure()[0],0)
        write(second,{'blocks':[{'text':'changed'}]})
        exitcode,rc=measure()
        self.assertEqual((exitcode,rc['status'],len(rc['stale_reviews'])),(1,'needs_review',1))
        record(run,1,'Synthetic re-review, changed reading')
        self.assertEqual(measure()[0],0)

    def test_unavailable_extraction_needs_operator_and_invalid_resume_preserves_hold(self):
        from test_uploads import create_job, admit_fixture
        queue=jobs.Jobs(self.root/'uploads')
        job=create_job(queue)
        with patch.object(worker,'existing',return_value=False), patch.object(worker,'scan',side_effect=admit_fixture), \
                patch('process_email.read_rendered_pdf',return_value={
                    'status':'awaiting_ocr_readers','pages_needing_ocr':[1],'reason':'uncertain scan'}) as reader:
            result=worker.work(queue, job['id'])
        self.assertFalse(reader.call_args.kwargs['managed'])
        self.assertTrue(reader.call_args.kwargs['local_ocr'])
        self.assertEqual(result['files'][0]['status'],'extraction_unavailable')
        self.assertIn('managed OCR',result['files'][0]['reason'])
        self.assertFalse(queue.state(job['id'])['recoverable'])
        env=jobs.offline_environment()
        env.update(PIPELINE_DSN='unreachable',SLICE_LEDGER=str(self.root/'unused.jsonl'))
        proc=subprocess.run([sys.executable,str(P/'upload_worker.py'),'--root',str(queue.root),
                             '--job',job['id'],'--resume','--managed-ocr'],env=env,capture_output=True)
        self.assertEqual(proc.returncode,2,proc.stderr)
        self.assertIn(b'positive budgets',proc.stderr)
        self.assertEqual(queue.get(job['id']),result)
        self.assertFalse((self.root/'unused.jsonl').exists())

    def test_legacy_cli_cannot_enable_a_second_paid_path(self):
        for switches in (['--runpod'],['--reader-budget','50']):
            result=subprocess.run([sys.executable,str(P/'upload_worker.py'),'--root',str(self.root),
                                   '--job','0'*32,*switches],capture_output=True)
            self.assertEqual(result.returncode,2,result.stderr)
            self.assertIn(b'legacy paid flags',result.stderr)
