"""Render every field of a saved record offline, retaining currency glyphs."""
import io
import json
import os
from functools import lru_cache
from pathlib import Path
from threading import RLock

_FONT_LOCK = RLock()


@lru_cache(maxsize=1)
def _font():
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    import reportlab
    candidates = [
        os.environ.get('PIPELINE_PDF_FONT'),
        '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',
        '/usr/share/fonts/dejavu/DejaVuSans.ttf',
        '/System/Library/Fonts/Supplemental/Georgia.ttf',
        'C:/Windows/Fonts/arial.ttf',
        Path(reportlab.__file__).parent/'fonts/Vera.ttf',
    ]
    for path in candidates:
        if path and Path(path).is_file():
            font = TTFont('EvidenceUnicode', str(path))
            pdfmetrics.registerFont(font)
            return font
    raise ValueError('Install a TrueType font and set PIPELINE_PDF_FONT')


def render_pdf(record):
    from reportlab.pdfgen.canvas import Canvas
    from reportlab.lib.pagesizes import A4
    out=io.BytesIO()
    pdf=Canvas(out,pagesize=A4)
    with _FONT_LOCK:
        font=_font()
    y=0

    def line(value,title=False):
        nonlocal y
        size=12 if title else 9
        for row in str(value).splitlines() or ['']:
            # Keep unsupported characters visibly recoverable instead of square glyphs.
            segments=[]
            buf=''
            width=0
            for ch in row:
                piece=ch if font.face.charToGlyph.get(ord(ch)) else ascii(ch)[1:-1]
                advance=font.stringWidth(piece,size)
                if width+advance>A4[0]-80:
                    segments.append(buf)
                    buf=''
                    width=0
                buf+=piece
                width+=advance
            segments.append(buf)
            for part in segments:
                if y<48:
                    if y:pdf.showPage()
                    y=A4[1]-45
                    pdf.setFont(font.fontName,10)
                    pdf.drawString(40,y,'Answer evidence    /    '+str(pdf.getPageNumber()))
                    y-=26
                pdf.setFont(font.fontName,size)
                pdf.drawString(40,y,part)
                y-=18 if title else 12
    line(record['question'],True)
    line(record['status']+'   '+(record.get('reason') or ''))
    fields=[('Facts used','facts'),('Pages consulted','pages_used'),('Calculations','derived'),
            ('Final answer','final'),('Answer and claims','answer'),('Page checks','page_checks'),
            ('Search totals','searches'),('File decisions','file_decisions'),('Usage','usage'),
            ('Reference branches','branches'),('Held back','held_back'),
            ('Truncations','truncations'),('Steps','steps_log')]
    printed={'question','status','reason','cost_usd'}|{key for _,key in fields}
    fields.extend((key,key) for key in sorted(record.keys()-printed))
    for heading,key in fields:
        line(heading,True)
        values=record.get(key,[])
        if isinstance(values,dict):values=[{k:v} for k,v in values.items()]
        if not isinstance(values,list):values=[values]
        for item in values:
            if key=='steps_log':
                line(f"Step {item.get('number')} - {item.get('node') or item.get('tool')}",True)
                line(item.get('decision') or item.get('error') or '')
            if key=='final':
                for fid in item.get('ids',[]):
                    kind='calculated' if fid in record.get('derived',{}) else record.get('facts',{}).get(fid,{}).get('kind')
                    line(f'{fid} - {kind}')
            line(json.dumps(item,ensure_ascii=False,default=str))
        if not values:line('None recorded')
    line('USD '+str(record.get('cost_usd',0)))
    pdf.save()
    return out.getvalue()
