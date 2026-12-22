import unittest

from app.services.recruitment_ai import ai_restrictions


class TestRecruitmentAI(unittest.TestCase):
    def test_ai_restrictions_mandatory(self):
        text = """
        Please fill out this form.
        During this application process I agree to use only my own words. I understand that plagiarism, the use of AI or other generated content will disqualify my application.
        Do not use ChatGPT to answer application questions.
        Nie używaj AI podczas rekrutacji.
        Experience with AI is required.
        """
        result = ai_restrictions(text)
        self.assertIn("During this application process I agree to use only my own words. I understand that plagiarism, the use of AI or other generated content will disqualify my application.", result)
        self.assertIn("Do not use ChatGPT to answer application questions.", result)
        self.assertIn("Nie używaj AI podczas rekrutacji.", result)

    def test_ai_restrictions_extra_prohibitions(self):
        text = """
        No AI allowed during the test.
        Zakaz używania AI w trakcie rozmowy.
        Knowledge of AI is important.
        """
        result = ai_restrictions(text)
        self.assertIn("No AI allowed during the test.", result)
        self.assertIn("Zakaz używania AI w trakcie rozmowy.", result)
        self.assertNotIn("Knowledge of AI is important.", result)

    def test_ai_restrictions_deduplication(self):
        text = """
        No AI allowed.
        No AI allowed.
        During this application process I agree to use only my own words. I understand that plagiarism, the use of AI or other generated content will disqualify my application.
        """
        result = ai_restrictions(text)
        self.assertEqual(len(result), 2)
        self.assertIn("No AI allowed.", result)
        self.assertIn("During this application process I agree to use only my own words. I understand that plagiarism, the use of AI or other generated content will disqualify my application.", result)

    def test_ai_restrictions_negative(self):
        text = """
        No prior AI experience required.
        No email needed.
        AI tools are permitted.
        AI is not required.
        No AI allowed.
        """
        result = ai_restrictions(text)
        self.assertNotIn("No prior AI experience required.", result)
        self.assertNotIn("No email needed.", result)
        self.assertNotIn("AI tools are permitted.", result)
        self.assertNotIn("AI is not required.", result)
        self.assertIn("No AI allowed.", result)

if __name__ == "__main__":
    unittest.main()
