"""Runtime checks for selection and source-context guards. No external services."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock,patch

from test_correctness import P, function
from budget import SliceLedger


class Entrypoints(unittest.TestCase):
    def test_charge_selection_and_switch_back(self):
        with tempfile.TemporaryDirectory() as temp,patch.dict(os.environ,DAILY_CAP_USD='0',
                ANSWER_BUDGET_USD='.5',SLICE_BUDGET_USD='2'):
            root=Path(temp).resolve()
            launch=root/'case-a/documents/01'
            second=root/'case-b/documents/02'
            original=root/'private-launch-ledger'
            expected=root/'.budgets'/('b'*64+'.jsonl')
            for run in (launch,second):
                (run.parent.parent/'receipts').mkdir(parents=True)
                (run.parent.parent/'receipts/process_email.json').write_text(
                    json.dumps(dict(email=dict(sha256=run.parent.parent.name[-1]*64))))
            documents=Mock()
            select=function('select_document','ui_server.py',dict(RUN=launch,LAUNCH_RUN=launch,
                LAUNCH_LEDGER=original,conn=Mock(),multi=Mock(),db=Mock(),tools=Mock(),documents=documents,
                jl=lambda p:[],PAGE_SIZE={},IMG_CACHE={},_PDF={},Path=Path,os=os))
            for run,path in ((second,expected),(launch,original)):
                documents.resolve.return_value={'run_path':str(run)}
                select({'case_id':[run.parent.parent.name]})
                ledger=SliceLedger()
                self.assertEqual(ledger.path,path)
                ticket=ledger.reserve('answer','q',.05,'mock','question')
                ledger.settle(ticket,.01)
                self.assertEqual(len(path.read_text().splitlines()),2)

    def test_context_missing_never_assumes_historical_labels(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/'manifest').mkdir()
            (root/'manifest/pages.csv').write_text('page,status\n')
            result=subprocess.run([sys.executable,str(P/'c1_label_chunk.py'),'--run',tmp,
                '--recon',str(root/'recon'),'--out',str(root/'out')],capture_output=True,text=True)
            self.assertNotEqual(result.returncode,0)
            self.assertIn('document_context.json required',result.stderr)
            self.assertFalse((root/'out/chunks.jsonl').exists())
