"""Detect source spans and follow only unambiguous, in-document references."""
from collections import defaultdict
import re
from .models import digest, schema

# Offset-preserving masks keep generated page metadata out of citation spans.
MARKER = re.compile(r'(?im)^\[[^\]\n]*\|\s*PDF pages? [^\]\n]+\]|\[(?:continues on )?PDF page \d+[^\]\n]*\]')
LABEL = r'(?:[a-z][- ]?)?\d{1,7}\b|(?=[ivxlcdm]+\b)m{0,3}(?:cm|cd|d?c{0,3})(?:xc|xl|l?x{0,3})(?:ix|iv|v?i{0,3})(?<=[ivxlcdm])\b'
PAGE = rf'(?:{LABEL})'
SEP = r'(?:,\s*(?:and\b)?|\band\b|&|[-–—]|\bto\b)'
LEGACY_TITLE = r'(?:\d+(?:\.\d+)*(?:\([a-z0-9]+\))?|[a-z]\b)'
TITLE = r'(?:\d+(?:\.\d+)*(?:\([a-z0-9]+\))*|[a-z]\b)'

def explicit_pattern(title):
    return re.compile(
    rf'(?i)\b(?:(?P<page>pages?\b|pp?\.)\s*(?P<label>{PAGE}(?:\s*{SEP}\s*{PAGE})*)'
    rf'|(?P<heading>notes?|sections?|tables?)\b\s*:?\s*(?P<title>{title})(?!\w))')

EXPLICIT = explicit_pattern(TITLE)
LEGACY_EXPLICIT = explicit_pattern(LEGACY_TITLE)
SEE = re.compile(r'(?i)\bsee also\s+([^.\n;]{2,100})')
MONTH = re.compile(
    r'(?i)^(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|'
    r'aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b')
LEGACY_MONTH = re.compile(r'(?i)^(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b')


def masked(text):
    return MARKER.sub(lambda m:' '*len(m[0]),text)


def reference(row, span, kind, target, depth, parent):
    key=row['source_id']
    return dict(ref_id=digest([key,span,kind,target]),from_source_id=key,document=row['document_id'],
                span=list(span),printed=row['text'][slice(*span)],kind=kind,target=target,
                depth=depth,parent=parent,status='open',pages=[],evidence_ids=[])


def series(text, start, stop, title=TITLE):
    """Expand bounded numeric ranges. Preserve a source span even for implicit members."""
    latest=text[start:stop]
    while True:
        item=re.compile(rf'\s*(?P<sep>{SEP})\s*(?P<item>{title})(?!\w)',re.I).match(text,stop)
        if not item:return
        end=item.end()
        target=item['item']
        if item['sep'].lower() in ('-', '–','—','to'):
            if (latest.isdigit() and target.isdigit() and max(len(latest),len(target))<=7
                    and 0<int(target)-int(latest)<=250):
                for n in range(int(latest)+1,int(target)+1):
                    yield (start,end), str(n)
            else:
                # Keep an unresolved range instead of silently dropping its end.
                yield (start,end), text[start:end]
        else:
            yield item.span('item'),target
        latest,start,stop=target,item.start('item'),end


def detect(row, depth=1, parent=None, *, legacy=False):
    pattern=LEGACY_EXPLICIT if legacy else EXPLICIT
    title=LEGACY_TITLE if legacy else TITLE
    text=masked(row['text'])
    for m in pattern.finditer(text):
        kind='page' if m['page'] else m['heading'].lower().rstrip('s')
        if kind=='page' and re.fullmatch('[ivxlcdm]+',m['label'],re.I):
            roman=m['label']
            if not (roman.isupper() or roman.islower()) or roman=='I':continue
            if roman[0].lower() in 'mdc' and re.match(r'\s+[a-z]',text[m.end():]):continue
        # A titled heading is a destination, not a citation to itself.
        line=text[text.rfind('\n',0,m.start())+1:].split('\n',1)[0].strip()
        extras=list(series(text,*m.span('title'),title)) if kind!='page' else []
        if not legacy:
            line=clean_marker(line)
        if not extras and kind!='page' and line.startswith(m[0]) and heading_title(line[len(m[0]):],legacy=legacy):
            continue
        yield reference(row,m.span(),kind,m['label'] or m['title'],depth,parent)
        for span,target in extras:
            yield reference(row,span,kind,target,depth,parent)
    for m in SEE.finditer(text):
        if not pattern.search(text,m.start(1),m.end(1)):
            yield reference(row,m.span(),'heading',m[1].strip(),depth,parent)
    if row['kind']=='cell':
        parts=text.split('|')
        col=str(row.get('column') or (parts[1] if len(parts)>1 else '')).strip()
        value=str(row.get('value') or parts[-1]).strip()
        if (re.fullmatch('notes?',col,re.I) or str(row.get('verification','')).startswith('note_reference:')):
            start=text.rfind(value)
            first=re.fullmatch(rf'({title})(?:\s*{SEP}\s*{title})*',value,re.I)
            if start>=0 and first:
                end=start+first.end(1)
                yield reference(row,(start,end),'note',first[1],depth,parent)
                for span,target in series(text[:start+len(value)],start,end,title):
                    yield reference(row,span,'note',target,depth,parent)


def clean_marker(line):
    return re.sub(r'^#{1,6}\s*','',line.strip())


def heading_title(s,*,legacy=False):
    title=s.lstrip(' .:–-—)').strip()
    return bool(title and len(title)<=110 and title[0].isalpha() and not (LEGACY_MONTH if legacy else MONTH).match(title)
                and not title.endswith(('.', '!', '?',';')) and not re.search(
                    r'(?i)^(?:sets? out|see|gives?|details? (?:the|how)|contains?|includes?|lists?|shows?|provides?|describes?|explains?|discloses?|is|was|of|on|for|in)\b',title))


def physical_title(text):
    """Use expanded title rules only after validating stored index offsets."""
    return heading_title(re.sub(r"^([A-Za-z]+)[‑-](?=[A-Za-z])", r"\1", text))


def additional(rows, models, depth, parent):
    """Only accept a unique verbatim pointer on the requested source."""
    data=[dict(index=i,text=masked(r['text'])) for i,r in enumerate(rows) if r['kind']!='cell']
    if not data:return [],[]
    response=models.request('CHECK_MODEL',
        'Identify indirect references to headings not already explicit page, note, table or section numbers. '
        'Return index, exact quote of each pointer and its verbatim heading target. Ignore generated metadata '
        'in square brackets. Return an empty list if absent.',data,
        schema(pointers=[dict(index='integer',quote='string',target='string')]),limit=750)
    refs,holds=[],[]
    for item in response['pointers']:
        i=item['index']
        quote=item['quote']
        target=item['target']
        if (type(i)!=int or not 0<=i<len(rows) or rows[i]['kind']=='cell' or not target.strip()
                or not quote or masked(rows[i]['text']).find(quote)<0 or masked(rows[i]['text']).find(quote)!=masked(rows[i]['text']).rfind(quote) or target.casefold() not in quote.casefold()):
            holds.append(dict(reason='unconfirmed reference span',proposal=item))
            continue
        start=masked(rows[i]['text']).index(quote)
        refs.append(reference(rows[i],(start,start+len(quote)),'heading',target,depth,parent))
    return refs,holds


# Numbered notes, explicitly typed sections and tables are separate namespaces.
# A bare number is a conventional note heading, never enough to prove a section.
NUMBERED = re.compile(rf'^(?:(note|section|table)\s+)?({TITLE})(?=$|[\s.:–—)-])', re.I)
CONTINUED = re.compile(r"\s+(?:\((?:continued|continuation|cont[’']?d)\)|(?:continued|continuation|cont[’']?d)\.?$)", re.I)
SUBPART = re.compile(r'\s+(?:\(([a-z])\)|([a-z])\))\s+(?=[^\W\d_])',re.I)
QUOTED_SECTION = re.compile(r'(?i)[“"](?P<title>[^“”"\n]{3,180})[”"]\s+(?:section|chapter)\b')
EXTERNAL = re.compile(
    r'(?i)^\s*(?:,\s*\d{4,}\b|(?:of|under)\s+(?!(?:this|our)\s+(?:report|document|section)\b)'
    r'[^.,;\n]{0,100}\b(?:act|code|law|constitution|regulations?|statute|ordinance|articles|directive)\b)')


PUBLICATION = re.compile(
    r'(?i)\b(?:acts?|codes?|law|regulations?|ordinance|legislation|articles|guidance|guidelines?|'
    r'directive|handbook|book|manual|standard|licen[cs]e|IAS|IFRS|ISA|VPGA|GAAP|FRS)\b')
ADDRESS = re.compile(
    r'(?i)\b(?:registered office|postal address|street|road|avenue|jalan|postcode|zip code|'
    r'(?:lot|unit|suite|block|floor|plot|building)\s+[\w-]+)\b')
LEGEND = re.compile(r'(?im)\bnote\s+(\d+(?:\.\d+)*)\s*:\s*\S')


# A reference belongs to the current document only when its qualifier
# identifies it, or there is no competing publication or address.
LOCAL_OWNER = re.compile(
    r'(?i)^(?:(?:this|these|our|the)\s+)?(?:(?:group|company|consolidated|annual|financial|interim|'
    r'statutory|audited|separate|accompanying)\s+)*(?:report(?: and accounts)?|document|accounts|'
    r'statements|section|chapter|appendix|notes?)(?=$|[.,;:)\s])')
PUBLICATION_ID = re.compile(
    r'\b(?:[A-Z]{2,}[a-z]?|[A-Z][a-z]+(?:\s+[A-Z][\w-]+){0,5})'
    r'\s+(?:[A-Z]{1,6}[\s-]*)?\d+(?:[./-]\d+)+\s*[,(:–-]?\s*$')


# A publication can qualify a locator in either direction. Match the
# publication first, then check its full owner rather than just "our".
FINANCIAL_DOCUMENT = re.compile(
    r"(?i)\b(?:report and accounts|financial statements|accounts|annual report|report)\b")
SELF_ENTITY = r"(?:(?:the|our|this)\s+)?(?:group|company|reporting entity)"
SELF_TITLE = re.compile(
    rf"(?i)(?:(?:our|these|this|the|{SELF_ENTITY}['’]s)\s+)?"
    r"(?:(?:own|group|company|consolidated|annual|financial|interim|statutory|audited|"
    r"unaudited|separate|accompanying|individual|standalone|condensed)\s+)*")
SELF_SUFFIX = re.compile(
    rf"(?i)^of\s+{SELF_ENTITY}(?=$|[.,:;)\]]|\s+(?:for|as|at|which|where|provides?|"
    r"explains?|describes?|sets?|shows?|contains?|discloses?)\b)")


def financial_owner(phrase):
    """True for competing ownership, False for a local publication, None for ordinary prose."""
    title = FINANCIAL_DOCUMENT.search(phrase)
    if not title:
        return None
    lead, tail = phrase[:title.start()], phrase[title.end():].strip()
    if title[0].lower() == "report" and re.fullmatch(r"(?i)our (?:independent )?auditors?['’]s? ",lead):
        lead = "our "
    if not SELF_TITLE.fullmatch(lead):
        # Keep the match tied to a noun phrase. "To understand how X
        # accounts for revenue" is a purpose clause, not a publication.
        if re.search(r"[,;:!?]|\b(?:but|see|refer|with|how|why|where|whether)\b", lead, re.I):
            return None
        if (re.search(r"['’]s?\s|\b(?:its|their|another|other|that|those)\b", lead, re.I)
                or re.match(r"(?:the |our )?(?:[A-Z][\w-]*|\d{4}\b)", lead)
                or re.match(r"(?i)(?:our|the)\s+", lead)):
            return True
        return None
    if re.match(r"(?i)^(?:of|by|issued by|published by|prepared by|for the parent)\b", tail):
        return not SELF_SUFFIX.match(tail)
    return False


def preceding_publication(before):
    # A possessive title immediately before the locator also governs it.
    # Stop at clause boundaries to avoid borrowing an unrelated owner.
    prefix = re.sub(r"(?i)[\s,:(–—-]*(?:see(?: also)?|refer to|on|in|at)?\s*$", "", before)
    prefix = re.split(r"[,;:(]|\b(?:in|from|under|consult|see|refer to)\s+", prefix, flags=re.I)[-1]
    # A descriptive caption ("Governance Report on page ...") may
    # be a section of this document. Require evidence of another owner.
    if not re.search(r"(?i)\b(?:accounts|financial statements|report)(?:\s+of\s+[\w'’ -]+)?$", prefix):
        return None
    if not re.search(r"(?i)['’]s?\s|\b(?:its|their|another|other|that|those)\b|"
                     r"\b(?:accounts|statements|report)\s+of\b|"
                     r"\b(?:plc|ltd|limited|inc|gmbh|llc|corp|sa|ag)\b", prefix):
        return None
    return financial_owner(' '.join(prefix.split()))


def foreign_owner(left,right,kind):
    # Recover the owner on both sides of a coordinated list.
    before = re.sub(r'(?i)\b(?:notes?|sections?|tables?)\s+[\d().a-z]+'
                    r'(?:\s*(?:,|\band\b|&)\s*[\d().a-z]+)*\s*(?:,|and|&)\s*$', '', left)
    after = re.sub(r'(?i)^(?:\s*(?:,\s*(?:and\s+)?|and\s+|&\s*|[-–—]|to\s+(?!\d{4}\b))\s*'
                   r'(?:\d+(?:\.\d+)*|\([a-z0-9]+\))(?:\([a-z0-9]+\))*)+', '', right)
    # For a quoted heading the stored span ends before the closing
    # quote. Only use its suffix for publication ownership, since another
    # named section can itself be a local container.
    quoted = kind == 'heading' and re.match(r'(?i)^[”"]\s+(?:section|chapter)\b', after)
    if quoted:
        after = after[quoted.end():]
    owner = re.match(r'(?is)^\s*(of|in|from|under|to)\s+(.+)',after)
    if owner:
        name = ' '.join(owner[2].split())
        # A named subdivision can explicitly belong to this report. Do
        # not discard a competing publication before the second "of".
        here = re.search(r'(?i)\bof (?:this|these|our) (?:annual |financial )?(?:report|accounts|statements|document)\b',name)
        if here and not PUBLICATION.search(name[:here.start()]) and not FINANCIAL_DOCUMENT.search(name[:here.start()]):
            name = name[here.start()+3:]
        ownership = financial_owner(name)
        if ownership is not None:
            return ownership
    preceding = preceding_publication(before)
    if preceding is not None:
        return preceding
    if owner and not quoted and owner[1].casefold() != 'to':
        local = LOCAL_OWNER.match(name)
        if local:
            # "the annual report of <somebody else>" is not self-reference.
            tail = name[local.end():]
            if re.match(r'(?i)^\s+(?:of|by|issued by|published by|prepared by|for the parent)\b',tail):
                return True
        elif (kind in ('page','section','heading') or
              re.match(r'(?:the\s+|that\s+|those\s+|[A-Z])',name)):
            return True
    # A title can govern a locator without a known publication word.
    # Keep sentence-initial instructions and explicit self-references local.
    title = re.search(r"(?<!\w)([A-Z][\w’'-]+(?:[ \t]+[A-Z][\w’'-]+){1,7})"
                      r"(?:[ \t]+\d+(?:[./-]\d+)*)?[ \t]*[,:(–-]?[ \t]*$", before)
    if (title and kind in ('page','section')
            and not re.match(r'(?i)^(?:section|chapter|part|appendix|schedule)\b',title[1])
            and not re.search(r'(?i)\b(?:contents|summary)\s*$',title[1])):
        words = title[1].split()
        while words and words[0].lower() in ('please','see','also','read','refer','to','consult','the','on','in'):
            words.pop(0)
        if len(words) >= 2 and not LOCAL_OWNER.fullmatch(' '.join(words)):
            return True
    if re.search(r"(?i)\b(?:guidelines?|guidance|standards?)\s+(?:on|for)\s+[^,;:]{1,90}[,:]\s*$",before):
        return True
    if PUBLICATION_ID.search(before):
        return True
    if re.search(r'\b[A-Z]{2,}(?:\s*\([A-Z]+\))?[,:\s]*$',before):
        if not re.search(r'(?i)\b(?:see|also|to|in|on|at|per|and|or|refer|under|this|these|the|our|pdf)\s*$',before):
            return True
    # A publication title or identifier directly governing the pointer.
    return bool(re.search(r'(?i)\b(?:bulletin|prospectus|circular|memorandum|guideline|directive|'
                          r'handbook|practice note|standard|regulation|manual|decree|ordinance|'
                          r'statute|guidance|policy paper|publication|code|act|licen[cs]e)'
                          r'(?:\s+[\w.-]+(?:[/.-]\w+)*)?\s*[,(:–-]?\s*$',before))


def outside_reason(row, ref, legends):
    """Classify the pointer in its source clause, including inherited list qualifiers."""
    if not ref.get('span'):
        return ''
    text=masked(row['text'])
    start,stop=ref['span']
    # In "Practice Notes 1 and 2" the second span contains only "2".
    left=text[max(0,start-180):start]
    if ref['kind']=='section' and re.search(
            r'(?i)\b(?:p\s*\.?\s*o\s*\.?\s*)?box\s+[\w-]+\s*[,;]?\s*$',left):
        return 'outside-document section or address'
    right=text[stop:stop+220]
    left=re.split(r'[;!?]|\.\s+(?=[A-Z])',left)[-1]
    right=re.split(r'[;!?]|\.\s+(?=[A-Z])',right)[0]
    kind=ref['kind']
    if kind=='section':
        if (EXTERNAL.match(right) or ADDRESS.search(left)
                or re.match(r'\s*,[^.;\n]{0,100}\b\d{4,6}\b',right)):
            return 'outside-document section or address'
    if kind=='note':
        if (re.match(r'\s*:',right) or re.search(r'%\s*$',left)
                or ref['target'].casefold() in legends):
            return 'local table legend'
        if re.search(r'(?i)\b(?:practice|guidance|technical|application|advisory)\s*(?:notes?\b[\d,\sand&-]*)?$',left):
            return 'outside-document guidance'
    if kind in ('section','note','page','table','heading'):
        if foreign_owner(left,right,kind):
            return 'outside-document reference'
        if re.search(r'(?i)\b(?:IAS|IFRS|ISA|VPGA|FRS)\s*\d+[\s,:–-]*$',left):
            return 'outside-document reference'
        if re.search(r'(?i)\b(?:licen[cs]e|code|guidance|act|ordinance|manual|handbook|book)\s*[,(:–-]?\s*$',left):
            return 'outside-document reference'
        if (re.match(r'(?i)^\s*(?:[-–—,:]|(?:of|under|in|from)\b)',right)
                and not re.match(r'(?i)^\s*(?:of|in)\s+(?:this|our|these)\b',right)
                and PUBLICATION.search(right.split('\n')[0][:120])):
            return 'outside-document reference'
    return ''


def named_pointers(row, depth, parent):
    # Keep these source-bound additions separate from the existing on-disk
    # pointer schema, so old signed indices are still checked in full.
    if row['kind'] not in ('text_section','figure'):return
    for match in QUOTED_SECTION.finditer(masked(row['text'])):
        yield reference(row,match.span('title'),'heading',match['title'],depth,parent)


def split_headings(line):
    """Recover an enumerated title when the text layer joined several lines.

    Only split at explicit subpart markers. A continued parent may introduce
    a new subpart, so evaluate continuation independently at each level.
    """
    m=NUMBERED.match(line)
    if not m:return
    kind=(m[1] or 'note').lower()
    target=m[2].casefold()
    tail=line[m.end():].lstrip(' .:–—-)')
    part=SUBPART.search(tail)
    if part and part.start()>110:part=None
    title=tail[:part.start()] if part else tail
    cont=CONTINUED.search(title)
    if cont:title=title[:cont.start()]
    title=title.strip()
    if not heading_title(title) or '://' in title or re.search(r'\s\d+$',title):return
    if not m[1] and not target[0].isdigit():return
    # Mere subheadings (including their own note number) do not prove body text.
    content=tail[part.end():] if part else ''
    inline=(len(re.findall(r'\b\d+\b',content))>=3 or
            (len(content.split())>=8 and content.endswith(('.', '!', '?'))))
    yield kind,target,title.casefold(),bool(cont),inline
    if kind!='note' or not part or not target.isdigit():return
    sub=(part[1] or part[2]).casefold()
    subtitle=tail[part.end():]
    boundary=SUBPART.search(subtitle)
    if boundary:subtitle=subtitle[:boundary.start()]
    continuation=CONTINUED.search(subtitle)
    if continuation:subtitle=subtitle[:continuation.start()]
    if heading_title(subtitle):
        yield kind,f'{target}({sub})',subtitle.strip().casefold(),bool(continuation),False


class Resolver:
    def __init__(self,corpus):
        self.corpus=corpus
        self.labels=defaultdict(list)
        self.headings=defaultdict(list)
        for d,labels in getattr(corpus,'labels',{}).items():
            for p,v in labels.items():
                if v is not None:self.labels[d,str(v).casefold()].append(p)
        self.page_lines=defaultdict(list)
        indices=set()
        self.named=defaultdict(list)
        self.numbered=defaultdict(list)
        self.bodies=set()
        self.legends=defaultdict(set)
        for row in corpus.rows.values():
            if row['source_id'] in getattr(corpus,'blocked',set()):continue
            if row['kind'] in ('cell','message') or not row.get('page'):continue
            for pg in row.get('pages') or [row['page']]:
                self.legends[row['document_id'],pg].update(LEGEND.findall(masked(row['text'])))
            pg=row['page']
            lines=[]
            for raw in row['text'].splitlines():
                marker=re.match(r'^\[(?:continues on )?PDF page (\d+)\]',raw,re.I)
                if marker and int(marker[1]) in (row.get('pages') or []):
                    pg=int(marker[1])
                line=clean_marker(masked(raw))
                if re.fullmatch(r'(?i)(?:table of )?contents|(?:notes? )?index(?: to .*)?',line):
                    indices.add((row['document_id'],pg))
                if line:
                    lines.append((line,pg))
                    self.page_lines[row['document_id'],pg].append(line)
            for i,(line,pg) in enumerate(lines):
                if row['kind'] in ('table_row','figure'):continue
                following=i+1
                if re.fullmatch(rf'(?:note\s+)?{TITLE}',line,re.I) and following<len(lines) and lines[following][1]==pg:
                    line+=' '+lines[following][0]
                    following+=1
                # Do not index a page locator even if a footer or a second
                # chunk follows it, or the locator is on a line of its own.
                if re.search(r'(?i)(?:\s|\.{2,}|…)(?:[a-z]-)?\d{1,5}\s*$',line) and not SUBPART.search(line):continue
                if (following<len(lines) and lines[following][1]==pg and
                    re.fullmatch(r'(?i)(?:[. …]*)(?:[a-z]-)?\d{1,5}',lines[following][0])):continue
                d=row['document_id']
                key=row['source_id']
                self.named[d].append((line,pg,key))
                for kind,target,title,cont,inline in split_headings(line):
                    if kind=='note':continue
                    self.numbered[d,kind,target].append((pg,key,title,cont))
                    if inline:
                        self.bodies.add((d,pg,kind,target))
                    if not cont:self.headings[d].append((line,pg,key))
        self.indices=indices
        from .note_index import NoteIndex
        self.notes=NoteIndex(corpus,indices)
        for doc in self.headings:
            self.headings[doc]=[item for item in self.headings[doc] if (doc,item[1]) not in indices]

    def note_body(self,doc,page,target,kind='note'):
        """An index hit is a candidate. Closing a branch requires evidence beyond its title."""
        if kind=='note':
            return self.notes.body(doc,page,target.casefold())
        if (doc,page,kind,target.casefold()) in self.bodies:return True
        prefix=re.compile(r'^(?:'+re.escape(kind)+r'\s+)?'+re.escape(target)+r'(?=$|[\s.:\-–)])',re.I)
        lines=self.page_lines[doc,page]
        for i,line in enumerate(lines):
            match=prefix.match(line)
            if not match:continue
            start=i+(1 if line[match.end():].strip(' .:–-—)') else 2)
            for body in lines[start:]:
                if re.fullmatch(r'(?:[. …]*)(?:[A-Za-z]-)?\d{1,5}',body):continue
                if re.match(r'(?i)^(?:note|section|table)\s+\w+|^\d+[.):]?\s+[^\W\d]',body):return False
                if re.search(r'\d|[.!?]$|\w+\s+\w+\s+\w+',body):return True
        return False

    def pages(self,ref,*,require_extent=False):
        """Locate candidate pages. Traversal and tool replies also require a proven end."""
        d=ref['document']
        target=ref['target'].strip().casefold()
        origin=ref['from_source_id']
        if origin in self.corpus.rows:
            row=self.corpus.rows[origin]
            reason=outside_reason(row,ref,self.legends[d,row.get('page')])
            if reason:return [],reason
        if ref['kind']=='note':
            return self.notes.pages(d,target,origin,require_extent,ref.get('span'))
        if ref['kind']=='page':
            pages=[]
            missing=[]
            for item in re.split(r'\s*(?:,\s*(?:and\b)?|\band\b|&)\s*',target):
                bounds=re.fullmatch(r'(\d+)\s*(?:[-–—]|to)\s*(\d+)',item)
                if bounds:
                    lo,hi=map(int,bounds.groups())
                    if hi<lo or hi-lo>=len(self.corpus.pages):
                        return [],'invalid or out-of-document range'
                    labels=map(str,range(lo,hi+1))
                else:labels=[item]
                for label in labels:
                    matches=self.labels[d,label]
                    if len(matches)!=1:missing.append(label)
                    else:pages.extend(matches)
            return list(dict.fromkeys(pages)),('missing or ambiguous printed pages '+', '.join(missing)) if missing else ''
        if ref['kind']=='heading':
            matches=set()
            for line,p,key in self.named[d]:
                if key==origin or (d,p) in self.indices:continue
                if line.casefold()==target:
                    matches.add(p)
                elif len(line)>150 and line[:len(target)].casefold()==target:
                    # Long lines can contain both the heading and the first
                    # sentence. Do not match arbitrary short title prefixes.
                    rest=line[len(target):]
                    if (len(target.split())>=3 and re.match(r'^(?:[.:]\s+|\s+)[A-Z][a-z]+\s+[a-z]',rest)
                            and re.search(r'[.!?](?:\s|$)',rest)):
                        matches.add(p)
            if len(matches)!=1:return [], 'missing or ambiguous heading'
            if require_extent:
                return self.notes.named_extent(d,next(iter(matches)),target,origin)
            return sorted(matches),''
        kind=ref['kind']
        candidates=[(p,t,cont) for p,key,t,cont in self.numbered[d,kind,target]
                    if key!=origin and (d,p) not in self.indices]
        starts={(p,t) for p,t,cont in candidates if not cont}
        if len(starts)!=1:return [],'missing or ambiguous heading'
        page,title=starts.pop()
        pages=[page]
        for p in sorted({p for p,t,cont in candidates if cont and p>page}):
            if p!=pages[-1]+1 or {t for n,t,cont in candidates if cont and n==p}!={title}:
                return pages,'ambiguous or noncontiguous continuation'
            pages.append(p)
        return pages,''



def schedule(resolver,stack,visited,limit,max_depth):
    queued={}
    branches=[]
    # A confirmed printed range gets the page budget before inferred note
    # extents. Keep stack order among equally explicit references.
    for ref in sorted(reversed(stack),key=lambda r:r['kind']!='page'):
        r=dict(ref)
        branches.append(r)
        if r['depth']>max_depth:
            r.update(status='unresolved',reason='depth limit')
            continue
        pages,reason=resolver.pages(ref,require_extent=True)
        r['targets']=pages
        consumed=[]
        unavailable=[]
        cut=[]
        for p in pages:
            d=r['document']
            if (d,p) not in resolver.corpus.pages:
                unavailable.append(p)
            elif f'{d}:{p}' in visited or (d,p) in queued:consumed.append(p)
            elif len(visited)+len(queued)>=limit:cut.append(p)
            else:
                queued[d,p]=r['ref_id']
                consumed.append(p)
        if r['kind'] in ('note','section','table') and any(not resolver.note_body(r['document'],p,r['target'],r['kind']) for p in consumed):
            reason=r['kind']+' heading without readable body'
        if unavailable:r['unavailable']=unavailable
        if cut:r['budget_omitted']=cut
        reason='page budget' if cut else ('target page unavailable' if unavailable else reason)
        r.update(pages=consumed,reason=reason)
        if reason:r['status']='unresolved'
    return branches,list(queued),{f'{d}:{p}':v for (d,p),v in queued.items()}


def close(branches,visited):
    result=[]
    for branch in branches:
        r=dict(branch)
        sources=[]
        for p in r['pages']:
            read=visited.get(f"{r['document']}:{p}")
            if not read or not read['ids']:
                r.update(status='unresolved',reason='target has no readable evidence')
            else:sources.extend(read['ids'])
        r['evidence_ids']=list(dict.fromkeys(sources))
        if r['status']=='open':
            if sources:r.update(status='resolved',reason='')
            else:r.update(status='unresolved',reason='no matching evidence')
        result.append(r)
    # A search can reach a child before its parent. Retain all incoming
    # links without introducing cycles into the primary traversal tree.
    owners=defaultdict(list)
    for r in result:
        for sid in r['evidence_ids']:owners[sid].append(r['ref_id'])
    for r in result:
        r['parents']=[key for key in owners[r.get('from_source_id')] if key!=r['ref_id']]
    return result



def index_chunk(chunk):
    """Keep the index with the verified chunk so a stale side table cannot override the source."""
    text = chunk['text']
    local = dict(text=text,source_id=chunk['chunk_id'],document_id='',kind=chunk['kind'])
    refs = [{k:item[k] for k in ('span','kind','target','printed')} for item in detect(local)]
    return dict(chunk,reference_index=dict(version=2,refs=refs,sha256=digest(text),characters=len(text),
                preview=text[:220],omitted_characters=max(0,len(text)-220)))


def short_parts(row, pointer):
    """Expand an omitted common prefix without changing the signed span index."""
    if pointer['kind'] not in ('note','section','table'):
        return
    target = pointer['target']
    if '(' not in target:
        return
    text = masked(row['text'])
    end = pointer['span'][1]
    while True:
        m = re.compile(r'\s*(?:,\s*(?:and\s+)?|\band\s+|&\s*)'
                       r'((?:\([a-z0-9]+\))+)(?!\w)',re.I).match(text,end)
        if not m:
            return
        parts = re.findall(r'\([a-z0-9]+\)',target,re.I)
        count = m[1].count('(')
        if not 0 < count <= len(parts):
            return
        target = target.split('(')[0] + ''.join(parts[:-count]) + m[1]
        yield reference(row,m.span(1),pointer['kind'],target,pointer['depth'],pointer['parent'])
        end = m.end()


def implicit_lists(row, depth, parent, seen):
    """An isolated 'Note 6(a) and (d)' can look like a heading to older indices."""
    text = masked(row['text'])
    for match in EXPLICIT.finditer(text):
        if match['page'] or '(' not in match['title']:
            continue
        kind = match['heading'].casefold().rstrip('s')
        head = reference(row, match.span(), kind, match['title'], depth, parent)
        if head['ref_id'] in seen:continue
        rest = list(short_parts(row, head))
        if rest:
            yield head
            yield from rest
    if row['kind']=='cell' and re.fullmatch(r'(?i)notes?', str(row.get('column') or '').strip()):
        value=str(row.get('value') or '').strip()
        pos=text.rfind(value)
        first=re.match(TITLE, value, re.I)
        if pos>=0 and first and '(' in first[0]:
            head=reference(row,(pos,pos+first.end()),'note',first[0],depth,parent)
            rest=list(short_parts(row,head))
            if rest and rest[-1]['span'][1]==pos+len(value):
                yield head
                yield from rest


def destination_line(row, start, stop, prefix, suffix, target):
    if row['kind'] not in ('text_section','table_row'):
        return False
    # An extraction marker or an echoed marginal subsection number can
    # precede a typed heading. Do not mask "see Note ..." or body prose.
    prefix = clean_marker(prefix)
    if prefix and not (prefix.isdigit() and target.endswith('.'+prefix)):
        return False
    line = suffix.strip()
    for _,_,_,a,b in row.get('navigation_layout') or ():
        if a <= start < stop <= b:
            line = row['text'][stop:b].strip()
            break
    if not line or not line[0].isupper():
        return False
    return physical_title(line) or bool(re.match(
        r'^.{2,90}?\s+(?:The|These|This|We|Our|All)\s+[a-zA-Z]{2,}\b',line)
        and physical_title(line.split(' ',1)[0]))


def navigable(row, pointers):
    """Disambiguate extracted tokens only after validating the original span index."""
    text=masked(row['text'])
    for pointer in pointers:
        start,stop=pointer['span']
        prefix=text[text.rfind('\n',0,start)+1:start].strip()
        suffix=text[stop:].split('\n',1)[0]
        if pointer['kind']=='section':
            if re.search(r'(?i)\bsection\s+\d+\s*,\s*$',prefix) and re.fullmatch(r'\d{4,6}',pointer['target']):
                continue
            if re.search(r'\([a-z]\)$',prefix,re.I) and re.match(r'\s+[A-Z]',suffix):
                continue
        if (pointer['kind']=='note' and pointer['printed'].lower().startswith('note')
                and destination_line(row,start,stop,prefix,suffix,pointer['target'])):
            continue
        if (pointer['kind']=='note' and re.fullmatch(r"(?i)note\s*:\s*a",pointer['printed'])
                and re.match(r"\s+[a-z]",suffix)):
            continue  # a footnote sentence beginning with the indefinite article
        if pointer['kind']=='note' and not clean_marker(prefix):
            # A physical heading may be merged into the table's column headings.
            title=re.split(r'\s+(?=(?:19|20)\d{2}\b|At \d{1,2} [A-Z]|£|€|\$)',suffix,maxsplit=1)[0]
            if title!=suffix and title.strip() and title.strip()[0].isupper() and heading_title(title):
                continue
        if (pointer['kind']=='page' and re.match(r'(?i)p\.',pointer['printed'])
                and re.search(r'(?i)\bc\.\s*$',text[:start])):
            continue  # C.P. before a postal code
        if (pointer['kind']=='note' and pointer['printed'].lower().startswith('note')
                and re.fullmatch(r'(?:19|20)\d{2}',pointer['target'])
                and not text[text.rfind('\n',0,start)+1:start].strip()
                and (re.match(r'(?:/\d{2,4}\b|\s+(?:19|20)\d{2}\b)',text[stop:])
                     or ('\n' in pointer['printed'] and re.match(r'\s*[£€$]',suffix)))):
            continue  # the Note column followed by a financial-year column
        yield pointer
        yield from short_parts(row,pointer)


def indexed_refs(row, depth=1, parent=None, *, layout=None):
    """Bind local positions to the active document identity, including on older unindexed runs."""
    if layout:row=dict(row,navigation_layout=layout)
    index = row.get('reference_index')
    if index is None:
        yield from active_refs(row,detect(row,depth,parent),depth,parent)
        return
    if not isinstance(index,dict) or index.get('version',1) not in (1,2):
        raise ValueError('Stored pointers differ from the source text')
    legacy='version' not in index or index['version']==1
    actual = list(detect(row,depth,parent,legacy=legacy))
    expected = [{k:item[k] for k in ('span','kind','target','printed')} for item in actual]
    if (index.get('sha256') != digest(row['text'])
            or index.get('refs') != expected):
        raise ValueError('Stored pointers differ from the source text')
    # Verify old signed offsets with their own grammar before interpreting
    # nested identifiers and extraction markers under the current rules.
    yield from active_refs(row,detect(row,depth,parent) if legacy else actual,depth,parent)


def active_refs(row,pointers,depth,parent):
    seen=set()
    for group in (navigable(row,pointers), implicit_lists(row,depth,parent,seen), named_pointers(row,depth,parent)):
        for pointer in group:
            if pointer['ref_id'] not in seen:
                seen.add(pointer['ref_id'])
                yield pointer


def prepare_inventory(run,case_id,document_id,filename,context):
    """Persist page-range digests once, alongside the first chunk of each range."""
    import json
    import os
    import tempfile
    path=run/'stageC/chunks.jsonl'
    rows=[json.loads(line) for line in path.read_text().splitlines() if line]
    groups=defaultdict(list)
    for row in rows:
        row.update(document_id=document_id,case_id=case_id,filename=filename,
                   carrier_message=context.get('carrier_message') or row.get('msg_key'),
                   mime_part=context.get('part'),archive_path=context.get('archive_path'))
        row.pop('range_summaries',None)
        for page in row.get('pages') or [row.get('page')]:
            if page:groups[(page-1)//8].append((page,row))
    for pairs in groups.values():
        by_page=defaultdict(list)
        for page,row in pairs:
            by_page[page].append(dict(id=row['chunk_id'],digest=digest(row['text']),
                                      excerpt=' '.join(masked(row['text']).split())[:120]))
        pages=sorted(by_page)
        summary=dict(first=pages[0],last=pages[-1],pages=[dict(page=p,entries=by_page[p]) for p in pages])
        pairs[0][1].setdefault('range_summaries',[]).append(summary)
    with tempfile.NamedTemporaryFile(mode='w',dir=path.parent,delete=False,encoding='utf8') as fh:
        for row in rows:fh.write(json.dumps(row,ensure_ascii=False)+'\n')
    os.replace(fh.name,path)


def range_digest(corpus,doc,pages):
    """Only return persisted text for currently eligible rows in the requested window."""
    from multi_document import ref
    result=[]
    for block in getattr(corpus,'range_summaries',{}).get(doc,[]):
        for page in block['pages']:
            n=page['page']
            if n not in pages:continue
            excerpts=[]
            for item in page['entries']:
                key=ref(corpus.docs[doc],item['id'])
                if key in corpus.blocked or key not in corpus.pages.get((doc,n),()):continue
                row=corpus.authorize(key,doc)
                if digest(row['text'])!=item['digest'] or item['excerpt']!=' '.join(masked(row['text']).split())[:120]:
                    raise ValueError('Stored range summary differs from authorized content')
                excerpts.append(dict(source_id=key,text=item['excerpt']))
            if excerpts:result.append(dict(page=n,entries=excerpts))
    return result
