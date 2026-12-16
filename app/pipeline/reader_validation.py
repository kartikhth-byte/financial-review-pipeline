"""Schema checks for usable full-page reader artifacts (not just valid JSON)."""

import re


def resolved_field(block):
    """Require two distinct spans. Substrings can drop a sign, a digit or a unit."""
    label, value, raw = (block.get(key) for key in ('field_label', 'field_value', 'text'))
    if not all(isinstance(x, str) and x.strip() for x in (label, value, raw)):
        return False
    label, value, raw = label.strip(), value.strip(), raw.strip()
    # A hyphen/minus may be part of the amount. Never strip it as punctuation.
    separator = r'(?:\s+|\s*[:：=—]\s*)'
    for left, right in ((label, value), (value, label)):
        if re.fullmatch(re.escape(left) + separator + re.escape(right), raw):
            return True
    return False


def valid_paddle(data):
    try:
        blocks=paddle_blocks(data)
    except ValueError:
        return False
    return (isinstance(blocks, list)
            and bool(blocks) and all(isinstance(b, dict) and isinstance(b.get('block_label'), str)
            and isinstance(b.get('block_bbox'), list) and len(b['block_bbox']) == 4
            and b.get('block_content') is not None for b in blocks))


def valid_claude(data):
    if not isinstance(data, dict): return False
    if not all(isinstance(data.get(k), list) for k in ('blocks', 'tables', 'figures')): return False
    if not any(data[k] for k in ('blocks', 'tables', 'figures')):
        # Explicit blank-page output must still identify its printed page.
        return data.get('printed_page_number') is not None
    for b in data['blocks']:
        if not isinstance(b, dict): return False
        if b.get('type') == 'field':
            label, value, raw = b.get('field_label'), b.get('field_value'), b.get('text')
            if not isinstance(raw,str) or not isinstance(label,str) or not label.strip() or label not in raw:
                return False
            if value is not None and not resolved_field(b):
                return False
            if value is None:
                notes = data.get('uncertain')
                if not b.get('id') or not isinstance(notes, list) or not any(
                    isinstance(x, dict) and x.get('where') == b['id']
                    and isinstance(x.get('reason'), str) and x['reason'].strip() for x in notes
                ):
                    return False
        if b.get('type') in ('table', 'figure'):
            # The transcription prompt explicitly omits text on these pointers.
            collection = data['tables' if b['type'] == 'table' else 'figures']
            if not b.get('id') or not any(isinstance(x, dict) and x.get('block_id') == b['id'] for x in collection): return False
        elif not isinstance(b.get('text'), str) or not b['text'].strip():
            return False
    for t in data['tables']:
        if not isinstance(t, dict) or not all(isinstance(t.get(k), list) and t[k] for k in ('columns', 'rows', 'cells')): return False
        if any(not isinstance(item,dict) for key in ('rows','columns','cells') for item in t[key]):return False
        cols = {c.get('col_id') for c in t['columns']}; rows = {r.get('row_id') for r in t['rows']}
        if None in cols or None in rows: return False
        if any(c.get('col_id') not in cols or c.get('row_id') not in rows or 'raw' not in c for c in t['cells']): return False
    return all(isinstance(f, dict) and isinstance(f.get('datapoints'), list) and all(isinstance(point,dict) for point in f['datapoints']) for f in data['figures'])


def blank_page_proof(run, page):
    """Return pixel/source provenance only for a provably all-white rendered page.

    Empty model output is never sufficient. No threshold, downsampling or OCR is
    used: even one non-white pixel prevents this exception. Remote Paddle runs
    have a hash-verified render receipt/manifest but no original PDF; local runs
    additionally check their admission/source bindings when those are present.
    """
    import csv
    import hashlib
    import json
    import re
    from pathlib import Path
    from PIL import Image
    run=Path(run)
    def sha(path):
        h=hashlib.sha256()
        with path.open('rb') as stream:
            for block in iter(lambda:stream.read(1024*1024),b''):h.update(block)
        return h.hexdigest()
    try:
        if type(page) is not int or page<1:return None
        render=json.loads((run/'receipts/a3_render.json').read_text())
        source=render.get('pdf_sha256')
        if render.get('status')!='ok' or not isinstance(source,str) or not re.fullmatch('[0-9a-f]{64}',source):return None
        count=render.get('pdf_page_count')
        with (run/'manifest/pages.csv').open() as stream:rows=list(csv.DictReader(stream))
        if type(count) is not int or count<page or len(rows)!=count:return None
        if [int(r['page']) for r in rows]!=list(range(1,count+1)):return None
        row=rows[page-1]
        if row.get('status')!='ok':return None
        image_path=run/f'pages/p{page:03d}.png'
        image_hash=sha(image_path)
        if image_hash!=row.get('upright_sha256'):return None
        admission_path=run/'receipts/a2_admission.json'
        if admission_path.exists():
            admission=json.loads(admission_path.read_text())
            pdfs=[a for a in admission.get('admitted',[]) if str(a.get('file','')).lower().endswith('.pdf')]
            if admission.get('status')!='ok' or len(pdfs)!=1 or pdfs[0].get('sha256')!=source:return None
            path=(run/'admitted'/pdfs[0]['file']).resolve()
            if not path.is_relative_to((run/'admitted').resolve()) or sha(path)!=source:return None
        intake_path=run/'receipts/a1_intake.json'
        if intake_path.exists():
            intake=json.loads(intake_path.read_text())
            if intake.get('input',{}).get('kind') in ('pdf_upload','email_attachment') and intake['input'].get('sha256')!=source:return None
        with Image.open(image_path) as image:
            rgb=image.convert('RGB')
            if rgb.width<1 or rgb.height<1 or rgb.getextrema()!=((255,255),(255,255),(255,255)):return None
            pixel_hash=hashlib.sha256(f'{rgb.width}x{rgb.height}:'.encode()+rgb.tobytes()).hexdigest()
            if row.get('upright_pixel_sha256') and pixel_hash!=row['upright_pixel_sha256']:return None
        return {'page':page,'source_sha256':source,'image_sha256':image_hash,'pixel_sha256':pixel_hash,'method':'all_rgb_pixels_exactly_white'}
    except (OSError,ValueError,KeyError,TypeError,IndexError):return None


def paddle_page(data,run,page):
    try:
        blocks=paddle_blocks(data)
    except ValueError:
        return False
    if blocks==[]:
        return blank_page_proof(run,page) is not None
    return valid_paddle(data)


def claude_page(data,run,page):
    if isinstance(data,dict) and all(data.get(k)==[] for k in ('blocks','tables','figures')):
        # White pixels cannot support a claimed printed label. Number-only
        # pages need a real footer/number block, not this blank-page exception.
        return data.get('printed_page_number') in (None,'') and blank_page_proof(run,page) is not None
    return valid_claude(data)


def paddle_blocks(data):
    """Select by schema, never guess between two different payloads."""
    if not isinstance(data,dict):
        raise ValueError('reader output must be an object')
    if 'parsing_res_list' in data and 'blocks' not in data:
        if data.get('schema') not in (None,'paddle-v1'):
            raise ValueError('unsupported Paddle schema')
        return data['parsing_res_list']
    if data.get('schema') == 'blocks-v1' and 'parsing_res_list' not in data:
        rows=data.get('blocks')
        if not isinstance(rows,list) or any(not isinstance(b,dict) or not isinstance(b.get('text'),str)
                                           or not b.get('type') or not b.get('bbox') for b in rows):
            raise ValueError('invalid blocks-v1 output')
        return [dict(block_label=b['type'],block_content=b['text'],block_bbox=b['bbox'],
                     block_id=b.get('id',i)) for i,b in enumerate(rows)]
    raise ValueError('unsupported or ambiguous reader schema')
