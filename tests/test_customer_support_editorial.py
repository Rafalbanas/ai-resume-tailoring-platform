import re
from pathlib import Path

from docx import Document
from pypdf import PdfReader

from app.models.candidate import CandidateProfile, Experience, Personal, Project
from app.models.job import JobRequest
from app.models.resume import TailoredResume
from app.services.docx_generator import generate_docx
from app.services.fact_validator import FactValidator
from app.services.pdf_generator import PDFGenerator
from app.services.summary_review import sign_summary
from app.services.support_editorial import customer_application_support, relevant_analytics_project


def test_customer_support_editorial_preserves_sources_and_reaches_exports(tmp_path):
    profile = CandidateProfile(
        personal=Personal(name='Synthetic Candidate', email='candidate@example.com'),
        summary_facts=['Administered Windows Server and VMware infrastructure.'],
        skills={'systems': ['Windows', 'Linux', 'VMware', 'Python', 'FastAPI', 'Docker',
                            'GitHub Actions', 'Kubernetes', 'pandas', 'NumPy', 'scikit-learn']},
        experience=[
            Experience(company='Example Applications', title='Technical Support Engineer', start='2022-01', end='2024-11',
                       facts=['Provided Tier 2 support for dispatch applications to business partners.',
                              'Managed cases in Salesforce and escalated complex incidents via Jira.']),
            Experience(company='Example Services', title='IT Specialist', start='2020-01', end='2021-12',
                       facts=['Supported Windows workstations and diagnosed VPN connectivity issues.']),
        ],
        projects=[
            Project(name='Automation Portal', description='Developed a personal FastAPI application for job analysis.',
                    technologies=['FastAPI', 'Docker', 'Linux', 'GitHub Actions', 'Kubernetes', 'Python', 'Windows']),
            Project(name='MSc Analytics Thesis', description='Built a Python data pipeline for an academic machine learning study.',
                    technologies=['Python', 'pandas', 'NumPy', 'scikit-learn']),
        ],
    )
    job = JobRequest(company='Synthetic Analytics', role='IT System Support Specialist', job_description=(
        'Twój zakres obowiązków:\n'
        '- Techniczne wsparcie klientów i partnerów w zakresie działania aplikacji analitycznych.\n'
        '- Rejestrowanie zgłoszeń w systemie CRM i eskalacja incydentów.\n'
        'Nasze wymagania:\n- Znajomość Windows i Linux.\n- Komunikacja z klientami.\n'
        'Mile widziane:\n- Doświadczenie z narzędziami analizy danych.\n- Python.'
    ))
    key = 'synthetic-editorial-review'
    validator = FactValidator(profile, review_key=key)
    generic = profile.summary_facts[0]
    source_id, = validator.catalog.direct_sources(generic)
    draft = TailoredResume(headline='Technical Support Engineer', professional_summary=generic,
                           summary_source_fact_ids=[source_id], core_skills=[], experience=[])
    draft.summary_attestation = sign_summary(draft, profile, key)
    result = validator.validate(draft, job).resume
    lead = result.professional_summary.split('.')[0].lower()
    assert 'applications' in lead and 'partners' in lead
    assert '. Managed cases in Salesforce and escalated' in result.professional_summary
    assert [entry.company for entry in result.experience] == ['Example Applications', 'Example Services']
    assert result.projects[0].name == 'MSc Analytics Thesis'
    assert all(len(project.technologies) <= 5 for project in result.projects)
    assert all(validator.catalog.get(source) for source in result.summary_source_fact_ids)
    assert all(validator.catalog.get(source) for project in result.projects for source in project.source_fact_ids)
    generator = PDFGenerator(Path('templates'), Path('static'), tmp_path)
    pdf, docx = tmp_path / 'cv.pdf', tmp_path / 'cv.docx'
    generator.generate(result, profile, pdf, template_name='modern_sidebar')
    generate_docx(result, profile, docx, template_name='modern_sidebar')
    pdf_text = ' '.join(page.extract_text() or '' for page in PdfReader(pdf).pages)
    docx_text = ' '.join(Document(docx).element.xpath('//w:t/text()'))
    for text in (pdf_text, docx_text):
        text = re.sub(r'\s+', ' ', text)
        assert 'business partners' in text and 'MSc Analytics Thesis' in text
        assert 'Example Applications' in text and 'Example Services' in text
        assert 'SPSS' not in text


def test_analytics_ranking_requires_application_support_and_real_analytics_context():
    from app.services.job_sections import extract_sections
    from app.services.role_focus import target_focus

    evidence = 'Built a data pipeline and compared predictive models in an academic project.'
    duties = 'Responsibilities:\nProvide technical support for customer applications.\n'
    no_analytics = duties + 'Benefits:\nAccess to analytics training and courses.'
    focus = target_focus('Technical Support Engineer', no_analytics)
    assert customer_application_support(focus)
    assert not relevant_analytics_project(focus, evidence, extract_sections(no_analytics)[0])
    analytics = duties + 'Nice to have:\nExperience with data analysis tools.'
    assert relevant_analytics_project(focus, evidence, extract_sections(analytics)[0])
    assert not relevant_analytics_project(focus, 'Configured virtual machines.', extract_sections(analytics)[0])
