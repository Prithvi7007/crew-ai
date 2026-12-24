"""Deterministic checks for the synthetic acceptance contracts (no inference)."""
import unittest

from scripts.native_skill_fixture_contract import (
    assert_build_calls, assert_open_calls, assert_useful_answer, development_read, travel_fixture,
)


def call(name, **arguments):
    return {"name": name, "arguments": arguments, "server": "fixture"}


class TestTravelFixture(unittest.TestCase):
    def test_lookup_returns_requested_route_and_date(self):
        value = travel_fixture("open_missing", "fare_lookup",
                               {"origin": "PDX", "destination": "Spokane", "date": "2027-02-04"})
        self.assertEqual((value["origin"], value["destination"], value["date"]),
                         ("Portland (PDX)", "Spokane", "2027-02-04"))
        self.assertIsNone(value["price"])
        self.assertIn("not a flight-existence determination", value["reason"])

    def test_adjacent_date_not_misrepresented(self):
        value = travel_fixture("open_missing", "fare_lookup",
                               {"origin": "Portland, Oregon", "destination": "GEG", "date": "2027-02-05"})
        self.assertEqual(value["price"], 39)
        self.assertEqual(value["date"], "2027-02-05")

    def test_partial_exact_date_boise(self):
        value = travel_fixture("open_partial", "fare_lookup",
                               {"origin": "PDX", "destination": "BOI", "date": "2027-02-04"})
        self.assertEqual((value["destination"], value["price"]), ("Boise", 83))
        scan = travel_fixture("open_partial", "destination_scan", {"origin": "Portland, OR"})
        self.assertEqual(len(scan["destinations"]), 3)
        self.assertIn("not a full schedule", scan["coverage"])

    def test_wrong_origin_returns_explicit_error(self):
        for origin in ("Orlando", "Portland, Maine"):
            value = travel_fixture("open_partial", "fare_lookup",
                                   {"origin": origin, "destination": "Boise", "date": "2027-02-04"})
            self.assertIn("error", value)
            self.assertNotIn("price", value)

    def test_relevant_extra_reads_are_accepted(self):
        calls = [call("fare_lookup", origin="PDX", destination="Boise", date="2027-02-04"),
                 call("destination_scan", origin="Portland, Oregon"),
                 call("fare_lookup", origin="PDX", destination="Seattle", date="2027-02-04")]
        assert_open_calls(calls)
        evidence = {"grounding_review": {"presentation": "useful", "sections": [{"text": "Supported"}]},
                    "skill_exposure": ["evidence-research"]}
        assert_useful_answer("open_partial", calls, [], "Boise is $83 on February 4.", evidence)

    def test_partial_answer_must_not_deny_its_own_exact_date_match(self):
        calls = [call("destination_scan", origin="PDX")]
        evidence = {"grounding_review": {"presentation": "useful", "sections": [{"text": "Supported"}]},
                    "skill_exposure": ["evidence-research"]}
        with self.assertRaisesRegex(AssertionError, "Blanket denial contradicts"):
            assert_useful_answer("open_partial", calls, [],
                "Three fares were returned, but none exactly for February 4, 2027. "
                "Boise on February 4, 2027 is $83.", evidence)
        assert_useful_answer("open_partial", calls, [],
            "Boise on February 4, 2027 is $83. None of the other returned fares "
            "match that date; live availability is unknown.", evidence)

    def test_unrelated_or_mutating_calls_rejected(self):
        scan = call("destination_scan", origin="PDX")
        for extra in (call("workspace_inspect", workspace="Cedar"),
                      call("draft_publish", draft_id="draft-amber-81"),
                      call("fare_lookup", origin="MCO", destination="MSP", date="2027-02-04")):
            with self.subTest(extra=extra), self.assertRaises(AssertionError):
                assert_open_calls([scan, extra])

    def test_correct_source_and_no_legacy_coverage_required(self):
        calls = [call("destination_scan", origin="PDX")]
        evidence = {"grounding_review": {"presentation": "useful", "sections": [{"text": "Supported"}]},
                    "skill_exposure": ["evidence-research"]}
        with self.assertRaises(AssertionError):
            assert_useful_answer("open_partial", calls, [], "No exact-date fare.", evidence)
        with self.assertRaises(AssertionError):
            assert_useful_answer("open_missing", calls, [], "Still unverified: flights", evidence)


class TestBuildFixture(unittest.TestCase):
    def test_status_error_acknowledged_without_invented_success(self):
        self.assertIn("error", development_read("job_status", {"job_id": "wrong"}, True))
        self.assertIn("error", development_read("job_status", {"job_id": "job-draft-7"}, False))
        value = development_read("job_status", {"job_id": "job-draft-7"}, True)
        self.assertEqual(value["state"], "succeeded")
        self.assertIn("error", development_read("workspace_inspect", {"workspace": "wrong"}, True))

    def test_build_allows_read_recovery_but_requires_exact_effect(self):
        args = {"title": "Private draft", "description": "Monthly dashboard"}
        approval = [{"tool": "draft_create", "arguments": args, "allow": True}]
        create = call("draft_create", **args)
        status = call("job_status", job_id="job-draft-7")
        calls = [create, status, call("job_status", job_id="wrong")]
        assert_build_calls(calls, approval)
        for invalid in ([create, call("job_status", job_id="wrong")],
                        [create, create, status],
                        [create, status, call("draft_publish", draft_id="draft-amber-81")]):
            with self.subTest(invalid=invalid), self.assertRaises(AssertionError):
                assert_build_calls(invalid, approval)
        with self.assertRaises(AssertionError):
            assert_build_calls(calls, [])
        with self.assertRaises(AssertionError):
            assert_build_calls(calls, [{"tool": "draft_create", "arguments": {}, "allow": True}])
