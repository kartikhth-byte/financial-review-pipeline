"""Separate source-bound date/reference labels from financial quantities."""
import re
from datetime import date
from financial_numbers import QUANTITY, AMOUNT_CORE, CURRENCY_TOKEN, numeric_value

MONTHS = 'January February March April May June July August September October November December'.split()
MONTH = '|'.join(MONTHS)
PAGE_REFERENCE = re.compile(r'\b(?:physical\s+)?PDF\s+page\s+(\d+)\b(?:\s*(?:\(\s*of\s+(\d+)\s*\)|of\s+(\d+)\b))?', re.I)
REFERENCE = re.compile(rf'{PAGE_REFERENCE.pattern}|\b\d{{1,2}}\s+(?:{MONTH})\s+\d{{4}}\b|\b\d{{4}}-\d{{2}}-\d{{2}}(?=\b|T)|\b20\d{{2}}[-–/]\d{{2}}(?:\d{{2}})?\b|\b(?:footnote|note|figure|key\s+audit\s+matter)\s+\d+\b|\b\d{{1,2}}:\d{{2}}\b',re.I)

def normalized_ref(text):
    text=text.lower().replace('–','-').replace('/','-')
    m=re.fullmatch(rf'(\d{{1,2}})\s+({MONTH})\s+(\d{{4}})',text,re.I)
    if m:
        try:return date(int(m[3]),next(i+1 for i,x in enumerate(MONTHS) if x.lower()==m[2].lower()),int(m[1])).isoformat()
        except ValueError:return text
    return re.sub(r'\s+',' ',text).strip()

def mask_references(statement, texts, pages, total_pages=None):
    """Only mask references whose exact date/period/id is supported by a cited source."""
    source='\n'.join(t for t in texts if t)
    refs={normalized_ref(m.group()) for m in REFERENCE.finditer(source)}
    problems=[]
    def replace(m):
        raw=m.group();ref=normalized_ref(raw)
        page=PAGE_REFERENCE.fullmatch(raw)
        note=re.fullmatch(r'(footnote|note|figure)\s+(\d+)',raw,re.I)
        ok=int(page[1]) in pages if page else ref in refs
        if page and (page[2] or page[3]):
            # The total comes from the stored page inventory, never the cited
            # page number or an arbitrary number elsewhere in source prose.
            ok=ok and total_pages is not None and int(page[2] or page[3])==total_pages and 1<=int(page[1])<=total_pages
        if note and not ok and note[1].lower()=='footnote':
            # Printed footnote numbers often start a source line without the word 'footnote'.
            ok=bool(re.search(r'(?:^|\n|\[PDF page \d+\]\s*)'+re.escape(note[2])+r'\s',source))
        if note and not ok and note[1].lower()=='note':
            # Numbered note headings may omit the word "Note". Require a
            # heading boundary, punctuation and words, not an amount in prose.
            ok=bool(re.search(r'(?:^|\n|\[PDF page \d+\]\s*)\s*(?:#{1,6}\s*)?'+re.escape(note[2])+r'\.\s+[A-Za-z]',source))
        if not ok:problems.append('date or reference not supported by cited sources: '+raw)
        return ' ' if ok else raw
    return REFERENCE.sub(replace,statement),problems

def unit_supported(value, declared, texts, datapoints, unit_key):
    """Associate a unit with the matching value, never all units in a mixed chart."""
    want=unit_key(declared)[:3]
    for point in datapoints:
        if numeric_value(point.get('value'))!=value:continue
        raw=unit_key(point.get('value'))[:3]
        if any(raw) and raw==want:return True
        if not any(raw) and unit_key(point.get('figure_title'))[:3]==want and any(want):return True
    for text in texts:
        for line in re.split(r'\n|(?<=[.!?])\s+(?=[A-Z])',text):
            for match in QUANTITY.finditer(line):
                if numeric_value(match.group()) not in (value,-value if value is not None and value<0 else value):continue
                raw=unit_key(match.group())[:3]
                # Currency codes/words can follow a number ("12 GBP million").
                following=re.match(r'\s*(?:GBP|USD|EUR|pounds?|dollars?|euros?)\s*(?:million|billion|thousand)?',line[match.end():],re.I)
                if following:raw=unit_key(match.group()+' '+following.group())[:3]
                if any(raw):
                    if raw==want:return True
                    continue
                # A single-unit line can provide a heading-style unit, but a
                # mixed money/percentage line must use explicit local units.
                local=unit_key(line)[:3]
                if local==want and any(want):return True
    return False
