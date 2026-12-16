#!/usr/bin/env python3
"""Admit only explicitly clean, hash-matching files from the shared ClamAV stage.

Per-file verdicts: one infected, encrypted or over-limit attachment is quarantined on its own
and the clean files continue (listed). The whole input is held only when the scanner itself
failed, or when the email file (the container of everything else) is not confirmed clean.
A direct PDF upload has a single input, so it is admitted or held as a whole.
"""
import json
import re
import shutil
import sys
from admission_inputs import inventory
from common import D, RUN, sha256_file, write_receipt, require, prepare_run

if __name__ == "__main__":
    prepare_run()

log=(D['logs']/'clamscan.log').read_text()
version=(D['logs']/'clamscan_version.txt').read_text().strip()
fresh=(D['logs']/'freshclam.log').read_text()
exit_lines=re.findall(r'^clamscan_exit=(\d+)$',log,re.M)
code=int(exit_lines[0]) if len(exit_lines)==1 else -1
intake=require('a1_intake');inputs=inventory(RUN,intake)
direct=intake['input'].get('kind')=='pdf_upload'
verdicts=[]
for path,expected,is_attachment in inputs:
    prefix=str(path)+': '
    results=[line[len(prefix):] for line in log.splitlines() if line.startswith(prefix)]
    verdict=results[0] if len(results)==1 else 'NO UNIQUE RESULT (not confirmed clean)'
    actual=sha256_file(path)
    clean=verdict=='OK' and actual==expected
    reason=None if clean else ('source hash changed after intake' if actual!=expected else
                               'scanner alert: '+verdict if verdict.endswith('FOUND') else 'scanner did not explicitly confirm this file clean')
    verdicts.append({'file':path.name,'verdict':verdict,'clean':clean,'sha256':actual,'attachment':is_attachment,'reason':reason})


def hold(reason,reason_code):
    quarantined=[]
    for path,_,is_attachment in inputs:
        if is_attachment:
            (D['admitted']/path.name).unlink(missing_ok=True)
            shutil.copy2(path,D['quarantine']/path.name);quarantined.append(path.name)
    write_receipt('a2_admission','held',reason=reason,reason_code=reason_code,scanner=version,scan_exit=code,
                  signature_max_age_days=7,verdicts=verdicts,quarantined=quarantined,
                  freshclam_ok='freshclam_exit=0' in fresh)
    sys.exit(1)


if code not in (0,1):
    hold({2:'scanner error'}.get(code,f'clamscan exit {code}'),'blocked_scanner')
def signature(verdict):
    return verdict[:-len(' FOUND')].strip() if verdict.endswith(' FOUND') else None


# With mail scanning, ClamAV also flags the email file when an attachment inside it is infected. That alert
# is cleared only by a residual scan (a2_scan): the email rescanned with exactly the flagged attachments
# emptied must be explicitly clean, and the removed parts must be exactly those flagged attachments.
# Equal signature names alone never clear it; any other container alert holds the whole email.
residual_path=D['logs']/'residual_scan.json'
residual=json.loads(residual_path.read_text()) if residual_path.exists() else None
flagged={v['sha256']:v['file'] for v in verdicts if v['attachment'] and v['verdict'].endswith('FOUND')}
for v in verdicts:
    if v['attachment'] or not v['verdict'].endswith('FOUND'):continue
    if not residual or residual.get('container')!=v['file'] or residual.get('container_sha256')!=v['sha256']:
        v['reason']='the email file has a scanner alert and no residual scan shows the rest of it is clean';continue
    removed={r['sha256'] for r in residual.get('removed',[])}
    # every attachment part carrying flagged bytes (duplicates included) must have been removed, and nothing else
    from collections import Counter
    # every attachment part of the email, duplicates included (the intake manifest); a run without one uses the
    # staged attachments listed in the intake receipt
    manifest=(json.loads((D['manifest']/'attachments.json').read_text()) if (D['manifest']/'attachments.json').exists()
              else (json.loads((D['receipts']/'a1_intake.json').read_text()).get('attachments') or []))
    expected=Counter(a['sha256'] for a in manifest if a.get('sha256') in flagged)
    removed_count=Counter(r['sha256'] for r in residual.get('removed',[]))
    if (residual.get('scan_exit')==0 and residual.get('verdict')=='OK' and removed==set(flagged) and removed_count==expected
            and set(residual.get('flagged_attachment_sha256',[]))==set(flagged)):
        v.update(clean=True,explained_by=sorted(flagged.values()),residual_scan='OK',
                 reason='the email rescanned with only the flagged attachments removed is clean; those attachments are quarantined on their own')
    else:
        v.update(residual_scan=residual.get('verdict'),
                 reason='the email still has a scanner alert with the flagged attachments removed (for example in its body), or the removed parts do not match: '+str(residual.get('verdict')))
container=[v for v in verdicts if not v['attachment']]
if direct:
    if not all(v['clean'] for v in verdicts):
        hold('malware or limit alert FOUND' if code==1 else 'source hash changed or scanner did not explicitly confirm every input clean',
             'quarantined' if code==1 else 'held_integrity')
elif not all(v['clean'] for v in container):
    hold('the email file itself is not confirmed clean, so nothing inside it is admitted','quarantined' if code==1 else 'held_integrity')
if code==1 and all(v['clean'] for v in verdicts if not v.get('explained_by')) and not any(not v['clean'] for v in verdicts if v['attachment']):
    hold('scanner reported an alert that is not attributed to a single file','held_integrity')

admitted=[];quarantined=[]
for (path,expected,is_attachment),v in zip(inputs,verdicts):
    if not is_attachment:continue
    target=D['admitted']/path.name
    if v['clean']:
        shutil.copy2(path,target)
        if sha256_file(target)==expected:
            admitted.append({'file':path.name,'sha256':expected});continue
        target.unlink(missing_ok=True);v.update(clean=False,reason='admission copy readback differs from source')
    target.unlink(missing_ok=True)
    shutil.copy2(path,D['quarantine']/path.name)
    quarantined.append({'file':path.name,'sha256':v['sha256'],'reason':v['reason']})
if direct and not admitted:
    hold('admission copy readback differs from source','held_integrity')
write_receipt('a2_admission','ok',scanner=version,scan_exit=code,signature_max_age_days=7,
              freshclam_ok='freshclam_exit=0' in fresh,verdicts=verdicts,admitted=admitted,quarantined=quarantined,
              summary=f'{len(admitted)} file(s) admitted, {len(quarantined)} quarantined with reasons')
