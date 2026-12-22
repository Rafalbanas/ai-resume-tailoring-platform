from pathlib import Path

import pytest

from app.models.candidate import CandidateProfile
from app.models.job import JobAnalysis, JobRequest
from app.models.resume import TailoredResume
from app.services.analysis_validator import AnalysisValidator
from app.services.fact_validator import FactValidator
from app.services.resume_editorial import distinct_skills
from scripts.pdf_parser_report import get_header_order


@pytest.mark.parametrize('fixture', ['veeva', 'comarch_sql', 'onerail'])
@pytest.mark.parametrize('career_change', [False, True])
def test_archived_postings_with_independent_profiles(fixture, career_change, profile):
    job = JobRequest.model_validate_json((Path('tests/fixtures/saved_jobs') / f'{fixture}.json').read_bytes())
    if career_change:
        profile = CandidateProfile.model_validate({
            'personal': {'name': 'Sample Architect', 'email': 'sample@example.test'},
            'experience': [{'company': 'Design Studio', 'title': 'Architect', 'start': '2021',
                            'end': '2024', 'facts': ['Developed drawings for residential buildings.']}],
            'projects': [{'name': 'Personal scripting', 'context': 'personal',
                          'description': 'Built a Python script for personal use.', 'technologies': ['Python']}],
        })
    raw = JobAnalysis(company=job.company, role=job.role, strong_matches=[], partial_matches=[],
                      missing_requirements=[], recommendation='REVIEW', match_level='LOW')
    analysis = AnalysisValidator(profile).validate(raw, f'{job.role}\n{job.job_description}')
    validator = FactValidator(profile, analysis=analysis)
    result = validator.validate(TailoredResume(headline='', professional_summary='', core_skills=[], experience=[]), job).resume
    assert result.experience
    assert all(any(e.company == row.company and e.title == row.title for e in profile.experience)
               for row in result.experience)
    assert not result.certifications
    if career_change:
        assert all('Python' not in bullet.text for row in result.experience for bullet in row.bullets)


def test_semantic_skills_keep_level_and_sources():
    resume = TailoredResume(headline='', professional_summary='', experience=[],
        core_skills=['SSH administration', 'Linux administration (SSH, systemd, logs)', 'Basic systemd service administration'],
        selected_skill_ids=['a', 'b', 'c'])
    distinct_skills(resume, semantic=True)
    assert resume.selected_skill_ids == ['b', 'c']


def test_parser_order_ignores_inline_heading_words():
    assert get_header_order('CONTACT\nExperience with testing\nPROJECTS\nCore Skills\n') == [
        'contact', 'projects', 'skills']


def test_academic_compaction_keeps_tools_and_scope():
    from app.services.content_quality import compact_academic_project

    overview = 'Python data pipeline for cycling FTP estimation and comparison of multiple machine learning models as part of the MSc thesis.'
    detail = 'Used Python, pandas and SHAP in a cycling FTP estimation pipeline and machine learning model comparison for the MSc thesis.'
    assert compact_academic_project(overview + ' ' + detail) == detail
    with_result = overview.replace('as part of', 'with a 15% improvement as part of')
    assert compact_academic_project(with_result + ' ' + detail) == with_result + ' ' + detail


def test_customer_scope_prefers_the_more_specific_attested_geography(profile):
    from app.models.job import JobRequirement
    from app.services.fact_catalog import FactCatalog
    from app.services.resume_editorial import grounded_intro

    profile.experience[0].end = '2024'
    profile.experience[0].facts = [
        'Supported customers across EMEA.', 'Worked with customers across EMEA, especially in the UK.',
        'Troubleshot network connectivity and supported customer applications.',
    ]
    job = JobRequest(company='Example', role='Customer Support',
                     job_description='Requirements\nTroubleshoot network connectivity for customers.')
    analysis = JobAnalysis(company='Example', role=job.role, strong_matches=[], partial_matches=[],
                           missing_requirements=[], recommendation='REVIEW', match_level='LOW',
                           requirements=[JobRequirement(name='Network connectivity')])
    catalog = FactCatalog(profile)
    text, sources = grounded_intro(catalog, job, analysis, evidence_first=True)
    assert 'especially in the UK' in text
    assert catalog.get('experience:0:fact:1').source_id in sources


@pytest.mark.parametrize('description', ['Wymagania: Python i obsługa użytkowników.', 'Requirements\n' + 'Python and SQL experience.\n' * 900])
def test_short_and_long_offers_with_sparse_profile(description):
    profile = CandidateProfile.model_validate({'personal': {'name': 'Sample', 'email': 'sample@example.test'}})
    job = JobRequest(company='Example', role='Analyst', job_description=description)
    result = FactValidator(profile).validate(TailoredResume(
        headline='Senior Analyst', professional_summary='I have 99 years of SQL experience.',
        core_skills=['SQL'], experience=[]), job).resume
    assert '99' not in result.professional_summary
    assert not result.core_skills
