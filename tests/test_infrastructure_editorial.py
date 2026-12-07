import re
from pathlib import Path

from bs4 import BeautifulSoup
from docx import Document
from pypdf import PdfReader

from app.models.candidate import CandidateProfile, Experience, Personal, Project
from app.models.job import JobRequest
from app.models.resume import TailoredResume
from app.models.skills import SkillEvidence, SkillsDocument, VerifiedSkill
from app.services.docx_generator import generate_docx
from app.services.fact_validator import FactValidator
from app.services.html_resume import render_html_resume
from app.services.pdf_generator import PDFGenerator
from app.services.skills_bank import SkillsBank
from app.services.summary_review import valid_source_summary


def test_infrastructure_transition_is_editorial_only_and_visible_in_exports(tmp_path):
    profile = CandidateProfile(personal=Personal(name='Example Candidate', email='candidate@example.com'),
        experience=[
            Experience(company='Example Support', title='Technical Support Engineer', start='2024-01', end='2024-11-19',
                       facts=['Provides Tier 2 application support to business partners.']),
            Experience(company='Example Systems', title='IT Specialist', start='2020-01', end='2023-12',
                       facts=['Configured Windows Server and supported VMware ESXi virtual machines.',
                              'Automated operational tasks with PowerShell.',
                              'Supported MikroTik networking and VPN operations.']),
        ], projects=[
            Project(name='Academic ML study', description='Evaluated machine learning models using Python.',
                    technologies=['Python']),
            Project(name='Personal delivery lab', description='Developed a personal web application.',
                    facts=['Configured GitHub Actions CI/CD and published Docker images to GHCR.',
                           'Deployed releases to a Linux VPS with health checks and rollback.'],
                    technologies=['Linux', 'Docker', 'GitHub Actions CI/CD', 'Python']),
        ])
    dictionary = {'Python': 'intermediate', 'Kubernetes': 'basic', 'Docker': 'intermediate', 'Linux': 'hands_on',
                  'Windows Server': 'hands_on', 'VMware ESXi': 'hands_on', 'PowerShell': 'intermediate', 'VPN': 'hands_on',
                  'GitHub Actions CI/CD': 'intermediate', 'Git': 'hands_on', 'Watercolor': 'hands_on'}
    bank_path = tmp_path / 'skills.json'
    skills = [VerifiedSkill(id=f'skill_{i}', name=name, category='Technology', level=level,
        verified=True, allowed_in_cv=True, evidence=[SkillEvidence(
            source_type='manual_verified', source_id=f'manual:{i}', description=f'Fixture confirms {name}',
        )]) for i, (name, level) in enumerate(dictionary.items())]
    bank_path.write_text(SkillsDocument(skills=skills).model_dump_json())
    bank = SkillsBank(bank_path, profile)
    job = JobRequest(company='Synthetic Retail', role='Młodszy Inżynier Systemowy / DevOps', job_description=(
        'Nasze wymagania:\n- Znajomość zagadnień Docker i Kubernetes.\n- Podstawowa znajomość języka Python.\n'
        'Twój zakres obowiązków:\n- Konfiguracja środowisk i utrzymanie procesów CI/CD w Azure DevOps.\n'
        '- Praca z Azure Container Registry i zarządzanie obrazami kontenerów.'
    ))
    key = 'synthetic-key'
    validator = FactValidator(profile, bank, review_key=key)
    raw = TailoredResume(headline='Technical Support Engineer', professional_summary='', core_skills=[], experience=[])
    result = validator.validate(raw, job).resume
    assert result.headline == 'IT Infrastructure & Systems | Target: Junior DevOps'
    assert [item.title for item in result.experience] == ['Technical Support Engineer', 'IT Specialist']
    assert result.experience[0].bullets[0].text.startswith('Provided')
    assert len(result.experience[1].bullets) >= 3
    assert {'Python', 'Basic Kubernetes', 'Windows Server', 'VMware ESXi', 'PowerShell', 'VPN'} <= set(result.core_skills)
    assert not {'Azure DevOps', 'Azure Container Registry', 'Watercolor'} & set(result.core_skills)
    assert result.projects[0].name == 'Personal delivery lab'
    assert 'Project work' in result.professional_summary and '4+ years' in result.professional_summary
    assert result.section_order.index('experience') < result.section_order.index('projects') < result.section_order.index('education')
    assert valid_source_summary(result, profile, key)
    unchanged = validator.validate_manual_edit(result, result, job)
    assert not unchanged.issues
    assert unchanged.resume.headline == result.headline and unchanged.resume.skill_rows == result.skill_rows

    generator = PDFGenerator(Path('templates'), Path('static'), tmp_path)
    pdf, docx = tmp_path / 'sample.pdf', tmp_path / 'sample.docx'
    html = BeautifulSoup(render_html_resume(
        result, profile, generator=generator, template_name='modern_sidebar',
    ), 'html.parser').get_text(' ', strip=True)
    generator.generate(result, profile, pdf, template_name='modern_sidebar')
    generate_docx(result, profile, docx, template_name='modern_sidebar')
    for text in (html, ' '.join(page.extract_text() or '' for page in PdfReader(pdf).pages),
                 ' '.join(Document(docx).element.xpath('//w:t/text()'))):
        text = re.sub(r'\s+', ' ', text)
        assert 'Target: Junior DevOps' in text and 'Basic Kubernetes' in text
        assert 'Example Support' in text and 'Example Systems' in text
