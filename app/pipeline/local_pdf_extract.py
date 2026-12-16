#!/usr/bin/env python3
"""Free local extraction preview. Not reconciled financial evidence or a reader substitute."""
import argparse
from contextlib import closing
import csv
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import pypdfium2 as pdfium
from upload_jobs import digest,write_json


def extract(run):
    run=Path(run)
    admission=json.loads((run/'receipts/a2_admission.json').read_text())
    render=json.loads((run/'receipts/a3_render.json').read_text())
    if admission['status']!='ok' or render['status']!='ok':raise ValueError('admission and complete rendering are required')
    source=run/'admitted'/admission['admitted'][0]['file']
    source_hash=digest(source)
    if source_hash!=admission['admitted'][0]['sha256']:raise ValueError('admitted source changed')
    tesseract=shutil.which('tesseract')
    if not tesseract:raise RuntimeError('Tesseract is required for local extraction')
    with (run/'manifest/pages.csv').open() as stream:rows=list(csv.DictReader(stream))
    out=run/'raw/local_text';out.mkdir(parents=True,exist_ok=True)
    prior_path=run/'receipts/local_extraction.json'
    prior=json.loads(prior_path.read_text()) if prior_path.exists() else {}
    with pdfium.PdfDocument(str(source)) as doc:
        if len(rows)!=len(doc):raise ValueError('page count differs from manifest')
        for row in rows:
            page=int(row['page']);image=run/f'pages/p{page:03d}.png'
            if digest(image)!=row['upright_sha256']:raise ValueError('rendered image changed')
            cached=out/f'p{page:03d}.json'
            if cached.exists():
                old=json.loads(cached.read_text())
                if old.get('image_sha256')!=row['upright_sha256'] or old.get('source_sha256')!=source_hash:raise ValueError('local extraction cache belongs to different source pixels')
                expected=prior.get('artifact_sha256',{}).get(cached.name)
                if expected and digest(cached)!=expected:raise ValueError('local extraction artifact changed')
                continue
            with closing(doc[page-1]) as pdf_page:
                with closing(pdf_page.get_textpage()) as textpage:native=textpage.get_text_range()
            result=subprocess.run([tesseract,str(image),'stdout','--psm','3'],capture_output=True,text=True,timeout=120)
            if result.returncode:raise RuntimeError('Tesseract extraction failed; document remains unavailable for questions')
            write_json(cached,{'page':page,'source_sha256':admission['admitted'][0]['sha256'],'image_sha256':row['upright_sha256'],
                              'native_text':native,'ocr_text':result.stdout,'verification':'UNRECONCILED_PREVIEW',
                              'note':'Native text and OCR may differ or omit content. Tables, charts, reading order and financial values require the validated readers.'})
    receipt={'stage':'local_extraction','status':'ok','pages':len(rows),'api_calls':0,'searchable':False,
             'artifact_sha256':{p.name:digest(p) for p in sorted(out.glob('p*.json'))}}
    write_json(run/'receipts/local_extraction.json',receipt)
    return receipt

if __name__=='__main__':
    ap=argparse.ArgumentParser();ap.add_argument('--run',required=True);args=ap.parse_args()
    print(json.dumps(extract(args.run)))
