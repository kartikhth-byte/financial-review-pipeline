"""Conservative cross-page text grouping, with exact per-block provenance."""
import re
from lib_read import source_text

FURNITURE = {'header', 'footer', 'number', 'page_number'}
HEADINGS = {'paragraph_title', 'doc_title', 'heading', 'title'}
PARAGRAPHS = {'text', 'paragraph', 'paragraph_text'}


def continued(left, right, sections, layout):
    if right['page'] != left['page'] + 1 or sections[left['page']] != sections[right['page']]:
        return False
    if left['label'] not in PARAGRAPHS or right['label'] not in PARAGRAPHS:
        return False
    # A table, heading or figure at the boundary prevents a prose join.
    for block, at_end in ((left, True), (right, False)):
        body = [b for b in layout.get(block['page'], []) if b.get('block_label') not in FURNITURE]
        if not body or body[-1 if at_end else 0].get('block_id') != block['block_id']:
            return False
    a, b = source_text(left['text']), source_text(right['text'])
    return bool(a and b and not re.search(r'[.!?:;][\)\]”"\']?$', a)
                and b[0].islower())


def group_blocks(blocks, pages, sections, layout, max_words=350):
    """Soft size limit: don't split a source paragraph just to meet the target.

    Furniture gets its own group. Uncertain boundaries stay separate. Adjacent
    groups are linked by C1 so a caller can fetch context without guessing.
    """
    result, current = [], []
    def flush():
        nonlocal current
        if current: result.append(current); current = []
    for p in pages:
        for b in blocks.get(p, []):
            if b['label'] in FURNITURE:
                continue
            boundary = current and current[-1]['page'] != p
            join = boundary and continued(current[-1], b, sections, layout)
            if current and ((boundary and not join) or b['label'] in HEADINGS
                            or (not join and sum(len(x['text'].split()) for x in current) >= max_words)):
                flush()
            current.append(b)
    flush()
    # Keep all furniture units once without inserting them into a paragraph.
    result += [[b] for p in pages for b in blocks.get(p, []) if b['label'] in FURNITURE]
    return result
