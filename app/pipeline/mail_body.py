"""Extract email body without attributing unsupported quoted formats to the sender."""
import re
from html.parser import HTMLParser

class VisibleHTML(HTMLParser):
    def __init__(self): super().__init__(); self.parts=[]; self.hidden=0
    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style'): self.hidden += 1
        if tag in ('p', 'div', 'br', 'tr', 'li'): self.parts.append('\n')
        if tag in ('td', 'th'): self.parts.append('\t')
    def handle_endtag(self, tag):
        if tag in ('script', 'style'): self.hidden = max(0, self.hidden-1)
        if tag in ('p', 'div', 'tr', 'li'): self.parts.append('\n')
        if tag in ('td', 'th'): self.parts.append('\t')
    def handle_data(self, text):
        if not self.hidden: self.parts.append(text)


def body_text(msg):
    plain = msg.get_body(preferencelist=('plain',)); rich = msg.get_body(preferencelist=('html',))
    text = plain.get_content() if plain else ''
    stub = re.search(r'(?i)(view|read|display|available|only).{0,60}(html|browser)|html.{0,60}(version|message)', text)
    if rich is not None and (not text.strip() or (len(text.split()) < 60 and stub)):
        parser = VisibleHTML(); parser.feed(rich.get_content()); text = ''.join(parser.parts)
    if not text.strip(): raise ValueError('no readable email body')
    text = text.replace('\r\n', '\n')
    if re.search(r'(?im)^\s*>|^On .{5,300}wrote:|^-+\s*Forwarded message|^Begin forwarded message:', text):
        raise ValueError('unsupported quoted-thread format; manual parsing required to preserve sender/date attribution')
    return text
