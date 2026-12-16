"""Inspect an admitted PDF in a short-lived process without service credentials."""
import json
import math
from contextlib import closing
from pathlib import Path
import subprocess
import sys


def probe(source, operation):
    from upload_jobs import offline_environment
    result = subprocess.run([sys.executable, str(Path(__file__).resolve()), str(source), operation],
                            env=offline_environment(), capture_output=True, text=True,
                            stdin=subprocess.DEVNULL, timeout=120)
    if result.returncode:
        raise ValueError('Cannot inspect PDF safely')
    return json.loads(result.stdout)


def preflight_pdf(source):
    """Only call after scanning. Bound page count and render size before rasterizing."""
    import pypdfium2 as pdfium
    with pdfium.PdfDocument(str(source)) as pdf:
        if not 1<=len(pdf)<=1000:raise ValueError('PDF must have between 1 and 1,000 pages')
        pixels=0
        for index in range(len(pdf)):
            with closing(pdf[index]) as page:
                width,height=page.get_size();area=width*height*(300/72)**2
                if not math.isfinite(area) or area<=0 or area>25_000_000:raise ValueError('A PDF page exceeds the supported render size')
                pixels+=area
        if pixels>4_000_000_000:raise ValueError('PDF exceeds the total render workload limit')
        return len(pdf)


def text_layer_pages(pdf):
    """Pages with a usable text layer (20 or more characters), and the page count."""
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(str(pdf)); with_text = 0
    try:
        for i in range(len(doc)):
            page = doc[i]
            try:
                textpage = page.get_textpage(); with_text += len(textpage.get_text_range().strip()) >= 20; textpage.close()
            finally:
                page.close()
        return with_text, len(doc)
    finally:
        doc.close()


if __name__ == '__main__':
    operation = {'preflight': preflight_pdf, 'text_pages': text_layer_pages}[sys.argv[2]]
    try:
        print(json.dumps(dict(value=operation(Path(sys.argv[1])))))
    except ValueError as exc:
        print(json.dumps(dict(reason=str(exc))))
