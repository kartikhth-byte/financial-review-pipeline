"""Resolve explicit file aliases and retain the spans that support a limited permission."""
import re
from collections import defaultdict
from pathlib import Path

# Reusable file decisions must have been computed under these rules.
FILE_POLICY_VERSION = 8


def tokens(s):
    return re.findall(r'[^\W_]+',s.casefold())


def aliases(files):
    candidates=defaultdict(set)
    for i,f in enumerate(files):
        name=f['name']
        candidates[name.casefold()].add(i)
        stem=Path(name).stem
        first=re.split(r'[\s_.-]+',stem)[0].casefold()
        # Group determiners are not reliable shorthand for an individual
        # document. A full filename such as Other.pdf still resolves.
        for alias in (stem.casefold(),first):
            if len(alias)>=2 and alias not in {'other','others','remaining','rest','all','any','every','only','none'}:
                candidates[alias].add(i)
    return {key:indices for key,indices in candidates.items() if key}


def mentions(text,index):
    """Prefer the longest printed name. Keep every candidate for an ambiguous stem."""
    # CJK particles and qualifiers commonly touch a Latin filename on either side.
    adjacent=r'[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]'
    found=[]
    for key,indices in index.items():
        for m in re.finditer(r'(?:(?<!\w)|(?<='+adjacent+'))'+re.escape(key)+r'(?:(?!\w)|(?='+adjacent+'))',text,re.I):
            found.append((m.start(),m.end(),indices))
    result=[]
    last=-1
    for start,end,indices in sorted(found,key=lambda x:(x[0],-x[1])):
        if start<last:continue
        result.extend((start,end,i) for i in sorted(indices))
        last=end
    return result


# Changing a prior decision requires a grounded instruction. The source
# scan separately decides when the default open case needs operator review.
EXCLUDE = r"(?:ignore|disregard|exclude|omit|do not use|don't use|never use)"
INCLUDE = r'(?:consider|use|include|consult|review|read|refer to|rely on|work from|look at|base (?:it|this) on|draw on|rely upon)'
PRONOUN = re.compile(r'\b(?:it|this|that|the file)\b', re.I)
FILE_TERM = re.compile(r'\b(?:files?|attachments?|documents?|reports?)\b',re.I)
DIRECTIVE = re.compile(r'\b(?:'+EXCLUDE+'|'+INCLUDE+r'|limit|confine|restrict|used|restricted|limited|superseded|withdrawn|obsolete)\b',re.I)
EXCEPTION = re.compile(r'\b(?:except|unless|not for|nothing (?:else|more|beyond)|no (?:other|further)|leave the rest|alone|sole|only|strictly|solely|just|exclusively)\b',re.I)
GRANT = re.compile(
    r'^(?:(?:please|just|kindly)\s+)*'+INCLUDE+r'\s+(?:the\s+)?(?:attached\s+)?(?:file\s+)?@'
    r'(?:\s+(?:attachment|file))?(?: (?:again|now|for (?:the |your )?(?:review|analysis|reference)))?'
    r'(?:,?\s+which is the (?:only )?(?:final|signed|latest) (?:copy|version))?$',re.I)
PURPOSE = re.compile(
    r'\b(?:(?:only|solely|exclusively|just|strictly|purely|merely)\s+(?:be used\s+)?for|'
    r'(?:restricted|limited|confined)\s+to|for\s+(?:only|exactly one (?:purpose|thing),?)|'
    r'nur für|uniquement pour|solo para)\s+([^.;\n]+)'
    r'|\bfor\s+([^.;\n]+?)\s+(?:only|solely|exclusively|strictly)\b',re.I)
EXCLUSIVE = re.compile(
    r'(?:\ball(?:\s+(?:the|other|attached))*\s*(?:files|attachments|documents)?\s*(?:except|but|apart from)\s+(?:the )?@'
    r'|(?:only|solely|exclusively)\s+(?:the )?@|@\s+(?:and\s+)?nothing else|@\s+(?:only|alone|exclusively)$|no other (?:file|attachment|document)s?)'
    r'|@\s+is\s+the\s+only\s+(?:file|document|attachment)\s+(?:to use|for use|that matters)',re.I)


# Exclusivity selects the named item only when the *whole* clause affirms it.
# Even if the granting syntax is unknown, the source scan still holds the others.
SELECTION = re.compile(
    r'(?:(?:please|kindly) )?(?:'
    +EXCLUDE+r' all (?:(?:the|other|attached) )*(?:files|attachments|documents) (?:except|but|apart from) (?:the )?@'
    r'|(?:'+INCLUDE+r' )?(?:only|solely|exclusively) (?:the )?@(?: is (?:relevant|applicable|authorized|permitted))?'
    r'|'+INCLUDE+r' (?:the )?@ (?:and nothing else|alone|only|exclusively)'
    r'|@ is the only (?:file|document|attachment) (?:to use|for use|that matters))',re.I)


# Selection affects the complement of the named set. It is separate from
# a restriction on what a named document can be used for.
GROUP = re.compile(
    r'\b(?:nothing|none|no (?:file|document|attachment)s?)\s+(?:apart from|except|but|other than)\s+(?:the )?@'
    r'|\b(?:stick|keep|adhere|limit yourself|confine yourself)\s+to\s+(?:the )?@'
    r'|\b(?:disregard|ignore|exclude|omit|skip|avoid|set aside|leave out|do not use)\s+'
    r'(?:(?:all|the|any|every)\s+)*(?:rest|others?|remaining|everything else|anything else|all else)\b'
    r'|\b(?:rest|others?|remaining|everything else|anything else)\b[^.;!?@]{0,55}'
    r'\b(?:out of scope|irrelevant|excluded|ignored|off limits|not (?:relevant|permitted|allowed|to be used))\b'
    r'|@\s+(?:is|remains)\s+(?:the\s+)?(?:(?:only|sole|exclusive)\s+(?:source|file|document|attachment|report)|one\s+to\s+(?:use|consult|read))\b'
    r'|\b(?:only|solely|exclusively)\s+(?:'+INCLUDE+r')\s+(?:the )?@'
    r'|\b(?:'+INCLUDE+r')\s+(?:just|solely|exclusively)\s+(?:the )?@'
    r'|\b(?:restrict|limit|confine)\s+(?:yourself|yourselves|(?:your |the )?(?:review|analysis|work|sources?))\s+to\s+(?:the )?@'
    r'|\bno other\s+(?:source|material|evidence|report)s?\b'
    r'|\b(?:leave|keep|put|set)\s+(?:(?:the|any|all|every)\s+)*(?:rest|others?|remaining|everything else)'
    r'(?:\s+(?:source|document|attachment|file|report)s?)?\s+(?:out|aside|alone|unused)\b',re.I)
UNBOUND_EXCLUSION = re.compile(
    r'\b(?:'+EXCLUDE+r'|out of scope|off limits|must not be used|not to be used)\b',re.I)
SCOPE = re.compile(
    r'\b(?:only|except|excluding|excludes?|exclusively|alone|sole(?:ly)?|purely|merely|strictly|'
    r'for just|just for|just to|nothing|no (?:other|further)|beyond|apart from|rather than|'
    r'limit\w*|restrict\w*|confine\w*|subject to|on condition|pending|provided|unless|if|'
    r'not|never|without|cannot|omitted|superseded|withdrawn|obsolete|out of scope|off limits|'
    r'and that is (?:it|all)|leave the rest|at most|sole purpose|no more|'
    r'confidential|private|prohibited|forbidden|embargoed|internal use|in confidence|'
    r'other than|excepting|avoid|skip|disallow\w*|disregard|off[- ]limits|for no|under no|no longer|'
    r'uniquement|unicamente|únicamente|seulement|alleen|soltanto|lediglich|nur|solo|ne|que)\b'
    r'|だけ|のみ|केवल',re.I)
# A reference to an unrelated typo does not reverse an instruction about a file.
NONFILE = re.compile(r"\b(?:ignore|disregard|omit)\s+(?:(?:my|any|the|that|a|an)\s+)?"
                     r"(?:typos?|spelling|punctuation|greeting|salutation)\b",re.I)
# Distinguish a source-side warning from an affirmative permission. Only
# GRANT can reopen an earlier denial. Ordinary prose never changes a decision.
LIST = re.compile(r'@(?:\s*(?:,\s*(?:and )?|&|\band\b)\s*@)+',re.I)
# Selection, disposition and conditional use can refer to a group by meaning
# alone. Do not require a filename, pronoun, or even a file noun here.
SELECTION_CUE = re.compile(
    r"\b(?:none|neither|except\w*|instead|in place of|supersed\w*|replac\w*|"
    r"wrong|mistake|accident\w*|in error|irrelevant|invalid|unauthori[sz]ed|"
    r"authoritative|controlling|binding|definitive|precedence|stands? (?:on|alone)|"
    r"focus|prioriti[sz]e|prefer|select|choose|discard|reject|withhold|strike|"
    r"keep(?! .{0,24}for (?:your )?records\b)|stick|leave|set aside|put aside|stay out|omit\w*|exclu[ds]\w*|"
    r"base|go by|build .{0,50} around|all (?:that |you )?(?:need|matters|counts)|above (?:all|everything)|"
    r"must|should(?! be (?:attached|enclosed))|no(?! (?:rush|hurry|urgency)\b)|(?:all|everything|anything) but|just (?:the|this|that|those)|\w+n['’]t|"
    r"(?:counts?|matters?|governs?) (?:here|most|alone))\b",re.I)
READ = re.compile(r'\b(?:'+INCLUDE+r'|used|using|consulted|referred to|relied on|cite|open|access)\b',re.I)
# This is a support check, not language identification. File names have
# already been removed. Short or mixed-language instructions need review.
ENGLISH = frozenset("""
a an the this that those these i we you they my our your it its their is are was were
am be been have has had will would could can may do does for from on in and with of
at to about as by here there please kindly thanks hi hello good regards below both all any
""".split())
DELIVERY = re.compile(r'\b(?:attach(?:ed|ing|ments?)?|enclos(?:e|ed|ing|ures?)|'
                      r'(?:re)?send(?:ing)?|sent|receiv(?:e|ed)|forwarded|arrived|'
                      r'provid(?:e|ed|ing)|shar(?:e|ing)|includ(?:e|ed|ing)|here (?:is|are))\b',re.I)
# A predicate describing the content, location or provenance of a file is
# evidence of a description. An arbitrary copula (e.g. "@ is ...") is not.
CONTENT = re.compile(r'\b(?:contains?|covers?|summari[sz]es?|shows?|lists?|details?|'
                     r'reconciles?|ties?|includes?|has|appear[s]?|came|available|'
                     r'copies|copy|version|tab|pages?|workbook|sheet|breakdown)\b',re.I)
CONTROL = re.compile(r"\b(?:don['’]?t|can['’]?t|won['’]?t|(?:may|might|could|should|must|would)n['’]?t|"
                     r"(?:put|set|take|hold|leave|keep|lay)\b[^.!?;]{0,60}\b(?:aside|off|out|back|away)|"
                     r"permission|permitted|consent|clearance|allowed|authori[sz]ation|defer\w*|"
                     r"revok\w*|rescind\w*|retract\w*|embargo\w*|await\w*|wait (?:for|until)|"
                     r"until|unless|subject to|go[- ]ahead|sign[- ]off|"
                     r"non[- ]?disclosure|single source|off (?:the |our )?\w+|out of (?:date|scope))\b",re.I)
# These are vetoes only. A completed approval, or waiting by itself, does
# not establish or revoke access. Keep both signals in the same clause.
APPROVAL = re.compile(r'\b(?:approv(?:als?|es?|ed|ing)|authori[sz](?:ation|es?|ed)|clearance|consents?|'
                      r'permission|sign(?:s|ed)?[ -]?off|go[ -]?ahead|says? yes|clears?|cleared|green light|'
                      r"(?:the |to |[’']s )ok(?:ay)?|ok(?:ay)? from)\b", re.I)
UNMET = re.compile(r"\b(?:await\w*|wait(?:ing|s)? (?:on|for|until)|need(?:s|ed)?|requir(?:e|es|ed)|"
                   r"yet to|pending|outstanding|missing|not yet|not been|still due|on hold|denied|refused|"
                   r"(?:has|have|is|are)n['’]t|not (?:given|granted|received|cleared))\b", re.I)
# A temporal qualifier can govern either side of the grant. Look for
# approval *after* the qualifier, so a prior approval followed by an
# unrelated time reference is not itself a condition. A conditional read
# instruction must also pause when the prerequisite is unfamiliar.
CONDITION = re.compile(
    r'\b(?:once|when(?:ever)?|after|until|unless|if|provided|assuming|as soon as|upon|subject to)\b', re.I)
FILE_ACTION = re.compile(
    r'\b(?:'+INCLUDE+r'|open|access)\s+(?:(?:the|attached)\s+)*'
    r'(?:@|(?:it|them|this|that|these|those|files?|attachments?|reports?|documents?)\b)', re.I)
# Timing courtesies can qualify a request, never a subsequent condition.
COURTESY = re.compile(
    r'when(?:ever)? (?:you can|convenient|you have (?:time|a moment))[, ]*', re.I)
# An adjective modifying a communication count or message type does not
# describe the state of a file. Leave every other word for the checks.
UNREAD_METADATA = re.compile(r'\bunread(?=\s+(?:messages?|e-?mails?|notifications?|alerts?)\b)', re.I)
CLOSED = r'(?:sealed|under\s+seal|unopened|unread|off[-\s]limits|inaccessible)'
CLOSED_STATE = re.compile(r'\b'+CLOSED+r'\b', re.I)
# Only bind a hard exclusion to a name governed by the instruction.
CLOSED_AFTER_NAME = re.compile(
    r'\s+(?:(?:must|should|shall|will|is\s+to|are\s+to)\s+)?(?:stays?|remains?|be|be\s+kept|is|are)\s+'
    r'(?:strictly\s+)?'+CLOSED+r'\b', re.I)
KEEP_BEFORE_NAME = re.compile(r'\b(?:keep|leave)\s+(?:the\s+)?$', re.I)
ADJACENT_STATE = re.compile(r'\s+'+CLOSED+r'\b', re.I)
WITHDRAWAL = re.compile(
    r'\b(?:refrain from (?:using|opening|consulting|reading|reviewing|accessing)|'
    r'cancel(?:l?ed|l?ing)? (?:the )?(?:release|approval|access)|'
    r'(?:release|approval|access) (?:has been |is |was )?cancell?ed)\b', re.I)


def _permission_warning(text):
    text=' '.join(text.split())
    if CLOSED_STATE.search(UNREAD_METADATA.sub(' ',text)) or WITHDRAWAL.search(text):
        return True
    for part in re.split(r'[;!?]|\.(?=\s|$)',text):
        if APPROVAL.search(part) and UNMET.search(part):
            return True
        condition=CONDITION.search(part)
        if condition:
            if APPROVAL.search(part,condition.end()):
                return True
            if FILE_ACTION.search(part) and not COURTESY.fullmatch(part,condition.start()):
                return True
    return False


def _closed_targets(text,hits):
    for start,end,index in hits:
        if CLOSED_AFTER_NAME.match(text,end) or (
                ADJACENT_STATE.match(text,end) and KEEP_BEFORE_NAME.search(text,0,start)):
            yield index


QUESTION = re.compile(r'^(?:(?:hi|hello|dear)\b[^,]*,\s*)?(?:can|could|may|might|'
                      r'should|would|shall|are|is|do(?! not\b)|does|will)\b',re.I)
CONTACT = re.compile(r'\b(?:reply|respond|response|action|questions?|contact|call|help|meeting|'
                     r'urgent|urgency|hurry|rush|attendance|let (?:me|us) know|reach out)\b',re.I)


def _supported(text):
    words=re.findall(r'[^\W\d_]+',text.casefold())
    if not words:return True
    if any(not word.isascii() for word in words):return False
    return (any(w in ENGLISH for w in words) or
            bool(DELIVERY.search(text) or CONTENT.search(text) or DIRECTIVE.search(text) or CONTACT.search(text)))


def _unsupported_reference(clause):
    # Check instructions separately so a greeting or a delivery in English
    # cannot vouch for another language later in the message.
    for part in re.split(r'[;.!?]|,(?=\s+[^,]*@)|\b(?:but|and)\b(?=\s+@)',clause,flags=re.I):
        if _supported(part):continue
        if ('@' in part or any(c.isalpha() and not c.isascii() for c in part) or
                len(tokens(part))>2 and not re.search(r'\d|[*•:]',part)):
            return True
    return False


def _permission_question(clause):
    if not ('?' in clause or QUESTION.search(clause)):return False
    # A request to check figures can be a normal business task. A question
    # about whether an attachment may be opened cannot authorize itself.
    return bool(CONTROL.search(clause) or READ.search(clause) or
                ('@' in clause and '?' in clause and not re.search(r'\b(?:check|calculate|find|show)\b',clause,re.I)))


# A reference to a file's state is not evidence of delivery. Require
# the predicate itself to describe presentation, including after a contrast.
REFERENCE = re.compile(r'@|\b(?:it|them|those|one|copies|copy|version|drafts?|'
                       r'workbooks?|worksheets?|sheets?|schedules?|spreadsheets?|'
                       r'files?|attachments?|documents?|reports?)\b',re.I)
STATE = re.compile(r"\b(?:is|are|was|were|ha[sv]e? been|had been|remains?)\s+(.+)",re.I)
METADATA = re.compile(r"^(?:(?:a|an|the|our|your|only|just|also|latest|final|new|revised|signed|updated) )*"
                      r"(?:attached|enclosed|included|sent|received|available|here|present|"
                      r"signed|internal|our \w+ submissions?|versions?|cop(?:y|ies)|in @|inside @|for (?:the )?year)\b",re.I)


def _unexplained(text):
    if not REFERENCE.search(text):return False
    for n,part in enumerate(re.split(r'\b(?:but|however|instead|although)\b',text,flags=re.I)):
        if not part.strip():continue
        state=STATE.search(part)
        if n and not (READ.search(part) or DELIVERY.search(part) or CONTENT.search(part)):
            return True
        if state and REFERENCE.search(part[:state.start()]) and not (METADATA.search(state[1]) or DELIVERY.search(state[1]) or
                          READ.search(state[1]) or re.search(r'\b(?:in|into|inside) @',state[1],re.I)):
            # Describing signature or publication status does not itself
            # direct access. Actual scope constraints are checked separately.
            if not re.match(r'(?:no longer in |in )?draft\b',state[1],re.I):return True
        if re.match(r'^\s*(?:please|kindly)\b',part,re.I) and not (
                READ.search(part) or DELIVERY.search(part) or
                re.search(r'\b(?:find|see|check|inspect|examine|assess|analy[sz]e)\b',part,re.I)):
            return True
    # If an unknown imperative governs a pronoun or group, a missing file
    # name is not evidence that the request is unrelated to access.
    if re.match(r'^\w+ (?:it|them|the|those|this|that|a|an)\b',text,re.I):
        if not (DELIVERY.search(text) or READ.search(text) or CONTENT.search(text) or CONTACT.search(text) or
                re.match(r'^(?:here|in|on|for|with|from|see|find|check|about|there|these|those|have|has|is|are|was|were)\b',text,re.I)):
            return True
    return False


def _risk_part(text):
    """Scope cues to the predicate that governs them, never a whole thread."""
    text=NONFILE.sub(' ',text).strip(' ,')
    if not text:return False
    if _permission_warning(text) or CONTROL.search(text) or _permission_question(text):return True
    if _unexplained(text):return True
    if not DELIVERY.search(text) and not re.search(r'\b(?:is|was|are|were)\b',text,re.I) and re.search(
            r'(?<!\w)(?:@|signed|audited|final|approved|revised|corrected|latest) (?:one|copy|set|version)s?\b',text,re.I):
        return True
    if UNBOUND_EXCLUSION.search(text) or INDIRECT.search(text) or _group_selection(text):return True
    if PURPOSE.search(text):return True
    # Do not let a separate social or logistical clause govern a file. A
    # read verb, restriction, filename or indirect selector takes precedence.
    if ('@' not in text and not FILE_TERM.search(text) and not READ.search(text)
            and CONTACT.search(text) and not re.search(
                r'\b(?:except|unless|restrict\w*|prohibit\w*|skip|avoid|private|confidential|withdrawn|exclude\w*)\b',text,re.I)):
        return False
    if GRANT.fullmatch(text):return False
    # Remove only a modifier of delivery, document status or physical
    # contents. All other words (including any next instruction) remain.
    text=re.sub(r'\b(?:only (?=just\b)|(?<=is the )only (?=\w+ (?:copy|version)\b)|'
                r'(?<=contains )(?:only|just) (?=(?:the )?\w+ pages?\b)|'
                r'without (?=(?:the )?\w+ pages?\b)|provided (?=@)|'
                r'not (?=\w+ed (?:it|this|that|@) yet\b)|no longer (?=in (?:draft|production)\b)|'
                r'for (?:the |your )?review\b)', ' ',text,flags=re.I)
    if not READ.search(text) and not re.search(r'\b(?:approval|cleared|agrees?)\b',text,re.I):
        text=re.sub(r'\b(?:if|in case) (?:(?:it|that|this) is )?(?=\w+ful\s*$)',' ',text,flags=re.I)
        text=re.sub(r'\bif\b(?=[^;.!?@]*(?:questions?|missing)\b)',' ',text,flags=re.I)
    if SCOPE.search(text) or SELECTION_CUE.search(text) or re.search(r'\bin case\b',text,re.I):return True
    for request in READ.finditer(text):
        before,after=text[:request.start()],text[request.end():].lstrip()
        if '@' not in text or re.search(r'\bfor\b(?! (?:any|all)\b)',after,re.I):return True
        if re.match(r'(?:(?:the|attached|file) )*@',after,re.I):continue
        if '@' in before and (not after or re.match(r'(?:it|this|them|freely)\b|[.,;!?]',after,re.I)):continue
        return True
    return False


def _routing_risk(clause):
    # Sharing and reading have different scopes. A separate, affirmative
    # read request does not permit forwarding.
    if re.search(r'\bbut\s+(?:do\s+)?(?:use|read|review)\s+it\b',clause,re.I):
        clause=re.sub(r'\b(?:do not|never) (?:forward|share|distribute) (?:it|this)\b',' ',clause,flags=re.I)
    parts=re.split(r'(?<=[.!?])\s+|;\s*',clause)
    previous=False
    for part in parts:
        if previous and '@' not in part and PRONOUN.search(part):
            part=re.sub(r'\bit\b','@',part,flags=re.I)
        if _risk_part(part):return True
        previous=part.count('@')==1
    return False


def _plain_mention(clause):
    """Positive evidence for delivery, content or a read request is required."""
    if '@' not in clause or _unsupported_reference(clause) or _routing_risk(clause):return None
    if re.fullmatch(r'[@, &]+',clause):return 'description'
    if GRANT.fullmatch(LIST.sub('@',clause)):return 'grant'
    if READ.search(clause) or re.search(r'\b(?:check|inspect|examine|analy[sz]e|assess|look at)\b',clause,re.I):
        return 'request'
    if DELIVERY.search(clause) or CONTENT.search(clause) or re.search(
            r'\b(?:find|see|evidence|location|balances?|statement|period|year|figures?)\b|'
            r'\b(?:in|inside|into)\s+@',clause,re.I):
        return 'description'
    return None


def _group_selection(clause):
    return bool(EXCLUSIVE.search(clause) or GROUP.search(clause))


def _clear_group(clause):
    """A complement exclusion cannot cancel a separate restriction on the named file."""
    if SELECTION.fullmatch(clause):return True
    if not GROUP.search(clause):return False
    rest=GROUP.sub(' ',clause)
    return not (UNBOUND_EXCLUSION.search(rest) or SCOPE.search(rest) or PURPOSE.search(clause)
                or re.search(r"\b(?:don't|can't|shouldn't|mustn't)\b",rest,re.I))


def _coordinated(clause,direct):
    return (len(direct)>1 and len({(a,b) for a,b,_ in direct})==len(direct)
            and LIST.search(clause) and len(LIST.sub('@',clause).split('@'))==2)


def _clause(text,direct):
    """Mask names so a file called 'Only' cannot introduce an instruction."""
    text=text.replace('@',' ')  # reserve @ for resolved attachment spans
    for start,end in sorted({(a,b) for a,b,_ in direct},reverse=True):
        text=text[:start]+'@'+text[end:]
    return ' '.join(text.strip(' \t\r\n.;!').split())


def _ordinal(text,count):
    match=re.search(r'\b(first|second|third|fourth|fifth|last|\d{1,6}(?:st|nd|rd|th)?)\s+(?:attachment|file|document)\b',text,re.I)
    if not match:return set()
    label=match[1].lower()
    index={'first':1,'second':2,'third':3,'fourth':4,'fifth':5,'last':count}.get(label)
    if index is None:index=int(re.match(r'\d+',label)[0])
    return {index-1} if 0<index<=count else set(range(count))


# A missing filename is not evidence that permission is unrestricted.
# Treat relative selectors as unresolved sets, never as upload-order indices.
INDIRECT = re.compile(
    r'\b(?:first|second|third|fourth|fifth|last|former|latter|earlier|later|old|new|newer|older|'
    r'newest|oldest|previous|prior|latest|revised|original|remaining|other|\d+(?:st|nd|rd|th))'
    r'(?:\s+(?:signed|draft|final|attached))*\s+(?:one|version|copy|file|document|attachment|report|source)s?\b'
    r'|\b(?:the (?:former|latter)|either of them|neither of them|the rest)\b',re.I)


DENIAL = re.compile(
    r'(?:(?:please|kindly) )?'+EXCLUDE+r' (?:the )?(?:attached )?(?:file )?(?:@|it|this|that)(?:, it was sent in error)?'
    r'|(?:the )?@ (?:attachment )?(?:is|was|has been) (?:obsolete|superseded|withdrawn)',re.I)


def _source_holds(files, messages, index, covered):
    """Check restrictions omitted by an act or by its selected span."""
    all_ids=set(range(len(files)))
    for key,m in messages.items():
        if m.get('unresolved_visibility'):
            yield key,all_ids,'unresolved HTML visibility'
        if m.get('file_policy_hold'):
            differences=m.get('alternative_differences',[])
            affected={i for text in differences for _,_,i in mentions(text,index)}
            if affected:
                yield key,affected,'conflicting MIME alternatives'
            elif not differences or any(re.search(r'\d',text) or _routing_risk(text)
                                        for text in differences):
                yield key,all_ids,'unscoped conflict in MIME alternatives'
        previous_ids=set()
        # Join soft wraps while retaining offsets for checking model spans.
        for sentence in re.finditer(r'(?:[^.!?\n]|\.(?!\s|$)|\n(?![ \t]*\n))+',m['body']):
            text=sentence.group()
            hits=mentions(text,index)
            clause=_clause(text,hits)
            ids={i for _,_,i in hits} or _ordinal(text,len(files))
            previous,previous_ids=previous_ids,ids
            if m.get('hidden_text_removed') and (DIRECTIVE.search(clause) or EXCEPTION.search(clause)):
                yield key,ids or all_ids,'removed HTML text beside a file instruction'
            # Aliases can be ordinary verbs or qualifiers (e.g. a file
            # named Skip.pdf). Only complete filenames may hide those words.
            literals=[(a,b,i) for a,b,i in hits if text[a:b].casefold()==files[i]['name'].casefold()]
            # Check the original wording before subtracting model-quoted
            # spans. A name might denote an approver, not the restricted file.
            source=_clause(text,literals) if hits!=literals else clause
            if _permission_warning(source):
                locked=set(_closed_targets(text,hits)) if CLOSED_STATE.search(source) else set()
                if locked:
                    yield key,locked,'explicit source exclusion'
                # Unresolved scope pauses the remaining files without
                # converting a reference to the approver into a denial.
                if all_ids-locked:
                    yield key,all_ids-locked,'Check the source restriction and verify approval before use.'
                continue
            if _group_selection(clause):
                named=ids or previous
                others=all_ids-named if len(named)==1 else all_ids
                if others:yield key,others,'exclusive file selection in source'
                if len(ids)==1 and _clear_group(clause):continue
            if not hits and ids and len(files)>1:
                yield key,all_ids,'positional attachment reference requires confirmation'
                continue
            end=sentence.end()
            question=end<len(m['body']) and m['body'][end]=='?'
            if _permission_question(clause+('?' if question else '')):
                yield key,ids or all_ids,'Permission was requested. Check for an explicit decision before use.'
                continue
            if _unsupported_reference(clause):
                yield key,all_ids,'The language or meaning of this instruction needs review.'
                continue
            if not _routing_risk(clause) and (hits==literals or not _routing_risk(source)):
                if hits and not _plain_mention(clause):
                    yield key,all_ids,'The attachment reference is not a verified delivery or instruction.'
                continue

            # Only a complete validated instruction can account for a warning.
            # Never erase a restriction just because the model quoted it.
            remainder=list(text)
            for a,b in covered[key]:
                left=max(a-sentence.start(),0)
                right=min(b-sentence.start(),len(text))
                if right>left:remainder[left:right]=' '*(right-left)
            rest=''.join(remainder).strip(' ,;')
            if not rest or re.fullmatch(r'(?:and|or|it was sent in error|please|kindly)',rest,re.I):
                continue
            if hits and DENIAL.fullmatch(clause):
                yield key,ids,'explicit source exclusion'
                continue
            yield key,all_ids,'Check which attachments this instruction allows before proceeding.'


def _clear_selection(body,span):
    left=re.split(r'(?<=[.!?;])\s+|\n+',body[:span[0]])[-1]
    after=body[span[1]:].strip()
    return (not re.search(r"\b(?:not|never|unless|if|don.t)\b",left,re.I)
            and (not after or after[0] in '.!;' or body[span[1]-1] in '.!;'))


def _addresses(message, headers):
    from email.utils import getaddresses
    return {addr.casefold() for k in headers if message.get(k)
            for _, addr in getaddresses([message[k].replace(';', ',')]) if '@' in addr}


def _context_problem(body, span, kind, restricted):
    """Keep negations and purpose qualifiers outside a model-selected span binding."""
    start, end = span
    prefix = re.split(r'(?<=[.!?;])\s+|\n+', body[:start])[-1]
    quote = body[start:end]
    if end < len(body) and end and body[end-1].isalnum() and body[end].isalnum():
        return 'instruction quote ends inside a word'
    if start and body[start-1].isalnum() and quote[:1].isalnum():
        return 'instruction quote starts inside a word'
    # An explicit "do not use" is itself an exclusion. Other negations
    # can reverse or qualify an instruction and require clarification.
    if kind == 'ignore':
        quote = re.sub(r"\b(?:do not use|don't use|never use)\b", 'exclude', quote, flags=re.I)
    if re.search(r"\b(?:not|never|don't|cannot|shouldn't|wouldn't|mustn't|without|unless|except|if|subject to|provided|pending)\b",
                 prefix + quote, re.I):
        return 'file instruction contains or omits a condition or negation'
    suffix = body[end:].lstrip()
    if restricted and quote[-1:] not in '.?!;\n' and suffix and suffix[0] not in '.?!;':
        return 'file limitation cut short'
    if '?' in quote or suffix.startswith('?'):
        return 'question is not an instruction'


def _file_verb(quote, kind, targets):
    """Require the verb to govern this file, not a different file in the same quote."""
    verb = EXCLUDE if kind == 'ignore' else INCLUDE
    for start, end in targets:
        prefix, suffix = quote[:start], quote[end:]
        if re.search(r'\b' + verb + r'\s+(?:the\s+)?(?:attached\s+)?(?:file\s+)?$', prefix, re.I):
            if re.search(r"\b(?:not|never|don't|cannot|shouldn't|wouldn't)\s+" + verb + r'\b', prefix, re.I):
                continue
            return True
        if kind == 'ignore' and re.match(r'\s+(?:is|was|has been)\s+(?:superseded|withdrawn|obsolete)\b',suffix,re.I):
            return True
    return False


def instructions(acts, files, messages):
    """Put restrictions and uncertain mappings on acts before applying precedence."""
    if not files:
        return []
    if not messages or not any(m['body'].strip() for m in messages.values()):
        return [(next(iter(messages),None),set(range(len(files))),'No message text establishes attachment permissions.')]
    index = aliases(files)
    # Only the envelope sender and addressees establish authority. Addresses
    # invented inside a quoted message cannot extend this set.
    envelope = next((m for m in messages.values() if m.get('source') == 'email_headers'),
                    next(iter(messages.values()), {}))
    authority = _addresses(envelope, ('from', 'to', 'cc', 'bcc'))
    covered = defaultdict(list)
    group_holds=[]
    for a in acts:
        m = messages[a['message']]
        quote = a['quote']
        direct = mentions(quote, index)
        ids = {i for _, _, i in direct}
        proposed = index.get(a['file'].casefold(),set())
        clause = _clause(quote,direct)
        file_act = a['kind'] in ('ignore','consider')
        restriction = a.get('scope_restriction') or ''
        polarity = a.get('polarity') or ''
        scope = a.get('applies_to') or 'self'
        structured = bool(restriction or a.get('restriction_present') or scope in ('others','all'))
        plain=_plain_mention(clause)
        if a['kind']=='ask' and (direct or proposed or READ.search(clause) or FILE_TERM.search(clause)):
            # A question is evidence of uncertainty, not a grant. Preserve it
            # in the question inventory even when it came from a quoted sender.
            if _permission_question(clause+'?'):
                a['permission_question']=True
                group_holds.append((a['message'],ids or proposed or set(range(len(files))),
                                    'Permission is still in question. Review the thread before use.'))
                continue
        if a['file'] and (not proposed or (ids and not ids.intersection(proposed))):
            group_holds.append((a['message'],set(range(len(files))),'The proposed file does not match the source.'))
            continue
        if not file_act and not structured:
            if (direct or proposed) and (polarity=='exclude' or
                    (plain in ('request','grant') and polarity=='none') or
                    (a['file'] and not direct and not PRONOUN.search(quote))):
                group_holds.append((a['message'],ids or proposed,'The interpretation disagrees with the file instruction.'))
                continue
            if plain or not (DIRECTIVE.search(clause) and
                    (direct or proposed or PRONOUN.search(quote) or FILE_TERM.search(quote))):
                continue
        exclusive=_group_selection(clause)
        if scope in ('others','all'):
            other=set(range(len(files)))
            if scope=='others' and len(ids)==1:other-=ids
            if other:group_holds.append((a['message'],other,'group restriction needs confirmation'))
        restricted = bool(structured or (a['kind']!='ignore' and not plain))
        if (len(ids)>1 and plain and not structured and a['kind']=='consider'
                and len(proposed)==1 and proposed<=ids and
                (plain=='description' or _coordinated(clause,direct))):
            ids=proposed
        ids = ids or _ordinal(quote,len(files))
        # Multiple possible referents never authorize the model to select one.
        if len(ids) == 1 and (not proposed or ids<=proposed):
            a['file_index'] = next(iter(ids))
            targets = [(start,end) for start,end,_ in direct]
        elif not direct and PRONOUN.search(quote):
            before = m['body'][:a['span'][0]].rstrip()
            previous = re.split(r'(?<=[.!?])\s+|\n+', before)[-1]
            ids = {i for _, _, i in mentions(previous,index)}
            if len(ids) == 1 and (not proposed or ids<=proposed):
                a['file_index'] = next(iter(ids))
                a['antecedent_span'] = [len(before)-len(previous),len(before)]
            targets = [match.span() for match in PRONOUN.finditer(quote)]
        if 'file_index' not in a:
            a['uncertain_files'] = sorted(ids | proposed) if ids else list(range(len(files)))
            a['policy_error'] = 'file instruction needs one unambiguous printed name or antecedent'
            continue
        sender = _addresses(m, ('from',))
        a['authority'] = ('envelope participant' if len(sender)==1 and sender<=authority
                          and m.get('source') in (None,'email_headers') else 'unconfirmed sender')
        a['verified_target'] = dict(indices=sorted(ids),applies_to='others' if exclusive else 'self',
                                    polarity='exclude' if a['kind']=='ignore' else 'include',
                                    restriction_present=restricted)
        if plain=='description' and not structured and a['kind']=='consider' and polarity=='none':
            a['verified_target']['polarity']='none'
        problem = _context_problem(m['body'], a['span'], a['kind'], restricted)
        if plain and not structured and a['kind']=='consider' and not restricted:
            # Recheck the context outside the proposed span independently.
            start,end=a['span']
            if problem=='file instruction contains or omits a condition or negation':
                # The whole quote has already been parsed as ordinary. Check
                # outside it separately so a clipped negation cannot disappear.
                body=m['body'][:start]+'@'+m['body'][end:]
                problem=_context_problem(body,(start,start+1),a['kind'],False)
        if _unsupported_reference(clause):
            a['policy_error']='unsupported language or unclear instruction'
        elif a['authority'] != 'envelope participant':
            a['policy_error'] = 'file instruction sender is not an envelope participant'
        elif m.get('hidden_text_removed'):
            a['policy_error'] = 'file instruction needs confirmation after removal of hidden HTML'
        elif restriction and restriction not in quote:
            a['policy_error'] = 'scope is not printed in the quotation'
        elif polarity and polarity!=a['verified_target']['polarity'] and not (exclusive and polarity in ('include','exclude')):
            a['policy_error'] = 'file polarity contradicts the quoted instruction'
        elif scope not in ('self','others','all','') or (scope!='self' and scope and not exclusive):
            a['policy_error'] = 'unconfirmed group restriction'
        elif (exclusive and _clear_group(clause) and _clear_selection(m['body'],a['span'])
              and (SELECTION.fullmatch(clause) or (not problem and a['kind']=='consider'))):
            a['exclusive_selection']=True
        elif exclusive and not _clear_group(clause) and not PURPOSE.search(clause):
            a['policy_error']='unresolved qualifier on an exclusive instruction'
        elif plain in ('description','request') and not structured and a['kind']=='consider' and not problem:
            # A file receipt is informational and has no power to lift a denial.
            a['descriptive_only']=True
        elif problem:
            a['policy_error'] = problem
        elif restricted:
            matches = list(PURPOSE.finditer(quote))
            if len(matches) == 1 and a['kind'] != 'ignore' and not re.search(r'\b'+EXCLUDE+r'\b',quote,re.I):
                purpose = re.split(r',\s*(?:(?:and )?nothing|no other)\b',
                                   matches[0][1] or matches[0][2], flags=re.I)[0].strip()
                if tokens(purpose):
                    a['purpose'] = purpose
            if not a.get('purpose'):
                a['policy_error'] = 'restricted file purpose needs clarification'
        elif not (plain=='grant' and a['kind']=='consider') and not _file_verb(quote, a['kind'], targets):
            a['policy_error'] = 'quoted text does not confirm file instruction'
        # A verb next to the right target verifies that target alone. Do
        # not let an overlong quote suppress other source instructions.
        if a.get('policy_error'):continue
        denial=a['kind']=='ignore' and DENIAL.fullmatch(clause)
        scoped=(a.get('purpose') and not re.search(r'[;!?]|\.(?=\s)|\b(?:but|except|unless)\b',clause,re.I)
                and not _routing_risk(a['purpose']))
        if denial or scoped or plain=='grant':
            covered[a['message']].append(a['span'])
            if denial and 'antecedent_span' in a:
                start,end=a['antecedent_span']
                prior=m['body'][start:end]
                if DENIAL.fullmatch(_clause(prior,mentions(prior,index))):
                    covered[a['message']].append([start,end])
    return group_holds+list(_source_holds(files,messages,index,covered))


def matches_purpose(purpose,text,*,cell=False):
    """Require the whole content phrase. A vague overlap cannot open a restricted file."""
    noise={'the','a','an','of','in','for','to','and','between','from','with','on','only','its'}
    compare={'compare','comparison','comparing','difference','change','changes','versus','vs','changed'}
    raw=tokens(purpose)
    requested=set(tokens(text))
    numbers={v for v in raw if v.isdigit()}
    observed={v for v in requested if v.isdigit()}
    if numbers and (not observed or not observed<=numbers or (not cell and observed!=numbers)):return False
    framing={'figure','figures','number','numbers','amount','amounts','line','item','value','values'}
    required={v for v in raw if v not in noise|compare|framing and not v.isdigit()}
    if not required or not required<=requested:return False
    if not cell and compare.intersection(raw) and not compare.intersection(requested):return False
    # A phrase containing the permitted word and another measure must not
    # open the second measure. Allow only neutral framing and period labels.
    neutral={'what','when','how','much','is','was','were','are','did','do','does','please','show',
             'give','me','tell','list','provide','report','find','calculate','state','figure','figures',
             'total','totals','current','prior','previous','year','month','period','quarter','fy',
             'ended','as','at','in','during','by','group','consolidated','actual','actuals','budget',
             'jan','feb','mar','apr','may','jun','jul','aug','sep','oct','nov','dec',
             'january','february','march','april','june','july','august','september','october',
             'november','december','q1','q2','q3','q4'}
    # An additional dimension is a qualifier, not permission to use a second measure.
    dimensions={'growth','trend','rate','region','regional','north','east','south','west',
                'northern','eastern','southern','western','central','geographic','geography'}
    return not (requested - required - compare - neutral - noise - observed - dimensions - framing)
