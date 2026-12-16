"""UI rendering and request boundary regressions, with no server or model calls."""
import ast
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import types
import unittest
from urllib.parse import urlparse, parse_qs
from test_correctness import P


class UITests(unittest.TestCase):
    def test_reviewed_region_uses_its_recorded_box(self):
        from test_correctness import function
        class Result:
            def __init__(self,row):self.row=row
            def fetchone(self):return self.row
        class Conn:
            def execute(self,query,args):
                return Result(('chunk','text_section',23,'PDF page 23','Text',['reviewed:note'],'Performance','HMT',{'bboxes':[[1,2,3,4]],'verification':'visual_review'}) if 'FROM chunks' in query else None)
        source=function('source','ui_server.py',{'conn':Conn(),'BLOCK_BOX':{},'TABLE_BOX':{},'page_size':lambda p:(100,100),'re':__import__('re')})
        result=source('chunk')
        self.assertEqual(result['boxes'],[[1,2,3,4]])
        self.assertEqual(result['locations'],[{'page':23,'bbox':[1,2,3,4]}])

    def test_long_question_is_rejected_not_shortened(self):
        tree=ast.parse((P/'ui_server.py').read_text())
        node=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='H')
        method=next(n for n in node.body if isinstance(n,ast.FunctionDef) and n.name=='do_POST')
        namespace={'json':json,'urlparse':urlparse,'parse_qs':parse_qs,'ensure_db':lambda:None}
        exec(compile(ast.Module(body=[method],type_ignores=[]),'ui_server.py','exec'),namespace)
        body=json.dumps({'question':'x'*2001}).encode();responses=[]
        handler=types.SimpleNamespace(path='/api/ask',authed=lambda q:True,rfile=io.BytesIO(body),headers={'Content-Length':str(len(body))},send=lambda code,obj:responses.append((code,obj)))
        namespace['do_POST'](handler);self.assertEqual(responses[0][0],400);self.assertIn('nothing was submitted',responses[0][1]['error'])

    def test_all_cited_passages_emails_pages_and_notes_are_displayed(self):
        if not shutil.which('node'):self.skipTest('Node required for UI rendering regression')
        html=(P/'ui.html').read_text()
        start=html.index('function turnHTML(');end=html.index('\nfunction add(',start)
        turn=html[start:end]
        start=html.index('async function openSource(');end=html.index('\ndocument.addEventListener',start)
        source=html[start:end]
        js='''const assert = require('assert');
const esc = x => String(x == null ? '' : x); const UNIT=x=>x||'';
const STATUS={VERIFIED:['ok','v','Source and value checks passed'],HELD:['held','!','Held']};
const TOKEN='synthetic-test-only';const pane={innerHTML:'',classList:{add(){}},querySelectorAll:()=>[]};
const $=()=>pane;const document={querySelectorAll:()=>[]};
let fixtures=[], pageCalls=[];const api=async (path,opt)=>path.startsWith('/page/')?(assert(opt.binary),pageCalls.push(path),new Blob(['test'])):fixtures[Number(new URL('http://local'+path).searchParams.get('id'))];
'''+turn+'\n'+source+'''
(async()=>{
  const rendered=turnHTML({question:'Q',status:'VERIFIED',answer:{answer:'A',claims:[]},verification_scope:'Mechanical only',verification:[{ok:true,notes:['single reader note']}],source_info:{}},'r');
  assert(rendered.includes('Mechanical only'));assert(rendered.includes('single reader note'));
  const btn={dataset:{ids:'0,1',rid:'r'},setAttribute(){}};
  fixtures=[{type:'email',sent:'first',from:'A',body:'FIRST EMAIL'}, {type:'email',sent:'second',from:'B',body:'SECOND EMAIL'}];
  await openSource(btn);assert(pane.innerHTML.includes('FIRST EMAIL'));assert(pane.innerHTML.includes('SECOND EMAIL'));
  fixtures=[{type:'passage',page:1,pages:[1,2],text:'A'.repeat(800)+'FULL END',locations:[{page:1,bbox:[0,0,10,10]},{page:2,bbox:[1,1,20,20]}]}, {type:'passage',page:2,text:'SECOND PASSAGE',boxes:[]}];
  await openSource(btn);assert(pane.innerHTML.includes('FULL END'));assert(pane.innerHTML.includes('SECOND PASSAGE'));assert(pageCalls.some(url=>url.includes('/page/1.jpg')));assert(pageCalls.some(url=>url.includes('/page/2.jpg')));
  fixtures=[{type:'passage',page:1,text:'DOC A',document:{case_id:'case-a',document_id:'one',document_name:'Annual A.pdf'}}, {type:'passage',page:1,text:'DOC B',document:{case_id:'case-b',document_id:'one',document_name:'Annual B.pdf'}}];
  await openSource(btn);assert(pane.innerHTML.includes('Annual A.pdf'));assert(pane.innerHTML.includes('Annual B.pdf'));
  assert(pageCalls.some(url=>url.includes('case_id=case-a&document_id=one')));assert(pageCalls.some(url=>url.includes('case_id=case-b&document_id=one')));assert(pageCalls.every(url=>!url.includes('token=')));
  assert.strictEqual((pane.innerHTML.match(/<img /g)||[]).length,2);
  const scoped=turnHTML({question:'Q',status:'VERIFIED',document:{case_id:'case-a',document_id:'one'},answer:{answer:'A',claims:[{sources:['p001_t0_r1_c1']}]},source_info:{p001_t0_r1_c1:{label:'Annual A.pdf · Page 1',kind:'table',page:1}}},'r');
  assert(scoped.includes('data-case="case-a"'));assert(scoped.includes('data-document="one"'));assert(scoped.includes('Annual A.pdf · Page 1'));
  const compared=turnHTML({question:'Compare',status:'VERIFIED',documents:[{document_id:'a',document_name:'A'},{document_id:'b',document_name:'B'}],answer:{answer:'Values differ',claims:[{statement:'Value 10',value:'10',document_ids:['a'],sources:['a::id']},{statement:'Value 90',value:'90',document_ids:['b'],sources:['b::id']}]},source_info:{'a::id':{label:'Same name · Page 1',kind:'table',page:1,document:{case_id:'c',document_id:'a'}},'b::id':{label:'Same name · Page 1',kind:'table',page:1,document:{case_id:'c',document_id:'b'}}}},'r');
  assert(compared.includes('data-document="a"'));assert(compared.includes('data-document="b"'));
  assert(compared.includes('<strong>A</strong>'));assert(compared.includes('<strong>B</strong>'));
})().catch(e=>{console.error(e);process.exitCode=1});
'''
        r=subprocess.run(['node','-e',js],capture_output=True,text=True,timeout=10);self.assertEqual(r.returncode,0,r.stderr)

if __name__=='__main__':unittest.main()
