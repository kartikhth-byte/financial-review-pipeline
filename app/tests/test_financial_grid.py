"""Synthetic regression controls for signed and hierarchical financial tables."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'pipeline'))
from admin.inventory import native_reading
import financial_grid as grid
import t1_text_layer as t


def fixture(count=2, marker='-', closing='95.00', units=('EUR',) * 4):
    rows, index = [], {}
    for r in range(count):
        y = 50 + 10 * r
        cells = []
        for i, (value, col, x, right, head) in enumerate(
            [
                ('100.00', 1, 50, 80, 'January 1, 2027'),
                ('30.00', 2, 105, 130, 'Additions'),
                (marker, 2, 134, 136, 'Additions'),
                ('35.00', 3, 152, 180, 'Transfers'),
                (closing, 4, 195, 225, 'December 31, 2027'),
            ]
        ):
            m = dict(table='M', row=r, col=col)
            cells.append(
                dict(
                    cell_id=f'p001_t1_r{r}_v{i}',
                    structure_model=m,
                    value=value,
                    r1=value,
                    unit=units[col - 1],
                    bbox_pt=[x, y, right, y + 8],
                    col_header=head,
                    row_label='Equipment',
                    association='table model',
                    period=None,
                )
            )
        rows.append(dict(band={}, cells=cells))
        index['M', r, 2] = dict(text='30.00 ' + marker)
    return [dict(rows=rows)], index


def run(*args, **kwargs):
    tables, index = fixture(*args, **kwargs)
    grid.check_movements(tables, index)
    return tables[0]['rows'][0]['cells']


def dc(row, col, text, box=None, head=False, stop=None):
    return dict(
        text=text,
        row=row,
        row_end=row + 1,
        col=col,
        col_end=stop or col + 1,
        column_header=head,
        row_header=False,
        row_section=False,
        bbox=box,
    )


def word(text, x0, x1, y=10):
    return dict(text=text, x0=x0, x1=x1, y0=y, y1=y + 8)


class Signs(unittest.TestCase):
    def test_negative_needs_physical_mark_and_reconciled_balance(self):
        a, b, s, c, d = run()
        self.assertEqual(c['value'], '-35.00')
        self.assertEqual(c['r1'], '35.00')
        self.assertEqual(c['sign_cell_id'], s['cell_id'])
        self.assertEqual(s['sign_for'], c['cell_id'])
        self.assertEqual(c['period'], '2027')
        self.assertEqual(c['balance_check']['difference'], '0.00')
        self.assertTrue(s['financial_holds'])

    def test_no_arithmetic_repair_without_a_mark(self):
        tables, index = fixture()
        for r in tables[0]['rows']:
            r['cells'].pop(2)
        grid.check_movements(tables, index)
        for cell in tables[0]['rows'][0]['cells']:
            self.assertTrue(cell['financial_holds'])
            self.assertEqual(cell['value'], cell['r1'])

    def test_ambiguous_single_observation_stays_held(self):
        *_, s, c, d = run(count=1)
        self.assertEqual(c['value'], '35.00')
        self.assertTrue(c['financial_holds'] and s['financial_holds'])

    def test_different_currencies_do_not_reconcile(self):
        *_, c, d = run(units=('EUR', 'USD', 'EUR', 'EUR'))
        self.assertNotIn('balance_check', c)
        self.assertTrue(c['financial_holds'])

    def test_bad_close_never_fixes_amount(self):
        *_, c, d = run(closing='165.00')
        self.assertEqual(c['value'], '35.00')
        self.assertEqual(d['balance_check']['status'], 'discrepancy')
        self.assertTrue(c['financial_holds'])

    def test_distinct_dash_column_does_not_negate(self):
        tables, index = fixture()
        for row in tables[0]['rows']:
            row['cells'][2]['structure_model']['col'] = 10
        grid.check_movements(tables, index)
        self.assertEqual(tables[0]['rows'][0]['cells'][3]['value'], '35.00')

    def test_cross_baseline_no_join(self):
        tables, index = fixture()
        for row in tables[0]['rows']:
            row['cells'][2]['bbox_pt'][1] -= 7
        self.assertFalse(grid.sign_candidates([r['cells'] for r in tables[0]['rows']], index)[0])

    def test_unicode_minus_survives(self):
        self.assertTrue(t.numeric(dict(text='−')))
        self.assertEqual(run(marker='−')[3]['value'], '−35.00')

    def test_preserve_accounting_and_localized_amounts(self):
        cells = [
            dict(value=v, unit='EUR', cell_id=str(i))
            for i, v in enumerate(('1.250,45', '(30,45)', '1.220,00'))
        ]
        self.assertEqual(grid.reconcile(cells, set())['status'], 'consistent')
        cells[2]['value'] = '1,220.00'
        self.assertIsNone(grid.reconcile(cells, set()))

    def test_missing_or_ambiguous_amount_never_fills_zero(self):
        for value in ('', '—', '1,234'):
            with self.subTest(value=value):
                cells = [dict(value=v, unit='EUR', cell_id=str(i)) for i, v in enumerate(('10', value, '10'))]
                self.assertIsNone(grid.reconcile(cells, set()))

    def test_rounding_does_not_prove_sign(self):
        tables, index = fixture()
        for row in tables[0]['rows']:
            for cell, v in zip(row['cells'], ('10', '2', '-', '1', '12')):
                cell['value'] = cell['r1'] = v
            index['M', row['cells'][0]['structure_model']['row'], 2]['text'] = '2 -'
        grid.check_movements(tables, index)
        c = tables[0]['rows'][0]['cells'][3]
        self.assertEqual(c['value'], '1')
        self.assertTrue(c['financial_holds'])

    def test_admin_checks_original_tokens_and_reciprocal_links(self):
        cells = run()
        sign, c = cells[2:4]
        sign['verification'] = 'layout_uncertain: sign component'
        by_id = {x['cell_id']: x for x in cells}
        self.assertEqual(native_reading(c, by_id), '35.00')
        for change in (
            dict(value='35.00'),
            dict(r1='75.00'),
            dict(sign_bbox_pt=[1, 2, 3, 4]),
            dict(balance_check={}),
            dict(sign_cell_id='p001_t1_r0_v1'),
        ):
            self.assertIsNone(native_reading(dict(c, **change), by_id))
        sign['verification'] = 'single_reader: amount'
        self.assertIsNone(native_reading(c, by_id))


class Context(unittest.TestCase):
    def test_repeated_periods_across_group_break(self):
        rows = {
            i: [dc(i, 0, x)]
            for i, x in enumerate(
                [
                    'At 1 April 2025',
                    'Additions',
                    'At 31 March 2026',
                    'Cost',
                    'Other',
                    'At 1 April 2026',
                    'Disposals',
                    'At 31 March 2027',
                ]
            )
        }
        periods = grid.scoped_periods(rows)
        self.assertEqual(periods[1][0], '2025/26')
        self.assertEqual(periods[6][0], '2026/27')
        self.assertNotIn(4, periods)

    def test_dotted_boundary_has_two_distinct_roles(self):
        rows = {
            i: [dc(i, 0, x)]
            for i, x in enumerate(
                [
                    'Balance at 01.01.2025',
                    'Addition',
                    'Balance at 31.12.2025 / 01.01.2026',
                    'Transfer',
                    'Balance at 31.12.2026',
                ]
            )
        }
        periods = grid.scoped_periods(rows)
        self.assertEqual(periods[1][0], '2025')
        self.assertEqual(periods[3][0], '2026')
        self.assertNotIn(2, periods)

    def test_suppress_wrong_cross_column_modifier(self):
        rows = {0: [dc(0, 1, 'Lease', [280, 10, 300, 18], True, 4)], 1: [dc(1, 2, 'liability', head=True)]}
        edits, _ = grid.header_edits(rows, [word('Lease', 280, 300)], {1: 200, 2: 300, 3: 400})
        self.assertEqual(edits[1], [('Lease', '')])
        self.assertNotIn(2, edits)

    def test_centred_year_not_discarded(self):
        rows = {0: [dc(0, 1, '2027', [280, 10, 300, 18], True, 4)]}
        edits, bad = grid.header_edits(rows, [word('2027', 280, 300)], {1: 200, 2: 300, 3: 400})
        self.assertFalse(edits or bad)

    def test_overlapping_words_held(self):
        rows = {0: [dc(0, 1, 'Income Incone', [101, 10, 151, 18], True, 3)]}
        edits, bad = grid.header_edits(
            rows, [word('Income', 102, 146), word('Incone', 104, 150)], {1: 120, 2: 150}
        )
        self.assertEqual(bad, {1, 2})

    def test_dont_borrow_a_label_across_two_panels(self):
        cells = []
        for i in range(3):
            for j, txt in enumerate(('Stock', '40', '11', 'Equity', '21')):
                cells.append(dc(i, j, txt, [50 * j, 10 * i, 50 * j + 35, 10 * i + 8]))
        c = dict(
            structure_model=dict(col=4, row=0, row_label='Stock Equity'),
            row_label='Stock Equity',
            col_header='2027',
            value='21',
            period='2027',
            unit='GBP',
        )
        grid.check_grid(dict(cells=cells), [c], [])
        self.assertEqual(c['row_label'], 'Equity')

    def test_fragment_of_year_or_label_is_not_a_measure(self):
        for text, v, col in [('2025 -2026', '-2026', 1), ('5 - 35%', '5', 0)]:
            c = dict(structure_model=dict(col=col, row=0), value=v, col_header='Count', unit=None)
            grid.check_grid(dict(cells=[dc(0, col, text)]), [c], [])
            self.assertTrue(c['financial_holds'])

    def test_count_and_physical_measure_never_override_money(self):
        for unit in ('USD million', 'percent'):
            c = dict(row_label='Output (tonnes)', col_header='Headcount', unit=unit)
            grid._infer_unit(c, [], '')
            self.assertEqual(c['unit'], unit)
        c = dict(row_label='Heat', col_header='2027', structure_model=dict(col=1))
        grid._infer_unit(c, [dc(1, 0, 'Heat (MWh)', [0, 0, 10, 10])], '')
        self.assertEqual(c['measure_unit'], 'MWh')

    def test_footers_and_notes_held(self):
        for text, v in [('Annual report', '2026'), ('Further discussion in Note', '11')]:
            c = dict(value=v, bbox_pt=[10, 950, 40, 960], row_label=text, association='table layout')
            grid.reconstruct([dict(cells=[c], rows=[])], None, [], (600, 1000))
            self.assertTrue(c['financial_holds'])

    def test_later_comparative_block_resets_period(self):
        rows = [
            dc(0, 1, 'Operations', head=True),
            dc(0, 2, 'Total 2025/26', head=True),
            dc(1, 1, '100'),
            dc(1, 2, '100'),
            dc(2, 1, 'Operations'),
            dc(2, 2, 'Total 2024/25 restated'),
            dc(3, 1, '50'),
            dc(3, 2, '50'),
        ]
        cells = [
            dict(
                structure_model=dict(row=i, col=1),
                col_header='Operations',
                row_label='Costs',
                unit='EUR',
                period=None,
                value=v,
            )
            for i, v in [(1, '100'), (3, '50')]
        ]
        grid.check_grid(dict(cells=rows), cells, [])
        self.assertEqual([c['period'] for c in cells], ['2025/26', '2024/25'])

    def test_notes_and_multiple_dates_prevent_fill(self):
        rows = [
            dc(0, 1, 'Costs', head=True),
            dc(0, 2, 'Total 2025/26', head=True),
            dc(0, 3, 'Total 2024/25', head=True),
            dc(1, 1, '45'),
        ]
        c = dict(structure_model=dict(row=1, col=1), col_header='Costs', row_label='Staff', value='45')
        grid.check_grid(dict(cells=rows), [c], [])
        self.assertFalse(c.get('period'))


class HeaderBoundaries(unittest.TestCase):
    @staticmethod
    def example(cells, row, col, label='Fees', head='Cost', value='75', model_label=None, model_head=None):
        c = dict(
            structure_model=dict(
                col=col, row=row, row_label=model_label or label, col_header=model_head or head
            ),
            row_label=label,
            col_header=head,
            value=value,
            period=None,
        )
        grid.check_grid(dict(cells=cells), [c], [])
        return c

    def test_subtotal_does_not_own_following_staff_row(self):
        rows = [
            dict(dc(0, 0, 'Recruitment'), row_section=True),
            dc(1, 0, 'Total Recruitment'),
            dc(1, 1, '30'),
            dc(2, 0, 'Engineering'),
            dc(2, 1, '75'),
        ]
        self.assertNotIn('row_group', self.example(rows, 2, 1, 'Engineering'))

    def test_bounded_movement_retains_balance_context(self):
        rows = [
            dict(dc(0, 0, 'Depreciation'), row_section=True),
            dc(1, 0, 'At 1 January 2021'),
            dc(2, 0, 'Charge'),
            dc(2, 1, '75'),
            dc(3, 0, 'At 31 December 2021'),
        ]
        self.assertEqual(self.example(rows, 2, 1, 'Charge')['row_group'], 'Depreciation')

    def test_year_below_total_and_another_year_in_separate_tier(self):
        rows = [
            dc(0, 1, 'Cost', head=True),
            dc(0, 2, 'Total', head=True),
            dc(1, 2, '2025/26', head=True),
            dc(2, 1, '75'),
        ]
        self.assertEqual(self.example(rows, 2, 1)['period'], '2025/26')
        rows.append(dc(0, 3, '2024/25', head=True))
        self.assertIsNone(self.example(rows, 2, 1)['period'])

    def test_repeated_percentile_comparatives(self):
        rows = [
            dc(0, 0, '2022-23'),
            dc(0, 1, 'Median', head=True),
            dc(0, 2, 'Upper', head=True),
            dc(1, 1, '75'),
            dc(2, 0, '2021-22'),
            dc(2, 1, 'Median'),
            dc(2, 2, 'Upper'),
            dc(3, 1, '75'),
        ]
        self.assertEqual([self.example(rows, i, 1)['period'] for i in [1, 3]], ['2022/23', '2021/22'])

    def test_differentiate_id_from_amount(self):
        rows = [dc(0, 1, '(00072152)')]
        self.assertTrue(self.example(rows, 0, 1, 'Firm', None, '(00072152)')['financial_holds'])
        self.assertNotIn(
            'financial_holds', self.example([dc(0, 1, '(450000)')], 0, 1, 'Firm', None, '(450000)')
        )

    def test_hold_mixed_successive_company_labels(self):
        rows = [dc(0, 0, 'Foundation Trust'), dc(1, 0, 'Ocean Limited'), dc(1, 1, '75')]
        c = self.example(rows, 1, 1, 'Trust Ocean Limited', 'Purchases', model_label='Ocean Limited')
        self.assertTrue(c['financial_holds'])
        self.assertNotIn('financial_holds', self.example(rows, 1, 1, 'Ocean Limited', 'Purchases'))

    def test_identical_dates_can_cross_spanner_boundary(self):
        rows = [
            dc(0, 1, 'Cost', [0, 0, 50, 10], True, 3),
            dc(0, 3, 'Net assets', [160, 0, 185, 10], True, 5),
            dc(1, 1, '1 January 2026', [10, 15, 40, 25], True),
            dc(1, 2, 'Charges', head=True),
            dc(1, 3, '31 December 2026', [100, 15, 135, 25], True),
            dc(1, 4, '31 December 2026', [160, 15, 195, 25], True),
            dc(2, 3, '75'),
            dc(2, 4, '95'),
        ]
        self.assertTrue(self.example(rows, 2, 3)['financial_holds'])
        self.assertNotIn('financial_holds', self.example(rows, 2, 4, value='95'))

    def test_unit_requires_exact_own_header_or_explicit_row_currency(self):
        rows = [dc(0, 1, '75')]
        self.assertEqual(self.example(rows, 0, 1, model_head='Cost £000')['unit'], 'GBP thousand')
        self.assertEqual(self.example(rows, 0, 1, label='Remuneration (£)', head='Median')['unit'], 'GBP')
        for head in ('Cost per £000', 'Expenses £000', 'Cost £000 USD', 'Cost £100'):
            self.assertFalse(self.example(rows, 0, 1, model_head=head).get('unit'))

    def test_shared_word_does_not_excuse_previous_company_fragment(self):
        rows = [dc(0, 0, 'Acme Holdings party'), dc(1, 0, 'Ocean Limited related party'), dc(1, 1, '75')]
        c = self.example(
            rows,
            1,
            1,
            'Holdings party Ocean Limited related',
            'Revenue',
            model_label='Ocean Limited related party',
        )
        self.assertTrue(c['financial_holds'])

    def test_opening_stock_on_wrapped_line_is_not_a_flow(self):
        rows = [
            dict(dc(0, 0, 'Valuation at 1 April 2021 - brought'), row_section=True),
            dc(1, 0, 'forward'),
            dc(1, 1, '75'),
            dc(2, 0, 'Additions'),
            dc(2, 1, '8'),
            dc(3, 0, 'Valuation at 31 March 2022'),
        ]
        self.assertEqual(self.example(rows, 1, 1, 'forward')['period'], '1 April 2021')
        self.assertEqual(self.example(rows, 2, 1, 'Additions', value='8')['period'], '2021/22')

    def test_opening_date_injected_into_movement_heading(self):
        rows = [
            dc(0, 0, 'Balance at 1 January 2023'),
            dc(1, 0, 'Adjustments'),
            dc(1, 1, '75'),
            dc(2, 0, 'At 31 December 2023'),
        ]
        self.assertTrue(
            self.example(rows, 1, 1, 'Adjustments', '1 January 2023 Costs', model_head='Costs 2,000')[
                'financial_holds'
            ]
        )

    def test_interim_date_does_not_reset_rollforward(self):
        rows = [
            dc(0, 0, 'At 1 January 2023'),
            dc(1, 0, 'Exchange differences'),
            dc(1, 1, '75'),
            dc(2, 0, 'Dividend for the six months ended 30 June 2023'),
            dc(3, 0, 'At 31 December 2023'),
        ]
        self.assertEqual(self.example(rows, 1, 1, 'Exchange differences')['period'], '2023')

    def test_attendance_mark_is_not_an_amount(self):
        self.assertTrue(
            self.example([dc(1, 1, '✓'), dc(2, 1, '-')], 2, 1, 'Person', 'Meeting', '-')['financial_holds']
        )

    def test_explicit_unit_column_beats_an_inferred_count(self):
        c = self.example([dc(1, 1, 'cubic metres'), dc(1, 2, '75')], 1, 2, 'Water', '2026')
        self.assertEqual(c['measure_unit'], 'cubic metres')


class StackedHeadings(unittest.TestCase):
    def test_skip_opening_balance_but_stop_at_other_aligned_data(self):
        cols = [{'right': 100}, {'right': 200}]
        for text, opening in [('At 1 October', True), ('Sector 7 exports', False)]:
            b = {'words': [word(text, 0, 43), word('7,891', 60, 100), word('1,236', 160, 200)]}
            self.assertTrue(t._aligned_data_band(b, cols))
            self.assertEqual(t._opening_row(b), opening)

    def test_previous_note_cannot_supply_tier_of_heading(self):
        cells = [
            dc(0, 0, 'Office'),
            dc(0, 1, 'Obsolete'),
            dc(0, 2, '90'),
            dc(1, 0, 'Note 8 New balances'),
            dc(1, 1, '2025/26 Previously'),
            dc(2, 1, 'stated'),
            dc(3, 0, 'Receipts'),
            dc(3, 1, '18'),
        ]
        self.assertEqual(t.model_labels(dict(cells=cells), cells[-1])[1], '2025/26 Previously stated')

    def test_same_balance_dates_cannot_collapse_across_scopes(self):
        rows = {
            0: [dc(0, 0, 'Cost'), dc(0, 1, '£000')],
            1: [dc(1, 0, 'At 1 July 2025')],
            2: [dc(2, 0, 'Transfers')],
            3: [dc(3, 0, 'At 30 June 2026')],
            4: [dc(4, 0, 'Depreciation')],
            5: [dc(5, 0, 'At 1 July 2025')],
            6: [dc(6, 0, 'Charge')],
            7: [dc(7, 0, 'At 30 June 2026')],
            8: [dc(8, 0, 'Note 7 New section')],
            9: [dc(9, 0, 'At 30 June 2026')],
        }
        scopes = grid.balance_sections(rows, {4: 'Depreciation'}, grid.scoped_periods(rows))
        self.assertEqual(
            scopes, {1: 'Cost', 2: 'Cost', 3: 'Cost', 5: 'Depreciation', 6: 'Depreciation', 7: 'Depreciation'}
        )


class HoldoutRisks(unittest.TestCase):
    def check(self, must_hold=True, previous=(), **fields):
        c = dict(
            value='17',
            row_label='Equipment',
            col_header='2026',
            unit='EUR',
            unit_basis='table title or header',
        )
        c.update(fields)
        grid.check_amount_context(c, previous)
        self.assertEqual(bool(c.get('financial_holds')), must_hold)
        self.assertEqual(c['value'], fields.get('value', '17'))

    def test_band_currency_is_not_a_count_unit(self):
        self.check(row_label='€40,000 – €65,000')
        self.check(
            False, row_label='€40,000 – €65,000', col_header='Expense €000', unit_basis='column header'
        )
        self.check(False, row_label='€40,000 – €65,000', unit='percent', value='17%')

    def test_explicit_note_header_wins_despite_mixed_column(self):
        self.check(col_header='Notes', value='13(b)')
        self.check(col_header='Note', value='17')
        self.check(False, col_header='Notes payable')

    def test_share_rows_cannot_inherit_statement_scale(self):
        self.check(row_label='Diluted (EUR)', unit='EUR thousand', previous=[dc(0, 0, 'Profit per share')])
        self.check(
            row_label='Basic',
            unit='EUR million',
            layout_reading=dict(row_label='Earnings per ordinary share Basic'),
        )
        self.check(False, row_label='Basic', unit='EUR', previous=[dc(0, 0, 'Earnings per share')])
        self.check(False, row_label='Basic pay', unit='EUR thousand')

    def test_repeated_heading_fragment_needs_review(self):
        self.check(col_header='Domestic sales Intercompany exports €000 Domestic sales')
        self.check(False, col_header='Domestic sales €000')

    def test_wrapped_previous_balance_has_one_date(self):
        rows = [
            dict(dc(0, 0, 'Accumulated cost at 1 July 2022 - as previously'), row_section=True),
            dc(1, 0, 'reported'),
            dc(1, 1, '400'),
            dc(2, 0, 'Additions'),
            dc(2, 1, '80'),
            dc(3, 0, 'At 30 June 2023'),
        ]
        self.assertEqual(
            HeaderBoundaries.example(rows, 1, 1, 'reported', value='400')['period'], '1 July 2022'
        )
        self.assertEqual(HeaderBoundaries.example(rows, 2, 1, 'Additions', value='80')['period'], '2022/23')

    def test_unmatched_parenthesis_is_never_silently_positive(self):
        self.check(value='590)')
        self.check(value='(590')
        self.check(False, value='(590)')


class AdjacentData(unittest.TestCase):
    def band(self, **changes):
        label = '€42,001 – €67,000'
        c = dict(
            row_label=label, value='28', col_header='2025/26', unit='EUR',
            unit_basis='table title or header', column_alignment='by_x_position',
            structure_model=dict(row_label=label, col_header='2025/26'),
            layout_reading=dict(col_header='2025/26'),
        )
        c.update(changes)
        grid.check_amount_context(c)
        return c

    def test_aligned_years_do_not_turn_band_counts_into_cash(self):
        c = self.band()
        self.assertIsNone(c['unit'])
        self.assertIn('range label', c['unit_basis'])
        self.assertNotIn('financial_holds', c)
        self.assertEqual(c['value'], '28')

    def test_no_silent_override_when_a_caption_or_column_conflicts(self):
        for changes in (dict(layout_reading={}), dict(layout_reading=dict(col_header='2022/23')),
                        dict(column_alignment='by_position'), dict(table_title='Cost in EUR'),
                        dict(unit='EUR thousand'), dict(col_header='Invoices')):
            with self.subTest(changes=changes):
                self.assertTrue(self.band(**changes)['financial_holds'])

    def test_previous_year_marker_cannot_be_appended_to_label(self):
        for marker in ('n/a', 'Not applicable', 'N / A'):
            row = [dc(2, 0, 'Turbines'), dc(2, 1, marker), dc(2, 2, '75')]
            c = HeaderBoundaries.example(row, 2, 2, 'Turbines ' + marker)
            self.assertIn('another column', ' '.join(c['financial_holds']))
            self.assertEqual(c['value'], '75')

    def test_literal_stub_and_unrelated_marker_are_not_conflicts(self):
        for stub, earlier in [('N/A responses', '14'), ('Turbines', 'N/A')]:
            row = [dc(2, 0, stub), dc(2, 1, earlier), dc(2, 2, '75')]
            c = HeaderBoundaries.example(row, 2, 2, stub)
            self.assertFalse(c.get('financial_holds'))


class FinancialAttribution(unittest.TestCase):
    def test_repeated_breakdown_after_year_end_is_not_next_year_movement(self):
        labels = ['At 31 December 2021', 'By location', 'By customer', 'Movement',
                  'At 31 December 2022', 'By location', 'By customer']
        periods = grid.scoped_periods({i: [dc(i, 0, a)] for i, a in enumerate(labels)})
        self.assertNotIn(1, periods)
        self.assertNotIn(2, periods)
        self.assertEqual(periods[3][0], '2022')

    def test_zero_suffix_cannot_be_lost_from_currency(self):
        for unit, head, held in [('EUR', "EUR equivalent '000", True),
                                 ('EUR thousand', 'EUR equivalent ’000', False),
                                 ('GBP', 'GBP', False)]:
            c = dict(value='4,435', unit=unit, col_header=head)
            grid.check_amount_context(c)
            self.assertEqual(bool(c.get('financial_holds')), held)

    def test_carrying_value_cannot_share_undiscounted_heading(self):
        for head, held in [('Undiscounted cash flows, carrying value', True),
                           ('Carrying amount at 31 December', False),
                           ('Contractual undiscounted cash outflows, total', False)]:
            c = dict(value='4,435', col_header=head)
            grid.check_amount_context(c)
            self.assertEqual(bool(c.get('financial_holds')), held)

    def test_separate_note_identifier_outside_wrapped_stub(self):
        cells = [dc(0, 1, 'Notes', head=True), dc(1, 0, 'Prior distribution'),
                 dc(2, 1, '15(a)'), dc(2, 2, '75')]
        bad = HeaderBoundaries.example(cells, 2, 2, 'Prior 15(a)')
        self.assertIn('note column', ' '.join(bad['financial_holds']))
        self.assertNotIn('financial_holds', HeaderBoundaries.example(cells, 2, 2, 'Prior distribution'))

    def test_separately_named_descriptor_is_not_the_company_name(self):
        row = [dc(0, 1, 'Registration', head=True), dict(dc(1, 0, 'Example Ltd'), row_header=True),
               dc(1, 1, 'Denmark'), dc(1, 2, '75')]
        bad = HeaderBoundaries.example(row, 1, 2, 'Example Ltd Denmark')
        self.assertEqual(bad['row_label'], 'Example Ltd')
        self.assertEqual(bad['row_label_as_read'], 'Example Ltd Denmark')
        self.assertEqual(bad['row_descriptors'], [dict(column=1, heading='Registration', text='Denmark')])
        self.assertNotIn('financial_holds', HeaderBoundaries.example(row, 1, 2, 'Example Ltd'))
        self.assertNotIn('financial_holds', HeaderBoundaries.example(row[1:], 1, 2, 'Example Ltd Denmark'))

    def test_units_and_unknown_columns_do_not_get_stripped(self):
        for title in ('Unit', 'Note', '2024', 'Price £000', ''):
            row = [dc(0, 1, title, head=True), dict(dc(1, 0, 'Water'), row_header=True),
                   dc(1, 1, 'litres'), dc(1, 2, '75')]
            self.assertEqual(HeaderBoundaries.example(row, 1, 2, 'Water litres')['row_label'], 'Water litres')

    def test_two_descriptor_columns_stay_ordered_with_their_names(self):
        row = [dc(0, 1, 'Region', head=True), dc(0, 2, 'Method', head=True),
               dict(dc(1, 0, 'Equities'), row_header=True),
               dc(1, 1, 'West'), dc(1, 2, 'Comparable firms'), dc(1, 3, '75')]
        c = HeaderBoundaries.example(row, 1, 3, 'Equities West Comparable firms')
        self.assertEqual(c['row_label'], 'Equities')
        self.assertEqual([(d['heading'], d['text']) for d in c['row_descriptors']],
                         [('Region', 'West'), ('Method', 'Comparable firms')])
        self.assertNotIn('row_descriptors', HeaderBoundaries.example(row, 1, 3, 'Equities West Extra'))
