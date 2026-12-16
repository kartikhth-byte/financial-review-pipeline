import sys,json,tempfile,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'pipeline'))
from PIL import Image
from admin.proof import examine,compare
from admin.inject import inject,STAGES


class Proof(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.case=c=self.root/'case'
        def save(name,value):
            path=c/name
            path.parent.mkdir(exist_ok=True,parents=True)
            path.write_text(json.dumps(value) if not isinstance(value,str) else value)
        from test_process_email import mail, text_pdf
        from email_thread import parse_email
        from process_email import thread_chunks
        import t1_text_layer as reader
        import pypdfium2
        body=[(60,100,'Report with a financial table',11),
              (60,150,'Sales',11),(330,150,'450',11),
              (60,175,'Costs',11),(330,175,'321',11)]
        pdf=text_pdf([body])
        original=mail('Report','Please read this.', [('report.pdf',pdf,'application/pdf'),
                                                       ('duplicate.pdf',pdf,'application/pdf')])
        save('input/test.eml','')
        (c/'input/test.eml').write_bytes(original)
        parsed=parse_email(original)
        save('manifest/mime_parts.json',parsed['parts'])
        messages=[dict(m,sent=m['date']['utc']) for m in parsed['messages']]
        save('manifest/email_thread.json',messages)
        attachments=[{k:v for k,v in a.items() if k!='data'} for a in parsed['attachments']]
        save('receipts/a1_intake.json',dict(status='ok',mime_parts=len(parsed['parts']),messages=messages,
                                          attachments=[dict(attachments[0],staged_as='doc')],not_staged=attachments[1:]))
        save('receipts/a2_admission.json',dict(status='ok',verdicts=[dict(file='doc',clean=True,attachment=True)]))
        save('receipts/process_email.json',dict(case_id='example',status='ok',documents=[
            dict(status='ready',document_id='thread',run='documents/thread'),
            dict(status='ready',document_id='doc',part=attachments[0]['part'],run='documents/01'),
            dict(status='duplicate',part=attachments[1]['part'],reason='duplicate')]))
        save('documents/01/manifest/pages.csv','page\n1\n')
        save('documents/01/receipts/t0_layout.json',dict(status='ok',pages_in_document=1,tables=0,pictures=0))
        save('documents/01/admitted/source.pdf','')
        (c/'documents/01/admitted/source.pdf').write_bytes(pdf)
        doc=pypdfium2.PdfDocument(pdf)
        try:
            page=doc[0]
            try: words,text,size=reader.page_words(page)
            finally:page.close()
        finally:doc.close()
        data=reader.classify(1,dict(ink_fraction=.05),words,text,size,[])
        save('documents/01/raw/text_layer/p001.json',data)
        chunks,cells,units,summary=reader.build_chunks({1:data},'report',None)
        save('documents/01/receipts/t1_text_layer.json',dict(value_inventory_version=2,units=len(units),cells=len(cells)))
        self.thread=thread_chunks(messages,'Report','example')
        self.chunks=chunks
        self.cells=cells
        for file,rows in [('thread/stageC/chunks',self.thread),('01/stageC/chunks',chunks),('01/stageC/cells_labeled',cells)]:
            save('documents/'+file+'.jsonl',''.join(json.dumps(x)+'\n' for x in rows))
        save('documents/01/pages/p001.png','')
        Image.new('RGB',(20,20)).save(c/'documents/01/pages/p001.png')
        self.fetch=lambda cid,did:[(x['chunk_id'],True,True) for x in (self.chunks if did=='doc' else self.thread)]
        self.answers=[dict(checkpoint_id='q',truncations=[],steps_log=[
            dict(tool='search',input={},output=dict(total=1,returned=1,results=[{'source_id':'cell'}])),
            dict(node='draft_facts',outputs=dict(proposed=[dict(kind='cell',source_id='cell')])),
            dict(node='page_check',outputs=dict(checks=[dict(source_id='cell')]))])]
    def test_equal_count_wrong_ids_still_red(self):
        self.assertTrue(compare('test','ids','input',['a','b'],['b','b'])['red'])
        self.assertFalse(compare('test','ids','input',['a','b'],['b'],{'a':'held with reason'})['red'])


    def test_missing_attachment_upstream_of_receipts(self):
        for name in ('a1_intake','a2_admission','process_email'):
            path=self.case/f'receipts/{name}.json'
            x=json.loads(path.read_text())
            if name=='a1_intake':x['attachments']=[]
            elif name=='a2_admission':x['verdicts']=[]
            else:x['documents']=[d for d in x['documents'] if d.get('document_id')!='doc']
            path.write_text(json.dumps(x))
        self.assertTrue(any(r['red'] and r['item_kind']=='attachment outcomes' for r in examine(self.case,self.fetch)))

    def test_equal_count_thread_substitution(self):
        path=self.case/'manifest/email_thread.json'
        thread=json.loads(path.read_text())
        thread[0]['body']='Other message'
        path.write_text(json.dumps(thread))
        self.assertTrue(any(r['red'] and r['item_kind']=='messages' for r in examine(self.case,self.fetch)))

    def test_correlated_value_deletion_including_receipt(self):
        run=self.case/'documents/01'
        victim=self.cells.pop()['cell_id']
        for chunk in self.chunks:
            for field in ('source_units','cells'):
                if victim in chunk.get(field,[]):chunk[field].remove(victim)
        for name,rows in [('chunks',self.chunks),('cells_labeled',self.cells)]:
            (run/f'stageC/{name}.jsonl').write_text(''.join(json.dumps(x)+'\n' for x in rows))
        receipt=run/'receipts/t1_text_layer.json'
        data=json.loads(receipt.read_text())
        for key in ('units','cells'):data[key]-=1
        receipt.write_text(json.dumps(data))
        self.assertTrue(any(r['red'] and r['item_kind']=='positioned values'
                            and victim in str(r) for r in examine(self.case,self.fetch)))

    def test_source_digits_and_prose_survive_unchanged(self):
        run=self.case/'documents/01'
        self.cells[0]['value']='999'
        for chunk in self.chunks:
            chunk['text']=chunk['text'].replace('450','999').replace('financial table','')
        for name,rows in [('chunks',self.chunks),('cells_labeled',self.cells)]:
            (run/f'stageC/{name}.jsonl').write_text(''.join(json.dumps(x)+'\n' for x in rows))
        red={r['item_kind'] for r in examine(self.case,self.fetch) if r['red']}
        self.assertTrue({'positioned values','source content','chunk fingerprints'} <= red,red)

    def test_table_location_bound_to_receipt(self):
        from admin.inventory import layout_ids
        run=self.case/'documents/01'
        body=dict(tables=[dict(id='T1',cells=[])],pictures=[])
        layout=dict(pages={'1':body})
        (run/'receipts/t0_layout.json').write_text(json.dumps(dict(status='ok',pages_in_document=1,tables=1,
                                                                  pictures=0,layout_ids=layout_ids(layout))))
        dest=run/'raw/layout/layout.json'
        dest.parent.mkdir()
        dest.write_text(json.dumps(dict(pages={'2':body})))
        self.assertTrue(any(r['red'] and r['item_kind']=='tables identities' for r in examine(self.case,self.fetch)))

    def test_holds_overrun_and_missing_tool_records(self):
        from admin.proof import answer_rows
        record=self.answers[0]
        steps=record['steps_log']
        steps[-1]['outputs'].update(checks=[],held=[dict(source_id='cell',reason='unavailable')])
        steps.append(dict(node='verify',outputs=dict(status='HELD',reason='budget: answer limit'),
                          calls=[dict(overrun=True,usd=.2,reserved_usd=.1)]))
        steps.extend(dict(tool=t,input={},output=dict(total=3,returned=1,next_cursor=None,results=[{}]))
                     for t in ('read_page','lookup_cells','read_note'))
        steps[0]['result_ids']=['another']
        result=answer_rows('case',[record])
        self.assertEqual(len([r for r in result if r['red'] and r['stage']=='retrieval']),4)
        self.assertTrue(any(r['stage']=='page_check' and not r['red'] and r['n_held']==1 for r in result))
        self.assertTrue(any(r['item_kind']=='cost overrun' for r in result))
        self.assertTrue(any(r['stage']=='answer' and r['items'][0]['reason']=='budget: answer limit' for r in result))

    def test_removed_native_coordinate_is_detected_even_with_matching_outputs(self):
        import office_fixtures
        from admin.inventory import office_content
        import hashlib
        run=self.root/'native'
        (run/'admitted').mkdir(parents=True)
        data=office_fixtures.xlsx_bytes()
        (run/'admitted/source.xlsx').write_bytes(data)
        receipt=dict(kind='xlsx',source='source.xlsx',source_sha256=hashlib.sha256(data).hexdigest())
        result=[]
        office_content(lambda *a:result.append(compare(*a)),run,receipt,[],[],[])
        self.assertTrue(any(r['item_kind']=='native coordinates' and r['red'] for r in result))

    def test_workbook_number_substitution_with_same_coordinate(self):
        import office_fixtures, hashlib
        from admin.inventory import office_content
        from o1_office import Builder, read_xlsx
        run=self.root/'book'
        (run/'admitted').mkdir(parents=True)
        path=run/'admitted/source.xlsx'
        data=office_fixtures.xlsx_bytes()
        path.write_bytes(data)
        receipt=dict(kind='xlsx',source=path.name,source_sha256=hashlib.sha256(data).hexdigest())
        book=Builder('book','spreadsheet')
        read_xlsx(path,book)
        def check():
            result=[]
            office_content(lambda *a:result.append(compare(*a)),run,receipt,book.units,book.chunks,book.cells)
            return {r['item_kind'] for r in result if r['red']}
        self.assertEqual(check(),set())
        victim=book.cells[0]
        for chunk in book.chunks:
            if victim['cell_id'] in chunk['source_units']:
                chunk['text']=chunk['text'].replace(victim['value'],'999,999')
        victim.update(value='999,999',raw_value='999999',r1='999,999')
        self.assertEqual(check(),{'native text by coordinate','native values by coordinate'})

    def test_recovered_layout_value_bound_to_exact_box_and_grid(self):
        from admin.inventory import layout_cells
        from t1_text_layer import NUM
        box=[60,110,85,122]
        grid=dict(text='450',row=2,col=1,bbox=box,column_header=False,row_header=False,row_section=False)
        layout={'pages':{'1':dict(tables=[dict(id='L1',cells=[grid])])}}
        cell=dict(cell_id='p001_mL1_r2_c1',value='450',page=1,bbox_pt=box,structure_model=dict(table='L1',row=2,col=1))
        for change in ({},dict(value='999'),dict(bbox_pt=[61,110,85,122]),dict(structure_model=dict(table='L1',row=1,col=1))):
            result=[]
            layout_cells(lambda *args:result.append(compare(*args)),layout,[dict(cell,**change)],set(),NUM)
            self.assertEqual(any(r['red'] for r in result),bool(change),change)

    def test_ocr_overrun_visible_even_if_document_is_held(self):
        from admin.screen import lease_overruns
        path=self.case/'documents/01/raw/paid_ocr/attempt/receipts/lease_cost.json'
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(dict(id='r',model='RunPod',purpose='OCR',overrun=True,
                                         reserved_usd=.2,usd=.3,other='must not display')))
        result=lease_overruns(self.case)
        self.assertEqual(len(result),1)
        self.assertEqual(result[0]['usd'],.3)
        self.assertNotIn('other',result[0])

    def test_pending_intake_privilege_scoped_to_clean_in_process_analysis(self):
        from admin.screen import ensure_case_proof, intake_analysis
        from unittest.mock import Mock
        conn=Mock()
        conn.execute.return_value.fetchone.return_value=(None,)
        docs=[dict(case_id='example',run_path=str(self.case/'documents/01'))]
        receipt=self.case/'receipts/process_email.json'
        receipt.write_text(json.dumps(dict(case_id='example',proof_pending=True,proof_required=True)))
        result=dict(case_id='example',red=0,rows=[dict(red=False)])
        (self.case/'receipts/stage_counts.json').write_text(json.dumps(result))
        with self.assertRaises(ValueError):ensure_case_proof(conn,docs)
        with intake_analysis(conn,self.case,result):
            ensure_case_proof(conn,docs)
            with self.assertRaises(ValueError):ensure_case_proof(Mock(),docs)
        with self.assertRaises(ValueError):ensure_case_proof(conn,docs)
        with self.assertRaises(ValueError),intake_analysis(conn,self.case,dict(result,red=1)):
            self.fail('access to a red screen')
        receipt.unlink()
        (self.case/'receipts/a1_intake.json').unlink()
        (self.case/'documents/01/receipts/a1_intake.json').write_text(json.dumps(dict(input=dict(kind='email_attachment'))))
        with self.assertRaisesRegex(ValueError,'processing incomplete'):ensure_case_proof(conn,docs)

def test_stage(stage):
    def run(self):
        self.assertFalse(any(r['red'] for r in examine(self.case,self.fetch,self.answers)))
        work,rows=inject(self.case,stage,self.fetch,self.answers,self.root)
        self.assertEqual([item.name for item in work.iterdir()],['screen.json'])
        self.assertTrue(any(row['stage']==stage and row['red'] for row in rows),rows)
        self.assertFalse(any(r['red'] for r in examine(self.case,self.fetch,self.answers)))
    return run

for name in STAGES:setattr(Proof,'test_loss_'+name,test_stage(name))

