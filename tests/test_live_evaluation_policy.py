import unittest
from scripts.live_evaluation import active, collect, record_run, run_case, score


def strict_check(condition, message):
    if not condition:
        raise AssertionError(message)


def report():
    return {"model_checks":[],"cases":[],"real_runs":[]}


class EvaluationPolicyTests(unittest.TestCase):
    def test_strict_legacy_behavior(self):
        self.assertFalse(active())
        with self.assertRaisesRegex(AssertionError,"model miss"):
            score(False,"model miss",strict_check)

    def test_model_misses_are_recorded_not_retried_or_raised(self):
        data=report()
        def perform():
            self.assertFalse(score(False,"model miss",strict_check))
            self.assertTrue(score(True,"model succeeded",strict_check))
        with collect(data):
            run_case("fixture",perform)
        self.assertEqual([r["passed"] for r in data["model_checks"]],[False,True])
        self.assertEqual(data["model_checks"][0]["case"],"fixture")
        self.assertEqual(data["cases"],[{"case":"fixture","application":"passed"}])
        self.assertFalse(active())

    def test_application_failure_cannot_be_masked(self):
        data=report()
        def perform():
            score(False,"model miss",strict_check)
            strict_check(False,"invalid source receipt")
        with self.assertRaisesRegex(AssertionError,"invalid source receipt"):
            with collect(data):
                run_case("fixture",perform)
        self.assertEqual(data["cases"],[{"case":"fixture","application":"failed"}])
        self.assertFalse(active())

    def test_actual_run_is_counted_once(self):
        data=report()
        row={"id":"test","model":"qwen4:latest","workflow":"langgraph-v2","state":"completed","metrics":{"tokens":42}}
        with collect(data):
            run_case("fixture",record_run,row)
            record_run(row)
        self.assertEqual(len(data["real_runs"]),1)
        self.assertEqual(data["real_runs"][0]["tokens"],42)
