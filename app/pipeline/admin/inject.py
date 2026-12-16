"""Faults operate on a private copy including a materialized SQL inventory."""
from pathlib import Path
import json
import sqlite3
import tempfile
import shutil
from .proof import examine,read

STAGES=('intake','admission','rendering','reader','reconcile','chunking','storage','indexing','retrieval','page_check')


def remove_first(path,key=None):
    if key:
        data=read(path)
        data[key].pop()
        path.write_text(json.dumps(data))
    else:
        lines=path.read_text().splitlines()
        if not lines:raise ValueError('no record to remove')
        path.write_text(''.join(line+'\n' for line in lines[1:]))


def inject(case,stage,fetch,answers=(),parent=None):
    if stage not in STAGES:raise ValueError('unknown stage')
    src=Path(case).resolve()
    if any(p.is_symlink() for p in src.rglob('*')):raise ValueError('unexpected symbolic link in case')
    if Path(parent or tempfile.gettempdir()).resolve().is_relative_to(src):
        raise ValueError('copy must be outside case')
    with tempfile.TemporaryDirectory(prefix='loss-',dir=parent) as tmp:
        rows=_inject(src,stage,fetch,answers,Path(tmp))
    # Keep the small diagnostic report, never the copied source, answers or SQL inventory.
    output=Path(tempfile.mkdtemp(prefix='loss-report-',dir=parent))
    (output/'screen.json').write_text(json.dumps(rows))
    return output,rows


def _inject(src,stage,fetch,answers,work):
    copy=work/'case'
    shutil.copytree(src,copy)
    process=read(copy/'receipts/process_email.json')
    for d in process['documents']:
        if d.get('run') and not (copy/d['run']).resolve().is_relative_to(copy/'documents'):
            raise ValueError('invalid document directory')
    db=sqlite3.connect(work/'copied_rows.sqlite')
    try:
        db.execute('CREATE TABLE inventory (doc text,chunk text,embedded int,lexical int)')
        for d in process['documents']:
            if d.get('status','').startswith('ready'):
                did=d['document_id']
                db.executemany('INSERT INTO inventory VALUES (?,?,?,?)',
                               [(did,*r) for r in fetch(process['case_id'],did)])
        db.commit()
        def copied(cid,did):
            return list(db.execute('SELECT chunk,embedded,lexical FROM inventory WHERE doc=?',(did,)))
        answer_copy=json.loads(json.dumps(answers,default=str))
        before=examine(copy,copied,answer_copy)
        if any(row['red'] for row in before):
            raise ValueError('case already red')
        if stage=='intake':
            p=copy/'manifest/mime_parts.json'
            p.write_text(json.dumps(read(p)[1:]))
        elif stage=='admission':
            p=copy/'receipts/a2_admission.json'
            data=read(p)
            data['verdicts'].remove(next(v for v in data['verdicts'] if v['attachment']))
            p.write_text(json.dumps(data))
        elif stage=='rendering':next(p for p in copy.glob('documents/*/pages/p*.png') if p.stem[1:].isdigit()).unlink()
        elif stage=='reader':next(copy.glob('documents/*/raw/text_layer/p*.json')).unlink()
        elif stage in ('reconcile','chunking'):
            name='cells_labeled' if stage=='reconcile' else 'chunks'
            remove_first(next(p for p in copy.glob(f'documents/*/stageC/{name}.jsonl') if p.stat().st_size))
        elif stage=='storage':db.execute('DELETE FROM inventory WHERE rowid=1')
        elif stage=='indexing':db.execute('UPDATE inventory SET embedded=0 WHERE rowid=1')
        elif stage=='retrieval':
            next(step['output']['results'] for rec in answer_copy for step in rec['steps_log']
                 if step.get('tool')=='search' and step['output']['results']).pop()
        elif stage=='page_check':
            next(step['outputs']['checks'] for rec in answer_copy for step in rec['steps_log']
                 if step.get('node')=='page_check' and step['outputs'].get('checks')).pop()
        db.commit()
        after=examine(copy,copied,answer_copy)
        return after
    finally:db.close()

