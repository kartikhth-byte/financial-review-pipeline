"""Source-bound checks on PDF table readings, before verification and chunking.

Never modify reader outputs. Each derived field carries the evidence for its
scope. A failed consistency check can withhold a value but cannot choose a sign.
"""

from collections import Counter, defaultdict
from decimal import Decimal, localcontext
from statistics import median
import re

from financial_numbers import convention, currencies, numeric_value, unit_of, scale_of

DASHES = {'-', '–', '—', '−'}
DATE = re.compile(
    r'(?i)\b(?:(?P<day>\d{1,2})\s+(?P<month>[a-z]{3,9})|(?P<mon>[a-z]{3,9})\s+(?P<d>\d{1,2}),?)\s+((?:19|20)\d{2})\b'
)
YEAR = re.compile(r'(?<![\d.,])(?:19|20)\d{2}(?:\s*[/–-]\s*\d{2,4})?(?!\d|[.,]\d)')
NA = re.compile(r'(?i)\b(?:n\s*/\s*a|not applicable)\b')


def hold(cell, reason):
    cell.setdefault('financial_holds', [])
    if reason not in cell['financial_holds']:
        cell['financial_holds'].append(reason)
    if not cell.get('association', '').startswith('uncertain'):
        cell['association'] = 'uncertain: ' + reason


def model(c):
    return c.get('structure_model') or {}


def clean(value):
    return ' '.join((value or '').split())


def date(text):
    matches = list(DATE.finditer(text or ''))
    if len(matches) != 1:
        return None
    m = matches[0]
    month = (m['month'] or m['mon'])[:3].lower()
    if month not in 'jan feb mar apr may jun jul aug sep oct nov dec'.split():
        return None
    return int(m[5]), month, int(m['day'] or m['d']), m[0]


def fiscal_interval(start, end):
    if not start or not end:
        return None
    if start[1:3] == ('jan', 1) and end[1:3] == ('dec', 31) and start[0] == end[0]:
        return str(start[0])
    if (start[1:3], end[1:3]) in (
        (('apr', 1), ('mar', 31)),
        (('jul', 1), ('jun', 30)),
        (('oct', 1), ('sep', 30)),
    ) and end[0] == start[0] + 1:
        return f'{start[0]}/{end[0]%100:02d}'
    return None


def compatible(values):
    """A single currency, amount scale and decimal convention are required."""
    units = {c.get('unit') for c in values}
    if len(units) != 1 or len(currencies(next(iter(units)))) != 1:
        return False
    return not any(
        c.get('period_conflict') or c.get('structure_source') in ('note_reference', 'possible_reference')
        for c in values
    )


def reconcile(values, signed):
    """Return a result only for complete monetary series. Use half a printed
    quantum per rounded value. Never let rounded-away changes prove a sign."""
    if len(values) < 3 or not compatible(values):
        return None
    formats = {convention(c['value']) for c in values} - {None}
    if len(formats) > 1:
        return None
    sep = next(iter(formats), None)
    nums = []
    for c in values:
        v = c['value']
        if not v or v in DASHES or '%' in v or len(v) > 80:
            return None
        try:
            n = numeric_value(v, decimal=sep, arithmetic=True)
        except ValueError:
            return None
        if n is None:
            return None
        nums.append(n.copy_negate() if c['cell_id'] in signed else n)
    with localcontext() as ctx:
        ctx.prec = 180
        tolerance = sum(Decimal(1).scaleb(n.as_tuple().exponent) for n in nums) / 2
        delta = sum(nums[:-1]) - nums[-1]
        return dict(
            status='consistent' if abs(delta) <= tolerance else 'discrepancy',
            difference=str(delta),
            tolerance=str(tolerance),
            inputs=[c['cell_id'] for c in values],
            closing=str(nums[-1]),
        )


def sign_candidates(rows, index):
    """A narrow mark in the gutter is not itself a column. Require a positive
    magnitude, the same baseline and either an explicit signed model cell or
    two adjacent populated columns with a mark between their aligned values."""
    slots = defaultdict(set)
    candidates = {}
    for row in rows:
        for i, mark in enumerate(row[:-1]):
            if mark['value'] not in ('-', '−', '–'):
                continue
            amount = row[i + 1]
            a, b = model(mark), model(amount)
            if not a or not b or (a['table'], a['row']) != (b['table'], b['row']):
                continue
            left, right = mark['bbox_pt'], amount['bbox_pt']
            h = max(1, right[3] - right[1])
            if abs(left[1] - right[1]) > 0.35 * h or not 0 <= right[0] - left[2] <= 5 * h:
                continue
            if not re.fullmatch(r"\d[\d.,'’ ]*", amount['value']) or not numeric_value(amount['value']):
                continue
            dc = index.get((a['table'], a['row'], a['col']))
            if not dc:
                continue
            raw = re.sub(r'\s+', '', dc['text'])
            explicit = a['col'] == b['col'] and raw == mark['value'] + amount['value'].replace(' ', '')
            if not explicit:
                if i == 0 or a['col'] + 1 != b['col'] or mark['value'] not in raw:
                    continue
                previous = row[i - 1]
                if any(model(previous).get(k) != a[k] for k in ('table', 'row', 'col')):
                    continue
                if previous['value'] in DASHES or numeric_value(previous['value']) is None:
                    continue
                if not 0 <= left[0] - previous['bbox_pt'][2] <= 1.5 * h:
                    continue
                if previous['value'].replace(' ', '') + mark['value'] not in raw:
                    continue
            key = (b['table'], b['col'], round(left[0]), round(right[2]))
            slots[key].add(b['row'])
            candidates[amount['cell_id']] = (mark, amount, key, explicit)
    return candidates, slots


def check_movements(tables, index):
    rows = [r['cells'] for t in tables for r in t['rows'] if r.get('band') is not None]
    candidates, slots = sign_candidates(rows, index)
    for row in rows:
        by_location = defaultdict(list)
        for c in row:
            m = model(c)
            if m and c['value'] not in DASHES:
                by_location[m['table'], m['row']].append(c)
        for values in by_location.values():
            anchors = [
                (i, date(c.get('col_header'))) for i, c in enumerate(values) if date(c.get('col_header'))
            ]
            for (start, opening), (end, closing) in zip(anchors, anchors[1:]):
                interval = fiscal_interval(opening, closing)
                series = values[start : end + 1]
                if not interval or len(series) < 3 or not compatible(series):
                    continue
                cols = [model(c)['col'] for c in series]
                if cols != list(range(cols[0], cols[-1] + 1)):
                    continue
                if any(c.get('period') and c['period'] != interval for c in series[1:-1]):
                    continue
                if not any(
                    re.search(
                        r'(?i)\b(?:additions?|disposals?|retirements?|movements?|transfers?|charge|depreciation|acquisitions?)\b',
                        c.get('col_header') or '',
                    )
                    for c in series[1:-1]
                ):
                    continue
                proposed = {c['cell_id'] for c in series[1:-1] if c['cell_id'] in candidates}
                if any(not candidates[k][3] and len(slots[candidates[k][2]]) < 2 for k in proposed):
                    continue
                result = reconcile(series, proposed)
                if not result:
                    continue
                for c in series:
                    c['balance_check'] = result
                if result['status'] == 'discrepancy':
                    for c in series:
                        hold(c, 'printed closing balance does not reconcile with signed movements')
                    continue
                for c in series[1:-1]:
                    if not c.get('period'):
                        c.update(period=interval, period_basis=f'column bounds: {opening[3]} to {closing[3]}')
                # Test every alternative against the same unmodified row.
                alternates = {k: reconcile(series, proposed - {k}) for k in proposed}
                if any(not alt or alt['status'] != 'discrepancy' for alt in alternates.values()):
                    for c in series:
                        hold(c, 'printed rounding cannot disambiguate a detached sign')
                    continue
                for k in sorted(proposed):
                    mark, c, _, explicit = candidates[k]
                    c.update(
                        sign_cell_id=mark['cell_id'],
                        sign_bbox_pt=mark['bbox_pt'],
                        sign_basis='signed model cell' if explicit else 'repeated aligned sign slot',
                        value=mark['value'] + c['value'],
                    )
                    mark['sign_for'] = k
                    hold(mark, 'sign component of ' + k + ', not a separate amount')
    for mark, c, _, _ in candidates.values():
        if not c.get('sign_cell_id'):
            hold(mark, 'possible detached sign, no proven amount assignment')
            hold(c, 'possible detached sign, unsigned magnitude unsafe')


def _text(row):
    return clean(' '.join(x['text'] for x in row))


def _inside(w, box):
    return (
        box[0] - 1 <= (w['x0'] + w['x1']) / 2 <= box[2] + 1
        and box[1] - 1 <= (w['y0'] + w['y1']) / 2 <= box[3] + 1
    )


def _axis(rows):
    """Right-aligned amounts, excluding merged boxes and header rows."""
    edges = defaultdict(list)
    for row in rows.values():
        for dc in row:
            text = clean(dc['text'])
            if (
                not dc.get('bbox')
                or dc['column_header']
                or dc['row_section']
                or dc['col_end'] != dc['col'] + 1
                or not dc['col']
                or text in DASHES
            ):
                continue
            if numeric_value(text) is not None or re.fullmatch(r'\d{2}[./]\d{2}[./]\d{2,4}', text):
                edges[dc['col']].append(dc['bbox'][2])
    return {i: median(v) for i, v in edges.items() if len(v) >= 2}


def _same_line(a, b):
    return min(a['y1'], b['y1']) - max(a['y0'], b['y0']) > 0.55 * min(a['y1'] - a['y0'], b['y1'] - b['y0'])


def header_edits(rows, words, axes):
    """Find fragments assigned across a rule. Never redistribute a centred
    spanning caption just because it is narrower than the columns it covers."""
    edits = defaultdict(list)
    disputes = set()
    for row in rows.values():
        for x in row:
            if not x['column_header'] or not x.get('bbox') or not x['col']:
                continue
            text = clean(x['text'])
            if not text:
                continue
            span = range(x['col'], x['col_end'])
            left, right = span.start, span.stop - 1
            tokens = [w for w in words if _inside(w, x['bbox']) and w['text'] in text.split()]
            if len(tokens) < 1:
                continue
            if any(
                _same_line(w, v)
                and w['text'] != v['text']
                and min(w['x1'], v['x1']) - max(w['x0'], v['x0'])
                > 0.55 * min(w['x1'] - w['x0'], v['x1'] - v['x0'])
                for i, w in enumerate(tokens)
                for v in tokens[:i]
            ):
                disputes.update(span)
                continue
            if Counter(w['text'] for w in tokens) != Counter(text.split()):
                continue
            if len(span) > 1:
                if YEAR.fullmatch(text) or currencies(text):
                    continue
                # E.g. a year on its own line followed by a right-aligned
                # word above one column. The year remains shared.
                parts = [w for w in tokens if not YEAR.fullmatch(w['text'])]
                if not parts:
                    continue
                lined = [(min(span, key=lambda j: abs(axes.get(j, -1e4) - w['x1'])), w) for w in parts]
                hits = {j for j, w in lined if abs(axes.get(j, -1e4) - w['x1']) <= 4}
                if len(hits) > 1 and all(_same_line(parts[0], w) for w in parts):
                    for col in span:
                        keep = [
                            w['text']
                            for w in parts
                            if next((j for j in sorted(hits) if w['x1'] <= axes[j] + 4), None) == col
                        ]
                        edits[col].append((text, ' '.join(keep)))
                elif len(hits) == 1:
                    slot = next(iter(hits))
                    next_words = [
                        clean(z['text'])
                        for z in rows.get(x['row_end'], [])
                        if z['col'] == slot and clean(z['text'])
                    ]
                    if not next_words or not next_words[0][0].islower():
                        continue
                    if min(w['x0'] for w in parts) < axes.get(slot - 1, -1) - 3:
                        continue
                    shared = ' '.join(w['text'] for w in tokens if YEAR.fullmatch(w['text']))
                    for col in span:
                        if col != slot:
                            edits[col].append((text, shared))
                continue
            if left not in axes or left + 1 not in axes or axes[left + 1] - axes[left] < 12:
                continue
            # A line ending exactly at the numeric right edge, followed
            # by words in the next slot. Only move those with source proof.
            spill = [
                w
                for w in tokens
                if w['x0'] >= axes[left] - 0.5 and w['x1'] > axes[left] + 5 and w['x1'] < axes[left + 1] + 2
            ]
            other = [w for w in tokens if w not in spill]
            if (
                not spill
                or any(w['text'].lower() in ('in', 'of', 'at', 'to', 'or', 'on', 'by') for w in spill)
                or not other
                or not any(abs(v['x1'] - axes[left]) < 3 for v in other)
            ):
                continue
            if any(YEAR.match(w['text']) or re.search(r'[£$€%\d]', w['text']) for w in spill):
                continue
            if all(any(_same_line(w, v) and 0 <= w['x0'] - v['x1'] < 10 for v in other) for w in spill):
                edits[left].append((text, _text(other)))
                # There is no proof of the reading order in a neighbouring
                # multiline header. Do not silently publish the other half.
                disputes.add(left + 1)
    return edits, disputes


def scoped_periods(rows):
    """Close each movement interval at the next dated balance, respecting
    section breaks and comparatives. Preserve the actual boundary strings."""
    periods = {}
    prior = None
    for r in sorted(rows):
        label = _text(x for x in rows[r] if x['col'] == 0)
        bounds = []
        for part in re.split(r'\s+(?:/|and)\s+', label, flags=re.I):
            d = date(part)
            numeric = re.search(r'\b(0?1|3[01])\.(0?1|12)\.((?:19|20)\d{2})\b', part)
            if numeric and re.search(r'(?i)\bbalance\b', label):
                d = (int(numeric[3]), 'jan' if int(numeric[2]) == 1 else 'dec', int(numeric[1]), numeric[0])
            # Incidental dates inside a transaction (an interim dividend,
            # for example) are not balance anchors.
            if d and (
                re.search(r'(?i)\b(?:at|balance|as of|as on|brought forward|carried forward)\b', label)
                or clean(label) == d[3]
            ):
                bounds.append(d)
        if not bounds:
            if re.match(r'(?i)^(?:note\s+\d+|cost|depreciation|amortisation|net book value)\s*:?$', label):
                prior = None
            continue
        d = bounds[0]
        if prior:
            n, opening = prior
            interval = fiscal_interval(opening, d)
            if (
                not interval
                and opening[1:3] == d[1:3] == ('dec', 31)
                and opening[0] + 1 == d[0]
                and re.search(r'(?i)\b(?:balance|at)\b', label)
            ):
                interval = str(d[0])
            if interval and r - n > 1:
                # A balance can be followed by its own breakdown before
                # next year's movements. Repeated rows just after each year
                # end have two possible owners. Do not infer either period.
                start = n + 1
                if opening[1:3] == d[1:3] == ('dec', 31):
                    while start < r:
                        first = _text(x for x in rows.get(start, []) if x['col'] == 0)
                        other = _text(x for x in rows.get(r + start - n, []) if x['col'] == 0)
                        if not first or first.casefold() != other.casefold():
                            break
                        start += 1
                for i in range(start, r):
                    periods[i] = interval, f'row bounds: {opening[3]} to {d[3]}'
        if len(bounds) == 1 and re.search(r'(?i)\bbalance at\b', label):
            periods[r] = d[3], 'balance date in row label'
        prior = r, bounds[-1]
    return periods


def _multi_panel(rows, axes):
    """Identify a second stub after a populated series of numeric columns."""
    labels = Counter()
    for row in rows.values():
        for x in row:
            if x['col'] < 2 or x['column_header'] or x['row_section']:
                continue
            if len(re.findall(r'[^\W\d_]', x['text'])) >= 4 and not currencies(x['text']):
                labels[x['col']] += 1
    return [
        col
        for col, n in labels.items()
        if n >= 3 and sum(i < col for i in axes) >= 2 and any(i > col for i in axes) and col not in axes
    ]


def _infer_unit(c, row, caption):
    label = clean(c.get('row_label'))
    col = clean(c.get('col_header'))
    text = label + ' ' + col
    if (
        c.get('unit')
        or c.get('measure_unit')
        or c.get('structure_source') in ('note_reference', 'possible_reference')
    ):
        return
    if re.search(r'(?i)\bper\s+|/\s*(?:employee|unit|share)|\bratio\b', text):
        return
    # A unit lost in the layout reading is usable when the model's own
    # column has the identical words plus just that unit. No sibling lookup.
    if not re.search(r'(?i)\b(?:count|number|fte|headcount|percent|years?)\b|%', text):
        other = clean(model(c).get('col_header'))
        suffix = other[len(col) :].strip() if col and other.startswith(col + ' ') else ''
        marker = re.fullmatch(r"[£€$¥](?:['’]?0{3}s?|[mk])?", suffix)
        inline = re.search(r"\(([£€$¥](?:['’]?0{3}s?|[mk])?)\)$", label)
        if marker and not currencies(text):
            c.update(unit=unit_of(suffix), unit_basis='identical model column with printed scale')
            return
        if inline and len(currencies(text)) == 1 and not currencies(col):
            c.update(unit=unit_of(inline[1]), unit_basis='printed row currency')
            return
    explicit = [clean(x['text']) for x in row if x['col'] < model(c)['col'] and x.get('bbox')]
    if re.search(r'(?:^|\s)\(?%\)?$', label) and not currencies(text):
        c.update(unit='percent', unit_basis='printed row label')
        return
    if (
        re.search(r'(?i)\b(?:fte[s]?|full[ -]time equivalents?)\b', caption)
        and re.search(r'(?i)\b(?:staff|agency|contract|permanent|other|total|number)\b', col)
        and not re.search(r'(?i)\bheadcount\b', col)
        and not currencies(text)
        and not re.search(r'(?i)\b(?:not|excluding)\s+(?:fte|full)', caption)
    ):
        c.update(measure_unit='FTE', measure_basis='table caption: ' + caption)
        return
    # A dedicated unit stub can name the count or physical unit directly.
    for x in row:
        v = clean(x['text'])
        if (
            0 < x['col'] < model(c)['col']
            and not currencies(text)
            and re.fullmatch(r'(?i)(?:persons|no\.? of employees|cubic met(?:re|er)s)', v)
        ):
            c.update(measure_unit=v, measure_basis='printed unit column')
            return
    matches = []
    measures = [
        (r'(?i)\bMWh\b', 'MWh'),
        (r'(?i)\bkWh\b', 'kWh'),
        (r'(?i)\bm[³3]\b', 'm³'),
        (r'(?i)\b(?:tonnes|tons)\s+(?:of\s+)?CO[₂2](?:e| equivalent)\b', 'tonnes CO₂e'),
        (r'(?i)\b(?:tonnes|tons)\b(?!\s+(?:of\s+)?CO)', 'tonnes'),
        (r'(?i)\bhours\b', 'hours'),
    ]
    for phrase in explicit + [col]:
        matches.extend((unit, phrase) for pattern, unit in measures if re.search(pattern, phrase))
    if len({u for u, _ in matches}) == 1 and not currencies(text):
        c.update(measure_unit=matches[0][0], measure_basis='printed measure: ' + matches[0][1])
    elif re.search(r'(?i)\bFTEs?\b|\bfull[ -]time equivalents?\b', col) and not currencies(col):
        c.update(measure_unit='FTE', measure_basis='column header')
    elif re.search(r'(?i)\bheadcount\b', col) and not currencies(col):
        c.update(measure_unit='headcount', measure_basis='column header')
    elif re.search(r'(?i)\b(?:number of|no[.] of)\s+\w', col) and not currencies(col):
        c.update(measure_unit=clean(YEAR.sub('', col)), measure_basis='column count heading')


def section_dates(rows):
    """A lone date attached to a total may span the entire header block.
    Refuse propagation when a comparative is present on ANY header tier."""
    result = {}
    seen = set()
    for i in sorted(rows):
        if i in seen:
            continue
        start = i
        block = list(rows[i])
        if any(x['column_header'] for x in block):
            while any(x['column_header'] for x in rows.get(i + 1, [])):
                i += 1
                seen.add(i)
                block.extend(rows[i])
        headings = defaultdict(list)
        for x in block:
            if x['col'] > 0 and clean(x['text']):
                headings[x['col']].append(clean(x['text']))
        text = [' '.join(v) for v in headings.values()]
        if any(numeric_value(v) is not None and not YEAR.fullmatch(v) for v in text):
            continue
        if any(re.search(r'(?i)\btotal\b', v) and YEAR.search(v) for v in text):
            years = {v for x in block for v in YEAR.findall(x['text'])}
            result[i] = (
                (next(iter(years)), f'dated total in heading rows {start+1}-{i+1}')
                if len(years) == 1
                else None
            )
        # Comparative tables with a year at the left of the heading row.
        stub = _text(x for x in block if x['col'] == 0)
        if (
            re.fullmatch(r'(?:19|20)\d\d[-/–]\d{2}', stub)
            and len(text) >= 2
            and all(re.search(r'[^\W\d_]', v) and not YEAR.search(v) for v in text)
        ):
            result[i] = (stub.replace('-', '/').replace('–', '/'), f'dated stub in heading row {start+1}')
    return result


def ambiguous_boundaries(rows):
    """Two adjacent identical dates under the same spanner can be the end
    of a movement series and the first snapshot of the next series. The
    model's spanner alone cannot identify which owns the first of the pair."""
    spans = [
        x
        for row in rows.values()
        for x in row
        if x['column_header'] and x['col_end'] > x['col'] + 1 and clean(x['text'])
    ]
    disputed = set()
    for row in rows.values():
        dates = {x['col']: date(x['text']) for x in row if x['column_header'] and date(x['text'])}
        for j, d in dates.items():
            if j + 1 not in dates or dates[j + 1][:3] != d[:3]:
                continue
            for span in spans:
                if span['col'] != j or not span.get('bbox'):
                    continue
                leaf = next(x for x in row if x['col'] == j)
                if (
                    leaf.get('bbox')
                    and span['bbox'][0] > leaf['bbox'][2]
                    and any(k < j and fiscal_interval(opening, d) for k, opening in dates.items())
                ):
                    disputed.add(j)
    return disputed


def _previous_fragment(label, expected, previous):
    """The layout reader may append the last line of the previous record
    before the next multiline row. Require evidence from both stubs."""
    if not label or not expected or label == expected:
        return False
    start = ' '.join(expected.split()[:2])
    before, found, _ = label.partition(start)
    tokens = set(re.findall(r'[^\W\d_]{3,}', before.lower()))
    previous_text = _text(x for x in previous if not x['column_header'] and not x['row_section']).lower()
    return bool(
        found
        and tokens
        and tokens.issubset(set(previous_text.split()))
        and tokens.difference(expected.lower().split())
    )


MOVEMENT_SECTION = re.compile(
    r'(?i)(?:accumulated )?(?:cost(?: or valuation)?|depreciation|amortisation|impairment|net book (?:value|amount)|carrying value)[: ]*'
)


def balance_sections(rows, groups, periods):
    """Attach the section to both endpoints as well as movements. Limit each
    section to its own dated balances, even where the opening and closing
    dates repeat under different accounting headings."""
    sections = dict(groups)
    for r, rr in rows.items():
        label = _text(x for x in rr if x['col'] == 0)
        if MOVEMENT_SECTION.fullmatch(label) and all(
            not x['col']
            or not clean(x['text'])
            or re.fullmatch(r"[£€$¥](?:['’]?0{3}s?|[mk])?", clean(x['text']))
            for x in rr
        ):
            sections[r] = label
    result = {}
    section = None
    for r in sorted(rows):
        if r in sections:
            section = sections[r]
            continue
        label = _text(x for x in rows[r] if x['col'] == 0)
        if re.match(r'(?i)^(?:total|net|note\s+\d+)\b', label):
            section = None
        if not section:
            continue
        bound = periods.get(r, (None, ''))[1]
        if MOVEMENT_SECTION.fullmatch(section):
            opening = date(label)
            if bound.startswith('row bounds:') or (
                opening and re.fullmatch(r'(?i)(?:balance\s+)?at\s+' + re.escape(opening[3]), label)
            ):
                result[r] = section
        elif bound.startswith('row bounds:') and date(section) and date(section)[3] in bound:
            if len(section) <= 120 and not re.search(r'\d[,.]\d{3}', section):
                result[r] = section
    return result


def check_amount_context(c, previous=()):
    """A true transcription can still be unsafe as an amount. Preserve the
    printed token and refuse to infer a sign, currency or reporting scale."""
    if c.get('structure_source') in ('note_reference', 'possible_reference') or c.get('status') == 'blank':
        return
    value = clean(c.get('value'))
    label = clean(c.get('row_label'))
    head = clean(c.get('col_header'))
    if value.count('(') != value.count(')'):
        hold(c, 'unmatched accounting parenthesis, sign unresolved')
    if re.fullmatch(r'(?i)(?:notes?|refs?|references?)\.?', head) and re.fullmatch(
        r'\d{1,4}(?:[a-z]|\([a-z]\))?', value, re.I
    ):
        hold(c, 'identifier under a reference heading, not a proven amount')
    if (
        c.get('unit_basis') == 'table title or header'
        and currencies(c.get('unit'))
        and not currencies(value + ' ' + head)
        and re.search(r'\d\s*(?:[-–—]|to)\s*[^\d\s]*\s*\d', label)
        and currencies(label)
        and re.fullmatch(r'\d+(?:[,.]\d{3})*', value)
    ):
        # A band in the stub is not a currency declaration for an integer
        # under two independently aligned year headings. Keep the reading
        # without assigning a unit or asserting what it counts. A conflicting
        # caption, different model heading or unaligned column needs review.
        m = model(c)
        layout = c.get('layout_reading') or {}
        if (
            c.get('column_alignment') == 'by_x_position'
            and YEAR.fullmatch(head)
            and clean(m.get('col_header')) == clean(layout.get('col_header')) == head
            and clean(m.get('row_label')) == label
            and not currencies(c.get('table_title'))
            and not scale_of(c.get('unit'))
        ):
            c.update(unit=None, unit_basis='currency confined to range label, measure unspecified')
        else:
            hold(c, 'currency appears in a band label, integer may be a count')
    if re.search(r'(?i)\b([a-z]{3,} [a-z]{3,})\b.+\b\1\b', head):
        hold(c, 'repeated phrase across header tiers, column assignment uncertain')
    if (
        currencies(c.get('unit'))
        and not scale_of(c.get('unit'))
        and re.search(r"(?<!\w)['’]000(?!\d)", head)
        and not currencies(value)
    ):
        hold(c, 'printed thousands multiplier absent from the monetary unit')
    if re.search(r'(?i)\bundiscounted cash (?:out)?flows?\b', head) and re.search(
        r'(?i)\bcarrying (?:amount|value)\b', head
    ):
        hold(c, 'carrying value and undiscounted flows are distinct measures')
    if scale_of(c.get('unit') or ''):
        parent = _text(x for x in previous if x['col'] == 0)
        layout = clean((c.get('layout_reading') or {}).get('row_label'))
        per_share = r'(?i)\bper (?:ordinary )?share\b'
        if re.search(per_share, label + ' ' + layout) or (
            re.search(r'(?i)\b(?:basic|diluted)\b', label) and re.search(per_share, parent)
        ):
            hold(c, 'per-share measure conflicts with inherited monetary scale')


def separate_descriptors(c, parts, named_columns, r):
    """Split an exact composite only when the model separately marks
    both the stub and the named descriptive columns. Keep their context
    with the cell. Units, numbers and unknown columns are not descriptors."""
    if len(parts) < 2 or parts[0]['col'] or not parts[0]['row_header']:
        return
    label = clean(c.get('row_label'))
    stub = clean(parts[0]['text'])
    if not stub or not label.startswith(stub + ' '):
        return
    context = []
    for x in parts[1:]:
        text = clean(x['text'])
        titles = [v for v in named_columns[x['col']] if v['row'] < r]
        if x['row_header'] or x['row_section'] or len(titles) != 1 or x['col_end'] != x['col'] + 1:
            return
        title = clean(titles[0]['text'])
        if (
            re.search(r'(?i)\b(?:units?|measures?|notes?|refs?|references?)\b', title)
            or YEAR.search(title) or currencies(title)
            or len(re.findall(r'[^\W\d_]', title)) < 4
            or len(re.findall(r'[^\W\d_]', text)) < 3
            or numeric_value(text) is not None
        ):
            return
        context.append(dict(column=x['col'], heading=title, text=text))
        if _text(parts[:len(context) + 1]) == label:
            c.update(row_label=stub, row_label_as_read=label, row_descriptors=context,
                     row_basis='separate model row header and named descriptive cells')
            return


def check_grid(grid, cells, bands):
    rows = defaultdict(list)
    for x in grid['cells']:
        rows[x['row']].append(x)
    for row in rows.values():
        row.sort(key=lambda x: x['col'])
    axes = _axis(rows)
    box = grid.get('bbox')
    words = [w for b in bands for w in b['words'] if box and _inside(w, box)]
    edits, disputes = header_edits(rows, words, axes)
    periods = scoped_periods(rows)
    # Repeated total headings start a new comparison period. A header
    # never owns later blocks just because only the first was tagged.
    dated_totals = section_dates(rows)
    boundaries = ambiguous_boundaries(rows)
    checkboxes = {x['col'] for rr in rows.values() for x in rr if clean(x['text']) in ('✓', '✔', '✗', '☑')}
    groups = {
        r: _text(x for x in row if x['row_section'] and x['col'] == 0)
        for r, row in rows.items()
        if any(x['row_section'] and x['col'] == 0 for x in row)
    }
    scoped_groups = balance_sections(rows, groups, periods)
    stubs = _multi_panel(rows, axes)
    caption = ''
    if box:
        nearby = [
            line
            for band in bands
            for line in band['lines']
            if box[1] - 48 < line['y1'] <= box[1] + 1
            and box[0] - 5 <= line['x0'] < box[2]
            and line['x1'] < box[2] + 100
        ]
        caption = clean(' '.join(line['text'] for line in sorted(nearby, key=lambda v: v['y0'])[-3:]))
    header_dates = sorted(
        (v['col'], date(v['text']))
        for row in rows.values()
        for v in row
        if v['column_header'] and date(v['text'])
    )
    periods_by_col = {}
    for (start, a), (end, b) in zip(header_dates, header_dates[1:]):
        interval = fiscal_interval(a, b)
        if interval:
            for i in range(start + 1, end):
                periods_by_col[i] = (interval, f'column bounds: {a[3]} to {b[3]}')
    # Repeated year headings inside a stacked table apply only to their
    # own column and are reset at the next heading block.
    bands_by_col = {}
    for ri, rr in rows.items():
        years = [x for x in rr if x['col'] and re.fullmatch(r'(?:19|20)\d\d/\d{2}', clean(x['text']))]
        if len(years) >= 2 and not any(x['col'] and numeric_value(clean(x['text'])) is not None for x in rr):
            for x in years:
                for ci in range(x['col'], x['col_end']):
                    bands_by_col[ri, ci] = clean(x['text'])
    named_columns = defaultdict(list)
    for rr in rows.values():
        for item in rr:
            if item['column_header'] and item['col_end'] == item['col'] + 1 and clean(item['text']):
                named_columns[item['col']].append(item)
    for c in cells:
        m = model(c)
        col, r = m['col'], m['row']
        row = rows[r]
        dc = next((v for v in row if v['col'] == col), None)
        if (
            not dc
            or c.get('status') == 'blank'
            or c.get('structure_source') in ('note_reference', 'possible_reference')
        ):
            continue
        raw = clean(dc['text'])
        head = clean(c.get('col_header'))
        if col in checkboxes and raw in DASHES and not c.get('unit'):
            hold(c, 'dash in a checkbox column is not a proven amount')
        if col in boundaries:
            hold(c, 'repeated date at an ambiguous boundary between header groups')
        if not head and not c.get('unit') and re.fullmatch(r'\(?0\d{5,}\)?', c['value']):
            hold(c, 'unheaded zero-padded identifier, not a proven amount')
        if _previous_fragment(clean(c.get('row_label')), clean(m.get('row_label')), rows.get(r - 1, [])):
            hold(c, 'row label contains text from the preceding record')
        if re.search(r'\b(?:19|20)\d\d\s*[-–]\s*(?:19|20)\d\d\b', raw) and re.fullmatch(
            r'[-–]?(?:19|20)\d\d', c['value']
        ):
            hold(c, 'year is part of a printed date range')
        if col == 0 and re.search(r'\d[%]?\s*[-–—]\s*\d', raw):
            hold(c, 'number is part of a range label')
        if NA.fullmatch(clean(c.get('row_label'))):
            hold(c, 'a neighbouring missing-data marker cannot identify this row')
        if NA.search(head):
            if NA.search(clean(m.get('col_header'))):
                hold(c, 'missing-data marker inside heading')
            else:
                head = clean(m.get('col_header'))
        if col in disputes:
            hold(c, 'overlapping text or split words in the printed column heading')
        for old, new in edits[col]:
            if old in head:
                head = clean(head.replace(old, new, 1))
        # A dangling conjunction abutting a scale is an unfinished header.
        if re.search(r"(?i)\b(?:and|or|of)\s+(?=[£€$¥]['’]?0)|&\s+(?=[£€$¥]['’]?0)", head):
            hold(c, 'incomplete heading ends with a conjunction')
        if head != clean(c.get('col_header')):
            c.setdefault('header_as_read', c.get('col_header'))
            c['col_header'] = head or None
            c['header_basis'] = 'native text within aligned column edges'
            if not head:
                hold(c, 'heading outside the column')
        parts = [x for x in row if x['col'] < col and x['text'].strip() and not x['column_header']]
        if stubs and col > min(stubs):
            # The adjacent panel starts after the last value column of the
            # previous panel. Do not borrow its row name for an empty subtotal.
            boundary = max(i for i in axes if i < min(stubs))
            panel = [
                x
                for x in parts
                if x['col'] > boundary
                and x['col'] not in axes
                and not currencies(x['text'])
                and not re.search(r'\d[,.]\d{2,}', x['text'])
            ]
            label = _text(panel)
            if re.search(r'[^\W\d_]{2}', label) and len(label) < 125:
                c['row_label'] = label
                c['row_basis'] = 'separate label column between numeric panels'
            else:
                hold(c, 'no unambiguous label in this panel')
        # A neighbouring data marker can be concatenated to a perfectly
        # good stub. Do not remove arbitrary words from the printed label.
        if NA.search(clean(c.get('row_label'))) and any(
            x['col'] > 0 and not x['row_header'] and NA.fullmatch(clean(x['text'])) for x in parts
        ):
            hold(c, 'row label includes a separate missing-data marker from another column')
        label = clean(c.get('row_label'))
        for x in parts:
            if not x['col'] or x['row_header'] or x['row_section']:
                continue
            token = clean(x['text'])
            if not token or not label.endswith(' ' + token):
                continue
            if any(
                v['row'] < r and re.fullmatch(r'(?i)(?:notes?|refs?|references?)\.?', clean(v['text']))
                for v in named_columns[x['col']]
            ):
                hold(c, 'separate note column entered the row label')
        separate_descriptors(c, parts, named_columns, r)
        if not m.get('row_label') and c.get('row_label') and box and c.get('bbox_pt'):
            b = c['bbox_pt']
            local = [
                w
                for w in words
                if w['x1'] < b[0] and w['y0'] < b[3] and w['y1'] > b[1] and re.search(r'[a-zA-Z]', w['text'])
            ]
            if not local:
                hold(c, 'layout label outside this table')
        if re.match(r'^\d\s*\)\s+', clean(c.get('row_label'))) and any(
            x['col'] == 0 and re.fullmatch(r'\d\s*\)', clean(x['text'])) for x in parts
        ):
            hold(c, 'isolated label fragment in a neighbouring stub')
        if m.get('row_label') and dc.get('bbox'):
            # A tall model cell may contain two physical rows. Never assign
            # either label to both rows on the basis of that merged cell.
            if len(re.findall(r'\d+[.,]\d{2}(?=\s|$)', raw)) > 1:
                hold(c, 'multiple amounts in one model cell')
        prior = max((i for i in groups if i < r), default=None)
        group = groups.get(prior, '')
        if not stubs and r in scoped_groups:
            c['row_group'] = scoped_groups[r]
        row_period = periods.get(r)
        if row_period and row_period[1].startswith('row bounds:'):
            start = row_period[1].split(': ', 1)[1].split(' to ', 1)[0]
            if (
                prior == r - 1
                and date(group)
                and start == date(group)[3]
                and (
                    re.fullmatch(r'(?i)(?:brought )?forward', clean(c.get('row_label')))
                    or (
                        re.search(r'(?i)\bas previously\s*$', group)
                        and re.fullmatch(r'(?i)(?:stated|reported)', clean(c.get('row_label')))
                    )
                )
            ):
                row_period = start, 'opening balance on wrapped row: ' + group
            elif (
                date(head)
                and date(head)[3] == start
                and not date(m.get('col_header'))
                and not date(c.get('row_label'))
            ):
                hold(c, 'movement column includes the opening balance date from another row')
        if not c.get('period') and not c.get('period_conflict') and not stubs:
            period = row_period or periods_by_col.get(col)
            local = [i for i, j in bands_by_col if j == col and i < r]
            if (
                not period
                and local
                and not any(max(local) < i < r and re.match(r'(?i)^note\s+\d+', v) for i, v in groups.items())
            ):
                period = (bands_by_col[max(local), col], f'printed year in heading row {max(local)+1}')
            yrs = YEAR.findall(group)
            if (
                not period
                and len(yrs) == 1
                and not date(group)
                and ('/' in yrs[0] or re.fullmatch(r'(?i)changes in [\w ]+ for \d{4}:?', group))
            ):
                period = (yrs[0], 'dated row group: ' + group)
            if not period and dated_totals:
                section_start = max((i for i in dated_totals if i < r), default=None)
                if section_start is not None and not any(
                    section_start < i < r and re.match(r'(?i)^note\s+\d+', v) for i, v in groups.items()
                ):
                    period = dated_totals[section_start]
            if (
                not period
                and caption
                and not header_dates
                and not any(YEAR.search(v['text']) for v in rows.get(0, []))
            ):
                d = date(caption)
                if (
                    d
                    and len(YEAR.findall(caption)) == 1
                    and re.search(r'(?i)\b(?:as (?:at|of)|at (?=\d))\b', caption)
                    and not re.search(r'(?i)prior|previous|comparative', caption)
                ):
                    c['as_of'] = d[3]
                    c['as_of_basis'] = 'dated caption immediately above this table'
            if period:
                c['period'], c['period_basis'] = period
        _infer_unit(c, row, caption)
        check_amount_context(c, rows.get(r - 1, []))


def reconstruct(tables, layout, bands, size):
    grids = {t['id']: t for t in (layout or {}).get('tables', [])}
    index = {(key, x['row'], x['col']): x for key, t in grids.items() for x in t['cells']}
    check_movements(tables, index)
    mapped = defaultdict(list)
    for t in tables:
        for c in t['cells']:
            m = model(c)
            if m and m['table'] in grids:
                mapped[m['table']].append(c)
            elif not m and c.get('bbox_pt') and not c['association'].startswith('uncertain'):
                check_amount_context(c)
                header = clean(c.get('col_header'))
                label = clean(c.get('row_label'))
                if re.search(r'(?<![.\d])\d{1,3}(?:[.,]\d{3})+\b', YEAR.sub('', header)):
                    hold(c, 'numeric data in unverified layout heading')
                elif re.search(r'(?i)\b(?:note|see|ref|page)\s*$', label) and re.fullmatch(
                    r'\d{1,3}', c['value']
                ):
                    hold(c, 'narrative reference is not an amount')
                elif (
                    c['bbox_pt'][1] > 0.9 * size[1]
                    and YEAR.fullmatch(c['value'])
                    and not header
                    and re.search(r'(?i)\breport\b', label)
                ):
                    hold(c, 'running report year outside a table')
    for key, group in mapped.items():
        check_grid(grids[key], group, bands)
