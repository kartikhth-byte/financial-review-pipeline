import unittest
from decimal import Decimal
from test_correctness import FakeDB,numval
import verification as V
from claim_context import numeric_value
from answer_precision import two_decimal_places

class ClaimContextTests(unittest.TestCase):
    def setUp(self):self.db=FakeDB()
    def check(self,statement,kind='qualitative',value=None,unit=None,sources=None,calcs=None):
        a={'answer':statement,'claims':[{'statement':statement,'kind':kind,'value':value,'unit':unit,'sources':sources or ['M1']}]}
        return V.verify(a,self.db,calcs or {},numval)
    def test_supported_dates_and_periods_are_context_not_money(self):
        self.db.messages['M1']='2026-12-03T10:00:00+00:00: use restated 2023-24 for the year ended 31 March 2025.'
        self.assertTrue(self.check('The 3 December 2026 instruction uses restated 2023-24 for the year ended 31 March 2025.')[0])
        self.assertFalse(self.check('The year ended 31 March 2026.')[0])
        self.assertFalse(self.check('The 2022-23 comparatives are restated.')[0])
    def test_actual_undeclared_amount_is_still_rejected(self):
        self.db.messages['M1']='On 31 March 2025 the balance was £999 million.'
        self.assertFalse(self.check('On 31 March 2025 the balance was £999 million.')[0])
    def test_numbered_note_heading_is_source_bound(self):
        self.db.messages['M1']='[PDF page 215] 27. Prior period restatements\nThe input data changed.'
        self.assertTrue(self.check('Note 27 describes prior period restatements.')[0])
        self.assertFalse(self.check('Note 28 describes prior period restatements.')[0])
        self.db.messages['M1']='The total was 27. Prior period restatements were considered.'
        self.assertFalse(self.check('Note 27 describes prior period restatements.')[0])
    def test_page_reference_must_match_cited_source(self):
        self.db.cells['p144_t1_r0_c1']=('12','GBP million','two_readers','31 March 2025 > Group','Assets')
        self.assertTrue(self.check('At 31 March 2025 assets on physical PDF page 144 were £12 million.','reported','12','GBP million',['p144_t1_r0_c1'])[0])
        self.assertFalse(self.check('Assets on physical PDF page 143 were £12 million.','reported','12','GBP million',['p144_t1_r0_c1'])[0])
    def test_mixed_chart_units_are_checked_per_datapoint(self):
        self.db.chunks['figure:7:x']=('GDP: 1.3%\nExpenditure: £65bn',[],{'verification':'two_readers','datapoints':[{'label':'GDP','value':'1.3%','series':'2024-25'},{'label':'Expenditure','value':'£65bn','series':'2024-25'}]})
        self.assertTrue(self.check('GDP growth is 1.3%.','reported','1.3%','percent',['figure:7:x'])[0])
        self.assertTrue(self.check('Expenditure is £65bn.','reported','£65bn','GBP billion',['figure:7:x'])[0])
        self.assertFalse(self.check('Expenditure is 65%.','reported','65','percent',['figure:7:x'])[0])
        self.assertFalse(self.check('Expenditure is £65m.','reported','65','GBP million',['figure:7:x'])[0])

    def test_page_total_uses_complete_inventory_and_cited_page(self):
        self.db.pages=set(range(1,255))
        self.db.chunks['text_section:254:contact']=('Email finance@example.com.',[],{'verification':'two_readers','pages':[254]})
        for reference in ('physical PDF page 254 (of 254)', 'PDF page 254 of 254'):
            with self.subTest(reference=reference):
                statement=f'The email on {reference} is finance@example.com.'
                self.assertTrue(self.check(statement, sources=['text_section:254:contact'])[0])
                self.assertTrue(self.check(statement,'reported','finance@example.com',sources=['text_section:254:contact'])[0])
        for reference in ('physical PDF page 254 (of 255)', 'physical PDF page 253 (of 254)'):
            with self.subTest(reference=reference):
                ok,details=self.check(f'The email on {reference} is finance@example.com.',sources=['text_section:254:contact'])
                self.assertFalse(ok)
                self.assertTrue(any('reference not supported' in p for c in details for p in c['problems']))

    def test_page_total_rejects_missing_or_incomplete_inventory(self):
        self.db.chunks['text_section:3:contact']=('Email finance@example.com. The number 3 is printed here.',[],{'verification':'two_readers'})
        statement='The email on physical PDF page 3 (of 3) is finance@example.com.'
        for inventory in (set(),{1,3},{0,1,2},{2,3,4}):
            with self.subTest(inventory=inventory):
                self.db.pages=inventory
                self.assertFalse(self.check(statement,sources=['text_section:3:contact'])[0])

    def test_page_context_cannot_replace_email_or_hide_an_amount(self):
        self.db.pages=set(range(1,255))
        self.db.chunks['text_section:254:contact']=('Email finance@example.com.',[],{'verification':'two_readers'})
        statement='The email on physical PDF page 254 (of 254) is finance@example.com.'
        self.assertFalse(self.check(statement,'reported','254','physical PDF page',['text_section:254:contact'])[0])
        self.assertFalse(self.check(statement.replace('finance@example.com','other@example.com'),'reported','other@example.com',sources=['text_section:254:contact'])[0])
        self.assertFalse(self.check(statement+' There were 999 enquiries.',sources=['text_section:254:contact'])[0])
        # A real cited page does not establish existence of another cited id.
        self.assertFalse(self.check(statement,sources=['text_section:254:missing'])[0])
    def test_parenthesized_text_keeps_negative_sign(self):
        self.db.messages['M1']='The loss was (£12 million).'
        self.assertFalse(self.check('Loss 12 GBP million.','reported','12','GBP million')[0])
        self.assertTrue(self.check('Loss -12 GBP million.','reported','-12','GBP million')[0])
    def test_reported_email_and_deadline_require_exact_text(self):
        self.db.messages['M1']='Email finance@example.com. Deadline 8 December 2026, 16:00 IST.'
        self.assertTrue(self.check('Email finance@example.com.','reported','finance@example.com')[0])
        self.assertFalse(self.check('Email other@example.com.','reported','other@example.com')[0])
        self.assertTrue(self.check('Deadline 8 December 2026, 16:00 IST.','reported','8 December 2026, 16:00 IST')[0])
        self.assertFalse(self.check('Deadline 8 December 2026, 17:00 IST.','reported','8 December 2026, 17:00 IST')[0])

    def test_numeric_values_with_scale_suffixes(self):
        for s,want in [('£65bn','65'),('-£12.5m','-12.5'),('(1,912)','-1912'),('1.3%','1.3')]:self.assertEqual(numeric_value(s),Decimal(want))
        self.assertIsNone(numeric_value('2024-25'))
    def test_calculation_context_and_operands_are_source_bound(self):
        self.db.cells['p143_a']=('100','GBP million','two_readers','2024-25','Net expenditure')
        self.db.cells['p143_b']=('90','GBP million','two_readers','2023-24','Net expenditure')
        calcs={'calc1':{'result':'10','unit':'GBP million','source_checked':True,'inputs':{'a':{'cell_id':'p143_a','printed':'100','verification':'two_readers'},'b':{'cell_id':'p143_b','printed':'90','verification':'two_readers'}}}}
        self.assertTrue(self.check('The change from 2023-24 to 2024-25 is 100 - 90 = 10 GBP million.','calculated','10','GBP million',['calc1'],calcs)[0])
        self.assertFalse(self.check('The change is 999 - 989 = 10 GBP million.','calculated','10','GBP million',['calc1'],calcs)[0])
    def test_currency_sign_and_parentheses_match_same_quantity(self):
        self.assertEqual(V.numbers('-£1,912m'),{'-1912'})
        self.assertEqual(V.numbers('(163,470)'),{'-163470'})
        self.assertIn('30.2',V.numbers('(2023-24 £30.2bn)'))

    def test_unit_cannot_bleed_from_an_unrelated_amount(self):
        self.db.messages['M1']='The first figure was 12% and the second figure was £65bn.'
        self.assertFalse(self.check('The first figure was £12bn.','reported','12','GBP billion')[0])

    def test_printed_thousands_unit_is_not_an_additional_zero(self):
        self.db.cells['p109_a']=('104,467,840','GBP thousand','two_readers','2024-25','Estimate')
        self.assertTrue(self.check('The estimate for 2024-25 was 104,467,840 (£000).','reported','104,467,840','GBP thousand',['p109_a'])[0])
        self.assertFalse(self.check('The estimate was 104,467,840 ($000).','reported','104,467,840','GBP thousand',['p109_a'])[0])
        self.assertFalse(self.check('The estimate was 104,467,840 (£000) plus 99.','reported','104,467,840','GBP thousand',['p109_a'])[0])
        self.db.cells['p109_b']=('1,000','GBP million','two_readers','2024-25','Balance')
        self.assertTrue(self.check('The balance was 1,000 GBP million.','reported','1,000','GBP million',['p109_b'])[0])
        self.assertIsNone(V.unit_key('1000')[1])

    def test_thousands_unit_allows_terminal_punctuation_not_numeric_continuation(self):
        # A bare dollar identifies a symbol, not a jurisdiction.
        for currency,code in [('£','GBP'),('$','$'),('USD','USD'),('€','EUR')]:
            self.db.cells['p109_a']=('104,467,840',code+' thousand','two_readers','2024-25','Estimate')
            for suffix in ('.', ',', ';', ':', ')', ''):
                with self.subTest(currency=currency,suffix=suffix):
                    ok,checks=self.check(f'The estimate was 104,467,840 in {currency}000{suffix}','reported','104,467,840',code+' thousand',['p109_a'])
                    self.assertTrue(ok,checks)
            for continuation in ('.5', ',500', '1'):
                with self.subTest(currency=currency,continuation=continuation):
                    self.assertFalse(self.check(f'The estimate was 104,467,840 in {currency}000{continuation}.','reported','104,467,840',code+' thousand',['p109_a'])[0])
        self.db.cells['p109_a']=('104,467,840','GBP thousand','two_readers','2024-25','Estimate')
        self.assertFalse(self.check('The estimate was 104,467,840 in $000.','reported','104,467,840','GBP thousand',['p109_a'])[0])
        self.db.cells['p109_us']=('104,467,840','USD thousand','two_readers','2024-25','Estimate')
        self.assertFalse(self.check('The estimate was 104,467,840 in $000.','reported','104,467,840','USD thousand',['p109_us'])[0])
        self.assertFalse(self.check('The estimate was 104,467,840 in £000. Plus 99.','reported','104,467,840','GBP thousand',['p109_a'])[0])

    def test_calculated_percentage_requires_two_places_in_value_and_prose(self):
        calcs={'calc1':{'result':'101.4068331897789262130347402','unit':'percent','source_checked':True,'inputs':{}}}
        for value,printed,expected in [('101.41','101.41',True),('101.4','101.4',False),('101.41','101.4',False),('101.410','101.410',False),('101.42','101.42',False)]:
            with self.subTest(value=value,printed=printed):
                ok,details=self.check(f'Cash increased by {printed}%.','calculated',value,'percent',['calc1'],calcs)
                self.assertEqual(ok,expected,details)
        ok,details=self.check('Cash increased by 101.4%.','calculated','101.4','percent',['calc1'],calcs)
        self.assertTrue(any('101.41%' in p and 'two decimal places' in p for c in details for p in c['problems']))

    def test_plural_thousands_aliases_retain_currency_and_scale(self):
        self.db.cells['p109_a']=('104,467,840','GBP thousand','two_readers','2024-25','Estimate')
        for label in ('£000s', "£000's", '£000’s', "£'000", '£’000s', 'GBP 000s', 'GBP000', '£ 000s'):
            with self.subTest(label=label):
                self.assertEqual(V.unit_key(label),V.unit_key('GBP thousand'))
                for declared in ('GBP thousand',label):
                    ok,checks=self.check(f'The estimate was 104,467,840 ({label}).','reported','104,467,840',declared,['p109_a'])
                    self.assertTrue(ok,checks)
        for label in ('$000s','EUR 000s','£000.5','£000,500','£0001','£000soup'):
            with self.subTest(label=label):
                self.assertFalse(self.check(f'The estimate was 104,467,840 ({label}).','reported','104,467,840','GBP thousand',['p109_a'])[0])
        for amount in ('£1,000','£1000','£000.5','£000,500','£0001','£000soup'):
            self.assertIsNone(V.unit_key(amount)[1],amount)
        self.assertFalse(self.check('The estimate was 104,467,840 (£000s) plus 99.','reported','104,467,840','GBP thousand',['p109_a'])[0])

    def test_plural_thousands_text_support_uses_same_currency(self):
        self.db.messages['M1']='The estimate in £000 was 104,467,840.'
        self.assertTrue(self.check('The estimate was 104,467,840 (£000s).','reported','104,467,840','GBP thousand')[0])
        self.assertFalse(self.check('The estimate was 104,467,840 ($000s).','reported','104,467,840','USD thousand')[0])
        self.db.messages['M1']='The estimate was 104,467,840.'
        self.assertFalse(self.check('The estimate was 104,467,840 (£000s).','reported','104,467,840','GBP thousand')[0])

    def test_percentage_zero_negative_and_half_up_boundaries(self):
        for raw,display in [('0','0.00'),('1.005','1.01'),('-1.005','-1.01'),('50','50.00')]:
            with self.subTest(raw=raw):
                self.assertEqual(two_decimal_places(raw),display)
                calcs={'calc1':{'result':raw,'unit':'percent','source_checked':True,'inputs':{}}}
                self.assertTrue(self.check(f'The calculated change is {display}%.','calculated',display,'percent',['calc1'],calcs)[0])
        with self.assertRaises(ValueError):two_decimal_places('NaN')

    def test_precision_rule_preserves_reported_percentages_and_rounded_money(self):
        self.db.messages['M1']='GDP growth was 1.3%.'
        self.assertTrue(self.check('GDP growth was 1.3%.','reported','1.3','percent')[0])
        calcs={'calc1':{'result':'28.9','unit':'GBP billion','source_checked':True,'inputs':{}}}
        self.assertTrue(self.check('The rounded value is £28.9bn.','calculated','28.9','GBP billion',['calc1'],calcs)[0])

if __name__=='__main__':unittest.main()
