"""Load separately recorded, pixel-bound corrections without editing reader attempts."""
import hashlib
import json
from pathlib import Path


def pixel_sha(path):
    from PIL import Image
    with Image.open(path) as source:
        im = source.convert('RGB')
        return hashlib.sha256(f'{im.width}x{im.height}:'.encode() + im.tobytes()).hexdigest()


def load(run):
    run = Path(run)
    path = run / 'manifest/reviewed_text.json'
    if not path.exists(): return []
    entries = json.loads(path.read_text())
    ids = set()
    for entry in entries:
        if entry['id'] in ids or not entry.get('text', '').strip() or not entry.get('reason'):
            raise ValueError('invalid or duplicate reviewed text correction')
        ids.add(entry['id'])
        if entry.get('kind', 'text_section') not in ('text_section', 'figure'):
            raise ValueError('invalid reviewed source kind')
        if len(entry['bbox']) != 4 or pixel_sha(run / f"pages/p{entry['page']:03d}.png") != entry['pixel_sha256']:
            raise ValueError('reviewed text page pixels differ')
        if entry['method'] == 'saved_reader_block':
            source = (run / entry['reader_path']).resolve()
            if not source.is_relative_to((run / 'raw').resolve()): raise ValueError('invalid correction source')
            if hashlib.sha256(source.read_bytes()).hexdigest() != entry['reader_sha256']:
                raise ValueError('reviewed reader artifact differs')
            matches = [b for b in json.loads(source.read_text())['blocks'] if b['id'] == entry['block_id']]
            if len(matches) != 1 or matches[0].get('text') != entry['text']:
                raise ValueError('correction must retain the saved reader text exactly')
        elif entry['method'] != 'visual_transcription':
            raise ValueError('unknown correction method')
    return entries
