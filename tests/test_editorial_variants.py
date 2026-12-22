from io import BytesIO
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.models.candidate import Project
from app.models.job import JobRequest, JobRequirement
from app.models.resume import TailoredResume
from app.services.fact_validator import FactValidator
from app.services.job_extractors import JobExtractorService
from app.services.job_extractors.base import ExtractionCandidate
from app.services.resume_editorial import distinct_skills, editorial_issues, skill_groups
from app.services.resume_export import check_reading_order
from tests.test_provider_fallback import sample_workflow_response
from tests.test_recording_demo import sign_in


def draft(**fields):
    return TailoredResume(headline='', professional_summary='', experience=[], core_skills=[], **fields)


def test_target_is_explicit_not_a_new_occupation(profile):
    job = JobRequest(company='Example', role='Automation Developer', job_description='Requirements\nPython automation experience.')
    analysis = sample_workflow_response('mock', 'test').analysis
    analysis.requirements = [JobRequirement(name='Python', status='strong', source_fact_ids=['experience:0:fact:0'])]
    validator = FactValidator(profile, analysis=analysis)
    candidate = draft()
    candidate.professional_summary = 'Results-driven professional with a proven track record.'
    report = validator.validate(candidate, job).resume
    assert report.headline == 'Target: Automation Developer'
    assert report.experience[0].title == profile.experience[0].title
    assert 'track record' not in report.professional_summary
    assert validator.validate(report, job).resume.headline == report.headline


def test_project_evidence_can_lead_even_for_support(profile):
    profile.projects = [Project(name='Storage lab', description='Maintained Linux hosts in a personal lab.',
                                facts=['Investigated storage failures on Linux.'], technologies=['Linux'])]
    analysis = sample_workflow_response('mock', 'test').analysis
    analysis.requirements = [JobRequirement(name='Linux', status='strong', source_fact_ids=['project:0:fact:0']),
                             JobRequirement(name='Python', status='strong', priority='preferred',
                                            source_fact_ids=['experience:0:fact:0'])]
    job = JobRequest(company='Example', role='Support Engineer', job_description='Requirements\nLinux\nStorage administration\nPreferred\nPython')
    resume = FactValidator(profile, analysis=analysis).validate(draft(), job).resume
    assert resume.section_order.index('projects') < resume.section_order.index('experience')
    assert resume.projects[0].name == 'Storage lab'


def test_grouping_keeps_conservative_proficiency_and_source_identity():
    resume = draft()
    resume.core_skills = ['K8s', 'Basic Kubernetes', 'DNS', 'Python', 'Linux', 'SSH', 'Postgres', 'PostgreSQL']
    resume.selected_skill_ids = [str(i) for i in range(len(resume.core_skills))]
    distinct_skills(resume)
    assert resume.core_skills == ['Basic Kubernetes', 'DNS', 'Python', 'Linux', 'SSH', 'Postgres']
    assert resume.selected_skill_ids == ['1', '2', '3', '4', '5', '6']
    assert skill_groups(resume.core_skills)['Networking'] == ['DNS']


def test_detect_inverted_dates_and_bad_grammar(profile):
    profile.experience[0].start, profile.experience[0].end = '2025-03', '2024-01'
    job = JobRequest(company='Example', role='Engineer', job_description='Requirements\nPython programming fundamentals.')
    result = FactValidator(profile).validate(draft(), job)
    assert any('ends before' in note for note in result.warnings)
    result.resume.professional_summary = 'I has experience with the the platform.'
    assert any('grammar' in note for note in editorial_issues(result.resume, profile))


def test_reading_order_is_not_just_presence():
    markup = '<main><h1>Engineering</h1><h2>Experience</h2><h3>Example</h3><h2>Skills</h2></main>'
    check_reading_order('Engineering Experience Example Skills', markup)
    with pytest.raises(ValueError, match='extraction order'):
        check_reading_order('Engineering Skills Experience Example', markup)


def test_hidden_section_is_reversible_and_cannot_add_credentials(profile):
    from app.models.resume import ResumeCertification
    from app.services.resume_editor import apply_resume_edits
    job = JobRequest(company='Example', role='Engineer', job_description='Requirements\nPython programming fundamentals.')
    validator = FactValidator(profile)
    original = validator.validate(draft(), job).resume
    edited = apply_resume_edits(original, {'section_visibility': 'edit', 'hide_education': 'on'})
    assert edited.excluded_sections == ['education']
    assert apply_resume_edits(edited, {'section_visibility': 'edit'}) == original
    edited.certifications.append(ResumeCertification(name='Unverified certificate'))
    assert any(i['field'] == 'certifications' for i in validator.validate_manual_edit(original, edited, job).issues)


def test_review_cannot_turn_counts_into_rates(profile):
    from app.services.fact_catalog import FactCatalog
    from app.services.resume_editorial import unsupported_metrics
    profile.experience[0].facts.append('Supported 120 users in 2 offices.')
    entries = FactCatalog(profile).prompt_entries
    assert unsupported_metrics('Increased capacity by 120%.', entries) == {'120%'}
    assert not unsupported_metrics('Supported 120 users.', entries)


def test_confirmation_cannot_override_new_tenure(profile):
    from fastapi import HTTPException

    from app.services.summary_confirmation import require_confirmation, summary_review
    from app.services.summary_review import sign_summary

    resume = draft()
    resume.professional_summary = 'I have supported Python systems for 42 years.'
    resume.summary_source_fact_ids = ['summary:0']
    resume.summary_attestation = sign_summary(resume, profile, 'secret')
    review = summary_review(resume, profile, 'secret', 'draft')
    assert review['model_reviewed'] and review['unsupported_metrics'] == ['42']
    with pytest.raises(HTTPException, match='Unsupported figures'):
        require_confirmation(review, 'on', review['token'])


def test_application_restriction_stops_provider_before_review():
    with TestClient(app) as client:
        sign_in(client)
        data = dict(company='Example', role='Engineer', csrf_token=client.cookies.get('csrf_token'),
                    job_description='Requirements: Linux and SSH.\nDo not use AI to write your application.')
        for endpoint in ['/analyze', '/compare']:
            response = client.post(endpoint, data=data)
            assert response.status_code == 409
        assert 'Write or paste my own CV without AI' in client.get('/').text


def test_profile_followup_binds_confirmed_scale_to_employer():
    from app.services.evidence_gaps import profile_questions
    from tests.test_provider_fallback import job
    with TestClient(app) as client:
        sign_in(client)
        response = sample_workflow_response('mock', 'test')
        draft_id = app.state.storage.save_draft(job(), response)
        question = next(q for q in profile_questions(response.analysis, app.state.profile)
                        if q.get('kind') == 'experience')
        form = dict(csrf_token=client.cookies.get('csrf_token'), question_id=question['id'],
                    details='Supported 125 users across four sites.', answer='confirm',
                    experience_context='employment', scope='practical')
        path = f'/analysis/{draft_id}/evidence'
        assert client.post(path, data=form).status_code == 400
        form['save_consent'] = 'on'
        assert client.post(path, data={**form, 'experience_context': 'project'}).status_code == 400
        assert client.post(path, data=form, follow_redirects=False).status_code == 303
        profile = app.state.profile
        assert [e.company for e in profile.experience if form['details'] in e.facts] == [question['owner']]
        assert form['details'] not in profile.summary_facts
        assert question not in profile_questions(response.analysis, profile)


def test_policy_in_application_form_is_separate_from_job_text():
    from app.core.config import Settings
    service = JobExtractorService(Settings())
    candidate = ExtractionCandidate(job_description='Experience with networking tools and APIs. ' * 3)
    result = service._result(candidate, 'https://example.org', 'html',
                             page_html='<label>Use of <b>AI</b> tools is prohibited during interviews.</label>')
    assert 'prohibited' in result.recruitment_notice
    assert result.job_description == candidate.job_description
    assert 'prohibited' in JobRequest(role='Support', company='Example',
                                     job_description=result.job_description,
                                     recruitment_notice=result.recruitment_notice).recruitment_notice


def test_ai_policy_inside_required_section_is_not_a_qualification():
    from app.services.job_sections import extract_sections
    units, _ = extract_sections('Requirements\nLinux administration\nAI tools are prohibited during the interview.\nSSH')
    assert [u.category for u in units] == ['mandatory', 'recruitment', 'mandatory']


def test_pdf_pair_uses_saved_reviewed_resume_and_does_not_replace_it(synthetic_download, monkeypatch):
    with TestClient(app) as client:
        sign_in(client)
        slug = 'pair_test'
        synthetic_download(app, slug, b'original')
        route = f'/preview/{slug}/pdf-variants'
        assert client.post(route, data={'csrf_token': 'bad'}).status_code == 403
        def generate(resume, profile, path, guide, *, template_name, photo_enabled):
            assert resume.professional_summary == profile.summary_facts[0]
            assert not photo_enabled
            path.write_bytes(template_name.encode())
        monkeypatch.setattr(app.state.pdf_generator, 'generate', generate)
        response = client.post(route, data={'csrf_token': client.cookies.get('csrf_token')})
        assert response.status_code == 200
        with ZipFile(BytesIO(response.content)) as archive:
            assert archive.read('ATS-Friendly.pdf') == b'ats_classic'
            assert archive.read('Modern-Sidebar.pdf') == b'modern_sidebar'
        assert app.state.storage.artifact(slug, 'resume.pdf').read_bytes() == b'original'
