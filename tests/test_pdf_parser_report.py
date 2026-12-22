import unittest

from scripts.pdf_parser_report import get_header_order


class TestPdfParserReport(unittest.TestCase):
    def test_header_detection_with_form_feed(self):
        # Test with \f before the header
        # \f should be replaced with \n so ^ matches
        text = "Some content\fExperience: "
        expected = ["experience"]
        self.assertEqual(get_header_order(text), expected)

    def test_header_detection_without_extra_newline(self):
        # Test without extra \n, just standard line
        text = "Some content\nExperience: "
        expected = ["experience"]
        self.assertEqual(get_header_order(text), expected)

    def test_header_detection_standard(self):
        # Standard case where header is on its own line
        text = "Introduction\nProfessional Summary:\nSummary content"
        expected = ["professional summary"]
        self.assertEqual(get_header_order(text), expected)

if __name__ == "__main__":
    unittest.main()
