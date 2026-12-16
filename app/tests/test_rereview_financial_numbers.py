"""Synthetic financial tables and graph regression cases, no API clients."""
from decimal import Decimal
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'pipeline'))
import pypdfium2 as pdfium
import test_answer_graph as fixture
from admin.inventory import pdf_content
from answer_graph.checks import (amount_matches, calculate, canonical_unit, fact,
                                 interpretation_supported, verify_fact)
from financial_numbers import numeric_value, table_contexts, unit_of
import t1_text_layer as reader


class FinancialGraph(unittest.TestCase):
    def graph(self, values, expression='a+b', readings=None):
        case=fixture.AnswerGraph()
        case.setUp()
        self.addCleanup(case.doCleanups)
        c=case.c
        for i,(value,unit) in enumerate(values,1):
            c.rows['a'+str(i)].update(value=value,unit=unit,text=f'Indicator {i} {value}')
        c.proposal['calculations'][0]['expression']=expression
        observed=iter((readings or values)*4)
        original=c.request
        def request(role,*args,**kwargs):
            if role!='VISION_MODEL':return original(role,*args,**kwargs)
            value,unit=next(observed)
            return dict(value=value,unit=unit,row='Sales',column='Current',period='',usable=True)
        c.request=request
        return case.graph()

    def test_never_add_ambiguous_or_different_currencies(self):
        self.assertEqual(unit_of('$ million'),'$ million')
        self.assertEqual(unit_of('US$ million'),'USD million')
        self.assertEqual(unit_of('C$ million'),'CAD million')
        for left,right in [('$','US$'),('C$','US$'),('¥','JPY'),('kr','DKK'),('R','ZAR'),('A$','HK$'),('Rs','INR'),('GBp','GBP')]:
            with self.subTest(left=left,right=right):
                units=[(v,u+' million') for v,u in [('10',left),('5',right)]]
                result=self.graph([(v,unit_of(u)) for v,u in units],readings=units)
                self.assertNotEqual(result['status'],'VERIFIED')
                self.assertFalse(result['derived'])
        # Also cover the exact old stored labels from the reviewer fixture,
        # before a bare dollar was preserved by extraction.
        legacy=self.graph([('10','USD million'),('5','USD million')],
                          readings=[('10','$ million'),('5','US$ million')])
        self.assertFalse(legacy['derived'])
        # A single table can preserve the printed currency without inventing an ISO code.
        same=self.graph([('10','$ million'),('5','$ million')])
        self.assertEqual(same['derived']['D1']['unit'],'$ million')
        self.assertNotEqual(legacy['status'],'VERIFIED')

    def test_unambiguous_and_mixed_notation(self):
        def euros(a,b):return [(a,'EUR million'),(b,'EUR million')]
        for a,b,want in [('1.234,5','2,345','1236.845'),('3,1','8,321','11.421'),
                         ('12,5','3,4','15.9'), ('3.1','8,321','8324.1'),
                         ('1,234.5','2.345','1236.845')]:
            with self.subTest(a=a,b=b):
                result=self.graph(euros(a,b))
                self.assertEqual(result['status'],'VERIFIED',result['held_back'])
                self.assertEqual(result['derived']['D1']['value'],want)
        result=self.graph(euros('1.234,5','2,345'),'a/b*100')
        self.assertEqual(result['derived']['D1']['value'],'52643.92')
        for a,b in [('2,345','3'), ('2.345','3'), ('2.34','3,6')]:
            with self.subTest(a=a,b=b):
                result=self.graph(euros(a,b))
                self.assertFalse(result['derived'])
                self.assertNotEqual(result['status'],'VERIFIED')
        for symbol in [',','.']:
            self.assertFalse(amount_matches(dict(value='2'+symbol+'345',unit='EUR'),
                                            dict(value='2345',unit='EUR')))

    def test_table_context_isolated_and_source_bound(self):
        cells=[dict(table=t,document_id='source',kind='cell',value=v,unit='EUR',
                    row='Sales',column='Current',period='') for t,v in
               [('B','2,345'),('B','1.234,5'),('A','2,345'),('A','1,234.5')]]
        contexts=table_contexts(cells)
        self.assertEqual(contexts['A']['decimal'],'.')
        self.assertEqual(contexts['B']['decimal'],',')
        self.assertEqual(contexts['B']['currency'],'EUR')
        results=[]
        for cell in (cells[0],cells[2]):
            f=fact(cell,{},None,dict(outcome='page_checked',reading=cell))
            results.append(calculate({'F1':f},'a',{'a':'F1'})['result'])
        self.assertEqual(results,['2.345','2345'])
        other=dict(cells[0],table='C',numeric_context=None)
        f=fact(other,{},None,dict(outcome='page_checked',reading=other))
        self.assertRaises(ValueError,calculate,{'a':f},'a',{'a':'a'})

    def test_currency_labels_and_signs(self):
        for printed,want in [('Rs. in lakhs','Rs lakh'),('GBp','GBX'),('CA$','CAD'),
                             ('AU$','AUD'),('Rp','IDR'),('Indian rupees','INR'),('₹ in crore','INR crore'),
                             ('MSEK','SEK million'),('TSEK','SEK thousand'),
                             ('Mrd. EUR','EUR billion'),('Mio. EUR','EUR million'),
                             ('Millions of yen','JPY million'),('R million','R million'),
                             ('rand','ZAR'),('ZAR','ZAR'),('$ in thousands','$ thousand')]:
            with self.subTest(printed=printed):
                self.assertEqual(unit_of(printed),want)
                self.assertEqual(canonical_unit(printed),want)
        self.assertEqual(numeric_value('–1,234'),Decimal('-1234'))
        self.assertEqual(numeric_value('R13 473'),Decimal('13473'))
        self.assertNotEqual(canonical_unit('USD million per share'),canonical_unit('USD million'))

    def test_difference_in_points_and_no_implicit_percentage_addition(self):
        operands=[('12.5%','percent'),('11.5%','percent')]
        result=self.graph(operands,'a-b')
        self.assertEqual(result['status'],'VERIFIED')
        self.assertEqual(result['derived']['D1']['unit'],'percentage points')
        self.assertEqual(Decimal(result['derived']['D1']['value']),1)
        self.assertFalse(self.graph(operands)['derived'])

    def test_each_interpretation_guard_independently(self):
        self.assertTrue(interpretation_supported('annual revenue fell','The annual revenue fell.'))
        for text in ('Revenue fell by half','Sales trebled','A dozen items','A third of profits'):
            self.assertFalse(interpretation_supported(text,text))
        for statement,quote in [('Profit rose and revenue fell','Profit fell and revenue rose'),
                                ('Asia declined','Asia increased and Europe declined'),
                                ('the dividend was approved','the dividend was not approved'),
                                ('approved','not approved'),('sales declined','sales rose')]:
            self.assertFalse(interpretation_supported(statement,quote))
        for prefix in ('We withdrew','We dispute','The company denies'):
            self.assertFalse(interpretation_supported('approval of the budget',prefix+' approval of the budget.'))
        with self.assertRaisesRegex(ValueError,'context'):
            fact(dict(kind='message',text='The transfer was not approved.'),
                 dict(quote='approved',interpretation='approved'),None)

    def test_contested_check_independent_of_sentence_guard(self):
        for state in ('overridden','uncertain'):
            with self.assertRaisesRegex(ValueError,'superseded or uncertain'):
                fact(dict(kind='text_section', text='Policy accepted.', acts=[dict(span=[0,15],state=state)]),
                     dict(quote='Policy accepted.',interpretation='Policy accepted'),None)


class IndependentNativeAmounts(unittest.TestCase):
    def test_real_pdf_word_grouping_and_independent_inventory(self):
        from test_process_email import text_pdf
        for raw in ['R450','US$450','C$450','R$450','HK$450','Rs.450','Rp400','CA$450','GBp450','R13 473',
                    '1 234','1 234 567','USD450','1.234,56','1,23,456','350%']:
            with self.subTest(raw=raw),tempfile.TemporaryDirectory() as temp:
                run=Path(temp)
                doc=text_pdf([[(60,100,'Financial table',11),(60,150,'Sales',11),
                               (330,150,raw,11),(60,175,'Costs',11),(330,175,raw,11)]])
                (run/'admitted').mkdir()
                (run/'admitted/source.pdf').write_bytes(doc)
                (run/'receipts').mkdir()
                with pdfium.PdfDocument(doc) as pdf:
                    page=pdf[0]
                    try:words,text,size=reader.page_words(page)
                    finally:page.close()
                page=reader.classify(1,dict(ink_fraction=.05),words,text,size,[])
                chunks,cells,_,summary=reader.build_chunks({1:page},'Report')
                self.assertEqual([c['value'] for c in cells],[raw,raw])
                self.assertIn('p001_t1',summary['numeric_contexts'])
                (run/'receipts/t1_text_layer.json').write_text(json.dumps(
                    dict(value_inventory_version=3,numeric_contexts=summary['numeric_contexts'])))
                errors=[]
                def compare(stage,item,source,expected,actual,*args):
                    if sorted(expected)!=sorted(actual):errors.append(item)
                with patch.object(reader,'build_table',side_effect=AssertionError('circular')):
                    pdf_content(compare,run,[page],{},cells,chunks)
                    self.assertFalse(errors)
                    pdf_content(compare,run,[page],{},cells[:1],chunks)
                    self.assertIn('positioned values',errors)

    def test_wide_column_gap_never_merges_three_digits(self):
        words=[dict(text='5',x0=12,x1=18,y0=1,y1=12),dict(text='123',x0=65,x1=83,y0=1,y1=12)]
        self.assertEqual(reader.financial_words(dict(words=words,h=11)),words)
