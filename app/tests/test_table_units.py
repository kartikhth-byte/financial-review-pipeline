"""Offline unit-association regressions from the report's mixed-unit tables."""
import json
from pathlib import Path
import tempfile
import unittest

from test_correctness import fixture, function, invoke, write


class TableUnitTests(unittest.TestCase):
    def setUp(self):
        ns = {}
        self.unit = function('unit_of', 'c1_label_chunk.py', ns)
        self.default = function('default_unit_of', 'c1_label_chunk.py', ns)
        self.cell = function('cell_unit', 'c1_label_chunk.py', ns)

    def test_scale_labels_and_flattened_footnotes(self):
        for label, expected in [
            ('In £ bn', 'GBP billion'), ('£ billions', 'GBP billion'),
            ('£millions', 'GBP million'), ('£ millions', 'GBP million'),
            ("£ '000", 'GBP thousand'), ('£’000', 'GBP thousand'),
            ('£’000s', 'GBP thousand'), ('£000', 'GBP thousand'),
            ('Maximum exposure £m94 > March 2025', 'GBP million'),
            ('Exposure £bn12', 'GBP billion'), ('2024-25 £', 'GBP'),
            ('£0000', None), ('£000.5', None), ('£000,500', None),
            ('£miles', None), ('£m94x', None), ('£m94.5', None),
        ]:
            with self.subTest(label=label):
                self.assertEqual(self.unit({'columns': [label]}), expected)

    def test_fields_do_not_join_and_mixed_units_have_no_default(self):
        for table in [
            {'columns': ['2024-25 £', '2023-24 £', 'Movement %']},
            {'unit_text': '£m', 'columns': ['Movement %']},
            {'columns': ['£m', '£bn']},
        ]:
            self.assertIsNone(self.unit(table))
        self.assertEqual(self.unit({'columns': ['2024-25 £', 'Movement']}), 'GBP')
        self.assertEqual(self.unit({'title': '2024-25 £', 'stub_header': 'Movement'}), 'GBP')

    def test_currency_and_percent_are_scoped_to_column_or_value(self):
        table = {'unit': None}
        for header, value, expected in [
            ('2024-25 £', '55,598', 'GBP'),
            ('2023-24 £', '54,012', 'GBP'),
            ('Movement %', '2.9%', 'percent'),
            ('Movement %', '-35.2', 'percent'),
            ('2024-25 £000', '195–200', 'GBP thousand'),
            ('2024-25', '£39,040', 'GBP'),
            ('2024-25', '(£39,040)', 'GBP'),
            ('2024-25', '-£39,040', 'GBP'),
        ]:
            with self.subTest(header=header, value=value):
                self.assertEqual(self.cell({'col_header': header, 'value': value}, table), expected)
        self.assertIsNone(self.cell({'col_header': 'Amount £m or £bn', 'value': '12'}, {'unit': 'GBP million'}))

    def test_quantiles_are_not_percentage_units(self):
        for h in ['2024-25 > Lower Quartile (25%)', 'Median (50%)', 'Upper Quartile (75%)', 'Percentile (95 %)']:
            with self.subTest(header=h):
                self.assertIsNone(self.unit({'columns': [h]}))
                self.assertEqual(self.cell({'col_header': h, 'row_label': 'Remuneration', 'value': '£39,040'}, {'unit': None}), 'GBP')
                self.assertEqual(self.cell({'col_header': h, 'row_label': 'Ratio', 'value': '5.4'}, {'unit': None}), 'ratio')
                self.assertIsNone(self.cell({'col_header': h, 'row_label': 'Remuneration', 'value': '39,040'}, {'unit': None}))

    def test_period_column_percent_is_not_a_numeric_percentage(self):
        for h in ['2024-25 %', '2024/25 %', '2024-2025 %', '2025 %',
                  'As at 31 March 2025 %', '31/03/2025 %', '2025-03-31 %',
                  'Departmental group > 2024-25 %']:
            with self.subTest(header=h):
                self.assertEqual(self.unit({'columns': [h]}), 'percent')
                self.assertEqual(self.cell({'col_header': h, 'value': '12.3'}, {'unit': None}), 'percent')
        for h in ['Median (50%)', 'Percentile (95 %)', 'Lower Quartile (25%)', 'Discount rate 5 %']:
            with self.subTest(header=h):
                self.assertIsNone(self.unit({'columns': [h]}))

    def test_date_and_description_columns_do_not_inherit_amount_units(self):
        table = {'unit': 'GBP million'}
        for leaf, value in [('Projected end date', 'Jun-2032'), ('Description', 'Guarantee expires in 2032.'), ('Project', 'Mortgage guarantees')]:
            self.assertIsNone(self.cell({'col_header': 'Maximum exposure £m94 > ' + leaf, 'value': value}, table))
        self.assertEqual(self.cell({'col_header': 'Maximum exposure £m94 > March 2025', 'value': '1,149'}, table), 'GBP million')
        self.assertEqual(self.cell({'col_header': 'Balance at reporting date (£m)', 'value': '1,149'}, table), 'GBP million')
        self.assertEqual(self.cell({'col_header': 'Expenditure to date (£bn)', 'value': '12'}, table), 'GBP billion')

    def test_currency_symbol_keeps_scale_and_explicit_value_scale_wins(self):
        for header, value, expected in [('2025 £m', '£12', 'GBP million'),
                                         ('2025 £m', '(£12)', 'GBP million'),
                                         ('2025 £m', '£12bn', 'GBP billion'),
                                         ('2025 £bn', '£12m', 'GBP million'),
                                         ('Movement %', '£12', None),
                                         ('Amount £m or £bn', '£12', None)]:
            with self.subTest(header=header, value=value):
                self.assertEqual(self.cell({'col_header': header, 'value': value}, {'unit': None}), expected)
        self.assertEqual(self.cell({'col_header': '2025', 'value': '£12'}, {'unit': 'GBP million'}), 'GBP million')
        self.assertEqual(self.cell({'col_header': 'Ratio %', 'row_label': 'Ratio', 'value': '12'}, {'unit': None}), 'percent')

    def test_global_declaration_survives_explicit_sibling_override(self):
        t = {'unit_text': 'In £m', 'stub_header': 'In £m',
             'columns': ['In £m', '2024-25 > Stake %', '2024-25 > Total net assets']}
        t['unit'] = self.unit(t); t['default_unit'] = self.default(t)
        self.assertIsNone(t['unit']); self.assertEqual(t['default_unit'], 'GBP million')
        self.assertEqual(self.cell({'col_header': t['columns'][1], 'value': '100'}, t), 'percent')
        self.assertEqual(self.cell({'col_header': t['columns'][2], 'value': '5,604'}, t), 'GBP million')

    def test_mixed_physical_and_currency_units_require_row_evidence(self):
        t = {'unit_text': "m3; £'000"}
        t.update(unit=self.unit(t), default_unit=self.default(t))
        self.assertIsNone(t['unit']); self.assertIsNone(t['default_unit'])
        for row in ['m3', 'm³', '$ m^{3} $']:
            self.assertEqual(self.cell({'row_label': row, 'value': '11,603'}, t), 'm3')
        self.assertIsNone(self.cell({'row_label': 'Water expenditure', 'value': '33'}, t))
        self.assertEqual(self.cell({'row_label': '000,£', 'value': '33'}, t), 'GBP thousand')
        self.assertIsNone(self.cell({'row_label': '000,£', 'value': 'Water expenditure'}, t))

    def test_currency_qualified_m3_is_a_footnote_not_volume(self):
        for label in ['£m3', '£ m3', 'Exposure £m3 > March 2025']:
            with self.subTest(label=label):
                self.assertEqual(self.unit({'columns': [label]}, candidates=True), {'GBP million'})
                self.assertEqual(self.unit({'columns': [label]}), 'GBP million')
        for label in ['m3', 'm³', '$ m^{3} $']:
            self.assertEqual(self.unit({'columns': [label]}, candidates=True), {'m3'})
        self.assertEqual(self.unit({'columns': ['£m3; m3']}, candidates=True), {'GBP million', 'm3'})
        self.assertIsNone(self.unit({'columns': ['£m3; m3']}))

    def test_displaced_r1_headers_keep_values_without_money_units(self):
        for row, value, header in [('In £m', '2024-25', ''), ('In £m', '2023-24', ''),
                                   ('£m', 'July 2025', ''), ('£m', 'January 2026', ''),
                                   ('', '£000', '2024-25'), ('', '%', 'Movement')]:
            with self.subTest(row=row, value=value):
                c = {'row_label': row, 'value': value, 'col_header': header, 'status': 'only_r1'}
                self.assertIsNone(self.cell(c, {'unit': 'GBP million'}))
                self.assertEqual(c['value'], value)

    def test_real_reconcile_and_chunk_keep_cell_units_and_values(self):
        tables = [
            (['2024-25 £', '2023-24 £', 'Movement %'], [('Salary and allowances', ['55,598', '54,012', '2.9%'])]),
            (['Lower Quartile (25%)', 'Median (50%)'], [('Remuneration', ['£39,040', '£55,800']), ('Ratio', ['5.4', '3.8'])]),
            (['Maximum exposure £m94 > March 2025', 'Maximum exposure £m94 > March 2024', 'Maximum exposure £m94 > Projected end date'], [('Mortgage guarantees', ['1,149', '949', 'Jun-2032'])]),
            (['2024-25 > Stake %', '2024-25 > Total net assets'], [('Bank of England', ['100', '5,604'])]),
        ]
        with tempfile.TemporaryDirectory() as d:
            run = Path(d); fixture(run)
            r1 = {'parsing_res_list': []}; r2 = {'blocks': [], 'tables': [], 'figures': []}
            for ti, (headers, rows) in enumerate(tables):
                html = '<table><tr><th>Item</th>' + ''.join('<th>' + h + '</th>' for h in headers) + '</tr>'
                for label, values in rows:
                    html += '<tr><td>' + label + '</td>' + ''.join('<td>' + v + '</td>' for v in values) + '</tr>'
                html += '</table>'
                r1['parsing_res_list'].append({'block_id': ti, 'block_label': 'table', 'block_bbox': [0, ti*100, 500, (ti+1)*100], 'block_content': html})
                r2['tables'].append({'block_id': f'b{ti}', 'columns': [{'col_id': f'c{ci}', 'header_path': h.split(' > ')} for ci, h in enumerate(headers)],
                                     'rows': [{'row_id': f'r{ri}', 'label': label} for ri, (label, _) in enumerate(rows)],
                                     'cells': [{'row_id': f'r{ri}', 'col_id': f'c{ci}', 'raw': value} for ri, (_, values) in enumerate(rows) for ci, value in enumerate(values)]})
                if ti == 3: r2['tables'][-1]['unit_text'] = 'In £m'
            write(run/'raw/reader1_paddle/p001.json', r1)
            write(run/'raw/reader2_sonnet/p001.json', r2)
            for script, args in [('b1_reconcile.py', ['--run', run, '--out', run/'stageB']),
                                 ('c1_label_chunk.py', ['--run', run, '--recon', run/'stageB', '--out', run/'stageC'])]:
                result = invoke(script, *args)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            canonical = [json.loads(l) for l in (run/'stageB/canonical/cells.jsonl').read_text().splitlines()]
            cells = [json.loads(l) for l in (run/'stageC/cells_labeled.jsonl').read_text().splitlines()]
            self.assertEqual([(x['table'], x['row_index'], x['col_index'], x['value']) for x in cells],
                             [(x['table'], x['row_index'], x['col_index'], x['value']) for x in canonical])
            expected = {'p001_t1': ['GBP', 'GBP', 'percent'], 'p001_t2': ['GBP', 'GBP', 'ratio', 'ratio'], 'p001_t3': ['GBP million', 'GBP million', None], 'p001_t4': ['percent', 'GBP million']}
            for table, units in expected.items():
                selected = sorted([c for c in cells if c['table'] == table], key=lambda c: (c['row_index'], c['col_index']))
                self.assertEqual([c['unit'] for c in selected], units)
                for c in selected:
                    self.assertEqual(c['cell_id'], f"{table}_r{c['row_index']}_c{c['col_index']}")
            chunks = [json.loads(l) for l in (run/'stageC/chunks.jsonl').read_text().splitlines()]
            row_chunks = [c for c in chunks if c['kind'] == 'table_row']
            for table in ['p001_t1', 'p001_t3']:
                self.assertIsNone(next(c for c in row_chunks if c['table'] == table)['unit'])
            ratio = next(c for c in row_chunks if c['table'] == 'p001_t2' and c['row_label'] == 'Ratio')
            self.assertEqual(ratio['unit'], 'ratio')
            self.assertIn('unit: ratio', ratio['text'])
            self.assertNotIn('unit: percent', ratio['text'])

    def test_r1_only_residue_through_real_reconcile_and_chunk(self):
        html_tables = [
            '<table><tr><td>Reserves</td><td></td><td></td></tr><tr><td>In £m</td><td>2024-25</td><td>2023-24</td></tr></table>',
            '<table><tr><td>EU Sanctions not renewed in:</td><td></td><td></td></tr><tr><td>£m</td><td>July 2025</td><td>January 2026</td></tr><tr><td>Cash inflow</td><td>1</td><td>2</td></tr></table>',
            '<table><tr><th></th><th></th><th>2017-18</th><th>2021-22</th></tr><tr><td>$ m^{3} $</td><td>Water consumption</td><td>11,603</td><td>3,997</td></tr><tr><td>000,£</td><td>Water expenditure</td><td>33</td><td>18</td></tr></table>',
            '<table><tr><th></th><th>2024-25</th><th>2023-24</th></tr><tr><td></td><td>£000</td><td>£000</td></tr><tr><td>Pay</td><td>100</td><td>90</td></tr></table>',
        ]
        with tempfile.TemporaryDirectory() as d:
            run = Path(d); fixture(run)
            write(run/'raw/reader1_paddle/p001.json', {'parsing_res_list': [
                {'block_id': i, 'block_label': 'table', 'block_bbox': [0, i*100, 500, (i+1)*100], 'block_content': html}
                for i, html in enumerate(html_tables)]})
            write(run/'raw/reader2_sonnet/p001.json', {'blocks': [{'id': 'b1', 'type': 'paragraph', 'text': 'No table extraction available.'}], 'tables': [], 'figures': []})
            for script, args in [('b1_reconcile.py', ['--run', run, '--out', run/'stageB']),
                                 ('c1_label_chunk.py', ['--run', run, '--recon', run/'stageB', '--out', run/'stageC'])]:
                result = invoke(script, *args)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            cells = [json.loads(l) for l in (run/'stageC/cells_labeled.jsonl').read_text().splitlines()]
            expected = {'2024-25': None, '2023-24': None, 'July 2025': None, 'January 2026': None,
                        '£000': None, 'Water expenditure': None, '11,603': 'm3', '3,997': 'm3', '33': 'GBP thousand', '18': 'GBP thousand'}
            seen = set()
            for c in cells:
                if c['value'] in expected:
                    seen.add(c['value']); self.assertEqual(c['unit'], expected[c['value']], c)
            self.assertEqual(seen, set(expected))


if __name__ == '__main__': unittest.main()
