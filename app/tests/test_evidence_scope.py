"""Selected-report evidence isolation using real UI helpers/routes and local fixtures."""
import ast
import json
from pathlib import Path
import re
import tempfile
import types
import unittest
from urllib.parse import urlparse,parse_qs
from test_correctness import P,write,function


class EvidenceScopeTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.repo=self.root/'repo';self.here=self.repo/'pipeline';self.here.mkdir(parents=True)
        self.original=self.repo/'runs/original';self.upload=self.repo/'uploads/new/documents/000'
        for run in (self.original,self.upload):
            write(run/'receipts/a2_admission.json',{'status':'ok','summary':'1 PDF admitted'})
            write(run/'receipts/a3_render.json',{'pdf_page_count':1})
            write(run/'receipts/a4_reader1.json',{'status':'ok','summary':'1/1 pages'})
            write(run/'receipts/a5_reader2_sonnet.json',{'status':'ok','summary':'1/1 pages'})
        write(self.original/'receipts/a1_intake.json',{'input':{'file':'original.eml'}})
        write(self.upload/'receipts/a1_intake.json',{'input':{'file':'source.pdf','kind':'pdf_upload'}})
        write(self.repo/'demos/results/results.json',[{'demo':'historical_wrong_report','pass':True}])
        (self.repo/'demos/results/DEMOS.md').write_text('GLOBAL ORIGINAL REPORT DEMOS: 7/7 passed')
        self.ns={'json':json,'Path':Path,'RUN':self.upload,'HERE':self.here}
        self.summary=function('summary','ui_server.py',self.ns)
        tree=ast.parse((P/'ui_server.py').read_text())
        handler=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='H')
        route=next(n for n in handler.body if isinstance(n,ast.FunctionDef) and n.name=='get_selected')
        self.ns.update(urlparse=urlparse,parse_qs=parse_qs,re=re,ensure_db=lambda:None,
                       select_document=self.select_document,conn=object(),multi=types.SimpleNamespace(many=lambda _:False,selected=lambda _:()))
        exec(compile(ast.Module(body=[route],type_ignores=[]),'ui_server.py','exec'),self.ns)

    def tearDown(self):self.temp.cleanup()

    def select_document(self,query):
        docs={'original':self.original,'new':self.upload}
        self.ns['RUN']=docs[query['document_id'][0]]

    def get(self,path,document):
        responses=[]
        handler=types.SimpleNamespace(path=path+'?document_id='+document,authed=lambda _:True,
                                     send=lambda code,body,*args:responses.append((code,body)))
        self.ns['get_selected'](handler)
        self.assertEqual(len(responses),1)
        return responses[0]

    def test_new_pdf_does_not_inherit_global_tests_and_uses_pdf_admission_wording(self):
        code,data=self.get('/api/summary','new')
        self.assertEqual(code,200);self.assertEqual(data['demos'],[])
        self.assertFalse(any('break-it' in row['text'] for row in data['items']))
        self.assertNotIn('historical_wrong_report',json.dumps(data))
        self.assertEqual(data['items'][0]['text'],'The uploaded PDF passed virus scanning')
        self.assertTrue(data['items'][0]['ok'])
        code,data=self.get('/api/evidence','new')
        self.assertEqual(code,200);self.assertIn('No failure-demo evidence recorded for this run',data['demos'])
        self.assertNotIn('GLOBAL ORIGINAL',json.dumps(data))

    def test_original_receipts_and_run_bound_evidence_remain_available(self):
        write(self.original/'demos/results/results.json',[{'demo':'original_only','pass':True}])
        (self.original/'demos/results/DEMOS.md').write_text('ORIGINAL RUN ONLY')
        (self.original/'EVIDENCE.md').write_text('ORIGINAL RECEIPTS')
        (self.original/'accuracy').mkdir();(self.original/'accuracy/report.md').write_text('ORIGINAL SCORE')
        code,summary=self.get('/api/summary','original')
        self.assertEqual(code,200);self.assertEqual(summary['demos'],[{'demo':'original_only','pass':True}])
        self.assertEqual(summary['items'][0]['text'],'The email and its attachments passed virus scanning')
        self.assertTrue(summary['items'][0]['ok'])
        code,evidence=self.get('/api/evidence','original')
        self.assertEqual(evidence,{'evidence':'ORIGINAL RECEIPTS','demos':'ORIGINAL RUN ONLY','accuracy':'ORIGINAL SCORE'})
        code,new=self.get('/api/evidence','new')
        self.assertNotIn('ORIGINAL',json.dumps(new))
        self.assertEqual(self.get('/api/summary','new')[1]['demos'],[])

    def test_two_reports_keep_their_own_pass_and_failure_results_after_switching(self):
        for run,name,passed in ((self.original,'original_control',True),(self.upload,'upload_control',False)):
            write(run/'demos/results/results.json',[{'demo':name,'pass':passed}])
            (run/'demos/results/DEMOS.md').write_text(name)
        for document,name,passed in [('original','original_control',True),('new','upload_control',False),('original','original_control',True)]:
            summary=self.get('/api/summary',document)[1]
            row=next(i for i in summary['items'] if 'break-it' in i['text'])
            self.assertEqual(row['ok'],passed)
            self.assertEqual(summary['demos'][0]['demo'],name)
            self.assertEqual(self.get('/api/evidence',document)[1]['demos'],name)

    def test_held_direct_pdf_is_never_described_as_scanned_successfully(self):
        write(self.upload/'receipts/a2_admission.json',{'status':'held','reason':'scanner error'})
        summary=self.get('/api/summary','new')[1]
        self.assertFalse(summary['items'][0]['ok'])
        self.assertIn('PDF',summary['items'][0]['text']);self.assertNotIn('email',summary['items'][0]['text'])

    def test_legacy_report_without_run_bound_demos_does_not_claim_global_passes(self):
        summary=self.get('/api/summary','original')[1]
        self.assertEqual(summary['demos'],[])
        self.assertTrue(summary['items'][0]['ok'])
        self.assertNotIn('historical_wrong_report',json.dumps(summary))
        self.assertIn('No failure-demo evidence',self.get('/api/evidence','original')[1]['demos'])


if __name__=='__main__':unittest.main()
