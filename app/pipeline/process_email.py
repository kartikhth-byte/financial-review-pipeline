#!/usr/bin/env python3
"""One email in, every part accounted for, every readable document stored and verified. $0: no model calls.

    python3 pipeline/process_email.py --eml thread.eml --root runs/

Layout (case = this email):
  <root>/<case_id>/                  intake, MIME inventory, admission (one ClamAV scan for everything)
  <root>/<case_id>/documents/thread  the email thread as its own document (messages M1..Mn)
  <root>/<case_id>/documents/NN      one folder per attachment that is read
Every stored id is qualified as <case_id>/<document_id>::<local id>, so page 5 of one file never
meets page 5 of another, and a second email never touches the first.

Text PDFs are read from their text layer and checked against OCR (t1_text_layer.py). A PDF with
pages that need OCR is held for the OCR readers (paid; not run here) and listed with the pages.
Anything not read (unsupported type, quarantined, empty, duplicate) is listed with its reason.
Re-running the same email resumes and changes nothing that already verified.
"""
import argparse
import csv
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import documents  # noqa: E402


def sha(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''): h.update(b)
    return h.hexdigest()


def write_json(path, value):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp'); tmp.write_text(json.dumps(value, indent=1, ensure_ascii=False)); tmp.replace(path)


def read_json(path, default=None):
    try: return json.loads(Path(path).read_text())
    except (OSError, ValueError): return default


def stage(name, args, run, log_dir, extra_env=None, *, pass_fds=()):
    """Allow only offline parser settings and stage-specific database access."""
    from upload_jobs import offline_environment
    env = offline_environment(database=name in ('c2_store', 'c2_verify'))
    env['PIPELINE_RUN'] = str(run)
    if name=='t0_layout': env.pop('PYTHONPATH', None)
    if set(extra_env or {}) - {'TOOLS_PY','PIPELINE_LOCAL_OCR'}:
        raise ValueError('unsupported parser environment')
    env.update(extra_env or {})
    t0 = time.time()
    log = Path(log_dir) / f'{name}.log'; log.parent.mkdir(parents=True, exist_ok=True)
    with log.open('w') as out:
        code = subprocess.call([str(a) for a in args], cwd=HERE, env=env, stdout=out, stderr=subprocess.STDOUT, pass_fds=pass_fds)
    print(f'  {name:<16} exit {code}  {time.time() - t0:5.1f}s', flush=True)
    if name=='t1_text_layer' and (code==75 or (Path(run)/'receipts/pod_stop_required.json').exists()):
        sys.exit('STOP: cannot confirm RunPod termination. Inspect the slice ledger immediately.')
    return code


def thread_chunks(thread, subject, case_id):
    chunks = []
    n = len(thread)
    for m in thread:
        when = m['sent'] or (f"{m.get('sent_raw') or 'no date'} ({m.get('sent_status')}: not converted to UTC"
                             + (f"; possible readings: {', '.join(m['sent_readings'])}" if m.get('sent_readings') else '')
                             + (f"; possible UTC times: {', '.join(m['sent_candidates_utc'])}" if m.get('sent_candidates_utc') else '') + ')')
        recips = ' | '.join(x for x in [f"to {m['to']}" if m.get('to') else None, f"cc {m['cc']}" if m.get('cc') else None,
                                         f"bcc {m['bcc']}" if m.get('bcc') else None,
                                         f"reply-to {m['reply_to']}" if m.get('reply_to') else None] if x)
        how = {'top': 'top of the email', 'email_headers': 'email headers'}.get(m.get('split_marker'), m.get('split_marker'))
        head = (f"Email {m['msg_key']} (message {m['chronological_order']} of {n}{', LATEST (top of the email)' if m.get('is_latest') else ''})"
                f" | sent {when} | from {m.get('from') or 'unknown sender'} | {recips or 'recipients not shown'} | subject {m.get('subject') or '(none)'}"
                f" | found as: {how}")
        text = head + '\n' + (m['body'] or '(empty message body)')
        cid = f"email_message:{m['msg_key']}:{hashlib.sha256((text + '|' + m['message_id']).encode()).hexdigest()[:16]}"
        chunks.append({'chunk_id': cid, 'kind': 'email_message', 'text': text, 'msg_key': m['msg_key'], 'sent': m['sent'],
                       'sent_raw': m.get('sent_raw'), 'sent_status': m.get('sent_status'), 'order_basis': m.get('order_basis'),
                       'is_latest': bool(m.get('is_latest')), 'from': m.get('from'), 'to': m.get('to'), 'cc': m.get('cc'), 'bcc': m.get('bcc'),
                       'reply_to': m.get('reply_to'), 'sent_candidates_utc': m.get('sent_candidates_utc'), 'sent_readings': m.get('sent_readings'),
                       'source_ref': f"email {m['msg_key']} ({m.get('from') or 'unknown'}, {m['sent'] or m.get('sent_raw')})",
                       'section': None, 'entity': None, 'source_units': [m['message_id']]})
    return chunks


MAX_NAME = 240


def display_name(filename):
    """Storage accepts names of 1-240 characters. Longer names are shortened in the middle, keeping the extension;
    the full original filename stays in the manifest and receipt."""
    name = (filename or '').strip() or 'attachment'
    if len(name) <= MAX_NAME: return name
    stem, dot, ext = name.rpartition('.')
    tail = (dot + ext) if dot and len(ext) <= 10 else ''
    return (name[:len(name) - len(tail)])[:MAX_NAME - len(tail) - 1] + '…' + tail


def store_and_verify(run, case_id, case_name, document_id, document_name, logs, *, pass_fds=()):
    """c2_store (hidden until verified), independent c2_verify, then mark ready. Idempotent."""
    context=read_json(run/'manifest/document_context.json',{})
    chunks=run/'stageC/chunks.jsonl'
    if chunks.is_file() and (document_id=='thread' or not (run/'receipts/c2_verify.json').exists()):
        from answer_graph.references import prepare_inventory
        prepare_inventory(run,case_id,document_id,document_name,context)
    if stage('c2_store', [sys.executable, 'c2_store.py', '--run', run, '--chunks', run / 'stageC', '--case-id', case_id,
                          '--case-name', case_name, '--document-id', document_id, '--document-name', document_name, '--defer-ready'], run, logs, pass_fds=pass_fds):
        return 'failed', 'storage did not complete; see the c2_store log'
    if stage('c2_verify', [sys.executable, 'c2_verify.py', '--run', run, '--chunks', run / 'stageC',
                           '--pending-case', case_id, '--pending-document', document_id], run, logs, pass_fds=pass_fds):
        return 'failed', 'independent storage verification did not pass; the document stays hidden'
    import db
    with db.connect(raw=True) as conn:
        doc = documents.resolve(conn, case_id, document_id, include_pending=True)
        with conn.transaction(): documents.ready(conn, doc)
    return 'ready', 'stored, indexed, independently verified and published'


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--eml', required=True); ap.add_argument('--root', required=True)
    ap.add_argument('--case-id'); ap.add_argument('--case-name')
    ap.add_argument('--workers', type=int, default=int(os.environ.get('PIPELINE_WORKERS', '2')))
    ap.add_argument('--supervised', action='store_true', help='Blind terminal review before extraction in a dedicated trial root')
    action = ap.add_mutually_exclusive_group()
    action.add_argument('--shadow-model', action='store_true', help='Explicitly enable the budgeted permission reader during review')
    action.add_argument('--extract-approved', action='store_true', help='Process a previously confirmed supervised case')
    a = ap.parse_args()
    eml = Path(a.eml).resolve(); digest = sha(eml)
    root = Path(a.root).resolve()
    marker = root / '.supervised'
    if a.supervised:
        import db
        from email import policy
        from email.parser import BytesParser
        from conversation.shadow import Trial
        if not os.getenv('PIPELINE_DSN') or a.case_id or a.case_name:
            ap.error('Supervision requires an explicit trial database and automatic case identity.')
        if not marker.is_file():
            if a.extract_approved or (root.exists() and any(root.iterdir())):
                ap.error('Use a new, dedicated supervised root.')
            root.mkdir(parents=True,exist_ok=True,mode=0o700)
            marker.touch(exist_ok=False,mode=0o600)
        # Nested mail would otherwise be expanded into the thread at intake.
        from mail_containers import OLE
        with eml.open('rb') as source:
            if source.read(8)==OLE:ap.error('Outlook containers are outside the supervised email trial.')
        envelope = BytesParser(policy=policy.default).parsebytes(eml.read_bytes())
        if any(p.get_content_maintype()=='message' or (p.is_multipart() and
               (p.get_filename() or p.get_content_disposition()=='attachment')) for p in envelope.walk()):
            ap.error('Nested email and multipart attachments are outside the supervised trial.')
        for kind in ('plain','html'):
            body = envelope.get_body(preferencelist=(kind,))
            if body is not None and body.get_filename():
                ap.error('A named attachment cannot supply the trial message body.')
        if a.shadow_model and not all(0 < float(os.getenv(k,'0')) < float('inf')
                                      for k in ('SLICE_BUDGET_USD','RUN_BUDGET_USD')):
            ap.error('Model budget disabled.')
        case_id = 'shadow-'+digest[:32]
        # Supervision never authorizes paid OCR or implied answers.
        os.environ['OCR_BUDGET_USD']='0'
        with db.connect(raw=True) as conn:
            try:
                trial = Trial(conn, root/case_id, digest, a)
                return process(a, eml, digest, case_id, root/case_id, trial)
            except ValueError as error:
                sys.exit('Supervised intake stopped: '+str(error))
    case_id = documents.identifier(a.case_id or f'email-{digest[:24]}')
    if a.extract_approved or a.shadow_model or case_id.startswith('shadow-') or any(
            (folder/'.supervised').exists() for folder in (root,*root.parents)):
        ap.error('Supervised cases require --supervised.')
    return process(a, eml, digest, case_id, root/case_id)


def process(a, eml, digest, case_id, case, trial=None):
    logs = case / 'logs'
    for d in ('input', 'logs', 'receipts'): (case / d).mkdir(parents=True, exist_ok=True)
    existing = [p for p in (case / 'input').iterdir() if p.suffix.lower() in ('.eml','.msg')]
    if trial and len(existing)>1:
        raise ValueError('Ambiguous case input.')
    if existing and sha(existing[0]) != digest:
        sys.exit(f'STOP: {case} already holds a different email; use another --root or --case-id')
    if not existing: shutil.copy2(eml, case / 'input' / eml.name)
    if trial and sha(existing[0] if existing else case/'input'/eml.name) != digest:
        raise ValueError('Email changed while staging.')
    if not trial:
        print(f'== case {case_id}  ({eml.name}, sha256 {digest[:16]}…)', flush=True)

    # A1 intake and A2 admission run once for the whole email
    if (read_json(case / 'receipts/a1_intake.json') or {}).get('status') != 'ok':
        stage('a1_intake', [sys.executable, 'a1_intake.py'], case, logs)
    a1 = read_json(case / 'receipts/a1_intake.json') or {}
    if a1.get('status') != 'ok':
        return finish(case, case_id, a1, None, [], 'failed', a1.get('reason', 'intake failed'))
    if (read_json(case / 'receipts/a2_admission.json') or {}).get('status') != 'ok':
        stage('a2_admission', ['bash', 'a2_scan.sh'], case, logs, {'TOOLS_PY': sys.executable})
    a2 = read_json(case / 'receipts/a2_admission.json') or {}
    if a2.get('status') != 'ok':
        return finish(case, case_id, a1, a2, [], 'held', a2.get('reason', 'admission did not pass'))

    subject = (a1.get('top_headers') or {}).get('subject') or eml.stem
    case_name = a.case_name or f'Email: {subject}'[:240]
    thread = read_json(case / 'manifest/email_thread.json') or []
    results = []
    attachments = read_json(case / 'manifest/attachments.json') or []
    if trial:
        if any(x.get('archive_parent') or x.get('detected_type')=='zip' for x in attachments):
            raise ValueError('Archives are outside the supervised email trial.')
        if not trial.gate(thread, attachments, a1, a2, READ_KINDS):
            return 0 if trial.review_status in ('confirmed','complete') else 3
        # The raw email stays in the admission area. Every reader below
        # requires a per-document decision from the confirmed review.
        write_json(case/'receipts/process_email.json', dict(case_id=case_id, status='held',
                   supervised_revision=trial.revision, proof_pending=True, documents=[]))

    # the thread as its own document
    t = case / 'documents/thread'
    for d in ('input', 'receipts', 'manifest', 'logs', 'stageC'): (t / d).mkdir(parents=True, exist_ok=True)
    source = {'file': eml.name, 'kind': 'email_thread', 'sha256': digest}
    if trial:
        # C2 stores the source bytes in PostgreSQL. Never copy excluded
        # payloads through the raw .eml when publishing the email thread.
        transcript = t/'input/thread.json'
        write_json(transcript, thread)
        source.update(file=transcript.name, sha256=sha(transcript), original_email_sha256=digest)
    elif not (t / 'input' / eml.name).exists():
        shutil.copy2(case / 'input' / eml.name, t / 'input' / eml.name)
    write_json(t / 'receipts/a1_intake.json', {'stage': 'a1_intake', 'status': 'ok', 'source': 'email_thread', 'case_id': case_id,
                                               'input': source})
    write_json(t / 'receipts/a2_admission.json', {'stage': 'a2_admission', 'status': 'ok', 'admitted': [], 'case_admission': 'see case receipts/a2_admission.json',
                                                  'email_verdict': next((v for v in a2.get('verdicts', []) if not v.get('attachment')), None)})
    write_json(t / 'manifest/email_thread.json', thread)
    with (t / 'manifest/pages.csv').open('w', newline='') as fh:
        csv.writer(fh).writerow(['page', 'status', 'rotation_applied', 'orientation_flag'])
    chunks = thread_chunks(thread, subject, case_id)
    (t / 'stageC/chunks.jsonl').write_text(''.join(json.dumps(c, ensure_ascii=False) + '\n' for c in chunks))
    (t / 'stageC/cells_labeled.jsonl').write_text('')
    write_json(t / 'stageC/chunk_summary.json', {'chunks': len(chunks), 'units_total': len(thread),
                                                 'units_missing': len({m['message_id'] for m in thread} - {u for c in chunks for u in c['source_units']})})
    print('== document thread  (' + str(len(thread)) + ' messages)', flush=True)
    status, reason = store_and_verify(t, case_id, case_name, 'thread', f'Email thread: {subject}'[:240], t / 'logs')
    results.append({'document_id': 'thread', 'name': f'Email thread: {subject}', 'kind': 'email_thread', 'messages': len(thread),
                    'chunks': len(chunks), 'status': status, 'reason': reason, 'run': 'documents/thread'})

    # every attachment: read, or listed with the reason it was not
    admitted = {x['file']: x['sha256'] for x in a2.get('admitted', [])}
    quarantined = {(x['file'] if isinstance(x, dict) else x): x for x in a2.get('quarantined', [])}
    verdicts = {v['file']: v for v in a2.get('verdicts', [])}
    for n, att in enumerate(attachments, 1):
        base = {'part': att['part'], 'carrier_message': att.get('carrier_message'), 'name': att['filename'], 'detected_type': att['detected_type'], 'bytes': att['bytes'], 'sha256': att['sha256']}
        for key in ('archive_parent','archive_index','archive_path','archive_entries','archive_issue'):
            if key in att:base[key]=att[key]
        if not att.get('staged_as'):
            results.append({**base, 'status': 'not_read', 'reason': att.get('reason') or att.get('outcome')}); continue
        staged = att['staged_as']
        if staged in quarantined:
            q = quarantined[staged]
            results.append({**base, 'status': 'quarantined', 'reason': (q.get('reason') if isinstance(q, dict) else None) or verdicts.get(staged, {}).get('reason')}); continue
        if att.get('archive_parent') and not any(
            r.get('part')==att['archive_parent'] and r.get('status')=='expanded' for r in results):
            results.append({**base,'status':'not_read','reason':'containing archive not admitted or not expanded'})
            continue
        if staged not in admitted:
            results.append({**base, 'status': 'not_read', 'reason': 'not in the admission receipt'}); continue
        kind = att['detected_type']
        if trial and kind in READ_KINDS:
            from conversation.shadow import file_id
            decision = trial.permissions[file_id(att)]['decision']
            if decision == 'ignore':
                results.append({**base, 'status': 'not_read', 'reason': 'Excluded by operator before extraction'})
                continue
            if decision not in ('consider','limited') or sha(case/'admitted'/staged) != att['sha256']:
                raise ValueError('No matching approval for this attachment.')
        small = kind in IMAGE_KINDS and small_image(case / 'admitted' / staged)
        if small:
            results.append({**base, 'status': 'not_read', 'reason': f'small picture ({small}), the size of a logo, icon or signature image; '
                                                                     f'listed, not sent to the OCR readers (pictures from {MIN_SIDE} pixels on each side are)'}); continue
        if kind == 'zip' and 'archive_entries' not in att and Path(att['filename'] or '').suffix.lower() in ('.xlsx', '.xlsm', '.docx', '.pptx'):
            results.append({**base, 'status': 'not_read', 'reason': 'named like an Office file, but its contents are not a valid Office document '
                                                                     '(damaged or not what the name says); admitted (virus-checked), not read'}); continue
        if kind=='zip':
            problem=att.get('archive_issue')
            results.append({**base,'status':'not_read' if problem else 'expanded',
                'reason':problem or f"archive inventoried, {att['archive_entries']} entries with separate dispositions"})
            continue
        if kind not in READ_KINDS:
            results.append({**base, 'status': 'not_read', 'reason': NOT_READ.get(kind, f"file type '{kind}' is admitted (virus-checked) but has no reader; "
                                                                               'it is listed here so it is not silently ignored')}); continue
        doc_id = ('pdf-' + att['sha256'][:60]) if kind in ('pdf',) + IMAGE_KINDS else f"{kind}-{att['sha256'][:63 - len(kind)]}"
        run = case / 'documents' / f'{n:02d}'
        print(f"== document {n:02d}" if trial else f"== document {n:02d}  {att['filename']}", flush=True)
        if kind == 'pdf':
            outcome = process_pdf(case, run, att, staged, case_id, case_name, doc_id, a2, a.workers)
        elif kind in IMAGE_KINDS:
            outcome = process_image(case, run, att, staged, case_id, case_name, doc_id, a2, a.workers)
        else:
            outcome = process_office(case, run, att, staged, kind, case_id, case_name, doc_id, a2)
        results.append({**base, 'document_id': doc_id, 'run': f'documents/{n:02d}', **outcome})

    overall = 'ok' if all(r['status'] == 'ready' for r in results if r.get('document_id')) else 'partial'
    if any((r.get('archive_issue') and r.get('reason')==r['archive_issue']) or r.get('archive_parent') and r['status']=='not_read'
           and r.get('reason')!='archive directory' and not r.get('reason','').startswith('same bytes as part') for r in results):
        overall='partial'
    return finish(case, case_id, a1, a2, results, overall, None, trial=trial)


IMAGE_KINDS = ('png', 'jpeg', 'tiff', 'gif')
READ_KINDS = ('pdf', 'xlsx', 'docx', 'pptx', 'text') + IMAGE_KINDS
NOT_READ = {
    'ole_office': 'old binary Office format (.doc, .xls, .ppt) or a password-protected Office file; admitted (virus-checked) but not read: '
                  'save it as .docx, .xlsx or .pptx, or remove the password, and send it again',
    'empty': 'empty file; nothing to read',
    'unknown_binary': 'file type not recognised from its bytes; admitted (virus-checked) but not read',
}
EXTENSION = {'xlsx': 'xlsx', 'docx': 'docx', 'pptx': 'pptx'}


def document_receipts(run, att, staged, case_id, a2, source_name, source_sha, extra=None):
    write_json(run / 'receipts/a1_intake.json', {'stage': 'a1_intake', 'status': 'ok', 'source': 'email_attachment', 'case_id': case_id,
                                                 'input': {'file': source_name, 'kind': 'email_attachment', 'sha256': source_sha, 'bytes': (run / 'admitted' / source_name).stat().st_size},
                                                 'original_filename': att['filename'], 'carrier_message':att.get('carrier_message'), 'part':att['part'], 'archive_path':att.get('archive_path'), 'mime_part': att['part'], **(extra or {})})
    verdict = next((v for v in a2.get('verdicts', []) if v['file'] == staged), None)
    write_json(run / 'receipts/a2_admission.json', {'stage': 'a2_admission', 'status': 'ok', 'scanner': a2.get('scanner'), 'verdict': verdict,
                                                    'admitted': [{'file': source_name, 'sha256': source_sha}], 'case_admission': 'see case receipts/a2_admission.json'})
    write_json(run / 'manifest/email_thread.json', [])
    write_json(run / 'manifest/document_context.json', {'source_type': 'email_attachment', 'entity': None, 'document_name': display_name(att['filename']),
                                                        'original_filename': att['filename'], 'carrier_message':att.get('carrier_message'), 'part':att['part'], 'archive_path':att.get('archive_path'), **(extra or {})})


def process_office(case, run, att, staged, kind, case_id, case_name, doc_id, a2):
    """Excel, Word, PowerPoint and text files: read from their own structure (o1_office), then stored and verified
    exactly like a PDF."""
    logs = run / 'logs'
    for d in ('input', 'admitted', 'manifest', 'receipts', 'logs', 'stageC'): (run / d).mkdir(parents=True, exist_ok=True)
    src = case / 'admitted' / staged
    if sha(src) != att['sha256']: return {'status': 'failed', 'reason': 'admitted copy changed after admission'}
    ext = EXTENSION.get(kind) or (Path(att['filename'] or '').suffix.lower().lstrip('.')[:10] or 'txt')
    source_name = f'source.{ext}'
    for d in ('input', 'admitted'):
        target = run / d / source_name
        if not target.exists(): shutil.copy2(src, target)
        if sha(target) != att['sha256']: return {'status': 'failed', 'reason': f'{d} copy differs from the admitted file'}
    document_receipts(run, att, staged, case_id, a2, source_name, att['sha256'])
    o1 = read_json(run / 'receipts/o1_office.json') or {}
    if o1.get('status') != 'ok' or o1.get('source_sha256') != att['sha256']:
        stage('o1_office', [sys.executable, 'o1_office.py', '--run', run, '--document-name', display_name(att['filename']), '--kind', kind,
                            '--filename', att['filename'] or ''], run, logs)
        o1 = read_json(run / 'receipts/o1_office.json') or {}
    if o1.get('status') != 'ok':
        return {'status': 'failed' if o1.get('status') != 'unavailable' else 'not_read',
                'reason': o1.get('reason') or 'the file could not be read; see the o1_office log'}
    status, reason = store_and_verify(run, case_id, case_name, doc_id, display_name(att['filename']), logs)
    if status == 'ready' and o1.get('not_read'):
        reason += '; not read inside the file: ' + '; '.join(f"{x['what']} ({x['why']})" for x in o1['not_read'])
    return {'status': status, 'reason': reason, 'reader': 'read from the file itself (no OCR)', 'pages': len(o1.get('pages') or []),
            'parts': [p['name'] + ('' if p['state'] == 'visible' else f" ({p['state']})") for p in o1.get('pages') or []],
            'chunks': o1.get('chunks'), 'table_values': o1.get('cells'), 'not_read_inside_file': o1.get('not_read')}


MIN_SIDE = 300


def small_image(path):
    """'W x H px' when every frame of the picture has a side under MIN_SIDE pixels (logos, icons, signature
    images), else None. A multi-frame file (TIFF, GIF) with any full-size frame is not small: the whole file goes
    to the OCR readers, so a full page behind a small first frame is never skipped."""
    from PIL import Image, ImageSequence
    try:
        with Image.open(path) as im:
            sizes = [frame.size for frame in ImageSequence.Iterator(im)]
    except Exception:
        return None  # unreadable: the image path reports it
    if not sizes or any(min(w, h) >= MIN_SIDE for w, h in sizes): return None
    w, h = sizes[0]
    return f'{w} x {h} px' + (f', all {len(sizes)} frames small' if len(sizes) > 1 else '')


def image_pdf(src, target):
    """An image attachment as a PDF, one page per frame, so it can go to the same OCR readers as a scanned page.
    Lossless: a JPEG file's own compressed stream is embedded unchanged; other pictures are embedded as exact
    pixels (PDFium stores them losslessly). Transparent areas are placed on white, as on paper. Deterministic:
    the same picture always gives the same PDF."""
    import pypdfium2 as pdfium
    from PIL import Image, ImageSequence
    with Image.open(src) as im:
        dpi = float((im.info.get('dpi') or (300, 300))[0] or 300)
        is_jpeg = im.format == 'JPEG'
        frames = []
        for f in ImageSequence.Iterator(im):
            f = f.copy()
            if f.mode in ('I;16', 'I;16B', 'I;16L', 'I;16N'):
                # 16-bit grey: keep the top 8 bits (65535 -> 255, 4096 -> 16); a plain convert('RGB') clips it to white
                f = f.convert('I').point(lambda v: v / 256).convert('L')
            elif f.mode not in ('1', 'L', 'P', 'RGB', 'RGBA', 'LA', 'CMYK', 'YCbCr', 'PA'):
                raise ValueError(f'unsupported image mode {f.mode}; not converted, so nothing is published from a possibly wrong page')
            before = f.convert('L').getextrema()
            if f.mode in ('RGBA', 'LA', 'P', 'PA') and (f.mode != 'P' or 'transparency' in f.info):
                rgba = f.convert('RGBA'); flat = Image.new('RGB', rgba.size, 'white'); flat.paste(rgba, mask=rgba.split()[3]); f = flat
            elif f.mode not in ('RGB', 'L'):
                f = f.convert('RGB')
            if before[0] != before[1] and f.convert('L').getextrema()[0] == f.convert('L').getextrema()[1]:
                raise ValueError('the picture lost all its detail in conversion; not published as a blank page')
            frames.append(f)
    pdf = pdfium.PdfDocument.new()
    for k, frame in enumerate(frames):
        w_pt, h_pt = frame.width * 72 / dpi, frame.height * 72 / dpi
        page = pdf.new_page(w_pt, h_pt)
        obj = pdfium.PdfImage.new(pdf)
        if is_jpeg and len(frames) == 1:
            obj.load_jpeg(str(src), inline=False)  # the original JPEG bytes, not re-encoded
        else:
            obj.set_bitmap(pdfium.PdfBitmap.from_pil(frame))
        obj.set_matrix(pdfium.PdfMatrix().scale(w_pt, h_pt))
        page.insert_obj(obj); page.gen_content()
    buffer = io.BytesIO(); pdf.save(buffer); data = buffer.getvalue()
    # PDFium writes the wall-clock time and a random file /ID; replace both (same length, so offsets hold)
    import re as _re
    data = _re.sub(rb'/(CreationDate|ModDate)\(D:\d{14}', lambda m: b'/' + m.group(1) + b'(D:20000101000000', data)
    blank = _re.sub(rb'/ID\s*\[<[0-9A-Fa-f]+><[0-9A-Fa-f]+>\]', lambda m: _re.sub(rb'[0-9A-Fa-f]', b'0', m.group(0)), data)
    ident = hashlib.sha256(blank).hexdigest().upper().encode()
    data = _re.sub(rb'(/ID\s*\[<)([0-9A-Fa-f]+)(><)([0-9A-Fa-f]+)(>\])',
                   lambda m: m.group(1) + ident[:len(m.group(2))] + m.group(3) + ident[:len(m.group(4))] + m.group(5), blank)
    Path(target).write_bytes(data)


def process_image(case, run, att, staged, case_id, case_name, doc_id, a2, workers):
    for d in ('input', 'admitted', 'manifest', 'receipts', 'logs'): (run / d).mkdir(parents=True, exist_ok=True)
    src = case / 'admitted' / staged
    if sha(src) != att['sha256']: return {'status': 'failed', 'reason': 'admitted copy changed after admission'}
    derived = run / 'input' / 'from_image.pdf'
    if not derived.exists():
        try:
            image_pdf(src, derived)
        except Exception as error:
            return {'status': 'failed', 'reason': f'the image could not be opened: {type(error).__name__}: {error}'[:300]}
    pdf_att = {**att, 'sha256': sha(derived), 'bytes': derived.stat().st_size}
    outcome = process_pdf(case, run, pdf_att, staged, case_id, case_name, doc_id, a2, workers, src=derived,
                          derived_from={'image_sha256': att['sha256'], 'image_type': att['detected_type'],
                                        'conversion': 'image placed on PDF pages losslessly (JPEG stream embedded as is; other pixels exact; transparency on white), one page per frame'})
    outcome['derived_from_image'] = att['sha256']
    return outcome


def text_layer_pages(pdf):
    from pdf_probe import probe
    return probe(pdf,'text_pages')['value']


def layout_reader(run, logs, pass_fds=()):
    """Stage t0_layout: the independent table-structure and chart reader (Docling), in its own interpreter.
    Not configured or not installed is recorded in the receipt and shown in the outcome; never skipped silently."""
    current = read_json(run / 'receipts/t0_layout.json') or {}
    if current.get('status') in ('ok', 'skipped'): return current
    py, models = os.environ.get('DOCLING_PY'), os.environ.get('DOCLING_MODELS')
    with_text, pages = text_layer_pages(run / 'admitted/source.pdf')
    if pages and with_text < pages / 2:
        write_json(run / 'receipts/t0_layout.json', {'stage': 't0_layout', 'status': 'skipped', 'api_calls': 0,
                   'pages': pages, 'pages_with_text_layer': with_text,
                   'reason': f'scanned document: {with_text} of {pages} pages have a text layer; it is read by the OCR readers, so the table-structure reader is not run'})
    elif not py or not models:
        write_json(run / 'receipts/t0_layout.json', {'stage': 't0_layout', 'status': 'unavailable', 'api_calls': 0,
                   'reason': 'the table-structure reader is not configured (set DOCLING_PY and DOCLING_MODELS); tables use the layout reading only'})
    else:
        stage('t0_layout', [py, 't0_layout.py', '--run', run, '--models', models], run, logs, pass_fds=pass_fds)
    return read_json(run / 'receipts/t0_layout.json') or {}


def process_pdf(case, run, att, staged, case_id, case_name, doc_id, a2, workers, src=None, derived_from=None):
    logs = run / 'logs'
    for d in ('input', 'admitted', 'quarantine', 'manifest', 'receipts', 'logs', 'raw', 'pages', 'staging'): (run / d).mkdir(parents=True, exist_ok=True)
    src = src or case / 'admitted' / staged
    if sha(src) != att['sha256']: return {'status': 'failed', 'reason': 'admitted copy changed after admission'}
    for d in ('input', 'admitted'):
        target = run / d / 'source.pdf'
        if not target.exists(): shutil.copy2(src, target)
        if sha(target) != att['sha256']: return {'status': 'failed', 'reason': f'{d} copy differs from the admitted file'}
    write_json(run / 'receipts/a1_intake.json', {'stage': 'a1_intake', 'status': 'ok', 'source': 'email_attachment', 'case_id': case_id,
                                                 'input': {'file': 'source.pdf', 'kind': 'email_attachment', 'sha256': att['sha256'], 'bytes': att['bytes']},
                                                 'original_filename': att['filename'], 'carrier_message':att.get('carrier_message'), 'part':att['part'], 'archive_path':att.get('archive_path'), 'mime_part': att['part'],
                                                 **({'derived_from': derived_from} if derived_from else {})})
    verdict = next((v for v in a2.get('verdicts', []) if v['file'] == staged), None)
    write_json(run / 'receipts/a2_admission.json', {'stage': 'a2_admission', 'status': 'ok', 'scanner': a2.get('scanner'), 'verdict': verdict,
                                                    'admitted': [{'file': 'source.pdf', 'sha256': att['sha256']}], 'case_admission': 'see case receipts/a2_admission.json'})
    write_json(run / 'manifest/email_thread.json', [])
    write_json(run / 'manifest/document_context.json', {'source_type': 'email_attachment', 'entity': None, 'document_name': display_name(att['filename']), 'original_filename': att['filename'], 'carrier_message':att.get('carrier_message'), 'part':att['part'], 'archive_path':att.get('archive_path'),
                                                        **({'derived_from': derived_from} if derived_from else {})})
    try:
        import upload_worker
        pages = upload_worker.preflight_pdf(run / 'admitted/source.pdf')
    except Exception as error:
        return {'status': 'held', 'reason': str(error) or type(error).__name__}
    render = read_json(run / 'receipts/a3_render.json') or {}
    if render.get('status') != 'ok' or render.get('pdf_sha256') not in (None, att['sha256']):
        stage('a3_render', [sys.executable, 'a3_render.py'], run, logs)
        render = read_json(run / 'receipts/a3_render.json') or {}
    if render.get('status') != 'ok':
        return {'status': 'failed', 'pages': pages, 'reason': 'page rendering failed: ' + str(render.get('reason'))}
    return read_rendered_pdf(run, case_id, case_name, doc_id, display_name(att['filename']), workers, pages,
                             local_ocr=os.getenv('PIPELINE_LOCAL_OCR')=='1', managed=True)


def read_rendered_pdf(run, case_id, case_name, doc_id, name, workers, pages, *,
                      local_ocr, managed=False, direct=False, pass_fds=()):
    """One extraction and storage path for admitted, rendered PDFs, independent of transport."""
    logs = run/'logs'
    layout_reader(run, logs, pass_fds=pass_fds)
    enable_remote = managed and local_ocr and all(
        0 < float(os.getenv(k,'0')) < float('inf') for k in ('SLICE_BUDGET_USD','OCR_BUDGET_USD'))
    t0_sha = sha(run / 'receipts/t0_layout.json') if (run / 'receipts/t0_layout.json').exists() else None
    t1 = read_json(run / 'receipts/t1_text_layer.json') or {}
    if (t1.get('status')=='partial' and enable_remote and
            t1.get('pages_awaiting_ocr') and (run/'receipts/c2_verify.json').exists()):
        return dict(status='held',pages=pages,pages_awaiting_ocr=t1['pages_awaiting_ocr'],
                    reason='published partial extraction is immutable. Retry OCR with a fresh case root and database.')
    if (t1.get('status') not in ('ok', 'partial') or
            (t1.get('status')=='partial' and enable_remote) or t1.get('t0_receipt_sha256') != t0_sha or
            local_ocr and 'local_ocr_pages' not in t1):
        args = [sys.executable, 't1_text_layer.py', '--run', run, '--document-name', name, '--workers', workers]
        local_env = {'PIPELINE_LOCAL_OCR': '1' if local_ocr else '0'}
        def read(*more):
            code = stage('t1_text_layer', [*args,*more], run, logs, local_env, pass_fds=pass_fds)
            result = read_json(run / 'receipts/t1_text_layer.json') or {}
            if code != 0 and not (code == 3 and result.get('status') == 'needs_ocr'):
                return {'status':'failed'}
            return result
        t1 = read()
        if enable_remote and t1.get('status') in ('needs_ocr','partial') and t1.get('needs_ocr_pages'):
            # The untrusted PDF parser has exited. The GPU process only receives rendered pages.
            from managed_ocr import run_isolated
            result = run_isolated(run, case_id, pass_fds=pass_fds)
            t1 = read('--managed-results',result)
    waiting='; '.join(i['reason'] for i in t1.get('ocr_issues',[])) or 'paid readers not run'
    if t1.get('status') == 'needs_ocr':
        return {'status': 'awaiting_ocr_readers', 'pages': pages, 'pages_needing_ocr': t1.get('needs_ocr_pages'),
                'reason': t1.get('reason') + '. ' + waiting}
    if t1.get('status') not in ('ok', 'partial'):
        return {'status': 'failed', 'pages': pages, 'reason': 'text-layer reading did not complete; see its log'}
    if direct and t1.get('status') == 'partial':
        return dict(status='extraction_unavailable', pages=pages, pages_needing_ocr=t1['needs_ocr_pages'],
                    reason=t1.get('reason','Incomplete OCR')+'. '+waiting)
    if direct and not os.getenv('PIPELINE_DSN'):
        return dict(status='storage_unavailable', reason='Configure the database before resuming this upload.')
    status, reason = store_and_verify(run, case_id, case_name, doc_id, name, logs, pass_fds=pass_fds)
    if status == 'ready' and t1.get('status') == 'partial':
        status = 'ready_except_scanned_pages'
        reason = (f"{reason}; text pages published. {t1.get('reason')}. {waiting}; "
                  'answers cannot use those pages until they are read')
    return {'status': status, 'reason': reason, 'pages': pages, 'pages_awaiting_ocr': t1.get('pages_awaiting_ocr'), 'chunks': t1.get('chunks'), 'table_values': t1.get('cells'),
            'structure_reader': (t1.get('structure_reader') or {}).get('reader'), 'structure': t1.get('structure'),
            'structure_note': (t1.get('structure_reader') or {}).get('reason'), 'values_held_layout_uncertain': t1.get('values_held_layout_uncertain'),
            'values_confirmed_by_ocr': t1.get('values_confirmed_by_ocr'), 'blank_or_graphic_pages': t1.get('no_text_pages'),
            'ocr_only_lines': t1.get('ocr_only_lines')}


def finish(case, case_id, a1, a2, results, status, reason, *, trial=None):
    parts = read_json(case / 'manifest/mime_parts.json') or []
    receipt = {'stage': 'process_email', 'status': status, 'reason': reason, 'case_id': case_id,
               'written_at': time.strftime('%Y-%m-%dT%H:%M:%S%z'), 'api_calls': 0,
               'email': (a1 or {}).get('input'), 'messages': len((a1 or {}).get('messages') or []),
               'intake_flags': (a1 or {}).get('problems'), 'mime_parts': [{k: p.get(k) for k in ('part', 'role', 'content_type', 'filename', 'bytes', 'outcome', 'reason')} for p in parts],
               'admission': {k: (a2 or {}).get(k) for k in ('status', 'scanner', 'summary', 'quarantined', 'reason')},
               'documents': results,
               'ids': 'every stored id is <case_id>/<document_id>::<local id>; select the case and its documents to ask questions'}
    unexplained = [r for r in results if r['status'] not in ('ready',) and not r.get('reason')]
    receipt['unexplained'] = unexplained
    receipt.update(proof_required=True, proof_pending=True)
    if trial:receipt['supervised_revision']=trial.revision
    write_json(case / 'receipts/process_email.json', receipt)
    import db
    from admin.screen import intake_analysis, screen
    ready = any(d.get('status','').startswith('ready') for d in results)
    # Refused mail must still have a local screen, including when no DB was provisioned.
    result = screen(None, case) if not ready else None
    if result is not None:
        write_json(case/'receipts/stage_counts.json', result)
    if ready or os.getenv('PIPELINE_DSN'):
        with db.connect(raw=True) as conn:
            result = screen(conn, case, persist=True)
            write_json(case/'receipts/stage_counts.json',result)
            if trial and ready and not result['red']:
                conversation = trial.publish(conn,results)
                write_json(case/'receipts/conversation.json',conversation)
            elif not trial and ready and not result['red'] and os.getenv('PIPELINE_CASE_PROOF')=='1':
                if float(os.getenv('RUN_BUDGET_USD','0'))>0:
                    from conversation.service import analyze
                    with intake_analysis(conn,case,result):
                        conversation=analyze(conn,case)
                    print('Conversation',conversation['status'],'acts',len(conversation['acts']),'USD',conversation['cost_usd'])
                    if conversation['status']!='ok':status='partial'
                else:
                    write_json(case/'receipts/conversation.json',dict(status='held',reason='intake budget disabled',cost_usd=0))
    if result['red'] and status=='ok':status='partial'
    print('Case checks',len(result['rows']),'unexplained mismatches',result['red'])
    receipt.update(status=status,proof_mismatches=result['red'],proof_pending=False)
    write_json(case/'receipts/process_email.json',receipt)
    if trial:
        trial.transition('processing','complete' if ready and not result['red'] else 'failed')
    if not trial:print(f"== {status.upper()}: " + ', '.join(f"{r.get('document_id') or r['name']}={r['status']}" for r in results) + (f' ({reason})' if reason else ''))
    if not trial:print(f'   receipt: {case}/receipts/process_email.json')
    else:print('Supervised processing',status)
    return 0 if status == 'ok' else 1


if __name__ == '__main__':
    sys.exit(main())
