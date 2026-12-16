"""Generic email parsing: full MIME inventory, readable body, thread splitting and dates.

Nothing here depends on a particular sender, company, date format or timezone.
Every MIME part is listed with what happened to it; nothing is skipped silently.
Pure functions only (no run folder, no database), so every rule is unit-testable.
"""
import email
import hashlib
import re
from datetime import datetime, timedelta, timezone
from email import policy
from email.utils import getaddresses, parsedate_to_datetime
from html.parser import HTMLParser

# ---------------------------------------------------------------- dates
# Common abbreviations only. Ambiguous ones are flagged, never silently trusted.
TZ_ABBR = {
    'UTC': 0, 'GMT': 0, 'Z': 0, 'UT': 0, 'BST': 60, 'IST': 330, 'CET': 60, 'CEST': 120, 'EET': 120, 'EEST': 180,
    'WET': 0, 'WEST': 60, 'EST': -300, 'EDT': -240, 'CST': -360, 'CDT': -300, 'MST': -420, 'MDT': -360,
    'PST': -480, 'PDT': -420, 'AKST': -540, 'HST': -600, 'JST': 540, 'KST': 540, 'SGT': 480, 'HKT': 480,
    'AEST': 600, 'AEDT': 660, 'ACST': 570, 'AWST': 480, 'NZST': 720, 'NZDT': 780, 'GST': 240, 'PKT': 300, 'MSK': 180,
}
# Abbreviations used for several zones: the instant is never chosen for the sender. Candidates are listed.
AMBIGUOUS_TZ = {'IST': [330, 60, 120], 'CST': [-360, 480, -300], 'GST': [240, -120], 'BST': [60, 360]}
MAX_OFFSET = 14 * 60
MONTHS = {m: i for i, names in enumerate((
    ('jan', 'january', 'janvier', 'januar', 'enero'), ('feb', 'february', 'février', 'fevrier', 'februar', 'febrero'),
    ('mar', 'march', 'mars', 'märz', 'marz', 'marzo'), ('apr', 'april', 'avril', 'abril'), ('may', 'mai', 'mayo'),
    ('jun', 'june', 'juin', 'juni', 'junio'), ('jul', 'july', 'juillet', 'juli', 'julio'),
    ('aug', 'august', 'août', 'aout', 'agosto'), ('sep', 'sept', 'september', 'septembre', 'septiembre'),
    ('oct', 'october', 'octobre', 'oktober', 'octubre'), ('nov', 'november', 'novembre', 'noviembre'),
    ('dec', 'december', 'décembre', 'decembre', 'dezember', 'diciembre')), 1) for m in names}
DAYS = r'(?:mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)[a-z]*\.?'


def parse_date(raw):
    """Return dict(utc, local, tz, tz_source, raw, status). Never raises.

    status: exact | timezone_unknown | timezone_ambiguous | unparsed. Only `exact`
    and `timezone_ambiguous` have a UTC instant; a missing zone is never guessed.
    """
    out = {'raw': raw, 'utc': None, 'local': None, 'tz': None, 'status': 'unparsed'}
    if not raw or not str(raw).strip():
        return out
    s = ' '.join(str(raw).split())
    try:  # RFC 2822, the normal header form
        dt = parsedate_to_datetime(s)
        off = re.search(r'([+-])(\d{2})(\d{2})\s*(\(.*\))?$', s)
        if dt is not None and dt.tzinfo is not None and off:
            # the same offset limit as the fallback parser: at most ±14:00, minutes below 60
            if int(off.group(2)) * 60 + int(off.group(3)) > MAX_OFFSET or int(off.group(3)) >= 60:
                out['reason'] = f'impossible UTC offset {off.group(1)}{off.group(2)}{off.group(3)}'
                return out
            return _finish(out, dt.replace(tzinfo=None), dt.utcoffset(), 'numeric')
    except (TypeError, ValueError, IndexError):
        pass
    t = re.sub(rf'(?i)^\s*{DAYS},?\s*', '', s)
    t = re.sub(r'(?i)\b(at|um|à|a las|alle)\b', ' ', t).replace(',', ' ')
    t = re.sub(r'(?i)(\d)(st|nd|rd|th)\b', r'\1', t)
    zone = None
    m = re.search(r'(?:UTC|GMT)?\s*([+-])(\d{1,2}):?(\d{2})\b\s*$', t)
    if m and not re.search(r'\d{4}\s*$', t[:m.start()] + 'x'):
        minutes = (1 if m.group(1) == '+' else -1) * (int(m.group(2)) * 60 + int(m.group(3)))
        if abs(minutes) > MAX_OFFSET or int(m.group(3)) >= 60:
            out['status'] = 'unparsed'; out['reason'] = f'impossible UTC offset {m.group(0).strip()}'
            return out
        zone = ('numeric', minutes)
        t = t[:m.start()]
    else:
        m = re.search(r'\(?\b([A-Z]{1,5})\)?\s*$', t)
        if m and m.group(1).upper() in TZ_ABBR:
            zone = (m.group(1).upper(), TZ_ABBR[m.group(1).upper()]); t = t[:m.start()]
    t = ' '.join(t.split())
    # a clock is h:mm or h.mm that is not part of a dotted date such as 09.02.2026
    clock = re.search(r'(?<![\d.])(\d{1,2})[:.](\d{2})(?![.\d])(?::(\d{2}))?\s*([ap]\.?m\.?)?', t, re.I)
    rest = (t[:clock.start()] + ' ' + t[clock.end():]) if clock else t
    words = re.findall(r'[A-Za-zÀ-ÿ]+|\d+', rest)
    month = next((MONTHS[w.lower()] for w in words if w.lower() in MONTHS), None)
    nums = [int(w) for w in words if w.isdigit()]
    year = next((n for n in nums if 1900 <= n <= 2200), None)
    day = None
    if month and year:
        day = next((n for n in nums if 1 <= n <= 31 and n != year), None)
    elif year:  # numeric dates: day-first unless impossible (ambiguous dd/mm is flagged)
        d = re.search(r'(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})', rest) or None
        iso = re.search(r'(\d{4})-(\d{1,2})-(\d{1,2})', rest)
        if iso: year, month, day = int(iso.group(1)), int(iso.group(2)), int(iso.group(3))
        elif d:
            a, b = int(d.group(1)), int(d.group(2))
            day, month = (a, b) if a > 12 or b <= 12 else (b, a)
            if a <= 12 and b <= 12 and a != b:
                out['day_month_ambiguous'] = True
                out['readings'] = [f'{year:04d}-{b:02d}-{a:02d} (day first)', f'{year:04d}-{a:02d}-{b:02d} (month first)']
    if not (year and month and day):
        return out
    hour = minute = second = 0
    if clock:
        hour, minute, second = int(clock.group(1)), int(clock.group(2)), int(clock.group(3) or 0)
        ap = (clock.group(4) or '').lower().replace('.', '')
        if ap == 'pm' and hour < 12: hour += 12
        if ap == 'am' and hour == 12: hour = 0
    try:
        local = datetime(year, month, day, hour, minute, second)
    except ValueError:
        return out
    if out.get('day_month_ambiguous'):
        out.update(status='date_ambiguous', local=None, utc=None, tz=None,
                   reason='numeric date could be day/month or month/day; not converted')
        return out
    if zone is None:
        return _finish(out, local, None, None)
    if zone[0] in AMBIGUOUS_TZ:
        out.update(local=local.isoformat(), utc=None, tz=None, tz_source=zone[0], status='timezone_ambiguous',
                   reason=f'{zone[0]} names several time zones; not converted',
                   candidates_utc=[(local - timedelta(minutes=o)).replace(tzinfo=timezone.utc).isoformat() for o in AMBIGUOUS_TZ[zone[0]]])
        return out
    return _finish(out, local, timedelta(minutes=zone[1]), zone[0])


def _finish(out, local, offset, source):
    out['local'] = local.isoformat()
    if offset is None:
        out['status'] = 'timezone_unknown'
        return out
    aware = local.replace(tzinfo=timezone(offset))
    out['utc'] = aware.astimezone(timezone.utc).isoformat()
    out['tz'] = aware.strftime('%z')
    out['tz_source'] = source
    out['status'] = 'exact'
    return out


# ---------------------------------------------------------------- body text
def _css_color(value):
    import colorsys
    value = value.strip().casefold()
    # CSS Color 4 also permits space-separated components with a slash before alpha.
    functional=re.fullmatch(r'((?:rgb|hsl)a?)\(([^,()]+)\)',value)
    if functional:
        value=functional[1]+'('+re.sub(r'\s*/\s*|\s+',',',functional[2].strip())+')'
    value = re.sub(r'\s+', '', value)
    if re.fullmatch(r'#[a-f0-9]{3,4}', value):
        return '#' + ''.join(c*2 for c in value[1:])
    numeric = re.fullmatch(r'(rgb|hsl)a?\(([\d.%-]+),([\d.%-]+),([\d.%-]+)(?:,([\d.%]+))?\)',value)
    if numeric:
        try:
            def number(token, unit):
                return float(token[:-1])/100 if token.endswith('%') else float(token)/unit
            if numeric[5] and number(numeric[5],1) < .1:return 'transparent'
            if numeric[1]=='rgb':
                rgb = [number(numeric[i],255) for i in (2,3,4)]
            else:
                rgb = colorsys.hls_to_rgb(number(numeric[2],360),number(numeric[4],100),number(numeric[3],100))
            return '#' + ''.join(f'{round(max(0,min(1,x))*255):02x}' for x in rgb)
        except (ValueError,OverflowError):
            return 'unresolved'
    if value.isalpha() and value not in ('transparent','inherit','initial','none','currentcolor'):
        try:
            from PIL.ImageColor import getrgb
            return '#'+bytes(getrgb(value)).hex()
        except (ImportError,ValueError):
            pass
    return {'white':'#ffffff','black':'#000000'}.get(value,value)


def _invisible_style(style):
    def tiny(field, threshold, *, percent=None):
        match=re.fullmatch(r'([-+]?(?:\d+\.?\d*|\.\d+))([a-z%]*)',style.get(field,''))
        if not match:return False
        limit = percent if percent is not None and match[2]=='%' else threshold
        if field=='font-size' and match[2] in ('em','rem'):limit=.16
        if field in ('height','width','max-height','max-width') and match[2] not in ('','px','pt'):limit=0
        return float(match[1])<=limit
    if tiny('font-size',2.5,percent=16) or tiny('opacity',.099,percent=9.9):return True
    if any(tiny(k,-500) for k in ('left','right','top','bottom','text-indent')):return True
    if any(style.get(k) in ('hidden','clip') for k in ('overflow','overflow-y','overflow-x')):
        if any(tiny(k,1) for k in ('height','width','max-height','max-width')):return True
    if re.search(r'scale[xy]?\(\s*0(?:\.0+)?\s*[,)]',style.get('transform','')):return True
    if re.search(r'rect\(\s*0(?:px)?(?:[,\s]+0(?:px)?){3}\s*\)',style.get('clip','')):return True
    return bool(re.search(r'inset\(\s*(?:50|100)%',style.get('clip-path','')))


def _indistinguishable(fg,bg):
    if fg==bg or fg=='transparent':return True
    if all(re.fullmatch(r'#[\da-f]{6}(?:[\da-f]{2})?',v) for v in (fg,bg)):
        if len(fg)==9 and int(fg[7:],16)<26:return True
        return max(abs(int(fg[i:i+2],16)-int(bg[i:i+2],16)) for i in (1,3,5))<=4
    return False


def _styles(raw):
    declarations = re.sub(r'/\*.*?\*/', '', raw.casefold(), flags=re.S).split(';')
    return {key.strip(): re.sub(r'!\s*important\b','',value).strip()
            for entry in declarations if ':' in entry for key, value in [entry.split(':', 1)]}


class VisibleHTML(HTMLParser):
    BLOCK = ('p', 'div', 'br', 'tr', 'li', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'hr', 'table', 'blockquote', 'pre')
    VOID = set('area base br col embed hr img input link meta param source track wbr'.split())
    ZERO = re.compile(r'^[+-]?(?:0+(?:\.0*)?|\.0+)(?:[a-z%]+)?$')

    def __init__(self, html, *, comparison=False):
        self.comparison=comparison
        self.list_counts={}
        super().__init__(convert_charrefs=True)
        self.parts, self.stack = [], []
        self.quote, self.line_start, self.removed = 0, True, False
        self.rules, self.ancestry = {}, []
        self.uncertain = False
        # Honor simple selectors used by mail clients in addition to inline styles.
        for css in re.findall(r'<style\b[^>]*>(.*?)</style\s*>', html, re.I | re.S):
            for selectors, style in re.findall(r'([^{}]+)\{([^{}]*)\}', css):
                for selector in selectors.split(','):
                    path = tuple(re.sub(r'''["']''', '', selector.replace('>', ' ')).split())
                    if path:
                        self.rules.setdefault(path, {}).update(_styles(style))

    def emit(self, text):
        if text:
            self.parts.append(text)
            self.line_start = text.endswith('\n')

    def handle_starttag(self, tag, attrs):
        attr = dict((k, v or '') for k, v in attrs)
        hidden, fg, bg = self.stack[-1][1:] if self.stack else (False, '#000000', '#ffffff')
        style = {}
        selectors = ['#' + attr['id']] if attr.get('id') else []
        selectors += ['.' + c for c in attr.get('class', '').split()]
        selectors.extend('[' + key + ']' for key in attr)
        selectors.extend('[' + key + '=' + val + ']' for key,val in attr.items())
        current = {'*', tag, *selectors, *(tag + s for s in selectors)}
        for path, styles in self.rules.items():
            if path[-1] in current:
                ancestors = reversed(self.ancestry)
                if all(any(token in node for node in ancestors) for token in reversed(path[:-1])):
                    style.update(styles)
        style.update(_styles(attr.get('style', '')))
        fg = _css_color(style.get('color', attr.get('color', fg)))
        bg = _css_color(style.get('background-color', style.get('background', attr.get('bgcolor', bg))))
        uncertain = any(re.search(r'(?:var|calc|env)\(|\\[a-f\d]',style.get(k,'')) for k in
                        ('visibility','display','color','opacity','font-size','transform','clip','height','width'))
        uncertain = uncertain or any(value=='unresolved' or
            re.search(r'(?:color-mix|light-dark|color|lab|lch|oklab|oklch|var|calc)\(',value)
            for value in (fg,bg))
        if uncertain:self.uncertain=True
        hidden = (hidden or uncertain or _invisible_style(style) or attr.get('aria-hidden','').lower()=='true'
                  or tag in ('script', 'style', 'head', 'title', 'template') or 'hidden' in attr
                  or style.get('display') == 'none' or style.get('visibility') in ('hidden', 'collapse')
                  or any(self.ZERO.fullmatch(style.get(k, '')) for k in ('font-size', 'opacity'))
                  or style.get('mso-hide') == 'all')
        if tag not in self.VOID:
            self.stack.append((tag, hidden, fg, bg))
            self.ancestry.append(current)
        if hidden:
            return
        if tag == 'blockquote': self.quote += 1
        if self.comparison and tag=='ol':
            start=attr.get('start','1')
            self.list_counts[len(self.stack)]=int(start) if re.fullmatch(r'-?[0-9]{1,8}',start) else 1
        if tag in self.BLOCK: self.emit('\n')
        if tag in ('td', 'th'): self.emit('\t')
        if self.comparison and tag=='li':
            for depth in range(len(self.stack)-1,0,-1):
                parent=self.stack[depth-1][0]
                if parent=='ul':
                    # Project a marker only where HTML actually has an unordered item.
                    # Never strip a minus or dash from arbitrary plain text.
                    if self.comparison=='hyphens': self.emit('- ')
                    break
                if parent=='ol':
                    n=attr.get('value','')
                    number=int(n) if re.fullmatch(r'-?[0-9]{1,8}',n) else self.list_counts[depth]
                    self.list_counts[depth]=number+1
                    self.emit(str(number)+'. ')
                    break

    def handle_endtag(self, tag):
        if tag in self.VOID:
            return
        for i in reversed(range(len(self.stack))):
            if self.stack[i][0] == tag:
                for name, hidden, _, _ in self.stack[i:]:
                    if not hidden and name == 'blockquote': self.quote -= 1
                if not self.stack[i][1] and tag in self.BLOCK: self.emit('\n')
                del self.stack[i:]
                del self.ancestry[i:]
                break

    def handle_data(self, text):
        if self.stack:
            tag, hidden, fg, bg = self.stack[-1]
            transparent = re.fullmatch(r'(?:(?:rgba|hsla)\(.*,|(?:rgba?|hsla?)\(.*/)0(?:\.0+)?%?\)|#[\da-f]{6}00|#[\da-f]{3}0', fg)
            if hidden or _indistinguishable(fg,bg) or transparent:
                if text.strip() and tag not in ('head', 'title', 'style', 'script'):
                    self.removed = True
                return
        if self.comparison is True and any(re.fullmatch(r'h[1-6]',name) for name,*_ in self.stack):
            # Do not collapse case-sensitive labels such as GBp and GBP.
            text=re.sub(r'\b[A-Za-z]+\b',lambda m:m[0].upper() if m[0].istitle() or m[0].islower() else m[0],text)
        if self.quote:
            out = []
            for k, line in enumerate(text.split('\n')):
                at_start = self.line_start if k == 0 else True
                out.append(('> ' * self.quote) + line.lstrip() if at_start and line.strip() else line)
            text = '\n'.join(out)
        self.emit(text)


def html_to_text(html, notes=None, *, comparison=False):
    p = VisibleHTML(html,comparison=comparison)
    p.feed(html)
    p.close()
    if p.uncertain and notes is not None:notes.append('unresolved_visibility')
    if p.removed and notes is not None:
        notes.append('hidden_text_removed')
    text = ''.join(p.parts).replace('\xa0', ' ')
    text = re.sub(r'[ \t]+\n', '\n', text)
    return re.sub(r'\n{3,}', '\n\n', text).strip()


# A renderer placeholder must consume the entire part. A link followed by
# a restriction, amount or signature is meaningful evidence, even if short.
STUB = re.compile(r'(?i)(?:(?:view|read|display|open) (?:(?:this |the )?(?:message|email) )?'
                  r'(?:(?:in |as )?(?:(?:your |the )?browser|html(?: version)?|online))'
                  r'|html (?:version|only)|(?:your (?:email )?client )?does not support html)[.!]?')


def same_alternative(plain, html, visible):
    original = _rendered_words(plain)
    if original == _rendered_words(visible):
        return True
    if original == _rendered_words(html_to_text(html, comparison=True)):
        return True
    if not re.search(r'(?m)^[ \t]*- [^\W\d_]',plain):
        return False
    rendered = html_to_text(html, comparison='hyphens')
    # A marker immediately before a quantity can change its sign.
    if re.search(r'(?m)^[ \t]*-[ \t]+(?:[\d$£€¥(]|[A-Z]{3}\s*\d)', rendered):
        return False
    return _rendered_words(rendered) == original


def decode_body(part):
    """Preserve undecodable bytes in the MIME source and flag any uncertain fallback."""
    raw=part.get_payload(decode=True) or b''
    declared=part.get_content_charset()
    for codec in dict.fromkeys([declared or 'utf-8','utf-8','cp1252','latin-1']):
        try:
            text=raw.decode(codec,errors='strict')
        except (UnicodeError,LookupError,ValueError):
            continue
        suspect=codec!=(declared or 'utf-8') or '\x00' in text or '\ufffd' in text
        return text.replace('\x00','\\x00'),suspect
    raise ValueError('unreadable MIME text')


def _content(part):
    return decode_body(part)[0]


def _rendered_words(text):
    """Compare presentation variants only. Keep the original source text for citation."""
    text=re.sub(r'(?m)^\s*(?:>\s*)*(?:[*•◦]\s+)?','',text)
    text=re.sub(r'(?<!\w)([*_]{1,2})([^\n]+?)\1(?!\w)',r'\2',text)
    text=re.sub(r'<https?://[^<>\s]+>','',text,flags=re.I)
    text=re.sub(r'(?<=[^\W\d_])\s+--\s+(?=[^\W\d_])',' — ',text)
    return ' '.join(text.split())


def _variant_sentences(first,second):
    """Retain the changed clauses for local file-policy checks at resolution time."""
    from collections import Counter
    def clauses(text):
        return Counter(re.split(r'(?<=[.!?;])\s+',_rendered_words(text)))
    a,b=clauses(first),clauses(second)
    return list((a-b).keys()) + list((b-a).keys())


def choose_body(msg):
    """Pick the readable body. Returns (text, source, notes, part_used). Plain wins unless it is empty or a stub."""
    plain = msg.get_body(preferencelist=('plain',))
    rich = msg.get_body(preferencelist=('html',))
    notes = []
    text = _content(plain) if plain is not None else ''
    source = 'text/plain' if plain is not None else None
    used = plain
    if rich is not None:
        html_text = html_to_text(_content(rich), notes)
        if not text.strip():
            text, source, used = html_text, 'text/html (no plain part)', rich
        elif STUB.fullmatch(' '.join(text.split())) and html_text.strip():
            notes.append('plain part is a stub; HTML part used')
            text, source, used = html_text, 'text/html (plain part was a stub)', rich
        elif html_text.strip() and not same_alternative(text, _content(rich), html_text):
            # Only the comparison pass renders default list markers and upper-case headings.
            # Never delete a source number or replace the original citation text.
            notes.append('alternative_body_conflict')
            if ' '.join(text.split()) in ' '.join(html_text.split()):
                text, source, used = html_text, 'text/html (expanded alternative)', rich
    return text.replace('\r\n', '\n').replace('\r', '\n'), source, notes, used


# ---------------------------------------------------------------- addresses
def addresses(value):
    if not value: return []
    return [{'name': n.strip() or None, 'email': a.strip().lower() or None} for n, a in getaddresses([str(value)]) if n or a]


def show(addrs):
    return '; '.join((f"{a['name']} <{a['email']}>" if a['name'] and a['email'] else a['email'] or a['name']) for a in addrs)


# ---------------------------------------------------------------- thread splitting
KEY = {  # header labels in several mail clients and languages -> canonical key
    'from': 'from', 'von': 'from', 'de': 'from', 'van': 'from', 'da': 'from', 'från': 'from', 'fra': 'from',
    'sent': 'sent', 'date': 'sent', 'gesendet': 'sent', 'datum': 'sent', 'envoyé': 'sent', 'envoye': 'sent', 'fecha': 'sent',
    'enviado el': 'sent', 'enviado': 'sent', 'verzonden': 'sent', 'inviato': 'sent', 'data': 'sent', 'skickat': 'sent', 'sendt': 'sent',
    'to': 'to', 'an': 'to', 'à': 'to', 'a': 'to', 'para': 'to', 'aan': 'to', 'till': 'to', 'til': 'to',
    'cc': 'cc', 'kopie': 'cc', 'bcc': 'bcc', 'subject': 'subject', 'betreff': 'subject', 'objet': 'subject',
    'asunto': 'subject', 'onderwerp': 'subject', 'oggetto': 'subject', 'ämne': 'subject', 'emne': 'subject',
    'reply-to': 'reply_to',
}
SEPARATORS = [
    ('outlook_original', re.compile(r'^\s*-{2,}\s*(original message|ursprüngliche nachricht|message d\'origine|mensaje original|oorspronkelijk bericht|messaggio originale)\s*-{2,}\s*$', re.I)),
    ('forwarded', re.compile(r'^\s*-{2,}\s*(forwarded message|weitergeleitete nachricht|message transféré|mensaje reenviado)\s*-{2,}\s*$', re.I)),
    ('apple_forwarded', re.compile(r'^\s*(begin forwarded message|anfang der weitergeleiteten nachricht)\s*:?\s*$', re.I)),
    ('outlook_rule', re.compile(r'^\s*_{10,}\s*$')),
]
ATTRIBUTION = [
    # A clock anchors the date before an RFC mailbox. Do not split commas in a display name.
    re.compile(r'^\s*Le\s+(?P<date>.+?\d{1,2}:\d{2}(?::\d{2})?),?\s+(?P<who>[^<>]*<[^<>@\s]+@[^<>\s]+>|[^,]+?)\s+a écrit\s*:\s*$', re.I),
    re.compile(r'^\s*On\s+(?P<date>.+?\d{1,2}:\d{2}(?::\d{2})?(?:\s*[ap]\.?m\.?)?(?:\s+(?:[+-]\d{4}|UTC|GMT|[A-Z]{2,4}(?=,)))?),?\s+(?P<who>[^<>]*<[^<>@\s]+@[^<>\s]+>|[^,]+?)\s+wrote\s*:\s*$', re.I),
    re.compile(r'^\s*On\s+(?P<date>.+?),?\s+(?P<who>[^,<>]*<[^<>@\s]+@[^<>\s]+>|[^,]+?)\s+wrote\s*:\s*$', re.I),
    re.compile(r'^\s*Le\s+(?P<date>.+?),?\s+(?P<who>.+?)\s+a écrit\s*:\s*$', re.I),
    re.compile(r'^\s*Am\s+(?P<date>.+?)\s+schrieb\s+(?P<who>.+?)\s*:\s*$', re.I),
    re.compile(r'^\s*El\s+(?P<date>.+?\d{1,2}:\d{2}(?::\d{2})?),?\s+(?P<who>[^<>]*<[^<>@\s]+@[^<>\s]+>|[^,]+?)\s+escribió\s*:\s*$', re.I),
    re.compile(r'^\s*El\s+(?P<date>.+?),?\s+(?P<who>.+?)\s+escribió\s*:\s*$', re.I),
    re.compile(r'^\s*(?P<who>[^<>]*<[^<>@\s]+@[^<>\s]+>)\s+(?:wrote|schrieb|a écrit)\s*:\s*$', re.I),
]
HEADER_LINE = re.compile(r'^\s*\*?(?P<key>(?i:enviado\s+el)|[A-Za-zÀ-ÿ-]{1,12})\*?\s*:\s*(?P<value>.*)$')


def _header_block(lines, i, need_from=True):
    """Parse Key: value lines from lines[i]. Returns (headers, next_index) or (None, i)."""
    headers, last, j = {}, None, i
    while j < len(lines) and not lines[j].strip():  # blank lines after a separator
        j += 1
        if j - i > 2: break
    start = j
    while j < len(lines):
        line = lines[j]
        if not line.strip(): break
        m = HEADER_LINE.match(line)
        key = KEY.get(' '.join(m.group('key').lower().split())) if m else None
        if key:
            headers[key] = (headers.get(key, '') + ', ' if key in headers else '') + m.group('value').strip()
            last = key
        elif headers and re.match(r'^[Xx]-[A-Za-z0-9._-]+\s*:',line):
            # Preserve extension headers and their folds verbatim. Never
            # count them as trusted fields when recognizing a header block.
            last=None
        elif headers and not last and line.startswith((' ','\t')):
            pass
        elif last and not HEADER_LINE.match(line) and (line[:1] in (' ', '\t') or (last in ('to', 'cc', 'bcc') and '@' in line)):
            headers[last] += ' ' + line.strip()  # folded header, or a wrapped address list
        else:
            break
        j += 1
    if not headers or (need_from and 'from' not in headers) or len(headers) < 2:
        return None, i
    return headers, j


def _attribution(lines, i):
    """'On <date>, <who> wrote:' possibly wrapped over two lines. Returns (match, lines_used)."""
    for span in (1, 2, 3):
        if i + span > len(lines): break
        joined = ' '.join(l.strip() for l in lines[i:i + span])
        if span > 1 and not re.search(r'(?i)(wrote|écrit|schrieb|escribió)\s*:\s*$', joined): continue
        for pattern in ATTRIBUTION:
            m = pattern.match(joined)
            if m: return m, span
        if span == 1 and not re.match(r'(?i)^\s*(on|le|am|el)\s', lines[i]): return None, 0
    return None, 0


def _quoted_block(lines, i):
    """Consecutive '>' lines (blank lines allowed inside). Returns (dequoted_lines, next_index)."""
    out, j = [], i
    while j < len(lines):
        line = lines[j]
        if line.lstrip().startswith('>'):
            out.append(re.sub(r'^\s*>\s?', '', line, count=1)); j += 1
        elif not line.strip() and j + 1 < len(lines) and lines[j + 1].lstrip().startswith('>'):
            out.append(''); j += 1
        else:
            break
    return out, j


def split_thread(text, depth=0):
    """Split a body into message segments, newest first, recursing into '>' quotes.

    Each segment: {marker, depth, headers, body}. Unrecognised text stays in the body
    of the message it appears in (the current message at this quote level), so no
    text is ever dropped.
    """
    lines = text.split('\n')
    segments = [{'marker': 'top', 'depth': depth, 'headers': {}, 'lines': []}]
    owner = 0  # segment that receives ordinary lines at this quote level
    last_quoted = None  # quoted segment (attributed) seen since the owner started: inline replies continue it
    notes = []

    def start(seg):
        nonlocal owner, last_quoted
        # Separate forwarded/header blocks are siblings, not each other's parents.
        seg['quoted_by_position'] = 0
        seg['lines'] = []; segments.append(seg); owner = len(segments) - 1; last_quoted = None

    def nest(quoted, first_update):
        nonlocal last_quoted
        first = len(segments)
        for k, sub in enumerate(split_thread('\n'.join(quoted), depth + 1)):
            if k == 0:
                sub.update(first_update)
                if sub['marker'] == 'attribution_quote':
                    sub['quoted_by_position'] = owner
            elif 'quoted_by_position' in sub:
                sub['quoted_by_position'] += first
            sub['lines'] = sub.pop('body').split('\n') if sub.get('body') else []
            segments.append(sub)
        return first

    i = 0
    while i < len(lines):
        line = lines[i]
        marker = next((name for name, rx in SEPARATORS if rx.match(line)), None)
        if marker:
            headers, nxt = _header_block(lines, i + 1, need_from=True)
            if headers:
                start({'marker': marker, 'depth': depth, 'headers': headers, 'raw_headers': '\n'.join(lines[i+1:nxt])}); i = nxt; continue
            if marker != 'outlook_rule':
                # A separator makes the sender of the following text uncertain, even
                # when the quoted header is damaged. Keep all unparsed fields.
                nxt = i+1
                while nxt < len(lines) and HEADER_LINE.match(lines[nxt]):
                    nxt += 1
                notes.append(dict(kind='thread',detail='incomplete quoted headers',line=i+1))
                start(dict(marker=marker+'_no_headers',depth=depth,headers={},
                           raw_headers='\n'.join(lines[i+1:nxt]),uncertain=True))
                i += 1
                continue
        m, used = _attribution(lines, i)
        if m:
            quoted, nxt = _quoted_block(lines, i + used)
            hdr = {'from': (m.groupdict().get('who') or '').strip(), 'sent': (m.groupdict().get('date') or '').strip()}
            if quoted:
                last_quoted = nest(quoted, {'marker': 'attribution_quote', 'headers': hdr, 'raw_headers': '\n'.join(lines[i:i+used])}); i = nxt; continue
            # An attribution line with no quoted text after it is not trusted as a message boundary:
            # the line stays where it is, in this message, and is flagged.
            notes.append({'kind': 'thread', 'detail': f"line looks like a reply attribution but no quoted text follows; kept in place, not split: {' '.join(lines[i:i + used]).strip()[:120]}"})
        # Outlook reply without a separator line: From: then Sent:/Date: and To:/Subject:
        mh = HEADER_LINE.match(line)
        prev_blank = i == 0 or not lines[i - 1].strip()
        if mh and KEY.get(mh.group('key').lower()) == 'from' and prev_blank:
            headers, nxt = _header_block(lines, i, need_from=True)
            if headers and 'sent' in headers and ('to' in headers or 'subject' in headers):
                start({'marker': 'outlook_header_block', 'depth': depth, 'headers': headers, 'raw_headers': '\n'.join(lines[i:nxt])}); i = nxt; continue
        if line.lstrip().startswith('>') and depth < 20:
            quoted, nxt = _quoted_block(lines, i)
            if last_quoted is not None:
                # inline reply: the author answered between quoted lines; the quote continues the same quoted message
                segments[last_quoted]['lines'] += [''] + quoted
                segments[last_quoted]['inline_continuations'] = segments[last_quoted].get('inline_continuations', 0) + 1
                i = nxt; continue
            nest(quoted, {'marker': 'unattributed_quote'}); i = nxt; continue
        segments[owner]['lines'].append(line); i += 1
    for seg in segments:
        seg['body'] = '\n'.join(seg.pop('lines')).strip('\n')
    if notes: segments[0].setdefault('notes', []).extend(notes)
    return segments


def person(value):
    a = addresses(value.replace(';', ',')) if value else []
    return a[0] if len(a) == 1 else ({'name': value.strip(), 'email': None} if value and value.strip() else None)


# ---------------------------------------------------------------- whole email
def sha(b): return hashlib.sha256(b).hexdigest()


def inventory(msg, prefix='1'):
    """Every MIME part with its role. Attachments carry bytes for staging; nested emails are parsed."""
    parts = []

    def walk(part, path, nested_in=None):
        ctype = part.get_content_type(); disp = part.get_content_disposition(); fn = part.get_filename()
        rec = {'part': path, 'content_type': ctype, 'disposition': disp, 'filename': fn,
               'content_id': (part.get('Content-ID') or '').strip('<>') or None, 'nested_in': nested_in,
               '_obj': part, '_parent': path.rsplit('.', 1)[0] if '.' in path else None}
        if ctype == 'message/rfc822':
            inner = part.get_payload(0) if isinstance(part.get_payload(), list) else None
            raw = inner.as_bytes(policy=policy.default) if inner is not None else b''
            rec.update(role='nested_email', bytes=len(raw), sha256=sha(raw) if raw else None, data=raw,
                       outcome='parsed_as_nested_email' if raw else 'empty_nested_email', reason=None if raw else 'nested message has no content')
            parts.append(rec)
            if inner is not None:
                for k, child in enumerate([inner], 1):
                    walk(child, f'{path}.{k}', nested_in=path)
            return
        if part.is_multipart():
            rec.update(role='container', outcome='expanded', reason=f'{len(part.get_payload())} child part(s)')
            parts.append(rec)
            for k, child in enumerate(part.iter_parts() if hasattr(part, 'iter_parts') else part.get_payload(), 1):
                walk(child, f'{path}.{k}', nested_in)
            return
        data = part.get_payload(decode=True) or b''
        rec.update(bytes=len(data), sha256=sha(data) if data else None)
        if ctype in ('text/plain', 'text/html') and disp != 'attachment' and not fn:
            rec.update(role='body_' + ctype.split('/')[1], data=data)
        elif disp == 'inline' and not fn and ctype.startswith('image/'):
            rec.update(role='inline_image', data=data)
        else:
            rec.update(role='attachment' if disp == 'attachment' or fn else 'unnamed_part', data=data)
        parts.append(rec)

    walk(msg, prefix)
    return parts


def magic_type(data, filename=None):
    """Detect the real type from bytes, not the file name."""
    head = data[:8]
    if data[:1024].lstrip(b' \t\r\n\x00').startswith(b'%PDF-'): return 'pdf'
    if head[:4] in (b'PK\x03\x04', b'PK\x05\x06'):
        # an Office file is a zip archive; its own parts say which kind (a renamed or nameless file still works)
        import io, zipfile
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z: names = set(z.namelist())
        except (zipfile.BadZipFile, ValueError, OSError):
            names = set()
        if '[Content_Types].xml' in names:
            if 'word/document.xml' in names: return 'docx'
            if 'xl/workbook.xml' in names: return 'xlsx'
            if 'ppt/presentation.xml' in names: return 'pptx'
        return 'zip'
    if head[:8] == b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1': return 'ole_office'
    if head[:3] == b'\xff\xd8\xff': return 'jpeg'
    if head[:8] == b'\x89PNG\r\n\x1a\n': return 'png'
    if head[:4] in (b'II*\x00', b'MM\x00*'): return 'tiff'
    if head[:6] in (b'GIF87a', b'GIF89a'): return 'gif'
    if not data: return 'empty'
    try:
        import codecs
        enc='utf-16' if data.startswith((codecs.BOM_UTF16_LE,codecs.BOM_UTF16_BE)) else 'utf-8-sig'
        try:
            text=data.decode(enc)
        except UnicodeDecodeError:
            if enc=='utf-16' or not (filename or '').casefold().endswith(('.txt','.csv','.tsv')):raise
            text=data.decode('cp1252')
        return 'unknown_binary' if re.search(r'[\x00-\x08\x0b\x0e-\x1f\x7f-\x9f]',text) else 'text'
    except UnicodeDecodeError:
        return 'unknown_binary'


SERIOUS_DEFECTS = ('StartBoundaryNotFoundDefect', 'NoBoundaryInMultipartDefect', 'MultipartInvariantViolationDefect',
                   'MultipartConversionError', 'MisplacedEnvelopeHeaderDefect')
EMAIL_HEADERS = ('from', 'to', 'cc', 'date', 'subject', 'message-id', 'received', 'mime-version', 'sender', 'reply-to')


class NotAnEmail(ValueError):
    """The input is not a usable email; intake refuses it with this reason."""


def check_structure(msg):
    """Refuse input that is not an email, or whose MIME structure cannot be trusted. Returns minor defect notes."""
    keys = {k.lower() for k in msg.keys()}
    if not keys & set(EMAIL_HEADERS):
        raise NotAnEmail('no email headers (From, To, Date, Subject, Message-ID...) found; this is not an email file')
    notes = []
    for part in msg.walk():
        for d in getattr(part, 'defects', []) or []:
            name = type(d).__name__
            if name in SERIOUS_DEFECTS:
                raise NotAnEmail(f'malformed MIME structure ({name}); the message parts cannot be separated reliably')
            notes.append({'kind': 'mime_defect', 'detail': f'{name}: {d}'})
    return notes


def reply_parent(top):
    for field in ('in_reply_to','references'):
        ids=re.findall(r'<[^<>\s]+>',top.get(field) or '')
        if ids:return ids[-1]
    return None


def parse_email(raw_bytes, _nested=False):
    """Parse one .eml into a thread and an attachment list.

    Raises NotAnEmail for non-email input or untrustworthy MIME structure; never drops content silently.
    Returns dict(messages, attachments, parts, problems, top_headers, body_source).
    """
    from mail_containers import envelope
    msg = envelope(raw_bytes)
    problems = check_structure(msg)
    parts = inventory(msg)
    text, body_source, notes, used_part = choose_body(msg)
    problems += [{'kind': n if n in ('hidden_text_removed', 'alternative_body_conflict') else 'body',
                  'detail': n} for n in notes]
    top = {
        'from': show(addresses(msg.get('From'))), 'to': show(addresses(msg.get('To'))), 'cc': show(addresses(msg.get('Cc'))),
        'bcc': show(addresses(msg.get('Bcc'))), 'reply_to': show(addresses(msg.get('Reply-To'))) or None,
        'subject': str(msg.get('Subject') or ''), 'date': str(msg.get('Date') or ''),
        'message_id': str(msg.get('Message-ID') or '') or None, 'in_reply_to': str(msg.get('In-Reply-To') or '') or None,
        'references': str(msg.get('References') or '') or None,
    }
    # body parts: the one used, its alternatives (same content, another format), and any additional text parts
    used_rec = next((p for p in parts if p.get('_obj') is used_part), None) if used_part is not None else None
    by_path = {p['part']: p for p in parts}
    def alternatives(record):
        # HTML frequently sits inside multipart/related with inline images.
        # Compare only branches that share a real alternative container.
        paths={}
        while record and record.get('_parent'):
            parent=by_path.get(record['_parent'])
            if parent and parent.get('content_type')=='multipart/alternative':
                paths[parent['part']]=record['part']
            record=parent
        return paths
    selected=alternatives(used_rec)
    uncertain_encoding=False
    extra = []
    differing=[]
    for p in parts:
        if p.get('role') not in ('body_plain', 'body_html') or p.get('nested_in'):
            if p.get('role') in ('body_plain', 'body_html'):
                p['outcome'], p['reason'] = 'used_in_nested_email', 'read as part of the nested email it belongs to'
            continue
        if decode_body(p['_obj'])[1]:
            uncertain_encoding=True
            problems.append(dict(kind='uncertain_encoding',part=p['part'],detail='review original MIME bytes and character set'))
        if p is used_rec:
            p['outcome'], p['reason'] = 'used_as_body', None
        elif any(k in selected and selected[k]!=v for k,v in alternatives(p).items()):
            content = _content(p['_obj'])
            alt = html_to_text(content) if p['role'] == 'body_html' else content.replace('\r\n', '\n')
            # get_body() selects only one alternative per type. Independently
            # compare every sibling so a second plain part cannot hide a denial.
            equiv = (same_alternative(text,content,alt) if p['role']=='body_html'
                     else _rendered_words(text)==_rendered_words(alt) or STUB.fullmatch(' '.join(alt.split())))
            conflict = bool(alt.strip() and not equiv)
            if conflict and 'alternative_body_conflict' not in notes:
                notes.append('alternative_body_conflict')
                problems.append(dict(kind='alternative_body_conflict',part=p['part'],detail='divergent MIME alternative'))
            if conflict:
                differing.extend(_variant_sentences(text,alt))
            if conflict and ' '.join(alt.split()) not in ' '.join(text.split()):
                # A quoted history in a divergent representation cannot be
                # attributed to the sender of the outermost message.
                segments_alt = split_thread(alt)
                head = segments_alt[0]['body'].strip()
                if head and ' '.join(head.split()) not in ' '.join(text.split()):
                    extra.append((p['part'], head))
                if len(segments_alt)>1:
                    p['quoted_alternative_count']=len(segments_alt)-1
                    p['outcome'],p['reason']='held_alternative_history','alternative quoted history retained in original MIME part for review'
                    notes.append('alternative_history_held')
                    problems.append(dict(kind='alternative_history_held',part=p['part'],detail=p['reason']))
                    continue
                p['outcome'], p['reason'] = 'appended_to_top_message', 'conflicting alternative retained separately'
            else:
                p['outcome'], p['reason'] = 'alternative_body_not_used', 'equivalent, contained or stub alternative'
        else:
            content = _content(p['_obj'])
            body = html_to_text(content) if p['role'] == 'body_html' else content.replace('\r\n', '\n')
            if body.strip():
                extra.append((p['part'], body.strip()))
                p['outcome'], p['reason'] = 'appended_to_top_message', 'an additional text part of this email; added to the top message after its main body'
            else:
                p['outcome'], p['reason'] = 'empty_text_part', 'text part with no visible text'
    segments = split_thread(text) if text.strip() else [{'marker': 'top', 'depth': 0, 'headers': {}, 'body': ''}]
    if not text.strip() and not extra:
        problems.append({'kind': 'body', 'detail': 'email has no readable body text'})
    for seg in segments:
        problems += seg.get('notes', [])
    email_key = (top['message_id'] or sha(raw_bytes))
    messages = []
    for pos, seg in enumerate(segments):
        h = seg['headers']
        if pos == 0:
            sender, to, cc, bcc, reply_to, subject, sent_raw = (top['from'], top['to'], top['cc'], top['bcc'], top['reply_to'],
                                                                 top['subject'], top['date'])
        else:
            sender = show([person(h.get('from'))]) if person(h.get('from')) else None
            to, cc, bcc, reply_to = (show(addresses(h.get(k, '').replace(';', ','))) or None for k in ('to', 'cc', 'bcc', 'reply_to'))
            subject, sent_raw = h.get('subject'), h.get('sent')
        when = parse_date(sent_raw)
        if when['status'] != 'exact':
            problems.append({'kind': 'date', 'position': pos, 'detail': f"date '{sent_raw}' is {when['status']}" + (f": {when['reason']}" if when.get('reason') else '')})
        body = seg['body'].strip()
        if pos == 0 and extra:
            body = '\n\n'.join([body] * bool(body) + [f'[additional text part {path}]\n{t}' for path, t in extra])
        uncertain_boundary = (seg.get('uncertain') or seg.get('marker')=='unattributed_quote'
                              or any(x.get('kind')=='thread' for x in seg.get('notes',[])))
        messages.append({
            'raw_headers':seg.get('raw_headers',''),
            'thread_split_confidence':'uncertain' if uncertain_boundary else 'explicit',
            'reply_parent_id':reply_parent(top) if not pos else None,
            'reply_headers':{key:top.get(key) for key in ('in_reply_to','references')} if not pos else {},
            'quoted_by_position': seg.get('quoted_by_position'),
            'file_policy_hold': bool(uncertain_boundary) or uncertain_encoding or (pos==0 and ('alternative_body_conflict' in notes or bool(differing))),
            'uncertain_encoding': uncertain_encoding,
            'alternative_differences': differing if pos==0 else [],
            'unresolved_visibility': pos==0 and 'unresolved_visibility' in notes,
            'hidden_text_removed': pos==0 and 'hidden_text_removed' in notes,
            'position_in_file': pos, 'split_marker': seg['marker'], 'quote_depth': seg['depth'],
            'from': sender, 'to': to or None, 'cc': cc or None, 'bcc': bcc or None, 'reply_to': reply_to or None, 'subject': subject,
            'sent_raw': sent_raw, 'date': when, 'body': body,
            'message_id': (top['message_id'] if pos == 0 and top['message_id'] else f'{email_key}#part-{pos}'),
            'source': 'email_headers' if pos == 0 else 'quoted_in_body',
            **({'inline_continuations': seg['inline_continuations']} if seg.get('inline_continuations') else {}),
        })
    # nested .eml attachments: each parsed once, here, at its own level (deeper ones by the recursive call)
    for p in parts:
        if p.get('role') == 'nested_email' and p.get('data') and not p.get('nested_in'):
            try:
                inner = parse_email(p['data'], _nested=True)
            except NotAnEmail as error:
                p['outcome'], p['reason'] = 'nested_email_refused', str(error)
                problems.append({'kind': 'nested_email', 'nested_part': p['part'], 'detail': str(error)})
                continue
            base = len(messages)
            for m in inner['messages']:
                if m.get('quoted_by_position') is not None:
                    m['quoted_by_position'] += base
                m['source'] = 'nested_email'; m['nested_part'] = p['part'] + (('/' + m['nested_part']) if m.get('nested_part') else '')
                m['position_in_file'] = len(messages)
                m['message_id'] = f"{email_key}#nested-{p['part']}-{m['message_id']}"
                messages.append(m)
            problems += [{**x, 'nested_part': p['part']} for x in inner['problems']]
    if not _nested:
        order_thread(messages, problems)
    # every attachment, including those inside nested emails, is registered (staged, scanned, read when supported)
    # Quoted history does not carry the outer MIME attachments. Each
    # message/rfc822 container owns the children of its own MIME envelope.
    owners = {}
    for message in messages:
        if message.get('msg_key'):
            owners.setdefault((message.get('nested_part') or '').replace('/', '.'), message['msg_key'])
    attachments = []
    seen = {}
    for p in parts:
        if p.get('role') in ('attachment', 'unnamed_part', 'inline_image'):
            data = p.get('data') or b''
            kind = magic_type(data, p.get('filename'))
            rec = {'part': p['part'], 'filename': p.get('filename') or f"unnamed_part_{p['part'].replace('.', '_')}",
                   'declared_type': p['content_type'], 'detected_type': kind, 'bytes': len(data), 'sha256': p.get('sha256'),
                   'disposition': p.get('disposition'), 'content_id': p.get('content_id'), 'data': data,
                   'nested_in': p.get('nested_in'), 'carrier_message': owners.get(p.get('nested_in') or '')}
            if not data:
                rec['outcome'], rec['reason'] = 'empty', 'attachment has no bytes (empty or undecodable)'
            elif p['sha256'] in seen:
                rec['outcome'], rec['reason'] = 'duplicate', f"same bytes as part {seen[p['sha256']]}"
            else:
                seen[p['sha256']] = p['part']; rec['outcome'] = 'staged'
            p['outcome'] = rec['outcome']; p['reason'] = rec.get('reason')
            attachments.append(rec)
    if not _nested:
        from mail_containers import expand
        attachments.extend(expand(attachments, magic_type))
        for item in attachments:
            if item.get('archive_issue'):
                problems.append(dict(kind='archive',part=item['part'],detail=item['archive_issue']))
    for p in parts:
        p.setdefault('outcome', 'recorded'); p.pop('data', None); p.pop('_obj', None); p.pop('_parent', None)
    return {'messages': messages, 'attachments': attachments, 'parts': parts, 'problems': problems,
            'top_headers': top, 'body_source': body_source}


def order_thread(messages, problems):
    """Chronological order by UTC instant. A message without a usable zone is placed just
    before the newer message that quoted it (the one above it in the file), and flagged.
    The latest message is the top of the file, never chosen by date alone."""
    for m in messages:
        m['order_basis'] = 'utc'
    dated = {idx: datetime.fromisoformat(m['date']['utc']) for idx, m in enumerate(messages) if m['date']['utc']}
    keyed = []  # (instant, phase, -file position): phase -1 = just before the instant, 0 = at it, +1 = just after
    for idx, m in enumerate(messages):
        if idx in dated:
            keyed.append((dated[idx], 0, -idx, idx)); continue
        newer = next((j for j in range(idx - 1, -1, -1) if j in dated), None)
        older = next((j for j in range(idx + 1, len(messages)) if j in dated), None)
        if idx == 0 and dated:
            m['order_basis'] = 'structural: top of the file is the latest message (date not converted)'
            keyed.append((max(dated.values()), 1, -idx, idx))
        elif newer is not None:
            m['order_basis'] = 'structural: placed just before the message that quoted it (date not converted)'
            keyed.append((dated[newer], -1, -idx, idx))
        elif older is not None:
            m['order_basis'] = 'structural: placed just after the older message it quotes (date not converted)'
            keyed.append((dated[older], 1, -idx, idx))
        else:
            m['order_basis'] = 'file position only (no message has a converted date)'
            keyed.append((datetime.min.replace(tzinfo=timezone.utc), 0, -idx, idx))
    keyed.sort(key=lambda k: k[:3])  # same instant and phase: lower in the file is older
    keyed = [(k[0], k[1], k[3]) for k in keyed]
    for n, (_, _, idx) in enumerate(keyed, 1):
        messages[idx]['chronological_order'] = n
        messages[idx]['msg_key'] = f'M{n}'
    for m in messages:
        m['is_latest'] = m['position_in_file'] == 0
        parent = m.pop('quoted_by_position', None)
        if parent is not None:
            m['quoted_by'] = messages[parent]['msg_key']
    top = messages[0]
    if top['chronological_order'] != len(messages):
        problems.append({'kind': 'order', 'detail': 'the top message is not the newest by date; top-of-file is kept as latest and this is flagged'})
