import unittest,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'pipeline'))
from conversation.understanding import understand,cited_summary
from conversation.service import filter_docs


class Script:
    def __init__(self,plans):self.calls=[];self.plans=plans
    def request(self,role,prompt,data,schema,**kw):
        self.calls.append(dict(usd=0))
        if isinstance(data,list):return dict(roles=[])
        return dict(acts=self.plans[data['body']])


def act(kind,quote,**kw):
    return dict(dict(kind=kind,quote=quote,topic='roof replacement',entities=['roof'],amounts=[],
                     owner='',file=''),**kw)


def thread(*bodies):
    return [dict(msg_key=f'M{i}',message_id=f'<m{i}>',chronological_order=i,body=text,
                 sent=f'2026-01-{i:02}T10:00:00+00:00',order_basis='utc',**{'from':'A <a@example.org>'})
            for i,text in enumerate(bodies,1)]


def run(plans,files=(),ask=None):
    return understand(thread(*plans.keys()),files,Script(plans),ask)


class Conversation(unittest.TestCase):
    def test_later_override_and_question(self):
        a='Approve the roof work.'; b='Reject the roof work.'; c='When is the roof work?'; d='The roof work starts tomorrow.'
        r=run({a:[act('approve',a)],b:[act('reject',b)],c:[act('ask',c)],d:[act('answer',d)]})
        self.assertEqual(r['decisions'],[r['acts'][1]['id']])
        self.assertEqual(r['open_questions'],[])
        self.assertEqual(r['acts'][0]['state'],'overridden')
        self.assertEqual(len(r['overrides']),2)

    def test_explicit_file_and_decoy(self):
        a='Ignore draft.pdf and consider signed.pdf.'
        files=[dict(document_id=f,name=f) for f in ['draft.pdf','signed.pdf','other.pdf']]
        r=run({a:[act('ignore','Ignore draft.pdf',file='draft.pdf'),
                  act('consider','consider signed.pdf',file='signed.pdf')]},files)
        self.assertEqual([x['decision'] for x in r['files']],['ignore','consider','consider'])
        self.assertEqual(r['files'][0]['message'],'M1')
        self.assertEqual(filter_docs(files,r['files']),files[1:])
        with self.assertRaises(ValueError):filter_docs(files[:1],r['files'])

    def test_no_question_thread_and_citations(self):
        a='Dana, schedule roof repairs.';b='The roof inspection passed.'
        calls=[]
        def ask(q,files,ids,acts):
            self.assertTrue(acts)
            calls.append(q)
            return dict(status='VERIFIED',final=[dict(ids=ids,text='Supported')])
        r=run({a:[act('request',a,owner='Dana')],b:[act('inform',b)]},ask=ask)
        self.assertIn('Dana',r['actions'])
        self.assertEqual(len(calls),2)
        self.assertTrue(all(x['acts'] for x in r['summary']))
        self.assertEqual(len(cited_summary([dict(text='invented',acts=[]),dict(text='invented',acts=r['actions']['Dana'])],r['acts'])[1]),2)

    def test_ambiguous_dates_and_amount_conflict(self):
        a='Approve roof for 500.';b='Reject roof for 500.'
        messages=thread(a,b)
        messages[-1]['order_basis']='structural'
        r=understand(messages,[],Script({a:[act('approve',a)],b:[act('reject',b)]}))
        self.assertFalse(r['overrides'][0]['certain'])
        self.assertEqual(r['decisions'],[])
        self.assertEqual([a['state'] for a in r['acts']], ['uncertain', 'uncertain'])
        self.assertTrue(r['held'])
        b='Reject roof for 600.'
        self.assertFalse(run({a:[act('approve',a,amounts=['500'])],b:[act('reject',b,amounts=['600'])]})['overrides'])

    def test_invalid_quotes_and_empty_message_visible(self):
        r=run({'Text':[act('decide','No such text')],'Hello':[]})
        self.assertEqual(r['act_counts'],{'M1':0,'M2':0})
        self.assertTrue(r['held'])


    def test_pronoun_and_later_limited_permission(self):
        body='The draft.pdf attachment is obsolete. Ignore it.'
        latter='Use draft only for the roof repair comparison, nothing else.'
        files=[dict(name='draft.pdf',document_id='d')]
        r=run({body:[act('ignore','Ignore it.',file='draft.pdf')],
               latter:[act('decide',latter)]},files)
        self.assertEqual(len(r['overrides']),1)
        self.assertEqual(r['files'][0]['decision'],'limited')
        self.assertEqual(r['files'][0]['message'],'M2')
        self.assertEqual(r['acts'][0]['antecedent_span'],[0,37])
        self.assertEqual(filter_docs(files,r['files'],'Compare roof repair'),files)
        with self.assertRaises(ValueError):filter_docs(files,r['files'],'Compare building prices')
        with self.assertRaises(ValueError):filter_docs(files,r['files'],'Show roof repair')

    def test_unclear_pronoun_is_never_silently_applied(self):
        body='The draft.pdf and plan.pdf are present. Ignore it.'
        files=[dict(name=name,document_id=name) for name in ('draft.pdf','plan.pdf')]
        r=run({body:[act('ignore','Ignore it.',file='draft.pdf')]},files)
        self.assertTrue(r['held'])
        self.assertNotIn('ignore',[f['decision'] for f in r['files']])


class ConversationReview(unittest.TestCase):
    files = [dict(document_id='f', name='accounts.pdf')]

    def test_unanswered_question_survives_unrelated_followup(self):
        question = 'When is the roof work?'
        info = 'Parking is paid.'
        for plans in ({question: [act('ask', question)]},
                      {'Start': [], question: [act('ask', question)], info: [act('inform', info)]}):
            with self.subTest(keys=list(plans)):
                result = run(plans)
                ask = next(a for a in result['acts'] if a['kind'] == 'ask')
                self.assertEqual(result['open_questions'], [ask['id']])

    def test_contested_decisions_cannot_be_verified(self):
        from answer_graph.checks import fact
        prior, latter = 'Approve the roof for 500.', 'Reject the roof for 500.'
        messages = thread(prior, latter)
        messages[1].update(order_basis='structural', sent=None)
        result = understand(messages, [], Script({prior:[act('approve',prior)], latter:[act('reject',latter)]}))
        self.assertFalse(result['decisions'])
        for a in result['acts']:
            row = dict(kind='message', text=a['quote'], acts=[a], source_id='msg')
            with self.assertRaises(ValueError):
                fact(row, dict(quote=a['quote']), None)

    def test_verified_quote_ancestry_can_resolve_undated_override(self):
        from email_thread import parse_email
        from test_email_intake import build
        prior, latter = 'Approve the roof for 500.', 'Reject the roof for 500.'
        for quote in ('On Mon, Mar 3, 2025 at 10:00 AM Bob Smith <bob@example.org> wrote:\n> ',
                      'From: Bob <bob@example.org>\nSent: March 3, 2025 10:00 AM\nSubject: Roof\n\n',
                      'Begin forwarded message:\nFrom: Bob <bob@example.org>\nDate: March 3, 2025 10:00 AM\n\n'):
            messages = parse_email(build(latter+'\n\n'+quote+prior))['messages']
            self.assertEqual(messages[1]['quoted_by'], messages[0]['msg_key'])
            result = understand(messages, [], Script({prior:[act('approve',prior)], latter:[act('reject',latter)]}))
            self.assertTrue(result['overrides'][0]['certain'])
            self.assertEqual(result['decisions'],[result['acts'][1]['id']])

    def test_sibling_quotes_do_not_establish_precedence(self):
        from email_thread import parse_email
        from test_email_intake import build
        one, two = 'Approve the roof work.', 'Reject the roof work.'
        text = ('Hello\nOn Mar 3, 2025 at 10:00 AM A <a@example.org> wrote:\n> '+one+
                '\nOn Mar 3, 2025 at 11:00 AM B <b@example.org> wrote:\n> '+two)
        messages = parse_email(build(text))['messages']
        result = understand(messages, [], Script({'Hello':[], one:[act('approve',one)],two:[act('reject',two)]}))
        self.assertFalse(result['overrides'][0]['certain'])
        self.assertFalse(result['decisions'])

    def test_overlap_rejected(self):
        from conversation.understanding import span
        with self.assertRaisesRegex(ValueError,'ambiguous'):
            span('No. No. No.','No. No.')

    def test_purpose_limits_are_never_unrestricted(self):
        for quote in ('Use accounts.pdf for revenue only.', 'Use accounts.pdf just for revenue.',
                      'accounts.pdf is restricted to the revenue figure.',
                      'accounts.pdf may only be used for revenue.', 'Use accounts.pdf for revenue and nothing else.',
                      'Verwenden Sie accounts.pdf nur für den Umsatz.',
                      "Utilisez accounts.pdf uniquement pour le chiffre d’affaires.",
                      'Se puede usar accounts.pdf solo para los ingresos.'):
            with self.subTest(quote=quote):
                r = run({quote:[act('consider', quote, file='accounts.pdf')]}, self.files)
                self.assertIn(r['files'][0]['decision'], ('limited','uncertain'))
                with self.assertRaises(ValueError):
                    filter_docs(self.files, r['files'], 'What were total liabilities?')

    def test_omitted_exception_and_sole_purpose(self):
        for body in ('Use accounts.pdf for revenue but not for payroll.',
                     'Use accounts.pdf for the sole purpose of checking revenue.',
                     'Use accounts.pdf for revenue alone.'):
            for quote in (body, 'Use accounts.pdf'):
                with self.subTest(body=body,quote=quote):
                    result=run({body:[act('consider',quote,file='accounts.pdf')]},self.files)
                    self.assertEqual(result['files'][0]['decision'],'uncertain')
                    self.assertTrue(result['held'])

    def test_truncated_decision_in_question_or_negation(self):
        for body in ('Should I approve the roof work?', 'We do not currently approve the roof work.'):
            with self.subTest(body=body):
                result=run({body:[act('approve','approve the roof work')]})
                self.assertFalse(result['decisions'])
                self.assertTrue(result['held'])

    def test_unparseable_multifile_and_pronoun_limit(self):
        files = self.files+[dict(document_id='g', name='notes.pdf')]
        for quote in ('Use accounts.pdf only for revenue; notes.pdf is background.',
                      'You may use it only for the revenue comparison.'):
            body = 'Here is accounts.pdf. '+quote
            result = run({body:[act('consider',quote,file='accounts.pdf')]}, files)
            with self.assertRaises(ValueError):
                filter_docs(self.files, result['files'], 'What was payroll?')
        self.assertEqual(result['files'][0]['decision'],'limited')
        self.assertEqual(filter_docs(self.files,result['files'],'Compare revenue'),self.files)

    def test_model_omitted_or_truncated_restrictions_held(self):
        text = 'Use accounts.pdf for revenue only.'
        for acts in ([], [act('consider','Use accounts.pdf',file='accounts.pdf')]):
            result = run({text:acts}, self.files)
            self.assertEqual(result['files'][0]['decision'],'uncertain')
            self.assertTrue(result['held'])

    def test_model_cannot_invent_ignore_or_change_negation(self):
        for body, quote in [('Please use accounts.pdf for the review.', 'Please use accounts.pdf for the review.'),
                            ('Do not ignore accounts.pdf.', 'ignore accounts.pdf.'),
                            ('Do not ignore accounts.pdf.', 'Do not ignore accounts.pdf.'),
                            ('Ignore the noise, use accounts.pdf.', 'Ignore the noise, use accounts.pdf.')]:
            with self.subTest(quote=quote):
                result = run({body:[act('ignore',quote,file='accounts.pdf')]},self.files)
                self.assertEqual(result['files'][0]['decision'],'uncertain')
                self.assertTrue(result['held'])
        text = 'Reject the roof work.'
        self.assertEqual(run({text:[act('approve',text)]})['decisions'],[])

    def test_external_sender_cannot_direct_attachment_use(self):
        first, second = 'Accounts attached.', 'Ignore accounts.pdf.'
        msgs = thread(first, second)
        msgs[1]['from']='Stranger <stranger@example.org>'
        result = understand(msgs, self.files, Script({first:[],second:[act('ignore',second,file='accounts.pdf')]}))
        self.assertEqual(result['files'][0]['decision'],'uncertain')
        self.assertEqual(result['files'][0]['authority'],'unconfirmed sender')

    def test_intermediate_uncertain_instruction_not_lost(self):
        bodies = ('Consider accounts.pdf.', 'Ignore accounts.pdf.', 'Consider accounts.pdf again.')
        msgs = thread(*bodies)
        msgs[1].update(order_basis='structural', sent=None)
        plans = {b:[act(k,b,file='accounts.pdf')] for b,k in zip(bodies, ('consider','ignore','consider'))}
        result = understand(msgs, self.files, Script(plans))
        self.assertEqual(result['files'][0]['decision'],'uncertain')
        self.assertIn(dict(previous=result['acts'][1]['id'],by=result['acts'][2]['id'],certain=False),
                      result['overrides'])

    def test_unknown_attachment_is_not_granted_implicit_permission(self):
        with self.assertRaises(ValueError):
            filter_docs(self.files, [])
        self.assertEqual(filter_docs([{'document_id':'thread'}], []), [{'document_id':'thread'}])

    def test_email_case_waits_for_policy_before_final_receipt(self):
        import tempfile
        from unittest.mock import Mock, patch
        from answer_graph.service import answer
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'manifest').mkdir()
            (root/'manifest/email_thread.json').write_text('[]')
            conn = Mock()
            conn.execute.return_value.fetchone.return_value = (None,)
            for ids in (('thread','ignored'), ('ignored',)):
                conn._pipeline_documents = tuple(
                    dict(case_id='case', document_id=d, run_path=str(root/'documents'/d)) for d in ids)
                with patch('answer_graph.service.Corpus', side_effect=AssertionError('unauthorized corpus access')) as corpus:
                    with self.assertRaisesRegex(ValueError, 'conversation policy unavailable'):
                        answer(conn,'Question',models=object())
                    corpus.assert_not_called()

    def test_scope_is_not_expanded_by_truncation_or_a_followup_sentence(self):
        from conversation.policy import matches_purpose
        for body, quote, kind in (
            ('Use accounts.pdf only for revenue in 2024.', 'Use accounts.pdf only for revenue', 'consider'),
            ('Use accounts.pdf only for revenue.', 'Use accounts.pdf only for rev', 'consider'),
            ('Use accounts.pdf. For payroll only.', 'Use accounts.pdf.', 'consider'),
            ('Do not ever ignore accounts.pdf.', 'ignore accounts.pdf.', 'ignore'),
            ('Do not ever ignore accounts.pdf.', 'Do not ever ignore accounts.pdf.', 'ignore'),
            ('Please do not under any circumstances use accounts.pdf.',
             'Please do not under any circumstances use accounts.pdf.', 'consider')):
            with self.subTest(body=body,quote=quote):
                r = run({body:[act(kind,quote,file='accounts.pdf')]}, self.files)
                self.assertEqual(r['files'][0]['decision'],'uncertain')
        body = 'Use accounts.pdf strictly for payroll.'
        r = run({body:[act('consider',body,file='accounts.pdf')]}, self.files)
        self.assertEqual(r['files'][0]['decision'],'limited')
        self.assertTrue(matches_purpose('Revenue','Total revenue 2025',cell=True))
        for text in ('Non-revenue expenses','Costs excluding revenue','Revenue from payroll'):
            self.assertFalse(matches_purpose('Revenue',text,cell=True))
