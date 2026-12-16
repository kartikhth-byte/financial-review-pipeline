"""Fail-closed mechanical checks. These do not establish semantic entailment."""
import json
import re
from decimal import Decimal, InvalidOperation
from claim_context import mask_references, numeric_value, unit_supported, QUANTITY, PAGE_REFERENCE
from answer_precision import two_decimal_places
import multi_document as multi

from financial_numbers import THOUSANDS_LABEL, unit_key


def numbers(text):
    # Preserve signs around currency and parentheses; compare quantities rather
    # than digit fragments such as the 12 inside -£12 or (12).
    values = (numeric_value(m.group()) for m in QUANTITY.finditer(str(text)))
    return {format(v.normalize(), 'f') for v in values if v is not None}


def displayed_quantities(text):
    """Keep the sign implied by an immediately preceding, non-negated decrease."""
    for match in QUANTITY.finditer(text):
        value = numeric_value(match.group())
        prefix = text[:match.start()]
        # Only infer an omitted sign in a narrow legacy prose construction.
        # Graph answers bind the signed printed cell directly.
        down = re.search(r'\b(?:fell|declined|decreased|reduced|dropped|down|lower|'
                         r'disminuyó|descendió|bajó|cayó|reculé|diminué|baissé|baisse|'
                         r'sank|sanken|fiel|zurückgegangen|verringerte sich)'
                         r'(?:\s+(?:by|en|de|un|um|von))?\s*(?:(?:about|around)\s*)?$', prefix, re.I)
        if value is not None and value > 0 and down:
            clause = re.split(r'[.!?;\n]|\b(?:but|whereas)\b', prefix[:down.start()], flags=re.I)[-1]
            if not re.search(r"\b(?:not|never|no|neither|nor|pas|jamais|nicht|kein|nunca)\b|n't\b", clause, re.I):
                value = -value
        yield value


def displayed_numbers(text):
    return {format(v.normalize(), 'f') for v in displayed_quantities(text) if v is not None}


def unresolved(status):
    return any(x in (status or '').lower() for x in ('unresolved', 'disagree', 'unknown'))


def note_reference(status):
    """A number in a notes column (or an unheaded column that may be one): it is not an amount."""
    return (status or '').lower().startswith(('note_reference', 'possible_reference'))


def layout_uncertain(status):
    """A value from a chart-like or loose table: the digits may be right, its row/column meaning is not established."""
    return 'layout_uncertain' in (status or '').lower()


def verify(ans, conn, calcs, numval):
    numval = numeric_value
    claims = ans.get('claims', [])
    if not claims:
        return False, [{'ok': False, 'problems': ['No source-checked claims; abstention is not verification.']}]
    results = []
    for c in claims:
        r = {'statement': c.get('statement', ''), 'kind': c.get('kind'), 'problems': [], 'notes': []}
        texts, cells, calculations, datapoints, pages = [], [], [], [], set()
        source_documents=set()
        scoped=multi.many(conn)
        def track(sid):
            if scoped:
                try: source_documents.add(multi.source_document(conn,sid)['document_id'])
                except ValueError as error: r['problems'].append(str(error))
            return multi.split(sid)[2]
        def confidence(status, sid):
            if note_reference(status): r['problems'].append(f'cited source {sid} is a note reference (a number pointing to a note), not an amount')
            elif unresolved(status): r['problems'].append(f'cited source {sid} has unresolved extraction')
            elif layout_uncertain(status): r['problems'].append(f'cited source {sid} comes from a chart-like or loose layout; what its value refers to is uncertain, so it cannot be verified mechanically (check the page)')
            elif 'single_reader' in (status or ''): r['notes'].append(f'{sid} was read by one reader only')
        for sid in c.get('sources', []):
            page_match = re.match(r'^p(\d+)_|^[a-z_]+:(\d+):', track(sid) if sid not in calcs else sid)
            if page_match: pages.add(int(next(x for x in page_match.groups() if x)))
            if sid in calcs:
                calc = calcs[sid]; calculations.append(calc)
                if not calc.get('source_checked'): r['problems'].append('calculation includes unverified or literal inputs')
                for value in calc.get('inputs', {}).values():
                    confidence(value.get('verification'), sid)
                    cell_id = value.get('cell_id')
                    if cell_id:
                        local_cell_id=track(cell_id)
                        row = conn.execute('SELECT value, unit, verification, col_header, row_label, period FROM cells WHERE cell_id=%s', (cell_id,)).fetchone()
                        if scoped and not row: r['problems'].append('calculation input is outside the selected source evidence')
                        if row and len(row)>3: texts.append(' '.join(str(x or '') for x in row[3:]))
                        pm = re.match(r'p(\d+)_', local_cell_id)
                        if pm: pages.add(int(pm[1]))
                continue
            row = conn.execute('SELECT value, unit, verification, col_header, row_label, period FROM cells WHERE cell_id=%s', (sid,)).fetchone()
            if row:
                cells.append(row[:2]); confidence(row[2], sid)
                if len(row) > 3: texts.append(' '.join(str(x or '') for x in row[3:]))
                continue
            row = conn.execute('SELECT text, source_units, metadata FROM chunks WHERE chunk_id=%s', (sid,)).fetchone()
            if row:
                texts.append(row[0]); meta = row[2] or {}
                if isinstance(meta, str): meta = json.loads(meta)
                if not meta: r['problems'].append('chunk lacks extraction provenance; rebuild in a fresh database')
                confidence(meta.get('verification'), sid)
                pages.update(meta.get('pages', []))
                datapoints.extend(meta.get('datapoints', []))
                units = row[1] or []
                if isinstance(units, str): units = json.loads(units)
                for uid in units:
                    cell = conn.execute('SELECT value, unit, verification, col_header, row_label, period FROM cells WHERE cell_id=%s', (uid,)).fetchone()
                    if not cell: continue
                    # a note reference in the cited row is not a candidate amount; it neither supports the claim nor
                    # makes an unrelated figure in the same row unverifiable
                    if note_reference(cell[2]): continue
                    cells.append(cell[:2]); confidence(cell[2], uid)
                continue
            # concat_ws skips NULLs: a message with no converted date or no subject is still checkable text
            row = conn.execute("SELECT concat_ws(' ', body, subject, sent::text) FROM messages WHERE msg_key=%s", (sid,)).fetchone()
            if row: texts.append(row[0] or ''); continue
            r['problems'].append(f'cited id does not exist: {sid}')
        if not c.get('sources'): r['problems'].append('no sources cited')
        if scoped:
            declared=c.get('document_ids')
            if not isinstance(declared,list) or not all(isinstance(d,str) for d in declared) or set(declared)!=source_documents:
                r['problems'].append('document_ids must match the cited source documents')
            if c.get('kind')=='reported' and len(source_documents)!=1:
                r['problems'].append('report each document value in a separate claim')
            if len(source_documents)!=1 and PAGE_REFERENCE.search(c.get('statement','')):
                r['problems'].append('page references require a claim attributed to one document')
        value, kind = c.get('value'), c.get('kind')
        total_pages = None
        if any(m[2] or m[3] for m in PAGE_REFERENCE.finditer(c.get('statement', ''))):
            if scoped and len(source_documents)==1:
                count, first, last = conn.execute('SELECT count(*), min(page), max(page) FROM pages WHERE _document_id=%s',(next(iter(source_documents)),)).fetchone()
            elif scoped:
                count,first,last=0,None,None
            else:
                count, first, last = conn.execute('SELECT count(*), min(page), max(page) FROM pages').fetchone()
            # Physical pages must form the complete sequence 1..N. A maximum
            # alone would silently accept an incomplete inventory as a total.
            if count and first == 1 and count == last: total_pages = count
        quantity_statement, ref_problems = mask_references(c.get('statement', ''), texts, pages, total_pages)
        r['problems'].extend(ref_problems)
        # A printed unit label such as £000 is not an additional amount of zero.
        # Only remove it when the declared unit and cited evidence support it.
        def mask_unit_label(match):
            label_unit = unit_key(match.group())
            supported = any(unit_key(u) == label_unit for _, u in cells)
            supported = supported or any(unit_key(m.group()) == label_unit for t in texts for m in THOUSANDS_LABEL.finditer(t))
            return ' ' if supported and label_unit == unit_key(c.get('unit')) else match.group()
        quantity_statement = THOUSANDS_LABEL.sub(mask_unit_label, quantity_statement)
        stmt_nums = displayed_numbers(quantity_statement)
        stated_unit = unit_key(c.get('statement', ''))
        if any(stated_unit[:3]):
            if not c.get('unit'): r['problems'].append('statement gives a unit but claim does not declare it')
            elif stated_unit[:3] != unit_key(c['unit'])[:3]: r['problems'].append('statement unit differs from declared claim unit')
        if kind not in ('reported', 'calculated', 'qualitative'): r['problems'].append('invalid claim kind')
        if stmt_nums and (kind == 'qualitative' or value in (None, '')):
            r['problems'].append('numerical statement must declare a reported or calculated value')
        if value not in (None, ''):
            v = numval(value)
            # Check the value the user actually sees, not only a hidden field.
            # Context references (dates/pages) are masked for numeric claims.
            if kind in ('reported', 'calculated'):
                if v is not None:
                    if format(v.normalize(), 'f') not in stmt_nums:
                        r['problems'].append('declared value is not displayed in the claim statement')
                else:
                    literal = re.sub(r'\s+', ' ', str(value)).strip()
                    pattern = r'(?<![\w@.])' + re.escape(literal) + r'(?![\w@]|\.\w)'
                    if not re.search(pattern, re.sub(r'\s+', ' ', c.get('statement', '')), re.I):
                        r['problems'].append('declared literal is not displayed in the claim statement')
            if kind == 'reported':
                candidates = {m.group().strip() for t in texts for m in QUANTITY.finditer(t)}
                found = any(str(value).strip() == str(cv).strip() or (v is not None and numval(cv) == v) for cv, _ in cells)
                found = found or (v is not None and any(numval(x) == v for x in candidates))
                if v is None and not any(unit_key(c.get('unit'))[:3]):
                    literal = re.sub(r'\s+', ' ', str(value)).strip()
                    pattern = r'(?<![\w@.])' + re.escape(literal) + r'(?![\w@]|\.\w)'
                    found = found or any(re.search(pattern, re.sub(r'\s+', ' ', t), re.I) for t in texts)
                if not found and v is not None and v < 0:
                    found = any(v in displayed_quantities(t) for t in texts)
                if not found: r['problems'].append(f'value {value} not found as a complete number in cited sources')
                if any(u for cv, u in cells if numval(cv) == v) and not c.get('unit'): r['problems'].append('reported value must declare its source unit')
                if c.get('unit') and cells and not any(unit_key(c['unit']) == unit_key(u) for cv, u in cells if numval(cv) == v):
                    r['problems'].append('currency or scale differs from cited value')
                if c.get('unit') and not cells:
                    if not unit_supported(v, c['unit'], texts, datapoints, unit_key):
                        r['problems'].append('claimed currency/scale is not supported by cited text')
                supported = {x for t in texts for x in numbers(t) | displayed_numbers(t)} | {x for cv, _ in cells for x in numbers(cv)} | numbers(value)
                if stmt_nums - supported: r['problems'].append('statement includes additional unsupported numbers')
            elif kind == 'calculated':
                good = False
                percentage = unit_key(c.get('unit'))[2] == 'percent' or any(unit_key(calc.get('unit'))[2] == 'percent' for calc in calculations)
                for calc in calculations:
                    if v is not None:
                        q = Decimal(1).scaleb(-max(0, -v.as_tuple().exponent))
                        rounded = Decimal(two_decimal_places(calc['result'])) if percentage else Decimal(calc['result']).quantize(q)
                        if rounded == v and (not c.get('unit') or unit_key(c['unit']) == unit_key(calc.get('unit'))): good = True
                if not good: r['problems'].append('value or unit does not match a source-checked calculation')
                if percentage:
                    if unit_key(c.get('unit'))[2] != 'percent':
                        r['problems'].append('calculated percentage must declare its percent unit')
                    display_ok = v is not None and v.is_finite() and v.as_tuple().exponent == -2
                    statement_ok = display_ok and any(
                        quantity is not None and quantity == v and quantity.as_tuple().exponent == -2
                        for quantity in displayed_quantities(quantity_statement))
                    if not display_ok or not statement_ok:
                        expected = sorted({two_decimal_places(calc['result']) + '%' for calc in calculations if unit_key(calc.get('unit'))[2] == 'percent'})
                        r['problems'].append('calculated percentages must use exactly two decimal places in both value and statement; calculator display: ' + ', '.join(expected))
                supported_calc = numbers(value)
                for calc in calculations:
                    if calc.get('source_checked'):
                        supported_calc |= numbers(calc.get('result'))
                        for inp in calc.get('inputs', {}).values(): supported_calc |= numbers(inp.get('printed'))
                if stmt_nums - supported_calc: r['problems'].append('calculated statement includes undeclared numbers')
        if kind == 'qualitative': r['notes'].append('Source existence checked; qualitative meaning requires human review.')
        r['ok'] = not r['problems']; results.append(r)
    # Free prose must be represented by claims, not just share a few digits with them.
    normalize = lambda s: re.sub(r'\s+', ' ', str(s)).strip()
    remaining = normalize(ans.get('answer', ''))
    for c in sorted(claims, key=lambda c: len(c.get('statement', '')), reverse=True):
        statement = normalize(c.get('statement', ''))
        if statement: remaining = remaining.replace(statement, '')
    if remaining.strip(' \n-*•'):
        results.append({'ok': False, 'problems': ['answer prose contains text not covered by the submitted claim statements']})
    return all(r['ok'] for r in results), results
