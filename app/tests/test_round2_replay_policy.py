"""No stored turn may be replayed after a material policy or proof change."""
import importlib
import os
import sys
import unittest
from unittest.mock import Mock, patch
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'pipeline'))


class ReplayPolicy(unittest.TestCase):
    def setUp(self):
        from contextlib import ExitStack
        stack=ExitStack()
        self.addCleanup(stack.close)
        self.doc=dict(case_id='case',case_name='Example',document_id='thread',
                      document_name='Mail',source_sha256='a'*64,run_path='/synthetic/documents/thread')
        self.conn=Mock(_pipeline_document=self.doc,_pipeline_documents=())
        stack.enter_context(patch.dict(sys.modules,{'tools':Mock(conn=self.conn)}))
        for name in ('ask','chat'):
            sys.modules.pop(name,None)
        self.ask=importlib.import_module('ask')
        self.chat=importlib.import_module('chat')
        self.proof=stack.enter_context(patch('admin.screen.ensure_case_proof'))
        self.current=stack.enter_context(patch('conversation.service.current',
                        return_value=dict(files=[dict(document_id='f',decision='consider')],acts=[])))
        self.data=stack.enter_context(patch('fingerprint.compute',return_value={'chunks':'abc'}))
        stack.enter_context(patch.dict(os.environ,ANSWER_MODEL='unit-model'))
        self.generate=stack.enter_context(patch.object(self.ask,'answer',side_effect=AssertionError('must not generate')))

    def stored(self):
        fp=self.chat.corpus_fp()
        rec=dict(question='Q',model='unit-model',document=self.ask.documents.public_info(self.doc),
                 corpus_fp=fp,status='VERIFIED')
        self.conn.execute.return_value.fetchone.return_value=('session','Q',rec,fp)
        self.conn.execute.return_value.fetchall.return_value=[('req',1,'Q','VERIFIED',rec,fp,[],'today')]
        return rec

    def test_current_record_then_restriction(self):
        rec=self.stored()
        self.assertTrue(self.chat.ask_turn('session','Q','req')['replayed'])
        self.assertEqual(len(self.chat.history('session')),1)
        self.ask.validate_cached_answer(rec,'Q',self.conn)
        self.current.return_value['files'][0]['decision']='ignore'
        self.assertEqual(self.chat.history('session'),[])
        with self.assertRaisesRegex(ValueError,'different corpus or policy'):
            self.chat.ask_turn('session','Q','req')
        with self.assertRaisesRegex(RuntimeError,'stale'):
            self.ask.validate_cached_answer(rec,'Q',self.conn)
        self.generate.assert_not_called()

    def test_missing_policy_and_failed_proof_block_saved_answers(self):
        rec=self.stored()
        self.current.return_value=None
        for request in (lambda:self.chat.history('session'),lambda:self.chat.ask_turn('session','Q','req'),
                        lambda:self.ask.validate_cached_answer(rec,'Q',self.conn)):
            with self.assertRaisesRegex(ValueError,'policy unavailable'):request()
            self.proof.side_effect=ValueError('unexplained loss')
            with self.assertRaisesRegex(ValueError,'unexplained loss'):request()
            self.proof.side_effect=None

    def test_registered_answer_cannot_fall_back_to_legacy_database(self):
        rec=self.stored()
        self.conn._pipeline_document=None
        with self.assertRaisesRegex(RuntimeError,'original document selection'):
            self.ask.validate_cached_answer(rec,'Q',self.conn)

    def test_old_records_without_provenance_are_not_released(self):
        rec=self.stored()
        rec.pop('corpus_fp')
        with self.assertRaisesRegex(RuntimeError,'unverified'):
            self.ask.validate_cached_answer(rec,'Q',self.conn)
        self.data.return_value={'chunks':'changed'}
        self.assertEqual(self.chat.history('session'),[])
        with self.assertRaisesRegex(ValueError,'different corpus or policy'):
            self.chat.ask_turn('session','Q','req')
