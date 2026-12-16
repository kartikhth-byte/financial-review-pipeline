"""Remaining review defects and actual-corpus provenance regressions; offline only."""
import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
from PIL import Image, ImageDraw
from test_correctness import FakeDB, fixture, invoke, write, function
import test_review_regressions as review
import lib_read as L
import verification as V
from ink_tokens import ocr_tokens, unread_tokens
from page_labels import select_label


class FollowupTests(unittest.TestCase):
    def test_currency_scale_labels_keep_spaces_and_apostrophes(self):
        unit=function('unit_of','c1_label_chunk.py',{})
        for label,expected in [('In £ bn','GBP billion'),('£bn','GBP billion'),('£ billion','GBP billion'),
                               ('£ m','GBP million'),('£million','GBP million'),("£ '000",'GBP thousand'),
                               ('£’000s','GBP thousand'),('£millions','GBP million'),('£ millions','GBP million'),
                               ('£ billions','GBP billion'),('£0000',None),('£000.5',None),('£000,500',None),('£miles',None)]:
            with self.subTest(label=label):self.assertEqual(unit({'columns':[label]}),expected)

    def test_spaced_billion_unit_reaches_cells_and_table_rows(self):
        with tempfile.TemporaryDirectory() as t:
            run=Path(t);r1,r2=fixture(run);r2['tables'][0]['stub_header']='In £ bn'
            write(run/'raw/reader2_sonnet/p001.json',r2)
            review.ExtractionReviewTests().reconcile(run)
            cells=[json.loads(l) for l in (run/'stageC/cells_labeled.jsonl').read_text().splitlines()]
            self.assertTrue(all(c['unit']=='GBP billion' for c in cells if c['table']=='p001_t1'))
            chunks=[json.loads(l) for l in (run/'stageC/chunks.jsonl').read_text().splitlines()]
            rows=[c for c in chunks if c['kind']=='table_row' and c['table']=='p001_t1']
            self.assertTrue(rows);self.assertTrue(all(c['unit']=='GBP billion' and 'unit: GBP billion' in c['text'] for c in rows))

    def test_worded_decrease_is_signed_and_source_supported(self):
        db=FakeDB();db.messages['M1']='Income decreased by 0.9%.'
        for statement,value,ok in [('Income decreased by 0.9%.','-0.9',True),
                                   ('Income fell by 0.9%.','-0.9',True),
                                   ('Income increased by 0.9%.','-0.9',False),
                                   ('Income did not decrease by 0.9%.','-0.9',False),
                                   ('Income decreased by 0.8%.','-0.9',False),
                                   ('Income decreased to 0.9%.','-0.9',False),
                                   ('Income decreased by 0.9%.','0.9',False)]:
            with self.subTest(statement=statement,value=value):
                self.assertEqual(V.verify(review.claim(statement,value,unit='percent'),db,{},None)[0],ok)
        db.messages['M1']='Income did not decrease by 0.9%.'
        self.assertFalse(V.verify(review.claim('Income decreased by 0.9%.','-0.9',unit='percent'),db,{},None)[0])
        db.messages['M1']='Income fell by about 0.9%.'
        self.assertTrue(V.verify(review.claim('Income fell by about 0.9%.','-0.9',unit='percent'),db,{},None)[0])
        for separator in ('but', 'whereas'):
            db.messages['M1']=f'Expenditure did not change, {separator} income decreased by 0.9%.'
            self.assertTrue(V.verify(review.claim('Income decreased by 0.9%.','-0.9',unit='percent'),db,{},None)[0])
        for negated in ('Neither revenue nor income decreased by 0.9%.', 'Income never decreased by 0.9%.', "Income hadn't decreased by 0.9%."):
            with self.subTest(negated=negated):
                db.messages['M1']=negated
                self.assertFalse(V.verify(review.claim('Income decreased by 0.9%.','-0.9',unit='percent'),db,{},None)[0])
                db.messages['M1']='Income decreased by 0.9%.'
                self.assertFalse(V.verify(review.claim(negated,'-0.9',unit='percent'),db,{},None)[0])

    def test_calculated_worded_decrease_preserves_two_decimal_rule(self):
        db=FakeDB();db.cells.update(a=('99','GBP million','two_readers'),b=('100','GBP million','two_readers'))
        calc=review.calculator(db)('(a-b)/b*100',{'a':'a','b':'b'})
        for statement,value,ok in [('Income decreased by 1.00%.','-1.00',True),('Income decreased by 1%.','-1.00',False),('Income increased by 1.00%.','-1.00',False)]:
            with self.subTest(statement=statement):
                self.assertEqual(V.verify(review.claim(statement,value,'calculated','percent',[calc['calc_id']]),db,{calc['calc_id']:calc},None)[0],ok)

    def test_table_and_cell_uncertainty_schema_is_scoped(self):
        table={'block_id':'b1'};cell={'row_id':'r1','col_id':'c1','raw':'10','cell_id':'z1'}
        for flag,expected in [({'where':'b1'},True),({'where':'z1'},True),({'where':'b1/r1/c1'},True),
                              ({'where':'b11'},False),({'where':'z11'},False),
                              ({'row_id':'r1','col_id':'c1','block_id':'b2'},False),({'row_id':'r1','col_id':'c1'},True)]:
            with self.subTest(flag=flag):self.assertEqual(L.uncertain_cell({'uncertain':[flag]},table,cell),expected)

    def test_uncertain_table_cannot_resolve_or_confirm_in_real_stages(self):
        for only_r2 in (False,True):
            with self.subTest(only_r2=only_r2),tempfile.TemporaryDirectory() as t:
                run=Path(t);fixture(run)
                block={'block_id':0,'block_label':'text' if only_r2 else 'table','block_bbox':[0,0,100,100],
                       'block_content':'Budget' if only_r2 else '<table><tr><th>Item</th><th>2025</th></tr><tr><td>Budget</td><td>10</td></tr></table>'}
                write(run/'raw/reader1_paddle/p001.json',{'parsing_res_list':[block]})
                data={'blocks':[],'figures':[],'tables':[{'block_id':'b1','columns':[{'col_id':'c1','header_path':['2025']}],
                     'rows':[{'row_id':'r1','label':'Budget'}],'cells':[{'row_id':'r1','col_id':'c1','raw':'20'}]}]}
                write(run/'raw/reader2_sonnet/p001.json',data)
                third=copy.deepcopy(data);third['tables'][0]['cells'][0]['raw']='20' if only_r2 else '10'
                third['uncertain']=[{'where':'b1','reason':'table unreadable'}]
                write(run/'raw/reader2_claude/p001.json',third)
                review.ExtractionReviewTests().reconcile(run)
                cells=[json.loads(l) for l in (run/'stageC/cells_labeled.jsonl').read_text().splitlines()]
                self.assertTrue(cells[0]['r3_uncertain'])
                self.assertEqual(cells[0]['status'],'only_r2' if only_r2 else 'disagree_unresolved')
                self.assertNotIn(cells[0]['verification'],('majority_2of3','reader2+reader3'))

    def test_single_digit_and_signed_numeric_tokenization(self):
        for token in ('7','7%','£7','-7%','−7','0'):
            with self.subTest(token=token):
                self.assertEqual(ocr_tokens(token),[token]);self.assertEqual(unread_tokens(ocr_tokens(token),'2012'),[token])
                self.assertEqual(unread_tokens(ocr_tokens(token),token),[])
        self.assertEqual(unread_tokens(['-7'],'7'),['-7'])

    def test_single_digits_reach_actual_ink_gate(self):
        with tempfile.TemporaryDirectory() as t:
            run=Path(t);fixture(run);(run/'pages').mkdir();(run/'bin').mkdir()
            im=Image.new('RGB',(800,500),'white');ImageDraw.Draw(im).rectangle((200,150,300,300),fill='black');im.save(run/'pages/p001.png')
            write(run/'raw/reader1_paddle/p001.json',{'parsing_res_list':[{'block_id':0,'block_label':'text','block_bbox':[0,0,20,20],'block_content':'2012'}]})
            (run/'stageB/canonical').mkdir(parents=True);(run/'stageB/canonical/blocks.jsonl').write_text(json.dumps({'page':1,'text':'2012'})+'\n')
            write(run/'reviews.json',{'regions':[]});stub=run/'bin/tesseract'
            for token in ('7','7%','-7','0'):
                with self.subTest(token=token):
                    stub.write_text('#!/bin/sh\nprintf "%s\\n" "'+token+'"\n');stub.chmod(0o755)
                    r=invoke('b3_ink_coverage.py','--run',run,'--pages',run/'pages','--out',run/'ink','--reviews',run/'reviews.json',env={'PATH':str(run/'bin')+':'+os.environ['PATH']})
                    self.assertNotEqual(r.returncode,0,r.stdout+r.stderr)
                    self.assertEqual(json.loads((run/'receipts/b3_ink_coverage.json').read_text())['status'],'needs_review')

    def charts(self):
        a={'blocks':[{'id':'heading','type':'title','text':'HM Treasury...'}, {'id':'f','type':'figure','bbox':[130,150,870,950]}],
           'figures':[{'block_id':'f','title':'..at a glance','datapoints':[{'label':'GDP','raw_value':'1.3%','series':'2025'}]}]}
        b=copy.deepcopy(a);b['blocks'][1]['id']='g';b['blocks'][1]['bbox']=[230,255,770,945]
        b['figures'][0].update(block_id='g',title='HM Treasury..at a glance')
        return a,b

    def test_chart_prefix_variant_requires_identity_and_geometry(self):
        a,b=self.charts();self.assertEqual(L.align_figures(a,b),{0:0})
        for case in ('different_title','different_box','duplicate','missing_box','different_orientation','unprinted_prefix'):
            with self.subTest(case=case):
                c=copy.deepcopy(b)
                if case=='different_title':c['figures'][0]['title']='HM Treasury..other assets chart'
                if case=='different_box':c['blocks'][1]['bbox']=[0,0,100,100]
                if case=='duplicate':c['figures'].append(copy.deepcopy(c['figures'][0]))
                if case=='missing_box':c['blocks'][1].pop('bbox')
                if case=='different_orientation':c['page_orientation_seen']='rotated_90'
                if case=='unprinted_prefix':c['blocks'][0]['text']='Other company'
                self.assertEqual(L.align_figures(a,c),{})

    def test_chart_alignment_integrates_without_overriding_point_uncertainty(self):
        for uncertain in (False,True):
            with self.subTest(uncertain=uncertain),tempfile.TemporaryDirectory() as t:
                run=Path(t);fixture(run);a,b=self.charts()
                if uncertain:b['uncertain']=[{'where':'g','reason':'unreadable'}]
                write(run/'raw/reader2_sonnet/p001.json',dict(tables=[],**a));write(run/'raw/reader2_claude/p001.json',dict(tables=[],**b))
                review.ExtractionReviewTests().reconcile(run)
                point=json.loads((run/'stageB/canonical/datapoints.jsonl').read_text().splitlines()[0])
                self.assertEqual(point['status']=='agreed_r2_r3',not uncertain)

    def test_page_label_majority_conflict_and_uncertainty(self):
        r1=[{'block_label':'number','block_content':'TLL'}];r2={'printed_page_number':'111'};r3={'printed_page_number':'111'}
        self.assertEqual(select_label(r1,r2,r3)['value'],'111')
        self.assertEqual(select_label(r1,r2,r3)['verification'],'two_readers')
        self.assertIsNone(select_label(r1,r2,{'printed_page_number':'112'})['value'])
        r3['uncertain']=[{'where':'printed_page_number'}]
        self.assertEqual(select_label(r1,r2,r3)['verification'],'single_reader')
        self.assertEqual(select_label([{'block_label':'number','block_content':'iv'}],{},None)['value'],'iv')

    def test_page_label_actual_chunk_metadata_and_observations(self):
        with tempfile.TemporaryDirectory() as t:
            run=Path(t);r1,r2=fixture(run);r1['parsing_res_list'].append({'block_id':9,'block_label':'number','block_content':'TLL','block_bbox':[0,80,10,100]})
            r2['printed_page_number']='111';r3=copy.deepcopy(r2);r3['blocks'].append({'id':'footer','type':'footer','text':'111'})
            write(run/'raw/reader1_paddle/p001.json',r1);write(run/'raw/reader2_sonnet/p001.json',r2);write(run/'raw/reader2_claude/p001.json',r3)
            review.ExtractionReviewTests().reconcile(run)
            labels=json.loads((run/'stageC/page_labels.json').read_text())
            self.assertEqual(labels['1']['value'],'111');self.assertEqual(labels['1']['candidates']['reader1'],['TLL'])
            chunks=[json.loads(l) for l in (run/'stageC/chunks.jsonl').read_text().splitlines()]
            self.assertTrue(all(c['printed_page']=='111' for c in chunks if 'printed_page' in c))
            self.assertTrue(all(c['page_label_provenance']['1']['value']=='111' for c in chunks if c.get('page')==1))

    def test_malformed_optional_reader_does_not_crash_chunking(self):
        with tempfile.TemporaryDirectory() as t:
            run=Path(t);_,second=fixture(run);second['printed_page_number']='111'
            write(run/'raw/reader2_sonnet/p001.json',second)
            third=run/'raw/reader2_claude/p001.json';third.parent.mkdir();third.write_text('{"blocks": [')
            review.ExtractionReviewTests().reconcile(run)
            label=json.loads((run/'stageC/page_labels.json').read_text())['1']
            self.assertEqual((label['value'],label['verification']),('111','single_reader'))
            self.assertIsNone(label['reader3_sha256'])

    def test_incidental_transcription_keeps_its_context_and_pixel_binding(self):
        from reviewed_text import pixel_sha
        with tempfile.TemporaryDirectory() as t:
            run=Path(t);fixture(run);(run/'pages').mkdir();Image.new('RGB',(100,100),'white').save(run/'pages/p001.png')
            write(run/'manifest/reviewed_text.json',[{'id':'photo','page':1,'bbox':[0,0,50,50],'text':'40','context':'Incidental advertisement inside a photograph; no financial unit stated.',
                  'reason':'Visible numeral missing from OCR','method':'visual_transcription','pixel_sha256':pixel_sha(run/'pages/p001.png')}])
            review.ExtractionReviewTests().reconcile(run)
            chunks=[json.loads(l) for l in (run/'stageC/chunks.jsonl').read_text().splitlines()]
            c=next(c for c in chunks if 'reviewed:photo' in c['source_units'])
            self.assertIn('Reviewer source context: Incidental advertisement',c['text'])
            self.assertTrue(c['text'].endswith('\n40'));self.assertIsNone(c.get('unit'))


if __name__=='__main__':unittest.main()
