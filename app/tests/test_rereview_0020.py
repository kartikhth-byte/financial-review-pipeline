"""Findings N01 to N06 of the patch 0020 re-review (ROUND2_PHASE1_REREVIEW_0020.md), each from the reviewer's
own reproduction. Each fails on patch 0020."""
import sys, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'pipeline'))
sys.path.insert(0, str(HERE))
import t1_text_layer as T
from test_review_findings import dcell, word, page


def accepted(c):
    return not c['verification'].startswith(('layout_uncertain:', 'note_reference:', 'possible_reference:'))


def layout_cell(value, label, head, x, y, cid='c1'):
    return {'cell_id': cid, 'page': 1, 'table': 't1', 'row_label': label, 'row_index': 0, 'col_header': head, 'col_index': 1,
            'value': value, 'unit': 'CNY thousand', 'period': None, 'association': 'table layout', 'bbox_pt': [x, y, x + 20, y + 8]}


class MergedHeadings(unittest.TestCase):
    """N01: Tiangong p200 (#114) and A2 p102 (S67): a heading built from neighbouring columns' words."""

    def model(self, head, value='1,777'):
        return {'id': 'L1', 'rows': 2, 'cols': 2, 'bbox': [0, 0, 500, 200], 'cells': [
            dcell(head, 0, 1, [400, 40, 480, 60], ch=True),
            dcell('Credited/(charged) to profit or loss', 1, 0, [20, 80, 200, 90], rh=True),
            dcell(value, 1, 1, [460, 80, 480, 90])]}

    def test_readers_with_different_heading_words_hold_the_value(self):
        c = layout_cell('1,777', 'Credited/(charged) to profit or loss',
                        'adjustment capitalised Revaluation arising from business combination RMB’000', 460, 80)
        T.merge_layout([{'cells': [c]}], {'tables': [self.model("Fair value adjustment arising from business combination RMB'000")], 'pictures': []})
        self.assertEqual(c['structure_source'], 'header_mismatch')
        self.assertTrue(c['association'].startswith('uncertain'))

    def test_extra_neighbouring_words_give_way_to_the_models_heading(self):
        c = layout_cell('2,121', 'Credited/(charged) to profit or loss', 'Total or loss £000', 460, 80)
        T.merge_layout([{'cells': [c]}], {'tables': [self.model('Total £000', '2,121')], 'pictures': []})
        self.assertTrue(c['association'].startswith(('confirmed', 'table model')), c['association'])
        self.assertEqual(c['col_header'], 'Total £000')

    def test_our_year_over_the_columns_is_kept(self):
        c = layout_cell('100', 'Credited/(charged) to profit or loss', '2023/24 Total fixed asset equipment cost Land £000', 460, 80)
        T.merge_layout([{'cells': [c]}], {'tables': [self.model('Total fixed asset equipment cost £000', '100')], 'pictures': []})
        self.assertEqual(c['structure_source'], 'both')
        self.assertEqual(c['col_header'], '2023/24 Total fixed asset equipment cost £000')

    def test_a_wrapped_heading_ending_goes_to_one_column(self):
        band = {'words': [{'text': 'or', 'x0': 305.7, 'x1': 313.8}, {'text': 'loss', 'x0': 316.2, 'x1': 331.7}], 'h': 9}
        cols = [{'x0': 232.8, 'right': 255.4, 'centre': 244.1}, {'x0': 327.2, 'right': 331.7, 'centre': 329.5},
                {'x0': 360.2, 'right': 382.7, 'centre': 371.5}]
        self.assertEqual(T.assign_header(band, cols, 200), {1: 'or loss'})

    def test_two_unit_marks_in_one_heading(self):
        self.assertTrue(T._polluted_header('Restated Buildings £000s Buildings £000s Adjustment £000s'))
        self.assertFalse(T._polluted_header('Total Funds 2025 £000'))


class ContentsPage(unittest.TestCase):
    """N02: A2 p4: page numbers on a contents page were accepted as values."""

    def test_contents_page_numbers_are_held(self):
        ws = [word('Contents', 50, 60), word('The year ahead', 50, 100), word('38', 320, 100),
              word('Balance sheet', 50, 120), word('77', 320, 120), word('Notes to the accounts', 50, 140), word('79', 320, 140)]
        _, cells, _, _ = T.build_chunks({1: page(ws)}, 'Report')
        self.assertTrue(cells)
        self.assertFalse([c for c in cells if accepted(c)])

    def test_an_ordinary_table_is_unaffected(self):
        ws = [word('2025', 320, 80), word('2024', 420, 80), word('Revenue', 50, 100), word('1200', 320, 100), word('1100', 420, 100),
              word('Costs', 50, 120), word('800', 320, 120), word('700', 420, 120)]
        _, cells, _, _ = T.build_chunks({1: page(ws)}, 'Report')
        self.assertEqual(len(cells), 4)
        self.assertFalse([c for c in cells if 'contents page' in c['verification']])


class RoundingStep(unittest.TestCase):
    """N03: A2 p58: 'Benefits in kind (to nearest £100)' beside £000 columns."""

    def test_rounding_step_is_not_a_scale(self):
        self.assertEqual(T.cell_unit('100', 'Benefits in kind (to nearest £100) 2023/24', 'Salary £000 Pension £000', '')[0], 'GBP')
        self.assertEqual(T.cell_unit('100', 'Salary (bands of £5,000) £000', '', '')[0], 'GBP thousand')
        self.assertEqual(T.cell_unit('5', 'Expense payments (taxable) total Rounded to the nearest £100 £00', '', '')[0], 'GBP hundred')


class ComparativeYears(unittest.TestCase):
    """N04: Langley p81: '(2023 - 23.52%)' in a row label became period '2023 - 23'."""

    def test_comparative_rate_is_not_a_period(self):
        label = 'Current income tax: corporation tax at 25.00% (2023 - 23.52%)'
        dt = {'id': 'L1', 'bbox': [0, 0, 500, 300], 'rows': 2, 'cols': 3, 'cells': [
            dcell('2024 €000', 0, 1, [300, 40, 350, 50], ch=True), dcell('2023 €000', 0, 2, [400, 40, 450, 50], ch=True),
            dcell(label, 1, 0, [20, 70, 290, 90], rh=True), dcell('2,973', 1, 1, [300, 70, 340, 80]), dcell('4,618', 1, 2, [400, 70, 440, 80])]}
        cs = {c['value']: c for t in T.recover_model_tables(1, {'tables': [dt]}, []) for c in t['cells']}
        self.assertEqual(cs['2,973']['period'], '2024')
        self.assertEqual(cs['4,618']['period'], '2023')
        self.assertTrue(cs['2,973']['period_conflict'])  # the row label names 2023: held, not shown as fact
        self.assertFalse(cs['4,618']['period_conflict'])

    def test_amounts_and_percentages_are_not_years(self):
        for text in ('2023 - 23.52%', 'Excess £2019.45', '£2022.23', '2020.5', '2024%'):
            m = T.PERIOD.search(text)
            self.assertNotIn(T.period_text(m) if m else None, ('2023 - 23', '2019', '2022/23', '2020', '2024'), text)
        for text, want in (('2023/24', '2023/24'), ('FY2024', 'FY2024'), ('2022.23', '2022/23'), ('31 March 2025', '31 March 2025'),
                           ('Year ended 31 December 2024 €000', '31 December 2024')):
            self.assertEqual(T.period_text(T.PERIOD.search(text)), want, text)

    def test_row_date_inside_the_column_period_is_no_conflict(self):
        self.assertEqual(T.pick_period('At 1 April 2023', '2023/24 £000'), ('1 April 2023', 'row label', False))
        self.assertTrue(T.pick_period('At 31 December 2023', '2024 €000')[2])


class HiddenPage(unittest.TestCase):
    """N05: a PDF whose rendered page is white: OCR finds nothing, so the text-layer figures are not printed."""

    def test_blank_page_image_is_not_published(self):
        pdf = T.pdfium.PdfDocument(str(HERE / 'fixtures/hidden_white.pdf')); pg = pdf[0]
        try:
            words, raw, size = T.page_words(pg)
        finally:
            pg.close(); pdf.close()
        p = T.classify(1, {'ink_fraction': 0}, words, raw, size, [])
        self.assertEqual(p['info']['class'], 'needs_ocr')
        _, cells, _, _ = T.build_chunks({1: p}, 'Hidden white table', {'pages': {'1': {'tables': [], 'pictures': []}}})
        self.assertFalse([c for c in cells if accepted(c)])

    def test_a_printed_page_is_unaffected(self):
        pdf = T.pdfium.PdfDocument(str(HERE / 'fixtures/hidden_white.pdf')); pg = pdf[0]
        try:
            words, raw, size = T.page_words(pg)
        finally:
            pg.close(); pdf.close()
        self.assertEqual(T.classify(1, {'ink_fraction': 0.02}, words, raw, size, [])['info']['class'], 'text_layer')


class Ratios(unittest.TestCase):
    """N06: Langley p36: 'Intensity ratio (tCO2e per €'000)' was given EUR thousand, and 2.22 a percent."""

    def test_ratio_has_no_money_or_percent_unit(self):
        self.assertIsNone(T.cell_unit('3.25', '2024', '', '', "Intensity ratio (tCO 2 eper €'000)")[0])
        self.assertIsNone(T.cell_unit('2.22', 'Greenhouse gas emissions (%) 2023', '', '', "Intensity ratio (tCO2e per €'000)")[0])
        self.assertEqual(T.cell_unit('0.131', '2024 RMB’000', '', '', 'Basic earnings per share (RMB)')[0], 'CNY')
        self.assertEqual(T.cell_unit('1,200', '2024 €’000', '', '', 'Performance fees')[0], 'EUR thousand')

    def test_stacked_heading_after_percentages_replaces_the_one_above(self):
        dt = {'id': 'L1', 'rows': 4, 'cols': 2, 'bbox': [0, 0, 500, 300], 'cells': [
            dcell('Greenhouse gas emissions (%)', 0, 1, [400, 40, 480, 50], ch=True),
            dcell('Electricity', 1, 0, [20, 60, 200, 70], rh=True), dcell('30.64%', 1, 1, [440, 60, 480, 70]),
            dcell('2023', 2, 1, [440, 80, 480, 90]),
            dcell("Intensity ratio (tCO2e per €'000)", 3, 0, [20, 100, 200, 110], rh=True), dcell('2.22', 3, 1, [440, 100, 480, 110])]}
        self.assertEqual(T.model_labels(dt, dt['cells'][-1])[1], '2023')


if __name__ == '__main__':
    unittest.main()
