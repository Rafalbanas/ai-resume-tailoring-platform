import pytest

from app.models.candidate import CandidateProfile, Experience, Personal
from app.models.job import JobRequest
from app.models.resume import ResumeBullet, ResumeExperience, TailoredResume
from app.services.fact_validator import FactValidator
from app.services.ollama_draft_review import sign_bullet, valid_bullet_attestation


@pytest.mark.parametrize(('end', 'start_verb'), [('2023-12', 'Managed'), ('Present', 'Manages')])
def test_reviewed_bullet_normalizes_only_ended_employment_without_losing_attestation(end, start_verb):
    profile = CandidateProfile(personal=Personal(name='Synthetic Candidate'), experience=[
        Experience(company='Example Applications', title='Technical Support Engineer', start='2022-01', end=end,
                   facts=['Manages support cases and documents in Salesforce for business partners.']),
    ])
    key = 'synthetic-bullet-review'
    validator = FactValidator(profile, review_key=key)
    source_id, = validator.catalog.direct_sources(profile.experience[0].facts[0])
    bullet = ResumeBullet(text=profile.experience[0].facts[0], source_fact_ids=[source_id])
    job = JobRequest(company='Synthetic Lab', role='Technical Support Engineer',
                     job_description='Requirements:\nExperience with Salesforce support for business partners.')
    draft = TailoredResume(headline='Technical Support Engineer', professional_summary='', core_skills=[], experience=[
        ResumeExperience(company='Example Applications', title='Technical Support Engineer',
                         dates='2022 – 2023', bullets=[bullet]),
    ])
    draft._bullet_attestations = [sign_bullet(bullet, profile, key)]
    assert valid_bullet_attestation(bullet, draft, profile, key)
    result = validator.validate(draft, job).resume
    expected = f'{start_verb} support cases and documents in Salesforce for business partners.'
    for candidate in (result, validator.validate(result, job).resume):
        rendered, = candidate.experience[0].bullets
        assert rendered.text == expected and rendered.source_fact_ids == [source_id]
        assert valid_bullet_attestation(rendered, candidate, profile, key)
