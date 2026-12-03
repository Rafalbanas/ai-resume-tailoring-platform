"""Synthetic offer families exercise JSON, actual HTML and PDF export."""
from pathlib import Path

import pytest
from pypdf import PdfReader

from app.models.job import JobRequest
from app.models.resume import TailoredResume
from app.models.skills import SkillEvidence, SkillsDocument, VerifiedSkill
from app.services.fact_validator import FactValidator
from app.services.pdf_generator import PDFGenerator
from app.services.skills_bank import SkillsBank


@pytest.mark.parametrize('title,must,nice,duty', [
    ('Technical Support Engineer', 'SQL', 'Python', 'Docker'),
    ('Application Support Engineer', 'SQL', 'Python', 'Docker'),
    ('Infrastructure Engineer', 'Linux', 'Bash', 'Docker'),
    ('DevOps Engineer', 'Docker', 'Linux', 'Python'),
    ('Backend Developer', 'Python', 'SQL', 'Docker'),
    ('Data/ML Engineer', 'Python', 'SQL', 'Docker'),
])
def test_editorial_role_matrix_selection(tmp_path, profile, title, must, nice, duty):
    original = profile.model_dump()
    # Reverse bank order to ensure evidence priorities, not insertion, win.
    labels = ['SQLite', 'Alembic', duty, nice, must]
    skills = [VerifiedSkill(
        id=f'skill_{label.lower()}', name=label, category='Synthetic',
        level='hands_on', verified=True, allowed_in_cv=True,
        evidence=[SkillEvidence(
            source_type='manual_verified', source_id=f'manual:{label.lower()}',
            description='Explicit synthetic verification',
        )],
    ) for label in labels]
    path = tmp_path / 'skills.json'
    path.write_text(SkillsDocument(skills=skills).model_dump_json(), encoding='utf-8')
    store = SkillsBank(path, profile)
    job = JobRequest(company='Synthetic', role=title, job_description=(
        f'Requirements:\nExperience with {must}.\n'
        f'Nice to have:\nExperience with {nice}.\n'
        f'Responsibilities:\nMaintain {duty}.'
    ))
    candidate = TailoredResume(
        headline='Candidate', professional_summary='A synthetic professional profile.',
        core_skills=['Unconfirmed Skill'], experience=[],
    )
    validator = FactValidator(profile, store)
    result = validator.validate(candidate, job).resume
    assert profile.model_dump() == original
    assert result.core_skills == [must, nice, duty]
    assert result.selected_skill_ids == [f'skill_{label.lower()}' for label in (must, nice, duty)]
    assert all(validator.catalog.get(sid) for exp in result.experience
               for bullet in exp.bullets for sid in bullet.source_fact_ids)

    generator = PDFGenerator(Path('templates'), Path('static'), tmp_path)
    html = generator.render_html(result, profile, template_name='ats_classic')
    pdf_path = tmp_path / 'cv.pdf'
    generator.generate(result, profile, pdf_path, template_name='ats_classic')
    pdf_text = ' '.join(page.extract_text() or '' for page in PdfReader(pdf_path).pages)
    for label in (must, nice, duty):
        assert label in html
        assert label in pdf_text
    for label in ('SQLite', 'Alembic', 'Unconfirmed Skill'):
        assert label not in html
        assert label not in pdf_text
