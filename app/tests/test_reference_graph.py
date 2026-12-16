import os,unittest
from unittest.mock import patch
import test_answer_graph as fixture
from answer_graph.references import detect,Resolver,schedule
from answer_graph.export import render_pdf
from t1_text_layer import local_scan


class ReferenceChecks(unittest.TestCase):
    def setUp(self):
        self.base=fixture.AnswerGraph()
        self.base.setUp()
        self.addCleanup(self.base.doCleanups)
        self.c=self.base.c
        self.c.labels={'a':{i:str(i+10) for i in range(1,72)}}
        for p in range(1,72):
            k='body'+str(p)
            self.c.pages.setdefault(('a',p),[]).append(k)
            self.c.rows[k]=dict(kind='text_section',document_id='a',page=p,file='doc',source_id=k,text='Body')
        self.c.search=lambda *a:[self.c.rows['body1']]
        self.c.rows['body1']['text']='[Report | PDF page 1]\nSee pages 12–81.'
        self.c.rows['body71']['text']='See p. 11'
        old=self.c.request
        self.c.request=lambda role,*a,**k:dict(pointers=[]) if role=='CHECK_MODEL' else old(role,*a,**k)

    def test_long_range_loop_and_replay(self):
        rec=self.base.graph()
        self.assertEqual(len(rec['pages_used']),71)
        self.assertEqual(len(rec['branches']),2)
        self.assertTrue(all(b['status']=='resolved' for b in rec['branches']))
        self.assertEqual(rec['branches'][1]['parent'],rec['branches'][0]['ref_id'])
        self.assertEqual(rec['branches'][0]['printed'],'pages 12–81')
        self.assertEqual(rec,self.base.graph(replay=True))
        self.assertTrue(render_pdf(rec).startswith(b'%PDF'))

    def test_page_limit_closes_all(self):
        with patch.dict(os.environ,ANSWER_PAGE_BUDGET='5'):
            rec=self.base.graph()
        self.assertEqual(len(rec['pages_used']),5)
        self.assertEqual(rec['branches'][0]['reason'],'page budget')
        self.assertEqual(rec['status'],'PARTIAL')

    def test_missing_and_ambiguous_targets_and_depth(self):
        self.c.rows['body1']['text']='See Note 8(c), Table 3, section 4 and page 9.'
        self.c.rows['body2']['text']='8(c) Cost\nTable 3 Income\nSection 4 Directors'
        self.c.rows['body3']['text']='Table 3 Other'
        r=Resolver(self.c)
        targets=list(detect(self.c.rows['body1']))
        self.assertEqual([r.pages(x)[0] for x in targets],[[2],[],[2],[]])
        self.assertTrue(all(b['reason']=='depth limit' for b in schedule(r,targets,{},100,0)[0]))

    def test_local_scan_preserves_low_confidence_tokens_and_rejects_noise(self):
        row=dict(info=dict(reason='scan'),lines=[{'text':'hidden'}])
        words=[dict(text=str(i),line=1,conf=c,x0=1,y0=1,x1=5,y1=6) for i,c in enumerate([95,88,30])]
        local_scan(row,words)
        self.assertEqual(row['ocr_only'][0]['text'],'0 1 2')
        self.assertEqual(row['lines'],[])
        local_scan(row,words[-1:])
        self.assertEqual(row['info']['local_ocr']['outcome'],'awaiting_ocr_readers')

