"""Printed labels are reconciled separately from physical PDF page numbers."""
import re
from collections import Counter


def select_label(reader1, reader2, reader3=None):
    def clean(raw):
        text = str(raw).strip() if raw is not None else ''
        return text if re.fullmatch(r'(?:[A-Za-z][- ]?)?\d+|[ivxlcdmIVXLCDM]+', text) else None
    def model_label(data):
        if not data: return None
        value = clean(data.get('printed_page_number'))
        footer_ids = {b['id'] for b in data.get('blocks', []) if b.get('id') is not None and b.get('type') == 'footer' and value and value in str(b.get('text', '')).split()}
        for u in data.get('uncertain', []):
            if isinstance(u, dict) and u.get('where') in {'printed_page_number', *footer_ids}: return None
        return value
    candidates = {'reader1': [str(b.get('block_content') or '').strip() for b in reader1 if b.get('block_label') == 'number'],
                  'reader2': (reader2 or {}).get('printed_page_number'), 'reader3': (reader3 or {}).get('printed_page_number')}
    first = candidates['reader1']
    votes = {'reader1': clean(first[0]) if len(first) == 1 else None,
             'reader2': model_label(reader2), 'reader3': model_label(reader3)}
    counts = Counter(v for v in votes.values() if v is not None)
    majority = [v for v,n in counts.items() if n >= 2]
    if len(majority) == 1: value, status = majority[0], 'two_readers'
    elif len(counts) == 1: value, status = next(iter(counts)), 'single_reader'
    else: value, status = None, 'UNRESOLVED' if counts else 'not_read'
    return {'value': value, 'verification': status, 'candidates': candidates, 'votes': votes,
            'supporting_readers': [k for k,v in votes.items() if value is not None and v == value]}
