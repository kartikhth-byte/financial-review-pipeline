"""Show a source image only when its pixels match the recorded run."""
import hashlib
import json
from PIL import Image


def page_image(run, manifest, conn, page, *, schema_name=None):
    if page not in manifest: raise ValueError('page is absent from the run manifest')
    path = run / f'pages/p{page:03d}.png'
    if path.exists():
        with Image.open(path) as original: image = original.convert('RGB')
        origin = 'run file'
    else:
        receipt = json.loads((run/'receipts/a2_admission.json').read_text())
        pdfs = [a for a in receipt['admitted'] if a['file'].lower().endswith('.pdf')]
        if len(pdfs) != 1: raise ValueError('expected exactly one admitted PDF')
        digest = pdfs[0]['sha256']
        query = "SELECT content FROM sources WHERE sha256=%s AND kind='attachment'"
        if schema_name:
            from psycopg import sql
            query = sql.SQL("SELECT content FROM {}.sources WHERE sha256=%s AND kind='attachment'").format(
                sql.Identifier(schema_name))
        row = conn.execute(query, (digest,)).fetchone()
        if not row or hashlib.sha256(bytes(row[0])).hexdigest() != digest: raise ValueError('admitted PDF is missing or its hash differs')
        import pypdfium2
        with pypdfium2.PdfDocument(bytes(row[0])) as doc:
            image = doc[page-1].render(scale=300/72).to_pil().convert('RGB')
        rotation = int(float(manifest[page].get('rotation_applied') or 0))
        if rotation: image = image.rotate(-rotation, expand=True)
        origin = 're-rendered from the admitted PDF'
    actual = hashlib.sha256(f'{image.width}x{image.height}:'.encode()+image.tobytes()).hexdigest()
    if actual != manifest[page].get('upright_pixel_sha256'):
        raise ValueError('page pixel hash differs from recorded run; source image withheld')
    return image, origin + '; pixels verified'
