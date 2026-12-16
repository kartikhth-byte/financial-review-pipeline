"""Explicit, hash-bound selection of saved alternate page transcriptions.

Original reader artifacts remain immutable. An alternate cannot vote twice as
both Reader 2 and Reader 3. Downstream stages use the same recorded selection.
"""
import hashlib
import json
from pathlib import Path
from reader_validation import claude_page


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def selected(run, page, folder='raw/reader2_sonnet'):
    run = Path(run)
    original = run / folder / f'p{page:03d}.json'
    manifest = run / 'manifest/reader_selection.json'
    entries = json.loads(manifest.read_text()) if manifest.exists() else {}
    entry = entries.get(str(page)) if folder == 'raw/reader2_sonnet' else None
    if entry is None:
        return original, {'path': str(original.relative_to(run)), 'sha256': sha(original)}
    candidate = (run / entry['path']).resolve()
    if not candidate.is_relative_to((run / 'raw').resolve()):
        raise ValueError('selected reader must be an existing raw artifact')
    if sha(original) != entry['original_sha256'] or sha(candidate) != entry['sha256']:
        raise ValueError(f'reader selection hash mismatch on page {page}')
    if not entry.get('reason') or not entry.get('model'):
        raise ValueError('reader selection requires reason and model provenance')
    meta = json.loads(candidate.with_suffix('.meta.json').read_text())
    if meta.get('model') != entry['model']:
        raise ValueError('selected model differs from recorded reader metadata')
    data = json.loads(candidate.read_text())
    if not claude_page(data,run,page):
        raise ValueError(f'selected reader is incomplete on page {page}')
    return candidate, entry


def load_selected(run, page, folder='raw/reader2_sonnet'):
    path, provenance = selected(run, page, folder)
    return json.loads(path.read_text()), provenance
