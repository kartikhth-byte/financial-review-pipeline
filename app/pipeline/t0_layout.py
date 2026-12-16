"""Stage T0: independent table-structure and chart reader (Docling layout model + TableFormer). No API calls.

Runs under its own interpreter (DOCLING_PY) so Docling's dependencies never mix with the pipeline's.
CPU only and offline: models are read from DOCLING_MODELS; Hugging Face access is switched off.
Docling does not re-read any text: TableFormer's row/column structure is matched back to the PDF's own
text cells. T1 compares this structure with its own layout reading (see t1_text_layer.merge_layout).

Writes raw/layout/layout.json and receipts/t0_layout.json. Never edits other outputs.
Usage: <docling python> t0_layout.py --run RUN --models DIR
"""
import argparse
import hashlib
import json
import os
import sys
import time
from pathlib import Path

os.environ['HF_HUB_OFFLINE'] = '1'
os.environ['TRANSFORMERS_OFFLINE'] = '1'


def receipt(run, **data):
    (run / 'receipts').mkdir(parents=True, exist_ok=True)
    (run / 'receipts/t0_layout.json').write_text(json.dumps({'stage': 't0_layout', 'api_calls': 0, **data}, indent=1))


def dir_mb(path):
    return round(sum(p.stat().st_size for p in Path(path).rglob('*') if p.is_file()) / 2 ** 20, 1)


def main():
    ap = argparse.ArgumentParser(); ap.add_argument('--run', required=True); ap.add_argument('--models', required=True)
    ap.add_argument('--threads', type=int, default=int(os.environ.get('DOCLING_THREADS', '4')))
    a = ap.parse_args(); run = Path(a.run); models = Path(a.models)
    admission = json.loads((run / 'receipts/a2_admission.json').read_text())
    source = run / 'admitted' / admission['admitted'][0]['file']
    if hashlib.sha256(source.read_bytes()).hexdigest() != admission['admitted'][0]['sha256']:
        receipt(run, status='failed', reason='admitted source changed'); sys.exit('STOP: admitted source changed')
    if not models.is_dir():
        receipt(run, status='unavailable', reason=f'Docling model folder not found: {models}'); sys.exit(4)
    try:
        from importlib.metadata import version
        from docling.datamodel.accelerator_options import AcceleratorDevice, AcceleratorOptions
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import PdfPipelineOptions, TableFormerMode
        from docling.document_converter import DocumentConverter, PdfFormatOption
    except ImportError as error:
        receipt(run, status='unavailable', reason=f'Docling is not installed for {sys.executable}: {error}'); sys.exit(4)

    opts = PdfPipelineOptions(artifacts_path=str(models))
    opts.do_ocr = False
    opts.do_table_structure = True
    opts.table_structure_options.mode = TableFormerMode.ACCURATE
    opts.table_structure_options.do_cell_matching = True
    opts.do_picture_classification = True
    opts.accelerator_options = AcceleratorOptions(device=AcceleratorDevice.CPU, num_threads=a.threads)
    t0 = time.time()
    converter = DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=opts)})
    result = converter.convert(str(source), raises_on_error=False)
    seconds = round(time.time() - t0, 1)
    doc = result.document
    pages = {}

    def page_of(item):
        return item.prov[0].page_no if item.prov else None

    def tl_box(prov, height):
        b = prov.bbox.to_top_left_origin(page_height=height)
        return [round(b.l, 2), round(b.t, 2), round(b.r, 2), round(b.b, 2)]

    for n, table in enumerate(doc.tables):
        p = page_of(table)
        if p is None: continue
        height = doc.pages[p].size.height
        cells = []
        for c in table.data.table_cells:
            box = None
            if c.bbox is not None:
                b = c.bbox.to_top_left_origin(page_height=height)
                box = [round(b.l, 2), round(b.t, 2), round(b.r, 2), round(b.b, 2)]
            cells.append({'text': c.text, 'row': c.start_row_offset_idx, 'row_end': c.end_row_offset_idx,
                          'col': c.start_col_offset_idx, 'col_end': c.end_col_offset_idx, 'column_header': bool(c.column_header),
                          'row_header': bool(c.row_header), 'row_section': bool(c.row_section), 'bbox': box})
        pages.setdefault(str(p), {'tables': [], 'pictures': []})['tables'].append(
            {'id': f'L{n + 1}', 'bbox': tl_box(table.prov[0], height), 'rows': table.data.num_rows, 'cols': table.data.num_cols, 'cells': cells})
    for n, picture in enumerate(doc.pictures):
        p = page_of(picture)
        if p is None: continue
        height = doc.pages[p].size.height
        preds = []
        meta = getattr(picture, 'meta', None)
        classification = getattr(meta, 'classification', None) if meta is not None else None
        for pred in (getattr(classification, 'predictions', None) or []):
            preds.append({'class': pred.class_name, 'confidence': round(float(pred.confidence), 3)})
        pages.setdefault(str(p), {'tables': [], 'pictures': []})['pictures'].append(
            {'id': f'F{n + 1}', 'bbox': tl_box(picture.prov[0], height), 'class': preds[0]['class'] if preds else None,
             'confidence': preds[0]['confidence'] if preds else None, 'predictions': preds[:3]})

    out = run / 'raw/layout'; out.mkdir(parents=True, exist_ok=True)
    data = {'reader': 'Docling layout model + TableFormer (accurate), CPU, no OCR', 'pages': pages}
    (out / 'layout.json').write_text(json.dumps(data, ensure_ascii=False))
    status = str(result.status).split('.')[-1].lower()
    from admin.inventory import layout_ids
    receipt(run, layout_ids=layout_ids(data), status='ok' if status == 'success' else 'failed' if status == 'failure' else 'partial',
            docling_status=status, errors=[str(e) for e in (result.errors or [])][:20],
            versions={k: version(k) for k in ('docling', 'docling-ibm-models', 'docling-core', 'torch')},
            device='cpu', threads=a.threads, models=str(models), models_mb=dir_mb(models), seconds=seconds,
            pages_in_document=len(doc.pages), tables=sum(len(v['tables']) for v in pages.values()),
            pictures=sum(len(v['pictures']) for v in pages.values()),
            charts=sum(1 for v in pages.values() for f in v['pictures'] if (f['class'] or '').endswith('chart')),
            output='raw/layout/layout.json')
    print(json.dumps({'status': status, 'tables': sum(len(v['tables']) for v in pages.values()), 'seconds': seconds}))


if __name__ == '__main__':
    main()
