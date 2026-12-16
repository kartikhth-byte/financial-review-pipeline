"""Facts are constructed from scoped sources, never from model-supplied digits."""
import csv
import io
import re
from pathlib import Path
from PIL import ImageDraw
from checked_math import evaluate
from financial_numbers import numeric_value, canonical_unit, convention, OPAQUE
from source_images import page_image
from verification import verify, numbers, displayed_numbers, unit_key
from .models import schema


def tokens(text):
    return re.findall(r'\w+',str(text or '').casefold())


def ambiguous_decimal(raw,unit):
    # 0,125 and 12,345% can be fractions. Without a locale we cannot infer
    # the decimal point from grouping or accept a reading that removed it.
    return bool(re.search(r'(?<![\d,.])0+,\d{3}(?![\d,.])',raw) or
                (('%' in raw or canonical_unit(unit)=='percent') and
                 re.search(r'(?<![\d,.])\d{1,3},\d{3}(?![\d,.])',raw)))


def amount_matches(stored,reading):
    """Compare sign and precision as well as magnitude, including units on the number."""
    if canonical_unit(stored.get('unit'))!=canonical_unit(reading.get('unit')):return False
    # Historical USD records can have originated from an ambiguous bare dollar.
    # Do not upgrade them to US$ without an explicit table provenance.
    context=stored.get('numeric_context') or {}
    if not context and 'US$' in str(reading.get('unit')) and 'US$' not in str(stored.get('unit')):
        return False
    if context.get('decimal') not in (',','.') and str(stored.get('value'))!=str(reading.get('value')):
        # Reformatting a single ambiguous group can silently change magnitude.
        if any(re.search(r'(?<![\d.,])\d{1,3}[.,]\d{3}(?![\d.,])',str(v.get('value')))
               for v in (stored,reading)):return False
    amounts=[]
    for source in (stored,reading):
        raw=str(source.get('value') or '').strip()
        if raw in ('–','—','-'):
            amounts.append('nil')
            continue
        decimal=context.get('decimal')
        if ambiguous_decimal(raw,source.get('unit')) and decimal not in (',','.'):return False
        value=numeric_value(raw,decimal=decimal)
        if value is None:return False
        explicit=unit_key(raw)[:3]
        declared=unit_key(source.get('unit'))[:3]
        if any(x and x!=y for x,y in zip(explicit,declared)):return False
        amounts.append(value.as_tuple())
    return amounts[0]==amounts[1]


def page_check(corpus,models,row):
    if row.get('verification','') and any(x in row['verification'] for x in ('blank intersection','arithmetic discrepancy')):
        return dict(outcome='page_mismatch',reason=row['verification'])
    from t1_text_layer import PERIOD,period_text
    path=Path(corpus.docs[row['document_id']]['run_path'])
    page=row['page']
    box=row.get('bbox')
    if not box or not page:
        return dict(outcome='page_mismatch',reason='missing printed cell location')
    with (path/'manifest/pages.csv').open() as fh:
        manifest={int(r['page']):r for r in csv.DictReader(fh)}
    schema_name=corpus.docs[row['document_id']].get('schema_name')
    image,_=page_image(path,manifest,corpus.conn,page,schema_name=schema_name)
    scale=image.width/float(manifest[page]['width_pt'])
    x,y,r,b=[round(v*scale) for v in box]
    if not (0<=x<r<=image.width and 0<=y<b<=image.height):
        return dict(outcome='page_mismatch',reason='box outside rendered page')
    first=min((c['bbox'][1] for c in corpus.rows.values() if c.get('table')==row['table']
               and c.get('bbox') and c['page']==page and c['document_id']==row['document_id']),default=box[1])
    if row.get('allowed_purpose'):
        # Limit visual context to the target row and its column heading.
        # Other known figures must not accompany this measure to the reader.
        from PIL import Image
        safe=Image.new('RGB',image.size,'white')
        for area in [(0,y,r,b),(x,max(0,int((first-60)*scale)),r,int(first*scale))]:
            if area[1]<area[3]:safe.paste(image.crop(area),area[:2])
        draw=ImageDraw.Draw(safe)
        for other in corpus.rows.values():
            if (other['kind']!='cell' or other['document_id']!=row['document_id']
                    or other['page']!=page or other['source_id']==row['source_id']):continue
            if not other.get('bbox'):
                return dict(outcome='page_mismatch',reason='cannot isolate the permitted measure')
            draw.rectangle([round(v*scale) for v in other['bbox']],fill='white')
        image=safe
    ImageDraw.Draw(image).rectangle((x-4,y-4,r+4,b+4),outline='red',width=3)
    crop=image.crop((0,max(0,int(first*scale-160*scale)),image.width,min(image.height,b+int(42*scale))))
    buf=io.BytesIO()
    crop.save(buf,format='PNG')
    reading=models.request('VISION_MODEL',
        'Read only the red boxed value. Transcribe its sign, digits, full row and column, period and unit as printed. '
        'Include the shared table scale. Use empty strings for missing fields. Set usable false if unreadable, '
        'a note reference, or its association is unclear.',
        dict(document=row['document_id'],page=page,box=box),
        schema(value='string',row='string',column='string',period='string',unit='string',usable='boolean'),
        image=buf.getvalue(),limit=500)
    if (reading.get('usable') is not True or not reading.get('value') or
        not (reading.get('column') or reading.get('row'))):
        return dict(outcome='page_mismatch',reason='digits or printed association not confirmed',reading=reading)
    def normal(k,s):
        if k=='period' and PERIOD.search(s):return tokens(period_text(PERIOD.search(s)))
        if k=='unit':return canonical_unit(s)
        return tokens(s)
    diff={}
    for k in ('row','column','period','unit'):
        before=row.get(k) or ''
        after=reading[k]
        if normal(k,before)!=normal(k,after):diff[k]=[before,after]
    if not amount_matches(row,reading):
        return dict(outcome='page_mismatch',reason='printed amount or unit differs from stored cell',
                    reading=reading,differences=diff)
    return dict(outcome='page_corrected' if diff else 'page_checked',reading=reading,differences=diff)


def check_use(row,reading,question):
    """A changed heading can change what the question or file policy allows."""
    if reading['outcome']=='page_mismatch':return reading
    seen=reading['reading']
    if 'unit' in row and canonical_unit(row['unit'])!=canonical_unit(seen.get('unit')):
        return dict(reading,outcome='page_mismatch',reason='unit, currency or scale changed')
    from conversation.policy import matches_purpose
    label=' '.join(str(seen.get(k) or '') for k in ('row','period','column'))
    why=None
    def years(value):
        result=set(re.findall(r'(?<!\d)(?:19|20)\d{2}(?!\d)',value))
        for start,end in re.findall(r'((?:19|20)\d{2})\s*[-–/]\s*(\d{2})(?!\d)',value):
            if (int(start)+1)%100==int(end):result.add(str(int(start)+1))
        return result
    def quarters(value):
        return set(re.findall(r'(?i)\bQ\s*([1-4])\b',value))
    period=seen.get('period') or ''
    column=seen.get('column') or ''
    requested=years(question)
    dated=years(period) or years(column)
    q_seen=quarters(period) or quarters(column)
    if requested and dated and requested.isdisjoint(dated):
        why='source period does not match the requested year'
    elif quarters(question) and q_seen and quarters(question).isdisjoint(q_seen):
        why='source period does not match the requested quarter'
    elif row.get('allowed_purpose') and not matches_purpose(row['allowed_purpose'],label,cell=True):
        why='visual correction falls outside the permitted file purpose'
    elif reading['outcome']=='page_corrected':
        # Printed units are often split out of a heading by the visual
        # reader. Count them as retained context, never as a file permission.
        context=set(tokens(label)) | set(tokens(seen.get('unit')))
        for field in ('row','column','period'):
            if field not in reading.get('differences',{}):continue
            old,new=reading['differences'][field]
            relevant=set(tokens(old)) & set(tokens(question))
            if relevant-set(tokens(new)) and not relevant<=context:
                why='visual correction removed requested context'
                break
            if field=='row' and tokens(old) and not set(tokens(old)).intersection(tokens(new)):
                why='incompatible row after visual correction'
                break
    return dict(reading,outcome='page_mismatch',reason=why) if why else reading


def calculate(facts,expression,inputs):
    used,vals={},{}
    # Scope inference to a single table. Separate tables or documents may
    # have different conventions even for the same currency.
    tables={}
    for fid in inputs.values():
        f=facts.get(fid,{})
        src=f.get('source') or {}
        table=(src.get('document_id'),src.get('table'))
        if not all(table):continue
        hints=tables.setdefault(table,set())
        for sep in ((f.get('stored') or {}).get('numeric_context') or {}).get('decimal'), convention(f.get('value')):
            if sep:hints.add(sep)
    conventions=set()
    currency_scopes=set()

    for name,fid in inputs.items():
        if fid not in facts or facts[fid]['kind']!='reported':
            raise ValueError('calculator requires a checked fact ID')
        f=facts[fid]
        if f['check'] not in ('page_checked','page_corrected','span_checked'):
            raise ValueError('unchecked calculation input')
        src=f.get('source') or {}
        hints=tables.get((src.get('document_id'),src.get('table')),set())
        if len(hints)>1 or 'mixed' in hints:
            raise ValueError('numeric notation conflicts within table')
        decimal=next(iter(hints),None)
        if not decimal and (ambiguous_decimal(str(f['value']),f.get('unit')) or
                            not f.get('stored') and convention(f['value'])==','):
            raise ValueError('numeric notation needs clarification')
        if decimal:
            conventions.add(decimal)
            if len(conventions)>1:raise ValueError('numeric notation differs between operands')
        value=numeric_value(f['value'],arithmetic=True,decimal=decimal)
        if f.get('stored') and not amount_matches(f['stored'],f):
            raise ValueError('calculation input differs from stored cell')
        if value is None or not value.is_finite():raise ValueError('non-numeric input')
        vals[name]=value
        unit=canonical_unit(f['unit'])
        if len(inputs)>1 and unit_key(unit)[0] in OPAQUE:
            scope=src.get('document_id'),src.get('table')
            currency_scopes.add(scope)
            if not all(scope) or len(currency_scopes)>1:
                raise ValueError('ambiguous currency across tables requires an explicit ISO code')
        used[name]=dict(fact_id=fid,printed=f['value'],unit=unit,verification=f['check'],decimal=decimal)
    return evaluate(expression,vals,used,{})


NUMBER_WORDS=re.compile(
    r"\d|[%‰¼½¾]|\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
    r"thirteen|fifteen|eighteen|(?:four|six|seven|nine)teen|twenty|thirty|forty|fifty|sixty|"
    r"seventy|eighty|ninety|hundreds?|thousands?|millions?|billions?|trillions?|lakhs?|crores?|"
    r"twice|thrice|(?:doubl|tripl|quadrupl)(?:e[ds]?|ing)|hal(?:f|ves|ved|ving)|quarters?|"
    r"dozens?|trebl(?:e[ds]?|ing)|first|second|thirds?|fourths?|fifths?|sixths?|sevenths?|eighths?|ninths?|tenths?|"
    r"percent(?:age)?|per cent|zilch|nil|tw[o]?fold|\w+fold|uno|dos|tres|eins|zwei|drei|"
    r"deux|trois|dix|douze|millions?|milliards?|mille|zwölf|doce|cien|mil|millionen)\b",re.I)


def interpretation_supported(statement,quote):
    # Entailment is advisory. Never release model-authored quantities or new content words.
    if NUMBER_WORDS.search(statement):return False
    words=tokens(statement)
    evidence=tokens(quote)
    # A contiguous phrase can still be the object of a denial or withdrawal.
    # Keep the full proposition. Only a leading article can be dropped.
    if not words or '?' in quote:return False
    return words==evidence or (evidence[:1] in (['a'],['an'],['the']) and words==evidence[1:])


def fact(row,proposal,models,reading=None):
    origin={k:row.get(k) for k in ('source_id','document_id','file','page','printed_page','table','bbox',
                                  'sender','date','message_id','verification','carrier_message','archive_path')}
    if row['kind']=='cell':
        if reading['outcome']=='page_mismatch':raise ValueError(reading['reason'])
        seen=reading['reading']
        if not amount_matches(row,seen):raise ValueError('amount or unit differs from stored cell')
        stored={key:row.get(key) for key in ('value','unit','row','column','period','numeric_context')}
        statement=' | '.join(v for v in (seen['row'],seen['column'],seen['period'],seen['value'],seen['unit']) if v)
        return dict(kind='reported',statement=statement,value=seen['value'],unit=seen['unit'],
                    source=origin,check=reading['outcome'],reading=seen,stored=stored)
    if row['kind']=='email_message' and not isinstance(row.get('acts'),list):
        raise ValueError('email chunk has no confirmed decision spans')
    quote=proposal['quote']
    if not quote or row['text'].find(quote)<0 or row['text'].find(quote)!=row['text'].rfind(quote):raise ValueError('missing or ambiguous exact span')
    start=row['text'].index(quote)
    if any(a['state'] in ('overridden','uncertain') and a['span'][0]<start+len(quote) and start<a['span'][1] for a in row.get('acts',[])):
        raise ValueError('quoted decision is superseded or uncertain')
    origin.update(span=[start,start+len(quote)],quote=quote)
    # Compute boundaries on the intact source. A hard wrap may split a
    # prohibition, and the final dot of a selected span may be a decimal.
    body=row['text']
    if row['kind'] not in ('message','email_message'):
        from .references import masked
        body=masked(body)
        # Native Office readers prepend a location line. Ignore only that
        # generated line and keep offsets relative to the unmodified source.
        first,sep,_=body.partition('\n')
        if (sep and first.startswith('['+str(row.get('file'))+' | ')
                and first.endswith(' | read from the file]')
                and (' | section: ' in first or ' | table: ' in first)):
            body=' '*len(first)+body[len(first):]
        if not body[start:start+len(quote)].strip():raise ValueError('generated page metadata')
    end=start+len(quote)
    left,right=0,len(body)
    for boundary in re.finditer(r'[.!?。！？](?=\s|$)|\n[ \t]*\n+',body):
        stop=boundary.end()
        # Generated page labels are not paragraph separators. Preserve a
        # negation or trailing qualifier across the page break.
        if boundary.group().startswith('\n') and row['text'][boundary.start():stop]!=boundary.group():
            continue
        if boundary.group()=='.' and re.search(r'(?i)(?:\b[a-z]\.|\b(?:mr|mrs|dr|prof|no|fig|inc|ltd|vs|etc)\.)$',body[:stop]):
            continue
        if stop<=start:left=stop
        if stop>=end:
            right=stop
            break
    while left<right and body[left].isspace():left+=1
    while right>left and body[right-1].isspace():right-=1
    full=body[left:right]
    if full!=row['text'][left:right]:
        full=' '.join(full.split())
    if not full or any(a['state'] in ('overridden','uncertain') and a['span'][0]<right and left<a['span'][1] for a in row.get('acts',[])):
        raise ValueError('statement includes a superseded or uncertain decision')
    origin.update(quote=full,statement_span=[left,right],selected_quote=quote)
    pages=row.get('pages') or []
    if len(pages)>1:
        origin['pages']=pages
        for m in re.finditer(r'\[(?:continues on )?PDF page (\d+)\]',row['text'][:start],re.I):
            if int(m[1]) in pages and int(m[1])!=origin['page']:
                origin.update(page=int(m[1]),printed_page=None)
    if row['kind'] in ('message','email_message') or proposal.get('interpretation'):
        if not proposal.get('interpretation'):
            return dict(kind='reported',statement=full,value=full,unit=None,source=origin,check='span_checked')
        if not interpretation_supported(proposal['interpretation'],full):
            # Never approve a clipped proposition as an interpretation. If the
            # full sentence was cited and the proposed opening is verbatim,
            # return only the original message, including all qualifiers.
            opening=proposal['interpretation'].strip().rstrip('.')
            if (row['kind'] in ('message','email_message') and quote==full
                    and len(tokens(opening))>=2 and full.startswith(opening+' ')
                    and '?' not in full and not NUMBER_WORDS.search(opening)
                    and not re.search(r'[.!?。！？](?:\s|$)|\n',full[:-1])):
                origin['quote_reason']='omitted context restored from source'
                return dict(kind='reported',statement=full,value=full,unit=None,source=origin,check='span_checked')
            raise ValueError('interpretation omits surrounding context')

    quote=full
    statement=proposal.get('interpretation') or quote
    if not interpretation_supported(statement,quote):
        raise ValueError('unsupported interpretation or numerical language requires source evidence')
    verdict=models.request('CHECK_MODEL','Does the source entail the entire statement? Return supported, contradicted or not addressed.',
                           dict(cited_quote=quote,statement=statement),schema(verdict='string'),limit=600)
    if verdict.get('verdict')!='supported':raise ValueError('entailment: '+str(verdict.get('verdict')))
    return dict(kind='interpreted',statement=statement,value=None,unit=None,source=origin,check='supported')


class CheckedSource:
    """Narrow adapter for the existing verifier, using verified page readings instead of stale labels."""
    def __init__(self,f):
        self.f=f

    def execute(self,query,params):
        f=self.f
        if params[0]!=f['source']['source_id']:raise ValueError('source differs from checked record')
        self.row=None
        if 'FROM cells' in query and f.get('reading'):
            r=f['stored']
            self.row=(r['value'],r['unit'],f['check'],r['column'],r['row'],r['period'])
        elif 'FROM messages' in query and not f.get('reading'):
            self.row=(f['source']['quote'],)
        return self

    def fetchone(self):return self.row


def verify_fact(f):
    if f['kind']=='interpreted':
        return f['check']=='supported' and interpretation_supported(f['statement'],f['source']['quote'])
    if f['check']=='span_checked':
        return f['statement']==f['value']==f['source']['quote']
    if not f.get('stored') or not amount_matches(f['stored'],f) or not amount_matches(f['stored'],f['reading']):
        return False
    # Rebuild the exact reportable statement from the checked reading. A
    # changed narrative must not invert a cell that still passes numerically.
    printed=' | '.join(f['reading'].get(k) for k in ('row','column','period','value','unit') if f['reading'].get(k))
    if f.get('statement')!=printed:return False
    source=f['source']['source_id']
    claim=dict(statement=f['value'],value=f['value'],kind='reported',sources=[source],unit=f['unit'])
    return verify(dict(answer=f['value'],claims=[claim]),CheckedSource(f),{},numeric_value)[0]


def release(lines,items):
    final,held=[],[]
    for line in lines:
        ids=line.get('ids') or []
        text=line.get('text','')
        if not ids or any(i not in items for i in ids) or not text.strip():
            held.append(dict(line=line,reason='missing supporting ID or text'))
            continue
        sources=[items[i]['statement'] for i in ids]
        allowed=set().union(*(numbers(v) for v in sources))
        if displayed_numbers(text)-allowed or not any(text==s for s in sources):
            held.append(dict(line=line,reason='unverified sentence or unsupported number'))
        else:final.append(line)
    return final,held

