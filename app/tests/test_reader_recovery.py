import hashlib,json,tempfile,unittest
from pathlib import Path
from test_correctness import fixture,write,invoke,P
from reader_selection import load_selected,sha
from reviewed_text import load,pixel_sha
import lib_read as L
from PIL import Image

class RecoveryTests(unittest.TestCase):
    def test_selection_is_hash_bound_and_does_not_double_vote(self):
        with tempfile.TemporaryDirectory() as t:
            run=Path(t);r1,r2=fixture(run)
            write(run/'raw/reader2_claude/p001.json',r2)
            write(run/'raw/reader2_claude/p001.meta.json',{'model':'alternate'})
            entry={'path':'raw/reader2_claude/p001.json','sha256':sha(run/'raw/reader2_claude/p001.json'),'original_sha256':sha(run/'raw/reader2_sonnet/p001.json'),'model':'alternate','reason':'incomplete original'}
            write(run/'manifest/reader_selection.json',{'1':entry})
            self.assertEqual(load_selected(run,1)[0],r2)
            result=invoke('b1_reconcile.py','--run',run,'--out',run/'stageB')
            self.assertEqual(result.returncode,0,result.stderr)
            cells=[json.loads(x) for x in (run/'stageB/canonical/cells.jsonl').read_text().splitlines()]
            self.assertFalse(any(c['status']=='only_r2_confirmed_r3' for c in cells))
            write(run/'raw/reader2_claude/p001.json',{})
            with self.assertRaisesRegex(ValueError,'hash mismatch'):load_selected(run,1)

    def test_small_omission_is_not_discarded_as_mostly_matching(self):
        with tempfile.TemporaryDirectory() as t:
            run=Path(t);r1,r2=fixture(run)
            r1['parsing_res_list'][2]['block_content']='Government should undertake value for money reviews in the years between spending reviews.'
            r2['blocks']=[{'id':'b','type':'paragraph','text':'Government should undertake thematic value for money reviews in the years between spending reviews.'}]
            write(run/'raw/reader1_paddle/p001.json',r1);write(run/'raw/reader2_sonnet/p001.json',r2)
            result=invoke('b1_reconcile.py','--run',run,'--out',run/'stageB');self.assertEqual(result.returncode,0,result.stderr)
            missing=[json.loads(l) for l in (run/'stageB/canonical/missing_in_r1.jsonl').read_text().splitlines()]
            self.assertEqual(missing[0]['text'],r2['blocks'][0]['text'])

    def test_layout_markers_do_not_create_false_disagreement(self):
        self.assertEqual(L.best_wer(L.comparison_text('• National Wealth Fund – Loan Investments.'),L.comparison_text('National Wealth Fund – Loan Investments.')),0)
        self.assertEqual(L.comparison_text('$ ^{*} $ Same impact on core department.'),'Same impact on core department.')
        a='31 March 2024 > Departmental Group (Restated)73'
        b='31 March 2024 > Departmental Group (Restated) $ ^{{73}} $'
        self.assertEqual(L.header_tokens(a),L.header_tokens(b))
        self.assertNotEqual(L.header_tokens(a),L.header_tokens('31 March 2024 > Core Department (Restated)73'))
        self.assertNotEqual(L.header_tokens(a),L.header_tokens('31 March 2025 > Departmental Group (Restated)73'))
        self.assertEqual(L.source_text('• Amount £12m (Restated)73'),'• Amount £12m (Restated)73')

    def test_chart_series_and_uncertainty_are_not_lost(self):
        d={'figures':[{'block_id':'chart','title':'Balances','datapoints':[{'label':'Assets','raw_value':'10','series':'2023'},{'label':'Assets','raw_value':'10','series':'2024'}]}]}
        a,b=L.figure_records(d)
        self.assertEqual(a['figure_title'],'Balances');self.assertFalse(L.same_datapoint(a,b))
        self.assertTrue(L.same_datapoint(a,a))
        d['uncertain']=[{'where':'chart','reason':'unreadable'}]
        self.assertFalse(L.same_datapoint(a,L.figure_records(d)[0]))

    def test_chart_chunks_isolate_disputed_points_and_keep_units(self):
        with tempfile.TemporaryDirectory() as t:
            run=Path(t);fixture(run)
            result=invoke('b1_reconcile.py','--run',run,'--out',run/'stageB');self.assertEqual(result.returncode,0,result.stderr)
            points=[{'page':1,'label':'Assets','value':'12','series':'2025','figure_title':'Figure 1 (£bn)','status':status} for status in ['agreed_r2_r3','disagree_r2_r3']]
            (run/'stageB/canonical/datapoints.jsonl').write_text('\n'.join(json.dumps(d) for d in points))
            result=invoke('c1_label_chunk.py','--run',run,'--recon',run/'stageB','--out',run/'stageC');self.assertEqual(result.returncode,0,result.stderr)
            chunks=[json.loads(l) for l in (run/'stageC/chunks.jsonl').read_text().splitlines()]
            charts=[c for c in chunks if c['kind']=='figure']
            self.assertEqual(len(charts),2);self.assertEqual({c['verification'] for c in charts},{'two_readers','UNRESOLVED'})
            self.assertTrue(all(len(c['source_units'])==len(c['datapoints'])==1 for c in charts))
            self.assertTrue(all('Figure 1 (£bn)' in c['text'] and '2025' in c['text'] for c in charts))

    def test_reviewed_text_rejects_changed_pixels_and_changed_source(self):
        with tempfile.TemporaryDirectory() as t:
            run=Path(t);(run/'pages').mkdir();image=run/'pages/p001.png';Image.new('RGB',(30,30),'white').save(image)
            raw=run/'raw/reader2_claude/p001.json';write(raw,{'blocks':[{'id':'b','text':'Actual words'}]})
            entry={'id':'one','page':1,'bbox':[0,0,30,30],'text':'Actual words','reason':'visually checked','method':'saved_reader_block','reader_path':str(raw.relative_to(run)),'reader_sha256':sha(raw),'block_id':'b','pixel_sha256':pixel_sha(image)}
            write(run/'manifest/reviewed_text.json',[entry]);self.assertEqual(load(run)[0]['text'],'Actual words')
            entry['text']='Invented words';write(run/'manifest/reviewed_text.json',[entry])
            with self.assertRaisesRegex(ValueError,'exactly'):load(run)
            entry['text']='Actual words';write(run/'manifest/reviewed_text.json',[entry]);Image.new('RGB',(30,30),'black').save(image)
            with self.assertRaisesRegex(ValueError,'pixels differ'):load(run)

    def test_recovered_text_survives_chunking(self):
        with tempfile.TemporaryDirectory() as t:
            run=Path(t);fixture(run);(run/'pages').mkdir();Image.new('RGB',(30,30),'white').save(run/'pages/p001.png')
            write(run/'manifest/reviewed_text.json',[{'id':'reviewed-note','page':1,'bbox':[0,0,30,30],'text':'Recovered note for retrieval','reason':'source verified','method':'visual_transcription','pixel_sha256':pixel_sha(run/'pages/p001.png')}])
            result=invoke('b1_reconcile.py','--run',run,'--out',run/'stageB');self.assertEqual(result.returncode,0,result.stderr)
            result=invoke('c1_label_chunk.py','--run',run,'--recon',run/'stageB','--out',run/'stageC');self.assertEqual(result.returncode,0,result.stderr)
            chunks=[json.loads(x) for x in (run/'stageC/chunks.jsonl').read_text().splitlines()]
            hits=[c for c in chunks if 'reviewed:reviewed-note' in c['source_units']]
            self.assertEqual(len(hits),1);self.assertEqual(hits[0]['verification'],'visual_review')
            self.assertIn('Recovered note',hits[0]['text']);self.assertIn('pixel_sha256',hits[0]['correction'])
            Image.new('RGB',(30,30),'black').save(run/'pages/p001.png')
            failed=invoke('b1_reconcile.py','--run',run,'--out',run/'stageB')
            self.assertNotEqual(failed.returncode,0)
            self.assertNotEqual(json.loads((run/'receipts/b1_reconcile.json').read_text())['status'],'ok')
