from app.models.job import JobRequest
from app.models.resume import TailoredResume
from app.services.fact_validator import FactValidator
from scripts.compare_resume_richness import OFFERS, rich_profile, sparse_draft


def test_weak_project_match_does_not_empty_the_only_practical_section():
    profile = rich_profile()
    profile.experience = []
    job = JobRequest(company="Example", role="Technical Support Engineer",
                     job_description="Requirements\n" + OFFERS["Technical Support Engineer"])
    draft = TailoredResume(headline="", professional_summary="", core_skills=[], experience=[])
    result = FactValidator(profile).validate(draft, job).resume
    assert result.experience == []
    assert result.projects
    assert all(p.source_fact_ids for p in result.projects)


def test_custom_cv_is_not_pruned_by_standard_job_filter():
    profile = rich_profile()
    job = JobRequest(company="Example", role="Technical Support Engineer", workflow="custom",
                     custom_instructions="Highlight Python, SQL, documentation and incidents, and keep both projects.")
    result = FactValidator(profile).validate(sparse_draft(profile), job).resume
    assert {p.name for p in result.projects} == {p.name for p in profile.projects}
