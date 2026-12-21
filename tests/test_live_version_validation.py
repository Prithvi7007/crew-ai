"""Offline tests for the live acceptance oracle, not the application runtime."""
import re
import unittest

from scripts.live_version_validation import latest_claim_pattern, version_pattern


class LiveVersionValidationTests(unittest.TestCase):
    def test_initial_postgres_release_can_use_official_major_name(self):
        pattern = version_pattern("19.0", postgres=True)
        for text in (
            "The latest stable PostgreSQL release is PostgreSQL 19, released on November 19.",
            "PostgreSQL 19 is the latest stable release.",
            "The latest stable release is PostgreSQL 19.0.",
            "The latest stable PostgreSQL release is 19.",
        ):
            with self.subTest(text=text):
                self.assertRegex(text, latest_claim_pattern(pattern))
        self.assertRegex("PostgreSQL 19, the latest version of the database", pattern)
        self.assertRegex("PostgreSQL 19.0 release notes", pattern)

    def test_alias_is_derived_from_oracle_not_one_release(self):
        for major in (10, 18, 20, 101):
            with self.subTest(major=major):
                pattern = version_pattern(f"{major}.0", postgres=True)
                self.assertRegex(f"PostgreSQL {major} is current", latest_claim_pattern(pattern))

    def test_major_only_cannot_hide_an_available_minor_update(self):
        pattern = version_pattern("19.1", postgres=True)
        for text in ("PostgreSQL 19", "PostgreSQL 19.0", "PostgreSQL 19.10"):
            self.assertNotRegex(text, pattern)
        self.assertRegex("PostgreSQL 19.1.", pattern)

    def test_unqualified_number_is_not_evidence_for_initial_release(self):
        pattern = version_pattern("19.0", postgres=True)
        for text in (
            "Latest announcement on November 19.",
            "19 improvements to PostgreSQL",
            "Latest Python release 19",
            "PostgreSQL 119",
            "PostgreSQL 19.1",
            "PostgreSQL 19.0.1",
            "PostgreSQL 19beta1",
            "PostgreSQL 19 RC2",
            "PostgreSQL 19.0-beta1",
            "PostgreSQL 19.0rc1",
        ):
            with self.subTest(text=text):
                self.assertNotRegex(text, pattern)

    def test_python_and_historical_postgres_stay_exact(self):
        for version, postgres, text in (
            ("3.15.0", False, "Python 3.15"),
            ("19.0", False, "PostgreSQL 19"),
            ("9.0", True, "PostgreSQL 9"),
            ("3.15.3", False, "Python 3.15.2"),
            ("3.15.3", False, "Python 3.15.30"),
        ):
            with self.subTest(version=version, text=text):
                self.assertNotRegex(text, version_pattern(version, postgres=postgres))
        self.assertRegex("Latest Python 3.15.3.", latest_claim_pattern(version_pattern("3.15.3")))

    def test_version_evidence_is_not_itself_a_current_release_assertion(self):
        pattern = version_pattern("19.0", postgres=True)
        self.assertRegex("PostgreSQL 19 is documented here", pattern)
        self.assertNotRegex("PostgreSQL 19 is documented here", latest_claim_pattern(pattern))
