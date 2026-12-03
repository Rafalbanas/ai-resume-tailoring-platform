import unittest
from datetime import date

from app.services.wording_utils import apply_past_tense_if_finished


class TestWordingUtils(unittest.TestCase):
    def setUp(self):
        # Using 2027-01-01 as the evaluation date
        self.as_of = date(2027, 1, 1)

    def test_date_handling_and_finished_logic(self):
        # Present or other non-finished identifiers
        self.assertEqual(
            apply_past_tense_if_finished("Troubleshoot errors.", "Present", as_of=self.as_of),
            "Troubleshoot errors."
        )
        self.assertEqual(
            apply_past_tense_if_finished("Troubleshoot errors.", "", as_of=self.as_of),
            "Troubleshoot errors."
        )

        # Future date
        self.assertEqual(
            apply_past_tense_if_finished("Troubleshoot errors.", "2030-01", as_of=self.as_of),
            "Troubleshoot errors."
        )

        # Current month (not finished)
        # If today is 2027-01-01, then 2027-01 is current, so it's not "finished in the past"
        # because _month("2027-01", end=True, ...) would be 2027-02-01 which is > 2027-01-01.
        self.assertEqual(
            apply_past_tense_if_finished("Troubleshoot errors.", "2027-01", as_of=self.as_of),
            "Troubleshoot errors."
        )

        # Previous month (finished)
        # _month("2026-12", end=True, ...) is 2027-01-01.
        # 2027-01-01 <= 2027-01-01 is True.
        self.assertEqual(
            apply_past_tense_if_finished("Troubleshoot errors.", "2026-12", as_of=self.as_of),
            "Troubleshot errors."
        )

        # MMM YYYY format
        self.assertEqual(
            apply_past_tense_if_finished("Troubleshoot errors.", "Dec 2026", as_of=self.as_of),
            "Troubleshot errors."
        )

    def test_verb_mapping_at_start(self):
        # Troubleshoot / Troubleshoots
        self.assertEqual(
            apply_past_tense_if_finished("Troubleshoot the server.", "2025-01", as_of=self.as_of),
            "Troubleshot the server."
        )
        self.assertEqual(
            apply_past_tense_if_finished("troubleshoots the server.", "2025-01", as_of=self.as_of),
            "troubleshot the server."
        )

        # Provides
        self.assertEqual(
            apply_past_tense_if_finished("Provides support.", "2025-01", as_of=self.as_of),
            "Provided support."
        )

        # Handle
        self.assertEqual(
            apply_past_tense_if_finished("Handle customer requests.", "2025-01", as_of=self.as_of),
            "Handled customer requests."
        )

        # Use
        self.assertEqual(
            apply_past_tense_if_finished("Use advanced tools.", "2025-01", as_of=self.as_of),
            "Used advanced tools."
        )

    def test_do_not_change_non_initial_verbs(self):
        # Learned to use SQL -> Should not change "use" to "used"
        # because "Learned" is the initial word and it's not in the map.
        self.assertEqual(
            apply_past_tense_if_finished("Learned to use SQL.", "2025-01", as_of=self.as_of),
            "Learned to use SQL."
        )

        # Conjugated coordinated actions must agree; infinitives stay intact.
        self.assertEqual(
            apply_past_tense_if_finished("Provides support and handles requests.", "2025-01", as_of=self.as_of),
            "Provided support and handled requests."
        )

        self.assertEqual(
            apply_past_tense_if_finished("Collaborates with support and escalates incidents.", "2025-01", self.as_of),
            "Collaborated with support and escalated incidents."
        )
        self.assertEqual(
            apply_past_tense_if_finished("Provides tools and use cases to use SQL.", "2025-01", self.as_of),
            "Provided tools and use cases to use SQL."
        )

    def test_bullets_and_prefixes(self):
        # Bullet points and numbers
        self.assertEqual(
            apply_past_tense_if_finished("* Provides support.", "2025-01", as_of=self.as_of),
            "* Provided support."
        )
        self.assertEqual(
            apply_past_tense_if_finished("1. Troubleshoot logs.", "2025-01", as_of=self.as_of),
            "1. Troubleshot logs."
        )
        self.assertEqual(
            apply_past_tense_if_finished("  Provides consulting.", "2025-01", as_of=self.as_of),
            "  Provided consulting."
        )

if __name__ == "__main__":
    unittest.main()
