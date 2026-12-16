"""One financial token grammar for extraction, page checks and calculation.

A currency symbol is evidence of precisely that symbol. A decimal convention
is learned from unambiguous cells in the same table, never from the machine's
locale. A table with incompatible evidence has no usable convention.
"""
import re
from collections import defaultdict
from decimal import Decimal, InvalidOperation

ISO = r'(?:EUR|USD|GBP|GBX|CHF|CNY|RMB|HKD|JPY|INR|PKR|LKR|NPR|IDR|CAD|AUD|SGD|AED|ZAR|SEK|NOK|DKK|BRL)'
CURRENCY_TOKEN = rf"(?:[£€¥₹]|(?:US|HK|CA?|AU?|SG?|R)?\$|{ISO}|kr|Rs\.?|Rp|R(?=\s*\d))"
AMOUNT_CORE = (
    r"(?:\d{1,3}(?:\.\d{3})+,\d+|\d{1,3}(?:\.\d{3}){2,}"
    r"|\d{1,3}(?:['’ \u00a0\u202f]\d{3})+(?:[.,]\d+)?"
    r"|\d{1,2}(?:,\d{2})+,\d{3}(?:\.\d+)?"
    r"|\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:[.,]\d+)?)")
QUANTITY = re.compile(
    rf'(?<![\w.])(?P<paren>\()?(?P<sign>[+−–-]?)(?:{CURRENCY_TOKEN}\s*)?'
    rf'(?P<amount>{AMOUNT_CORE})(?:\s*{CURRENCY_TOKEN}\b)?'
    r'(?:\s*(?:%|(?:bn|million|billion|thousand|m|k|lakhs?|crores?)\b))?'
    r'(?(paren)\))(?!\d|\.\d|,\d)', re.I)

# Symbols used in multiple jurisdictions remain distinct from explicit ISO units.
OPAQUE = {'$': {'USD','CAD','AUD','SGD','HKD'}, '¥': {'JPY','CNY'},
          'kr': {'SEK','DKK','NOK'}, 'R': {'ZAR'}, 'Rs': {'INR','PKR','LKR','NPR'}}
_CURRENCIES = [
    (r"BRL|R\$", 'BRL'), (r"SEK", 'SEK'), (r"DKK", 'DKK'), (r"NOK", 'NOK'),
    (r"kr", 'kr'), (r"(?-i:GBp)|GBX|pence", 'GBX'), (r"GBP|pounds?(?: sterling)?|£", 'GBP'),
    (r"USD|US dollars?|US\$", 'USD'), (r"EUR|euros?|€", 'EUR'),
    (r"JPY|yen", 'JPY'), (r"CNY|RMB|yuan", 'CNY'),
    (r"INR|Indian rupees?|₹", 'INR'), (r"PKR|Pakistani rupees?", 'PKR'),
    (r"LKR|Sri Lankan rupees?", 'LKR'), (r"NPR|Nepalese rupees?", 'NPR'),
    (r"Rs\.?|rupees?", 'Rs'), (r"IDR|Rp|rupiah", 'IDR'), (r"CHF|swiss francs?", 'CHF'),
    (r"AED|dirhams?", 'AED'), (r"HKD|HK\$", 'HKD'), (r"CAD|CA?\$", 'CAD'),
    (r"AUD|AU?\$", 'AUD'), (r"SGD|SG?\$", 'SGD'), (r"ZAR|rand", 'ZAR'),
    (r"\$|dollars?", '$'), (r'¥', '¥'), (r'(?-i:R)(?!\$)', 'R'),
]
_CODES = {f'code{i}':code for i,(_,code) in enumerate(_CURRENCIES)}
_CURRENCY = re.compile(r'(?<![a-z])(?:' + '|'.join(
    f'(?P<code{i}>{pat})' for i,(pat,_) in enumerate(_CURRENCIES)) +
    r')(?=$|[^a-z]|(?:m|mn|bn|k)\b)', re.I)
_COMPACT = re.compile(rf'\b([MTK])({ISO})\b')
THOUSANDS_LABEL = re.compile(
    rf"(?<!\w)(?:[£$€¥₹]|{ISO})\s*['’]?000(?:['’]?s)?(?!\w|[.,]\d)", re.I)
_SCALES = [(re.compile(pat,re.I),unit) for pat,unit in (
    (r"\b(?:thousands?|tausend|mille|milliers?|mil|miles)\b|(?<=[£$€¥₹\d])\s*k\b|\bk\b", 'thousand'),
    (r"\b(?:millions?|millionen|millón|millones)\b|\bmn\b|\bmio\b|(?<=[£$€¥₹\d])\s*m\b|\bm\b(?=\s*$)", 'million'),
    (r"\b(?:billions?|milliards?|milliarden)\b|\bmrd\b|\bbn\b|(?<=[£$€¥₹\d])\s*bn\b", 'billion'),
    (rf"(?:[£$€¥₹]|\b{ISO})\s?00(?!\d|[.,]\d)|\bhundreds?\b", 'hundred'),
    (r'\bcrores?\b|\bcr\.?\b', 'crore'),
    (r'\blakhs?\b|\blacs?\b', 'lakh'))]


def currencies(text):
    """Return distinct currency assertions. C$ is one token, never C plus $."""
    text = str(text or '')
    found = [m[2] if m[2]!='RMB' else 'CNY' for m in _COMPACT.finditer(text)]
    for m in _CURRENCY.finditer(text):
        code = _CODES[m.lastgroup]
        if code in ('R','kr') and not (
                re.fullmatch(r'\s*(?:R|kr)(?:\s+[\w.]+)?\s*',text)
                or re.match(r'\s*(?:\d|millions?\b|thousands?\b|billions?\b)', text[m.end():], re.I)
                or re.search(r'\d\s*$',text[:m.start()])):
            continue
        found.append(code)
    return list(dict.fromkeys(found))


def scale_of(text):
    if not text:return None
    match = _COMPACT.search(text)
    if match:return 'million' if match[1]=='M' else 'thousand'
    if THOUSANDS_LABEL.search(text) or re.fullmatch(r"\s*['’]?000(?:['’]?s)?\s*",text,re.I):
        return 'thousand'
    return next((label for rx,label in _SCALES if rx.search(text)),None)


def unit_of(text):
    if not text:return None
    if re.search(r'%|\bper ?cent\b', text, re.I):return 'percent'
    codes=currencies(text)
    return ' '.join(filter(None,(codes[0] if len(codes)==1 else None,scale_of(text)))) or None


def canonical_unit(raw):
    """Accept captions only when the complete unit is accounted for."""
    text=' '.join(str(raw or '').split())
    if not text:return ''
    if text.startswith('(') and text.endswith(')'):text=text[1:-1].strip()
    if text.lower() in ('%','percent','per cent'):return 'percent'
    if _COMPACT.fullmatch(text):return unit_of(text)
    codes=currencies(text)
    if len(codes)!=1:return text
    # Do not erase qualifiers such as per share, physical units or double scales.
    rest=_CURRENCY.sub(' ',text).strip()
    rest=re.sub(r'^(?:in|en)\s+|\s+(?:of|de|d[’\x27])$','',rest,flags=re.I).strip()
    if rest.casefold() in ('in','en'):rest=''
    if not rest:return codes[0]
    if not re.fullmatch(r"['’]?000(?:['’]?s)?|00|hundreds?|thousands?|millions?|billions?|"
                        r"millionen|millón|millones|milliards?|milliarden|tausend|mille|milliers?|mil|miles|m|mn|bn|k|lakhs?|lacs?|crores?|cr\.?|mio\.?|mrd\.?",rest,re.I):
        return text
    label=scale_of(text)
    return codes[0]+' '+label if label else text


def unit_key(unit):
    """Dimensions explicitly asserted in a printed label, amount or sentence."""
    raw=str(unit or '')
    codes=currencies(raw)
    currency=codes[0] if len(codes)==1 else tuple(sorted(codes)) or None
    scale=scale_of(raw)
    pct='percentage points' if re.search(r'\bpercentage points?\b',raw,re.I) else (
        'percent' if '%' in raw or re.search(r'\bper ?cent\b',raw,re.I) else None)
    return currency,scale,pct,None if currency or scale or pct else re.sub(r"\s+|'","",raw.lower())


def arithmetic_unit(unit):
    label=canonical_unit(unit)
    if re.fullmatch(ISO+r'(?: (?:hundred|thousand|million|billion|lakh|crore))?',label):
        return unit_key(label)
    return None,None,None,label


def convention(raw):
    """The decimal separator implied by a token. One three-digit tail is inconclusive."""
    m=QUANTITY.fullmatch(str(raw).strip())
    if not m:return None
    core=m['amount']
    if re.fullmatch(r'\d{1,3}[.,]\d{3}',core):return None
    if ',' in core and '.' in core:return ',' if core.rindex(',')>core.rindex('.') else '.'
    if core.count(',')>1:return '.'
    if core.count('.')>1:return ','
    return ',' if ',' in core else '.' if '.' in core else None


def table_contexts(cells):
    """Return independently scoped, deterministic evidence and annotate the source cells."""
    groups=defaultdict(list)
    for cell in cells:
        groups[cell['table']].append(cell)
    contexts={}
    for key,rows in groups.items():
        amounts=[c for c in rows if c.get('structure_source') not in ('note_reference','possible_reference')]
        sep={v for c in amounts if (v:=convention(c['value']))}
        codes=sorted({v for c in amounts for v in currencies(c.get('unit'))})
        context=dict(decimal=next(iter(sep)) if len(sep)==1 else 'mixed' if sep else None,
                     currency=codes[0] if len(codes)==1 else None,currencies=codes)
        contexts[key]=context
        for c in rows:c['numeric_context']=context
    return contexts


def numeric_value(raw, *, arithmetic=False, decimal=None):
    s=str(raw if raw is not None else '').strip().replace('−','-')
    if s in ('–','—','-'):return Decimal(0)
    match=QUANTITY.fullmatch(s)
    if not match or (match['paren'] and match['sign']):return None
    core=match['amount']
    if arithmetic and decimal and (decimal not in ('.',',') or convention(s) not in (None,decimal)):
        raise ValueError('numeric notation conflicts with table')
    ambiguous=re.fullmatch(r'\d{1,3}([.,])\d{3}',core)
    if ambiguous and decimal in ('.',','):
        core=core.replace(ambiguous[1],'.' if decimal==ambiguous[1] else '')
    elif ambiguous and arithmetic:
        raise ValueError('numeric notation needs clarification')
    elif ',' in core and '.' in core:
        if core.rindex(',')>core.rindex('.'):core=core.replace('.','').replace(',','.')
        else:core=core.replace(',','')
    elif core.count('.')>1:core=core.replace('.','')
    elif ',' in core:
        if re.fullmatch(r'\d{1,3}(?:,\d{3})+|\d{1,2}(?:,\d{2})+,\d{3}',core):
            core=core.replace(',','')
        else:core=core.replace(',','.')
    core=re.sub(r"['’ \u00a0\u202f]",'',core)
    try:
        value=Decimal(core)
        return value.copy_negate() if match['paren'] or match['sign'] in ('-','–') else value
    except InvalidOperation:return None
