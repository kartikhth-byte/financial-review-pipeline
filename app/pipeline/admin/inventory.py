"""Source-side checks. Build expected identities before looking at stage C."""
from collections import Counter, defaultdict
from hashlib import sha256
import re
import json


def fingerprint(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def mime_leaves(message, part='1'):
    """Classify terminal parts from original headers, including children of nested mail."""
    if message.get_content_type() == 'message/rfc822':
        yield part, 'nested_email', None
    if message.is_multipart():
        for i, child in enumerate(message.iter_parts(), 1):
            yield from mime_leaves(child, f'{part}.{i}')
    elif message.get_content_type() != 'message/rfc822':
        typ = message.get_content_type()
        disposition = message.get_content_disposition()
        filename = message.get_filename()
        if typ in ('text/plain', 'text/html') and disposition != 'attachment' and not filename:
            return
        role = ('attachment' if disposition == 'attachment' or filename else
                'inline_image' if disposition == 'inline' and typ.startswith('image/') else 'unnamed_part')
        data = message.get_payload(decode=True) or b''
        yield part, role, sha256(data).hexdigest() if data else None


def attachments(add, message, manifest, a1):
    expected, recorded, nested = [], [], []
    seen = set()
    for part, role, digest in mime_leaves(message):
        if role == 'nested_email':
            nested.append(part)
            continue
        outcome = 'empty' if not digest else 'duplicate' if digest in seen else 'staged'
        seen.add(digest)
        expected.append((part, outcome, digest))
        recorded.append((part, role, outcome, digest))
    for group in ('attachments', 'not_staged'):
        for a in a1.get(group, []):
            if group == 'attachments' and not a.get('staged_as') or group == 'not_staged' and not a.get('reason'):
                add('intake', 'attachment reason', 'staging disposition', [a['part']], [])
    actual = [(a['part'], a.get('outcome'), a.get('sha256'))
              for name in ('attachments', 'not_staged') for a in a1.get(name, [])]
    add('intake', 'attachment outcomes', 'MIME byte hashes and occurrence order', expected,
        [x for x in actual if '!' not in str(x[0])])
    add('intake', 'attachment roles', 'original MIME headers', recorded,
        [(a['part'], a['role'], a.get('outcome'), a.get('sha256')) for a in manifest
         if a.get('role') in ('attachment', 'inline_image', 'unnamed_part')])
    mail = [x for x in manifest if x.get('role') == 'nested_email']
    add('intake', 'nested messages', 'MIME message/rfc822 containers', nested,
        [x['part'] for x in mail if x.get('outcome') == 'parsed_as_nested_email'],
        {x['part']: x.get('reason') for x in mail if x.get('outcome') != 'parsed_as_nested_email'})


def layout_ids(layout):
    return {kind: [f"{p}/{item['id']}@{fingerprint(item)}"
                   for p, data in layout.get('pages', {}).items() for item in data[kind]]
            for kind in ('tables', 'pictures')}


# The proof uses PDFium character boxes directly. No reader segmentation,
# numeric parser, furniture filter, row classifier or table builder is invoked.
SCALAR = re.compile(r"(?ix) ^ \(? [+\-–−]? (?:[A-Z]{1,3}\$|Rs\.?|Rp|R|kr|[£€¥₹$]|[A-Z]{3})? \s* "
                    r"\d+(?:[.,'’\s]\d+)* (?:%|[A-Z]{3})? \)? $")
MARKER = re.compile(r"(?i)^\(?[£$€¥]?[’']?0{2,3}['’]?s?\)?$")


def _native_words(page):
    """Read glyphs in stream order and rotate their boxes to the displayed crop."""
    text=page.get_textpage()
    try:
        n=text.count_chars()
        chars=text.get_text_range(0,n) if n else ''
        left,bottom,right,top=page.get_cropbox()
        angle=page.get_rotation()%360
        word=''
        for i,ch in enumerate(chars[:n]):
            if ch.isspace() or ch in '\x00\ufffe':
                if word:yield word,box
                word=''
                continue
            try:l,b,r,t=text.get_charbox(i,loose=True)
            except Exception:continue
            coords={0:(l-left,top-t,r-left,top-b),90:(b-bottom,l-left,t-bottom,r-left),
                    180:(right-r,b-bottom,right-l,t-bottom),270:(top-t,right-r,top-b,right-l)}
            x,y,u,v=coords[angle]
            if word and (x-box[2]>.6*max(1,v-y) or abs(y-box[1])>.6*max(1,box[3]-box[1])):
                yield word,box
                word=''
            box=(min(box[0],x),min(box[1],y),max(box[2],u),max(box[3],v)) if word else (x,y,u,v)
            word+=ch
        if word:yield word,box
    finally:text.close()


# Independent recognizer. Match the complete token, never a date-shaped
# sequence, arbitrary three-letter word, or two unrelated numeric fields.
_AMOUNT = r"(?:\d{1,3}(?:\.\d{3})+,\d+|\d{1,3}(?:\.\d{3}){2,}|\d{1,3}(?:['’\s]\d{3})+(?:[.,]\d+)?|\d{1,2}(?:,\d{2})+,\d{3}(?:\.\d+)?|\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:[.,]\d+)?)"
_UNIT = r"(?:[£€¥₹]|(?:US|HK|CA?|AU?|SG?|R)?\$|EUR|USD|GBP|GBX|CHF|CNY|RMB|HKD|JPY|INR|PKR|LKR|NPR|IDR|CAD|AUD|SGD|AED|ZAR|SEK|NOK|DKK|BRL|kr|Rs\.?|Rp|R)"
_NATIVE = re.compile(rf"\(?[+–−-]?(?:{_UNIT})?\s?{_AMOUNT}\)?%?",re.I)
_MODEL = re.compile(rf"(?P<paren>\()?(?(paren)|[+–−-]?)(?:{_UNIT}\s*)?{_AMOUNT}(?:\s*{_UNIT})?(?:\s*(?:%|bn|million|billion|thousand|m|k|lakhs?|crores?))?(?(paren)\))",re.I)


def _native_groups(line,height=None):
    combined=[]
    for token,box in line:
        if combined:
            prefix,prior=combined[-1]
            gap=box[0]-prior[2]
            text=prefix+' '+token
            if (0 <= gap <= .4*max(1,height or box[3]-box[1]) and _NATIVE.fullmatch(text)
                    and not MARKER.fullmatch(text)):
                combined[-1]=(text,(prior[0],min(prior[1],box[1]),box[2],max(prior[3],box[3])))
                continue
        combined.append((token,box))
    return combined


def _page_lines(words):
    """Derive text objects directly from the original PDF, including margin repeats."""
    from statistics import median
    lines=[]
    for word,box in words:
        l,t,r,b=box
        if lines:
            prior=lines[-1]
            height=max(1,b-t,prior['bottom']-prior['top'])
            if (abs(b+t-prior['top']-prior['bottom']) < height and
                    -1 <= l-prior['right'] < 6*max(b-t,1)):
                prior['tokens'].append((word,box))
                prior.update(top=min(prior['top'],t),bottom=max(prior['bottom'],b),right=max(prior['right'],r))
                continue
        lines.append(dict(tokens=[(word,box)],top=t,bottom=b,right=r))
    for line in lines:
        line['height']=round(median(b[3]-b[1] for _,b in line['tokens']),2)
        line['text']=' '.join(w for w,_ in line['tokens'])
        line['pattern']=re.sub(r'\d+','#',line['text'].lower())
    return lines


def _grid_rows(words,legacy,spaced=False,*,lines=None,protect=None,unicode_minus=False):
    # A physical line can contain several separate text objects. Cluster
    # their centres, then separate table runs using edge-to-edge distances.
    bands=[]
    for obj in sorted(_page_lines(words) if lines is None else lines,key=lambda a:a['top']+a['bottom']):
        center=(obj['top']+obj['bottom'])/2
        if not bands or abs(center-bands[-1]['center'])>=.45*max(1,obj['height'],bands[-1]['height']):
            bands.append(dict(center=center,height=obj['height'],top=obj['top'],bottom=obj['bottom'],tokens=[]))
        band=bands[-1]
        band['tokens'].extend(obj['tokens'])
        band.update(top=min(obj['top'],band['top']),bottom=max(obj['bottom'],band['bottom']))
    groups=[]
    previous=None
    for band in bands:
        h=max(1,band['height'])
        if previous is not None and band['top']-previous>3.5*h:
            previous=None
        line=sorted(band['tokens'],key=lambda t:t[1][0])
        if spaced:line=_native_groups(line,h)
        indices=[j for j,(v,_) in enumerate(line) if (v in ('-','–','—') or (unicode_minus and v=='−') or
                 _NATIVE.fullmatch(v) and not MARKER.fullmatch(v)
                 and (not legacy or not re.search(r'\.\d+,|,\d\d$|(?:\.\d{3}){2}',v)))]
        if not indices:continue
        if any(j not in indices and line[j][0] not in ('%','*','†') for j in range(indices[0],len(line))):continue
        values=[line[j] for j in indices]
        labels=line[:indices[0]]
        if not labels and all(re.fullmatch(r'(19|20)\d\d',v) for v,_ in values):continue
        for j in range(len(labels)-1,0,-1):
            if labels[j][1][0]-labels[j-1][1][2]>5*h:
                labels=labels[j:]
                break
        if len(values)==1 and (not labels or len(' '.join(v for v,_ in labels))>80):continue
        if previous is None:groups.append([])
        groups[-1].append((band['center'],values))
        previous=band['bottom']
    tables=[g for g in groups if len(g)>1]
    if protect is not None:
        for table in tables:
            for mid,values in table:
                band=next(b for b in bands if b['center']==mid)
                if len(values)==1 and ' '.join(t for t,_ in band['tokens'][:-1]).lower() in ('page','p.','p'):
                    continue
                for other,peers in table:
                    if mid==other or (len(values)==1 and len(peers)!=1):continue
                    height=max(1,band['height'],next(b['height'] for b in bands if b['center']==other))
                    if any(abs(a[k]-b[k])<=1.5*height for _,a in values for _,b in peers for k in (0,2)):
                        protect.update(box for _,box in band['tokens'])
                        break
    return tables


def pdf_tokens(run,raw,add,legacy,spaced=False,unicode_minus=False):
    import pypdfium2 as pdfium
    doc=pdfium.PdfDocument(str(run/'admitted/source.pdf'))
    expected=[]
    sources={}
    repeats=Counter()
    try:
        for item in raw:
            info=item['info']
            p=info['page']
            if info['class']!='text_layer':continue
            page=doc[p-1]
            try:
                words=list(_native_words(page))
                height=page.get_height()
            finally:page.close()
            add('reader','PDF word identities',f'admitted PDF page {p}',
                [f"{p}/{i}@{fingerprint(w)}" for i,(w,_) in enumerate(words)],
                [f"{p}/{i}@{fingerprint(w)}" for i,w in enumerate(
                    word for line in item['lines'] for word in line['text'].split())])
            sources[p]=lines=_page_lines(words)
            for line in lines:
                line['margin']=line['top']<.07*height or line['bottom']>.93*height
            repeats.update({ln['pattern'] for ln in lines if ln['margin']})
    finally:doc.close()
    for p,lines in sources.items():
        protect=set()
        _grid_rows([],legacy,spaced,lines=lines,protect=protect,unicode_minus=unicode_minus)
        body=[ln for ln in lines if any(box in protect for _,box in ln['tokens'])
              or not (ln['margin'] and (repeats[ln['pattern']]>=3 or
              re.fullmatch(r'(?i)(page\s+)?(\d{1,4}|[ivxlcdm]{1,7})',ln['text'])))]
        for k,rows in enumerate(_grid_rows([],legacy,spaced,lines=body,unicode_minus=unicode_minus),1):
            for ri,(_,values) in enumerate(rows):
                for vi,(value,box) in enumerate(values):
                    expected.append((f'p{p:03d}_t{k}_r{ri}_v{vi}',
                                     fingerprint([p,[round(x,1) for x in box],value])))
    return expected


def layout_cells(add, layout, cells, waiting, grammar, blanks=False):
    """Every nonempty Docling grid location must be linked or explicitly accounted for."""
    import t1_text_layer as reader
    by_page = defaultdict(list)
    for cell in cells:
        by_page[cell['page']].append(cell)
    expected, mapped, held, drops = [], [], {}, {}
    recovered = []
    def model_cell(cell):
        return re.match(r'^p\d+_m', cell['cell_id'])
    for page, data in layout.get('pages', {}).items():
        p = int(page)
        for table in data['tables']:
            if blanks and p not in waiting:
                for dc in reader.blank_positions(table):
                    cid=f"p{p:03d}_m{table['id']}_r{dc['row']}_c{dc['col']}"
                    box=[round(v,1) for v in dc['bbox']] if dc['bbox'] else None
                    if not box or not any(not model_cell(c) and reader._inside(c,box) for c in by_page[p]):
                        recovered.append((cid,p,table['id'],dc['row'],dc['col'],box,dc['text'].strip()))
            for cell in table['cells']:
                value = ' '.join(cell['text'].split())
                if not value:
                    continue
                key = f"p{p:03d}/{table['id']}/r{cell['row']}c{cell['col']}@{fingerprint(value)}"
                expected.append(key)
                box = cell['bbox']
                if p in waiting:
                    held[key] = 'page awaiting OCR'
                elif cell['column_header'] or cell['row_header'] or cell['row_section'] or cell['col'] == 0:
                    drops[key] = 'header or label column, retained in source text'
                elif reader._dash(value) or reader.UNIT_MARK.match(value):
                    drops[key] = 'dash or unit marker'
                elif not _MODEL.fullmatch(value) and SCALAR.fullmatch(value):
                    held[key] = 'date-like or ambiguous grid text, not a verified amount: '+value
                elif not _MODEL.fullmatch(value):
                    drops[key] = 'non-scalar layout text, audited through page words'
                elif grammar is not None and not grammar.fullmatch(value.strip('£$€%')):
                    # Old immutable receipts did not attempt localised numbers.
                    # Keep the original token and the exclusion reason visible.
                    held[key] = 'legacy extraction omitted numeric grid value '+value
                elif reader.strong_heading(table, cell) and reader.PERIOD.fullmatch(value):
                    drops[key] = 'period heading'
                elif not box:
                    held[key] = 'model cell has no position'
                else:
                    linked = [c for c in by_page[p] if not model_cell(c) and reader._inside(c, box)]
                    if not linked:
                        # Recovery from the model has a single exact source location.
                        cid = f"p{p:03d}_m{table['id']}_r{cell['row']}_c{cell['col']}"
                        recovered.append((cid, p, table['id'], cell['row'], cell['col'], [round(x,1) for x in box], value))
                        if any(c['cell_id'] == cid and c['value'] == value for c in by_page[p]):
                            mapped.append(key)
                    elif any(reader._norm(c['value']) == reader._norm(value) for c in linked):
                        mapped.append(key)
                    else:
                        held[key] = 'overlapping reader values disagree at this position'
    emitted = []
    for cell in cells:
        if model_cell(cell):
            model = cell.get('structure_model') or {}
            emitted.append((cell['cell_id'],cell['page'],model.get('table'),model.get('row'),model.get('col'),
                            cell.get('bbox_pt'),cell['value']))
    add('reconcile','recovered layout values','Docling cell grid, box and original value',recovered,emitted)
    add('reconcile', 'reader table cells', 'Docling page/table/row/column and text hash',
        expected, mapped, held, drops)
    # Reveals reassignment of a table to a different page even in legacy layout receipts.
    locations = {(int(p), table['id']) for p, data in layout.get('pages', {}).items() for table in data['tables']}
    used = [(c['page'], c['structure_model']['table']) for c in cells if c.get('structure_model')]
    add('reader', 'model table locations', 'page-qualified layout table IDs', used, [key for key in used if key in locations])


def legacy_table_pages(add, layout, raw):
    """For pre-fingerprint layouts, cross-check page-unique printed words."""
    by_word = defaultdict(set)
    for item in raw:
        for line in item['lines']:
            for word in line['text'].casefold().split():
                by_word[word].add(item['info']['page'])
    for page, data in layout.get('pages', {}).items():
        for table in data['tables']:
            tokens = {w for cell in table['cells'] for w in cell['text'].casefold().split() if len(w) > 2}
            anchors = Counter(next(iter(by_word[w])) for w in tokens if len(by_word[w]) == 1)
            if anchors and not anchors[int(page)]:
                other, count = anchors.most_common(1)[0]
                if count >= 3:
                    add('reader', 'table page anchors', 'unique printed words in legacy layout',
                        [(other, table['id'])], [(int(page), table['id'])])


def native_reading(cell, by_id):
    """Reconcile the two original PDF tokens, never an unsigned substitute.

    Only a reciprocal, adjacent, held sign may contribute. Both IDs, both
    positions and both printed tokens are independently checked by pdf_tokens.
    A bad link deliberately produces a mismatch in the inventory.
    """
    if not cell.get('sign_cell_id'):
        if cell.get('sign_for') and by_id.get(cell['sign_for'], {}).get('sign_cell_id') != cell['cell_id']:
            return None
        return cell['value']
    sign = by_id.get(cell['sign_cell_id'], {})
    before = sign.get('bbox_pt') or []
    after = cell.get('bbox_pt') or []
    prefix, _, ordinal = cell['cell_id'].rpartition('_v')
    if (len(before) != 4 or len(after) != 4 or not ordinal.isdecimal()
            or sign.get('cell_id') != f'{prefix}_v{int(ordinal)-1}'
            or sign.get('sign_for') != cell['cell_id']
            or sign.get('value') not in ('-', '–', '−')
            or sign.get('sign_cell_id') or cell.get('sign_for')
            or cell.get('sign_bbox_pt') != before or before[2] > after[0]
            or min(before[3],after[3]) <= max(before[1],after[1])
            or not sign.get('verification','').startswith('layout_uncertain:')
            or cell['value'] != sign['value'] + str(cell.get('r1'))
            or not (cell.get('balance_check') or {}).get('status') == 'consistent'):
        return None
    return cell['r1']


def pdf_content(add, run, raw, layout, cells, chunks):
    import t1_text_layer as reader
    path = run / 'receipts/t1_text_layer.json'
    receipt = json.loads(path.read_text()) if path.is_file() else {}
    # Old immutable cases used the original amount grammar. Reconstruct the same
    # source inventory without interpreting newly supported formats as lost cells.
    legacy=receipt.get('value_inventory_version') is None
    grammar=re.compile(r'^\(?[-–−]?[£$€¥]?\s?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?\)?%?$') if legacy else None
    expected = pdf_tokens(run,raw,add,legacy,spaced=receipt.get('value_inventory_version',0)>=3,
                          unicode_minus=receipt.get('value_inventory_version',0)>=5)
    if receipt.get('value_inventory_version',0)>=3 or 'numeric_contexts' in receipt:
        contexts=receipt.get('numeric_contexts') or {}
        add('reconcile','numeric contexts','table locale and currency evidence',
            [(c['cell_id'],fingerprint(contexts.get(c['table']))) for c in cells],
            [(c['cell_id'],fingerprint(c['numeric_context'])) for c in cells if c.get('numeric_context')])
    by_id = {c['cell_id']: c for c in cells}
    actual = [(c['cell_id'], fingerprint([c['page'], c.get('bbox_pt'), native_reading(c, by_id)]))
              for c in cells if not re.match(r'^p\d+_m', c['cell_id'])]
    add('reconcile', 'positioned values', 'PDF numeric words before table building', expected, actual)
    waiting = {x['info']['page'] for x in raw if x['info']['class'] == 'needs_ocr'}
    layout_cells(add, layout, cells, waiting, grammar, receipt.get('value_inventory_version',0)>=4)
    if legacy:
        legacy_table_pages(add, layout, raw)
    source = {}
    for item in raw:
        page = item['info']['page']
        if page not in waiting:
            for prefix, field in [('l','lines'),('ocr','ocr_only')]:
                for i, line in enumerate(item[field]):
                    source[f'p{page:03d}_{prefix}{i}'] = line['text']
    source.update({c['cell_id']: c['value'] for c in cells})
    def words(text):
        return Counter(s for word in text.split() if (s := word.strip('[]|;:,()')))
    present = []
    for chunk in chunks:
        # Line and cell IDs can describe the same visible amount. Consume
        # occurrences separately within each representation.
        available = [words(chunk['text']),words(chunk['text'])]
        for key in chunk['source_units']:
            pool=available[bool(re.match(r'^p\d+_[mt]',key))]
            if key in source and words(source[key]) <= pool:
                present.append(key)
                pool -= words(source[key])
    add('chunking', 'source content', 'line words and cell values in their owning chunk', source, present)
    # All T1 chunk identifiers bind the emitted text and first source ID.
    wanted, observed = [], []
    for chunk in chunks:
        first = next(iter(chunk['source_units']), '')
        text = chunk['text']
        if chunk['kind'] != 'text_section':
            # Furniture is attached after the table/page-note ID was computed.
            for p, footer in chunk.get('running_header_footer', {}).items():
                text = text.replace(f' | running header/footer on page {p}: {footer}]\n', ']\n', 1)
        digest = sha256((text + '|' + first).encode()).hexdigest()[:16]
        wanted.append(f"{chunk['kind']}:{chunk['page']}:{digest}")
        observed.append(chunk['chunk_id'])
    add('chunking', 'chunk fingerprints', 'text-layer chunk creation hashes', wanted, observed)


def office_content(add, run, receipt, units, chunks, cells):
    """Reopen admitted native files. Verify raw XML text and cell identities independently."""
    from o1_office import archive_guard, sweep, logical_chunks
    kind = receipt['kind']
    src = run / 'admitted' / receipt['source']
    if src.parent.resolve() != (run / 'admitted').resolve() or src.is_symlink():
        raise ValueError('unsafe Office source')
    data = src.read_bytes()
    add('reader', 'Office source', 'admitted file SHA256', [receipt['source_sha256']], [sha256(data).hexdigest()])
    try:
        reconstructed = list(logical_chunks(chunks))
    except ValueError as error:
        add('chunking', 'native fragments', str(error), ['complete source order'], [])
        return
    if kind not in ('xlsx','docx','pptx'):
        return
    problem = archive_guard(data)
    if problem:
        raise ValueError(problem)
    missing = sweep(src, kind, chunks)
    add('reader', 'Office text', 'unmatched original OOXML text and chart entries',
        [f'{part}@{fingerprint(text)}' for part, text in missing], [])
    def coordinate(u):
        return re.sub(r'_[rht](\d+)_c?(\d+)$', r'_\1_\2', u)
    coords = [coordinate(k) for k in units]
    expected = []
    printed = {}
    raw_values = {}
    if kind == 'xlsx':
        import openpyxl
        from o1_office import show
        book = openpyxl.load_workbook(src, data_only=False)
        values = openpyxl.load_workbook(src, data_only=True)
        try:
            for i, sheet in enumerate(book.worksheets, 1):
                for (r, c), cell in sheet._cells.items():
                    if cell.value is not None and str(cell.value).strip():
                        key = f's{i:02d}_{r-1}_{c-1}'
                        expected.append(key)
                        original = values[sheet.title].cell(r,c)
                        value = original.value
                        display = show(value, original.number_format)
                        if display is None and cell.data_type == 'f':
                            display = f'[formula {cell.value} has no stored result]'
                        printed[key] = display
                        if type(value) in (int, float):
                            raw_values[key] = (repr(value), original.number_format)
        finally:
            book.close()
            values.close()
        actual = [u for u in coords if re.fullmatch(r's\d+_\d+_\d+', u)]
    elif kind == 'docx':
        import docx
        from docx.oxml.ns import qn
        doc = docx.Document(src)
        for i, table in enumerate(doc.tables,1):
            seen = set()
            for r, row in enumerate(table.rows):
                for c, cell in enumerate(row.cells):
                    if cell._tc in seen: continue
                    seen.add(cell._tc)
                    if any((e.text or '').strip() for e in cell._tc.iter(qn('w:t'))):
                        from o1_office import _docx_text
                        key = f'd_t{i:02d}_{r}_{c}'
                        expected.append(key)
                        printed[key] = ' '.join(x for x in (_docx_text(q) for q in cell._tc.iter(qn('w:p'))) if x)
        actual = [u for u in coords if re.fullmatch(r'd_t\d+_\d+_\d+', u)]
        from o1_office import _docx_text
        index = 0
        for block in doc.element.body.iterchildren():
            if block.tag in (qn('w:tbl'),qn('w:sectPr')):
                continue
            text = _docx_text(block, skip_boxes=block.tag==qn('w:p'))
            if text or block.tag==qn('w:p'):
                index += 1
            if text:
                expected.append(f'd_p{index}')
                printed[f'd_p{index}'] = text
        actual += [u for u in coords if re.fullmatch(r'd_p\d+', u)]
    else:
        from pptx import Presentation
        from pptx.enum.shapes import MSO_SHAPE_TYPE
        def shapes(group, prefix=''):
            for index, shape in enumerate(group):
                sid = prefix + str(index)
                if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
                    yield from shapes(shape.shapes, sid+'_')
                else:
                    yield sid, shape
        for i, slide in enumerate(Presentation(src).slides,1):
            table = 0
            for sid, shape in shapes(slide.shapes):
                if shape.has_text_frame and shape.text.strip():
                    expected.append(f's{i:02d}_sh{sid}')
                if shape.has_table:
                    table += 1
                    for r, row in enumerate(shape.table.rows):
                        for c, cell in enumerate(row.cells):
                            if cell.text.strip():
                                key = f's{i:02d}_t{table}_{r}_{c}'
                                expected.append(key)
                                printed[key] = cell.text.strip()
        actual = [u for u in coords if re.fullmatch(r's\d+_(?:sh[\d_]+|t\d+_\d+_\d+)',u)]
    add('reader', 'native coordinates', 'admitted workbook, document or slide objects', expected, actual)
    add('reconcile', 'native value identities', 'native cell units', [u for u in units if re.search(r'_r\d+_c\d+$', u)],
        [c['cell_id'] for c in cells])

    owners = {coordinate(u): ch['text'] for ch in reconstructed for u in ch['source_units']}
    add('chunking', 'native text by coordinate', 'display text from original Office objects', list(printed),
        [key for key, value in printed.items() if value and value in owners.get(key, '')])
    expected_values, actual_values = [], []
    for cell in cells:
        key = coordinate(cell['cell_id'])
        if key not in printed:
            continue
        expected_values.append((key, fingerprint([printed[key], raw_values.get(key)])))
        raw = (cell.get('raw_value'), cell.get('number_format')) if key in raw_values else None
        actual_values.append((key, fingerprint([cell['value'], raw])))
    add('reconcile', 'native values by coordinate', 'Office value, raw digits and number format',
        expected_values, actual_values)


def page_counts(raw, layout, cells):
    """Diagnostic breakdown. A missing reader is different from an empty page."""
    data=(layout or {}).get('pages',{}).get(str(raw['info']['page']),{})
    tables=data.get('tables',[])
    counts=dict(text_lines=len(raw.get('lines',[])),ocr_only=len(raw.get('ocr_only',[])),
                ocr_words=len(raw.get('ocr_boxes',[])),layout_tables=len(tables),
                layout_cells=sum(len(t['cells']) for t in tables),pictures=len(data.get('pictures',[])),
                extracted_cells=len(cells),extracted_tables=len({c['table'] for c in cells}),
                agreed=0,single_reader=0,unresolved=0,blank=0,disputed=0)
    for cell in cells:
        check=cell.get('verification','')
        if cell.get('status')=='blank': key='blank'
        elif cell.get('arithmetic_status')=='discrepancy' or cell.get('structure_source') in (
                'period_conflict','header_mismatch','arithmetic_conflict'): key='disputed'
        elif check.startswith('two_readers'):key='agreed'
        elif check.startswith('single_reader'):key='single_reader'
        else:key='unresolved'
        counts[key]+=1
    return counts


def archive_inventory(add, message, intake):
    """Read original payloads again, independent of staged files and processing receipts."""
    from email_thread import magic_type, inventory
    from mail_containers import expand
    roots=[]
    seen=set()
    for item in inventory(message):
        if item.get('role') not in ('attachment','unnamed_part','inline_image'):continue
        data=item.get('data') or b''
        key=item.get('sha256')
        roots.append(dict(part=item['part'],filename=item.get('filename') or 'attachment',
                     data=data,sha256=key,detected_type=magic_type(data,item.get('filename')),
                     outcome='staged' if key and key not in seen else 'duplicate'))
        seen.add(key)
    members=expand(roots,magic_type)
    children=[x for k in ('attachments','not_staged') for x in intake.get(k,[]) if '!' in str(x.get('part',''))]
    if members or children:
        def keys(items):
            return [(i['part'],i.get('archive_parent'),i.get('filename'),i.get('sha256'),i.get('outcome'),i.get('reason')) for i in items]
        add('intake','archive members','original archive directories and member hashes',keys(members),keys(children))
    return members
