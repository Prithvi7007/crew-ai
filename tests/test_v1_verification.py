"""Unsuccessful optional review must not erase unrelated completed work."""
import unittest
from response_contract import recall_review_fallback

class VerificationTests(unittest.TestCase):
    def test_retains_original_draft_without_claiming_verified_recall(self):
        evidence={'used':[{'text':'Project budget 10200.'}]}
        draft='Here is a shorter draft of the email.'
        text,status=recall_review_fallback(draft,evidence)
        self.assertIn(draft,text)
        self.assertIn('not verified',text)
        self.assertEqual(status,'partial_recall_review_unavailable')

    def test_categorical_denial_is_not_preserved(self):
        text,status=recall_review_fallback("Each conversation starts fresh without memory of past discussions.",{'used':[{'text':'Budget 10200.'}]})
        self.assertNotIn('starts fresh',text)
        self.assertEqual(status,'recall_review_unavailable')

    def test_failed_review_does_not_promote_prior_receipt(self):
        text,status=recall_review_fallback('The draft says prior deployment succeeded.',{'episodes':[{'user_text':'Deploy app'}]})
        self.assertIn('not verified',text)
        self.assertEqual(status,'partial_recall_review_unavailable')
