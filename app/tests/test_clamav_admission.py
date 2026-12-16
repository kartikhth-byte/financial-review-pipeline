"""Both intake types use the same executable admission stage; cloud calls are absent."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch,Mock
from test_correctness import P,write,invoke
from test_uploads import fake_clamav,pdf_bytes,create_job,admit_fixture
import upload_jobs as J
import upload_worker as W
from admission_inputs import inventory


class SharedAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.jobs=J.Jobs(self.root/'uploads');self.job=create_job(self.jobs)
        self.run,self.source=W.prepare(self.job,self.job['files'][0],self.jobs.folder(self.job['id']))
    def tearDown(self):self.tmp.cleanup()

    def scan(self,mode='clean',**env):
        with patch.dict(os.environ,{**fake_clamav(self.root,mode),**env}):W.scan(self.source,self.run)
        return json.loads((self.run/'receipts/a2_admission.json').read_text())

    def test_direct_pdf_uses_existing_stage_flags_logs_and_receipt(self):
        args=self.root/'arguments.txt'
        receipt=self.scan(TEST_CLAM_ARGS=str(args),CLAM_MAX_FILESIZE='123M',CLAM_MAX_SCANSIZE='456M')
        flags=args.read_text().splitlines()
        self.assertIn('--max-filesize=123M',flags);self.assertIn('--max-scansize=456M',flags)
        for flag in ('--fail-if-cvd-older-than=7','--alert-exceeds-max=yes','--alert-encrypted=yes','--scan-pdf=yes','--scan-mail=yes'):self.assertIn(flag,flags)
        self.assertEqual(flags[-1],str(self.source))
        self.assertEqual(receipt['status'],'ok');self.assertEqual(receipt['scan_exit'],0)
        self.assertTrue(receipt['freshclam_ok']);self.assertEqual(receipt['scanner'],'Synthetic ClamAV fixture')
        self.assertEqual(receipt['admitted'],[{'file':'source.pdf','sha256':J.digest(self.source)}])
        for name in ('a2_admission.log','clamscan.log','clamscan_version.txt','freshclam.log'):self.assertTrue((self.run/'logs'/name).exists())

    def test_legacy_email_and_pdf_with_spaces_and_colons_use_same_stage(self):
        run=self.root/'legacy intake';(run/'input').mkdir(parents=True);(run/'staging').mkdir()
        email=run/'input/mail: review.eml';pdf=run/'staging/report: annual.pdf'
        email.write_bytes(b'Subject: test\n\nSynthetic email');pdf.write_bytes(pdf_bytes())
        write(run/'receipts/a1_intake.json',{'status':'ok','input':{'file':email.name,'sha256':J.digest(email)},'attachments':[{'staged_as':pdf.name,'sha256':J.digest(pdf)}]})
        result=invoke('a2_scan.py',run=run,env=fake_clamav(self.root))
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        receipt=json.loads((run/'receipts/a2_admission.json').read_text())
        self.assertEqual(receipt['status'],'ok');self.assertEqual(len(receipt['verdicts']),2)
        self.assertEqual(receipt['admitted'],[{'file':pdf.name,'sha256':J.digest(pdf)}])
        self.assertEqual((run/'admitted'/pdf.name).read_bytes(),pdf_bytes())

    def test_failed_rescan_revokes_admission_and_preserves_original_bytes(self):
        original=self.source.read_bytes();self.scan()
        with self.assertRaises(W.Blocked) as exc:self.scan('malware')
        self.assertEqual(exc.exception.status,'quarantined')
        self.assertEqual(self.source.read_bytes(),original)
        self.assertFalse((self.run/'admitted/source.pdf').exists())
        self.assertEqual((self.run/'quarantine/source.pdf').read_bytes(),original)
        self.assertEqual(json.loads((self.run/'receipts/a2_admission.json').read_text())['status'],'held')

    def test_stale_definitions_limit_or_no_verdict_cannot_be_admitted(self):
        for mode,status in [('stale','blocked_scanner'),('limit','quarantined'),('missing_result','held_integrity')]:
            with self.subTest(mode=mode),self.assertRaises(W.Blocked) as exc:self.scan(mode)
            self.assertEqual(exc.exception.status,status);self.assertFalse((self.run/'admitted/source.pdf').exists())

    def test_changed_input_during_scan_is_held_despite_ok_verdict(self):
        with self.assertRaises(W.Blocked) as exc:self.scan('changed')
        self.assertEqual(exc.exception.status,'held_integrity')
        self.assertFalse((self.run/'admitted/source.pdf').exists())

    def test_post_admission_corruption_revokes_receipt_before_preview_or_parsing(self):
        def corrupt_after_stage(*args,**kwargs):
            admit_fixture(self.source,self.run)
            (self.run/'admitted/source.pdf').write_bytes(b'changed after admission')
            return Mock(returncode=0,stdout='',stderr='')
        with patch.object(W.subprocess,'run',side_effect=corrupt_after_stage),self.assertRaises(W.Blocked) as exc:W.scan(self.source,self.run)
        self.assertEqual(exc.exception.status,'held_integrity')
        self.assertEqual(json.loads((self.run/'receipts/a2_admission.json').read_text())['status'],'held')

    def test_failed_signature_refresh_is_recorded_but_current_definitions_can_scan(self):
        receipt=self.scan(TEST_FRESHCLAM_EXIT='1')
        self.assertEqual(receipt['status'],'ok');self.assertFalse(receipt['freshclam_ok'])

    def test_missing_scanner_does_not_try_to_install_or_use_old_verdicts(self):
        self.scan()
        tools=self.root/'no-scanner';tools.mkdir();(tools/'bash').symlink_to('/bin/bash')
        (tools/'dirname').symlink_to('/usr/bin/dirname')
        # No clamscan/freshclam/apt/brew in PATH. Python is selected by its absolute path.
        with patch.dict(os.environ,PATH=str(tools)),self.assertRaises(W.Blocked) as exc:W.scan(self.source,self.run)
        self.assertEqual(exc.exception.status,'blocked_scanner')
        receipt=json.loads((self.run/'receipts/a2_admission.json').read_text())
        self.assertEqual(receipt['scan_exit'],2);self.assertFalse((self.run/'admitted/source.pdf').exists())
        self.assertIn('unavailable',(self.run/'logs/clamscan.log').read_text())

    def test_input_inventory_rejects_traversal_and_extra_direct_attachments(self):
        intake=json.loads((self.run/'receipts/a1_intake.json').read_text())
        for name in ('../source.pdf','/tmp/source.pdf','source\n.pdf','nested/source.pdf'):
            with self.subTest(name=name),self.assertRaises(ValueError):inventory(self.run,{**intake,'input':{**intake['input'],'file':name}})
        with self.assertRaises(ValueError):inventory(self.run,{**intake,'attachments':[{}]})

    def test_inventory_preserves_run_path_spelling_for_scanner_verdicts(self):
        alias=self.root/'run-alias';alias.symlink_to(self.run,target_is_directory=True)
        intake=json.loads((self.run/'receipts/a1_intake.json').read_text())
        paths=inventory(alias,intake)
        self.assertEqual(paths[0][0],alias/'input/source.pdf')

    def test_scanner_failure_stops_batch_before_any_pdf_parser(self):
        with patch.dict(os.environ,fake_clamav(self.root,'stale')),patch.object(W,'existing',return_value=False),patch.object(W,'preflight_pdf') as parse,patch.object(W,'pipeline') as downstream:
            result=W.work(self.jobs,self.job['id'])
        parse.assert_not_called();downstream.assert_not_called()
        self.assertEqual(result['files'][0]['status'],'blocked_scanner')
        receipt=json.loads((self.run/'receipts/a2_admission.json').read_text())
        self.assertEqual(receipt['scanner'],'Synthetic ClamAV fixture');self.assertEqual(receipt['scan_exit'],2)


class PerFileAdmissionTests(unittest.TestCase):
    """Audit H46: one bad attachment is quarantined alone; the clean ones continue and are listed."""
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        run=self.run=self.root/'email';(run/'input').mkdir(parents=True);(run/'staging').mkdir()
        self.email=run/'input/thread.eml';self.email.write_bytes(b'Subject: test\n\nSynthetic email')
        self.good=run/'staging/001_good.pdf';self.bad=run/'staging/002_bad.pdf';self.doc=run/'staging/003_sheet.xlsx'
        self.good.write_bytes(pdf_bytes());self.bad.write_bytes(pdf_bytes()+b'%bad');self.doc.write_bytes(b'PK\x03\x04data')
        write(run/'receipts/a1_intake.json',{'status':'ok','input':{'file':self.email.name,'kind':'email','sha256':J.digest(self.email)},
              'attachments':[{'staged_as':p.name,'sha256':J.digest(p)} for p in (self.good,self.bad,self.doc)]})
    def tearDown(self):self.tmp.cleanup()
    def scan(self,mode='clean',**env):
        result=invoke('a2_scan.py',run=self.run,env={**fake_clamav(self.root,mode),**env})
        return result.returncode,json.loads((self.run/'receipts/a2_admission.json').read_text())

    def test_one_infected_attachment_is_quarantined_alone(self):
        code,rc=self.scan(TEST_CLAM_INFECTED='002_bad')
        self.assertEqual((code,rc['status']),(0,'ok'))
        self.assertEqual({a['file'] for a in rc['admitted']},{'001_good.pdf','003_sheet.xlsx'})
        self.assertEqual([q['file'] for q in rc['quarantined']],['002_bad.pdf'])
        self.assertIn('FOUND',rc['quarantined'][0]['reason'])
        self.assertFalse((self.run/'admitted/002_bad.pdf').exists());self.assertTrue((self.run/'quarantine/002_bad.pdf').exists())

    def test_infected_email_file_holds_everything(self):
        code,rc=self.scan(TEST_CLAM_INFECTED='thread.eml')
        self.assertEqual(rc['status'],'held');self.assertNotEqual(code,0)
        self.assertEqual(list((self.run/'admitted').glob('*')) if (self.run/'admitted').exists() else [],[])

    def test_scanner_error_or_missing_result_holds_everything(self):
        for mode in ('error','missing_result'):
            with self.subTest(mode=mode):
                code,rc=self.scan(mode)
                self.assertEqual(rc['status'],'held')

    def test_email_without_attachments_is_admitted(self):
        write(self.run/'receipts/a1_intake.json',{'status':'ok','input':{'file':self.email.name,'kind':'email','sha256':J.digest(self.email)},'attachments':[]})
        code,rc=self.scan()
        self.assertEqual((code,rc['status'],rc['admitted']),(0,'ok',[]))
