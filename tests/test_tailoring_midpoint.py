import pytest

from app.models.job import JobRequest
from app.services.fact_validator import FactValidator
from scripts.compare_resume_richness import OFFERS, rich_profile, sparse_draft


@pytest.mark.parametrize("role,first_project,featured_skill", [
    ("ML Engineer", "Academic ML thesis", "Machine Learning"),
    ("DevOps Engineer", "Personal operations lab", "Docker"),
    ("Technical Support Engineer", None, "SQL"),
])
def test_midpoint_highlights_role_evidence_without_changing_identity(role, first_project, featured_skill):
    profile = rich_profile()
    if role == "ML Engineer":
        profile.projects.reverse()
    validation = FactValidator(profile)
    draft = sparse_draft(profile)
    job = JobRequest(company="Example", role=role, job_description="Requirements\n" + OFFERS[role])
    target, middle, source = [
        validation.validate(draft, job.model_copy(update={"tailoring_level": level})).resume
        for level in (0, .5, 1)
    ]
    assert set(middle.core_skills) == set(source.core_skills)
    assert middle.core_skills.index(featured_skill) <= source.core_skills.index(featured_skill)
    assert middle.professional_summary != source.professional_summary
    assert source.projects[0].name == profile.projects[0].name
    assert source.headline == profile.experience[0].title
    for cv in (target, middle, source):
        assert [e.title for e in cv.experience] == [e.title for e in profile.experience]
        assert "Kubernetes" not in cv.model_dump_json()
    if first_project:
        assert middle.projects[0].name == target.projects[0].name == first_project
        # Relevant operational employment competes with the DevOps lab; only
        # the academic ML evidence has a clear project-only advantage here.
        leading, trailing = ('projects', 'experience') if role == 'ML Engineer' else ('experience', 'projects')
        assert middle.section_order.index(leading) < middle.section_order.index(trailing)
        assert middle.headline != source.headline
    else:
        assert middle.section_order.index("experience") < middle.section_order.index("projects")


def test_clear_project_advantage_can_lead_for_devops_without_role_exception():
    profile = rich_profile()
    for experience in profile.experience:
        experience.facts = ['Maintained office inventory.']
    validator = FactValidator(profile)
    job = JobRequest(company='Synthetic', role='DevOps Engineer',
                     job_description='Requirements\n' + OFFERS['DevOps Engineer'], tailoring_level=.5)
    result = validator.validate(sparse_draft(profile), job).resume
    assert result.section_order.index('experience') < result.section_order.index('projects')
    assert result.experience[0].title == profile.experience[0].title
