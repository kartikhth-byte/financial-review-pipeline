"""Match ink flags to visual reviews, checking input identity where recorded."""
import hashlib
from pathlib import Path


def iou(a, b):
    ix = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    union = ((a[2] - a[0]) * (a[3] - a[1])
             + (b[2] - b[0]) * (b[3] - b[1]) - ix * iy)
    return ix * iy / union if union else 0


def unreviewed_regions(flagged, reviews, pages_dir, reader_dir):
    """Retain every flag without a matching review of the relevant inputs.

    Every review requires identical page pixels and Reader 1 output bytes, so
    a review cannot hide a changed image or a newly missing extraction.
    """
    from PIL import Image

    identities = {}

    def matches(flag, review):
        page = flag['page']
        if review['page'] != page or iou(review['bbox'], flag['bbox']) <= 0.5:
            return False
        if review.get('exact_region') and (flag['bbox']!=review['bbox'] or flag.get('words')!=review.get('words')):
            return False
        pixel_hash = review.get('reviewed_pixel_sha256')
        reader_hash = review.get('reviewed_reader1_sha256')
        if pixel_hash is None and reader_hash is None:
            return False  # An overlap alone is not evidence of input identity.
        if not pixel_hash or not reader_hash:
            return False  # An incomplete identity record cannot approve a flag.
        if page not in identities:
            with Image.open(Path(pages_dir) / f'p{page:03d}.png') as source:
                im = source.convert('RGB')
                pixels = hashlib.sha256(
                    f'{im.width}x{im.height}:'.encode() + im.tobytes()).hexdigest()
            raw = Path(reader_dir) / f'p{page:03d}.json'
            identities[page] = (pixels, hashlib.sha256(raw.read_bytes()).hexdigest())
        return identities[page] == (pixel_hash, reader_hash)

    return [flag for flag in flagged if not any(matches(flag, r) for r in reviews)]
