"""Exact record checks shared by storage and read-only verification."""
import csv
import hashlib
import json
from datetime import datetime, timezone

CELL_COLS = 'cell_id page table_id table_title row_label row_index col_header col_index value r1 r2 r3 status verification scope period restated unit entity section association'.split()
MESSAGE_COLS = 'msg_key message_id sent sender recipient subject body is_latest chrono'.split()
CHUNK_COLS = 'chunk_id kind page msg_key section entity table_id row_label unit source_ref text source_units metadata'.split()
PAGE_COLS = 'page printed_page section rotation_applied orientation_flag'.split()

def chunk_id_digest(keys):
    """Stable across SQL result order. Preserve multiplicity and ID boundaries."""
    return hashlib.sha256(json.dumps(sorted(keys), separators=(',', ':')).encode()).hexdigest()


def source_files(run):
    """Direct uploads have a real PDF source, not a fabricated email thread."""
    a1=json.loads((run/'receipts/a1_intake.json').read_text())
    a2=json.loads((run/'receipts/a2_admission.json').read_text())
    attachments=[('attachment',run/'admitted'/s['file'],s['sha256']) for s in a2['admitted']]
    if a1['input'].get('kind')=='email_thread':
        kind = 'thread_transcript' if 'original_email_sha256' in a1['input'] else 'email'
        return [(kind,run/'input'/a1['input']['file'],a1['input']['sha256'])]
    if a1['input'].get('kind') in ('pdf_upload','email_attachment'):
        if len(attachments)!=1 or attachments[0][2]!=a1['input']['sha256']:
            raise ValueError('uploaded PDF differs from admission receipt')
        return attachments
    return [('email',run/'input'/a1['input']['file'],a1['input']['sha256'])]+attachments


def recipients(m):
    """To, plus Cc/Bcc when present, in the one recipient column (nothing dropped)."""
    parts = [m.get('to')] + [f"{label}: {m[k]}" for k, label in (('cc', 'Cc'), ('bcc', 'Bcc'), ('reply_to', 'Reply-To')) if m.get(k)]
    return ' | '.join(p for p in parts if p) or None


def load(run, ch):
    chunks = [json.loads(x) for x in (ch/'chunks.jsonl').read_text().splitlines() if x.strip()]
    cells = [json.loads(x) for x in (ch/'cells_labeled.jsonl').read_text().splitlines() if x.strip()]
    messages = json.loads((run/'manifest/email_thread.json').read_text())
    pp, sec = {}, {}
    for c in chunks:
        for p in c.get('pages', [c.get('page')]):
            if p is not None:
                sec[p] = c.get('section')
                if c['kind'] == 'text_section': pp[p] = c.get('printed_pages', {}).get(str(p), c.get('printed_page'))
    with (run/'manifest/pages.csv').open() as stream:
        pages = [(int(r['page']), pp.get(int(r['page'])), sec.get(int(r['page'])), int(r['rotation_applied'] or 0), r['orientation_flag']) for r in csv.DictReader(stream)]
    return {
        'messages': (MESSAGE_COLS, [(m['msg_key'], m['message_id'], datetime.fromisoformat(m['sent']) if m.get('sent') else None, m['from'], recipients(m), m['subject'], m['body'], bool(m.get('is_latest')), m['chronological_order']) for m in messages]),
        'pages': (PAGE_COLS, pages),
        'cells': (CELL_COLS, [tuple(c.get('table') if k == 'table_id' else bool(c.get(k)) if k == 'restated' else c.get(k) for k in CELL_COLS) for c in cells]),
        'chunks': (CHUNK_COLS, [tuple(c.get('table') if k == 'table_id' else {mk: mv for mk, mv in c.items() if mk not in CHUNK_COLS} if k == 'metadata' else c.get(k) for k in CHUNK_COLS) for c in chunks])}


def canonical(v):
    if isinstance(v, datetime): return v.astimezone(timezone.utc).isoformat()
    if isinstance(v, (dict, list)): return json.dumps(v, sort_keys=True, default=str, ensure_ascii=False)
    return v


def verify_records(conn, records):
    results = {}
    for table, (cols, expected) in records.items():
        want = {r[0]: tuple(canonical(x) for x in r) for r in expected}
        got = {r[0]: tuple(canonical(x) for x in r) for r in conn.execute(f"SELECT {', '.join(cols)} FROM {table}")}
        bad = [k for k in want.keys() & got.keys() if want[k] != got[k]]
        results[table] = {'expected': len(expected), 'stored': len(got), 'missing': sorted(want.keys()-got.keys()),
                          'unexpected': sorted(got.keys()-want.keys()), 'different': sorted(bad), 'duplicate_input_ids': len(want) != len(expected)}
    return results


def valid(results):
    return all(not any(r[k] for k in ('missing', 'unexpected', 'different', 'duplicate_input_ids')) for r in results.values())


def identity(records, source_hashes):
    return hashlib.sha256(json.dumps({'sources': sorted(source_hashes), 'records': records}, sort_keys=True, default=canonical).encode()).hexdigest()
