"""Offline checks: reviewed OCR noise must not hide changed or unreviewed data."""
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'pipeline'))
from ink_reviews import unreviewed_regions


class InkReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.image = self.root / 'p020.png'
        self.reader = self.root / 'p020.json'
        im = Image.new('RGB', (40, 40), 'white')
        im.save(self.image)
        self.reader.write_text(json.dumps({'block_content': 'Current Budget Deficit'}))
        self.flag = {'page': 20, 'bbox': [0, 0, 20, 20], 'words': ['Elon']}
        self.review = dict(
            page=20, bbox=[0, 0, 20, 20],
            reviewed_pixel_sha256=hashlib.sha256(b'40x40:' + im.tobytes()).hexdigest(),
            reviewed_reader1_sha256=hashlib.sha256(self.reader.read_bytes()).hexdigest())

    def remaining(self, flags=None, review=None):
        return unreviewed_regions(
            flags if flags is not None else [self.flag],
            [review if review is not None else self.review], self.root, self.root)

    def test_review_accepts_identical_inputs_despite_different_ocr_noise(self):
        self.assertEqual(self.remaining(), [])
        self.flag['words'] = ['different', 'noise']
        self.assertEqual(self.remaining(), [])

    def test_changed_pixels_remain_unreviewed(self):
        Image.new('RGB', (40, 40), 'black').save(self.image)
        self.assertEqual(self.remaining(), [self.flag])

    def test_changed_reader_output_remains_unreviewed(self):
        self.reader.write_text('{}')
        self.assertEqual(self.remaining(), [self.flag])

    def test_unreviewed_regions_and_pages_still_stop(self):
        new_region = {'page': 20, 'bbox': [25, 25, 40, 40]}
        new_page = {'page': 21, 'bbox': [0, 0, 20, 20]}
        self.assertEqual(self.remaining([self.flag, new_region, new_page]),
                         [new_region, new_page])

    def test_incomplete_identity_does_not_approve(self):
        del self.review['reviewed_reader1_sha256']
        self.assertEqual(self.remaining(), [self.flag])

    def test_legacy_overlap_behavior_is_preserved(self):
        legacy = {'page': 20, 'bbox': [0, 0, 20, 20]}
        self.assertEqual(self.remaining(review=legacy), [])
        self.flag['bbox'] = [10, 0, 30, 20]
        self.assertEqual(self.remaining(review=legacy), [self.flag])


if __name__ == '__main__':
    unittest.main()
