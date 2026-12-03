from pathlib import Path

from docx import Document
from pypdf import PdfReader

from app.models.job import JobRequest
from app.models.resume import TailoredResume
from app.services.docx_generator import generate_docx
from app.services.employment_dates import format_employment_dates
from app.services.fact_catalog import FactCatalog
from app.services.fact_validator import FactValidator
from app.services.pdf_generator import PDFGenerator


def test_format_employment_dates_yyyymm():
    # Case where end is YYYY-MM
    assert format_employment_dates("Apr 2026", "2026-11") == "Apr 2026 – Nov 2026"
    # Case where start is YYYY-MM
    assert format_employment_dates("2026-01", "Mar 2026") == "Jan 2026 – Mar 2026"
    # Case where both are YYYY-MM
    assert format_employment_dates("2026-01", "2026-05") == "Jan 2026 – May 2026"

def test_format_employment_dates_mmm_yyyy():
    assert format_employment_dates("Jan 2026", "Feb 2026") == "Jan 2026 – Feb 2026"

def test_format_employment_dates_present():
    assert format_employment_dates("Jan 2026", "Present") == "Jan 2026 – Present"
    assert format_employment_dates("Present", "Mar 2026") == "Present – Mar 2026"
    assert format_employment_dates("Present", "Present") == "Present – Present"

def test_format_employment_dates_empty():
    assert format_employment_dates("", "2026-11") == "Nov 2026"
    assert format_employment_dates("2026-01", "") == "Jan 2026"

def test_format_employment_dates_year_only():
    assert format_employment_dates("2026", "2027") == "2026 – 2027"

def test_format_employment_dates_invalid_month():
    # Invalid month 13 should be kept as is, while valid month 04 is formatted
    assert format_employment_dates("Apr 2026", "2026-13") == "Apr 2026 – 2026-13"

def test_employment_dates_e2e_validation_and_rendering(tmp_path, profile, resume_payload):
    # Set proper date format for the experience entry in the profile
    profile.experience[0].start = "Apr 2026"
    profile.experience[0].end = "2026-11"

    # Record original catalog ID
    catalog = FactCatalog(profile)
    source_id = catalog.get('experience:0:fact:0').source_id

    # Prepare resume and job
    resume = TailoredResume.model_validate(resume_payload)
    job = JobRequest(
        company='Acme',
        role='Engineer',
        job_description='A sufficiently complete job description for testing.'
    )

    # Validate
    validator = FactValidator(profile)
    result = validator.validate(resume, job)

    # Check if dates are correctly formatted in the validated resume
    # The first experience record should match "Apr 2026 – Nov 2026"
    assert result.resume.experience[0].dates == "Apr 2026 – Nov 2026"

    # Verify ID and Profile consistency
    # The source_id should be preserved in the record
    assert source_id in {sid for bullet in result.resume.experience[0].bullets for sid in bullet.source_fact_ids}
    assert profile.experience[0].end == "2026-11"

    # Check rendering
    pdf_path = tmp_path / "cv.pdf"
    docx_path = tmp_path / "cv.docx"

    generator = PDFGenerator(Path("templates"), Path("static"), tmp_path)
    generator.generate(result.resume, profile, pdf_path, template_name="ats_classic")
    generate_docx(result.resume, profile, docx_path, template_name="ats_classic")

    pdf_text = ' '.join(page.extract_text() for page in PdfReader(pdf_path).pages)

    # Check DOCX - if paragraph check fails, we might need to look at document.xml
    doc_obj = Document(docx_path)
    docx_text = ' '.join(p.text for p in doc_obj.paragraphs)

    if "Apr 2026 – Nov 2026" not in docx_text:
        for table in doc_obj.tables:
            for row in table.rows:
                for cell in row.cells:
                    if "Apr 2026 – Nov 2026" in cell.text:
                        docx_text += " " + cell.text

    assert "Apr 2026 – Nov 2026" in pdf_text
    assert "Apr 2026 – Nov 2026" in docx_text

def test_finished_role_tense_survives_revalidation(tmp_path, profile, resume_payload):
    profile.experience[0].start = "Apr 2020"
    profile.experience[0].end = "2020-11"
    profile.experience[0].facts = ['Provides technical support.']

    resume = TailoredResume.model_validate(resume_payload)
    resume.experience = []

    job = JobRequest(
        company='Acme',
        role='Engineer',
        job_description='A sufficiently complete job description for testing.'
    )

    validator = FactValidator(profile)
    result = validator.validate(resume, job)

    catalog = FactCatalog(profile)
    expected_id = catalog.get('experience:0:fact:0').source_id

    assert result.resume.experience[0].bullets[0].text == "Provided technical support."
    assert result.resume.experience[0].dates == "Apr 2020 – Nov 2020"
    assert result.resume.experience[0].bullets[0].source_fact_ids == [expected_id]

    # Re-validation with preserve_skills=True
    # Pass result.resume instead of resume
    result_revalidated = validator.validate(result.resume, job, preserve_skills=True)

    assert result_revalidated.resume.experience[0].bullets[0].text == "Provided technical support."
    assert result_revalidated.resume.experience[0].dates == "Apr 2020 – Nov 2020"
    assert result_revalidated.resume.experience[0].bullets[0].source_fact_ids == [expected_id]
