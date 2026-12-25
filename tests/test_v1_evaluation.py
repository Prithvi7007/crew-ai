"""Evaluation must distinguish missing evidence from an incorrect answer."""
import unittest
from crew_core.evaluation import score


class EvaluationTests(unittest.TestCase):
    def test_failure_attribution_and_metrics(self):
        expected={'answer':'BAI-FIXTURE-7','requires_effect':True}
        complete={'model_verified':True,'mode_verified':True,'state':'completed',
            'answer':'BAI-FIXTURE-7','effect_verified':True,'tokens':0,'wall_s':None}
        self.assertEqual(score(expected,complete)['status'],'passed')
        self.assertEqual(score(expected,complete)['wall_s'],None)
        for change,reason in [
            ({'model_verified':False},'unverified_model'),
            ({'mode_verified':False},'unverified_mode'),
            ({'state':'interrupted'},'execution'),
            ({'effect_verified':False},'tool_or_evidence'),
            ({'answer':'wrong'},'answer_synthesis'),
        ]:
            self.assertEqual(score(expected,{**complete,**change})['reason'],reason)

    def test_raw_error_not_architecture_proof(self):
        expected={'answer':'17','requires_effect':False}
        obs={'model_verified':True,'mode_verified':True,'state':'completed','answer':'18','layer':'raw'}
        self.assertEqual(score(expected,obs)['reason'],'raw_model_answer')
        self.assertIsNone(score(expected,obs)['tokens'])
