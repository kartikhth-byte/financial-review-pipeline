#!/usr/bin/env python3
"""Shared ClamAV stage for email intake and PDF uploads; uses the installed setup."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
from admission_inputs import inventory, write_message_bodies
import admission_residual as R
from common import D, RUN, require, sha256_file, write_receipt, prepare_run

if __name__ == "__main__":
    prepare_run()


def residual_scan(options,inputs,code,log,capture):
    """If the email file and some attachments were flagged, rescan the email with exactly those attachments emptied."""
    (D['logs']/'residual_scan.json').unlink(missing_ok=True)
    if code!=1:return
    container=inputs[:1]  # the email file itself (message bodies are scanned as their own inputs, never cleared this way)
    container=[path for path,_,_ in container]
    flagged={sha256_file(path) for path,_,attachment in inputs if attachment and R.verdict(log,path).endswith('FOUND')}
    if len(container)!=1 or not flagged or not R.verdict(log,container[0]).endswith('FOUND'):return
    target=D['logs']/'residual_scan_copy.eml'
    removed=R.build(container[0],flagged,target)
    rcode,rlog=capture(options+[str(target)],300)
    R.record(D['logs'],{'container':container[0].name,'container_sha256':sha256_file(container[0]),'residual':target.name,
                        'flagged_attachment_sha256':sorted(flagged),'removed':removed,'scan_exit':rcode,
                        'verdict':R.verdict(rlog,target),'log':rlog})


def execute():
    intake=require('a1_intake')
    write_receipt('a2_admission','running')
    write_message_bodies(RUN)
    inputs=inventory(RUN,intake)
    scanner=shutil.which('clamscan')
    updater=shutil.which('freshclam')

    def capture(command,timeout):
        try:
            result=subprocess.run(command,capture_output=True,text=True,timeout=timeout)
            return result.returncode,result.stdout+result.stderr
        except subprocess.TimeoutExpired:return 2,'Scanner command exceeded its time limit.\n'
        except OSError as error:return 2,'Scanner command could not run: '+type(error).__name__+'\n'

    # Freshclam uses the app's existing machine configuration and database.
    # An update failure alone does not reject a current database; clamscan's
    # seven-day age check below remains mandatory, as in the original stage.
    if scanner and updater:
        update_code,update_log=capture([updater,'--stdout'],180)
    else:update_code,update_log=2,'ClamAV or freshclam is unavailable; use the existing app setup.\n'
    (D['logs']/'freshclam.log').write_text(update_log+f'\nfreshclam_exit={update_code}\n')
    if scanner:
        version_code,version=capture([scanner,'--version'],15)
        if version_code:version='ClamAV version unavailable\n'
        options=[scanner,'--stdout',
            '--max-filesize='+os.environ.get('CLAM_MAX_FILESIZE','400M'),
            '--max-scansize='+os.environ.get('CLAM_MAX_SCANSIZE','1000M'),
            '--max-recursion=30','--max-files=100000','--fail-if-cvd-older-than=7',
            '--alert-exceeds-max=yes','--alert-encrypted=yes','--scan-mail=yes','--scan-pdf=yes']
        code,log=capture(options+[str(path) for path,_,_ in inputs],300)
        residual_scan(options,inputs,code,log,capture)
    else:code,log,version=2,'ClamAV scanner is unavailable in PATH.\n','ClamAV unavailable\n'
    (D['logs']/'clamscan_version.txt').write_text(version)
    (D['logs']/'clamscan.log').write_text(log+f'\nclamscan_exit={code}\n')
    return subprocess.call([sys.executable,str(Path(__file__).with_name('a2_admit.py'))])


if __name__=='__main__':sys.exit(execute())
