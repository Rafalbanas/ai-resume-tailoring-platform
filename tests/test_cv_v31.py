from app.models.job import JobRequest
from app.models.resume import TailoredResume
from app.services.fact_validator import FactValidator
from app.services.resume_editorial import chained_conjunctions
from app.services.role_focus import skill_focus_score


def test_scoped_copy_edit_preserves_source_and_stabilizes(profile):
    profile.experience[0].facts.append('Supported router networking and VPN and tunnel operations.')
    validator = FactValidator(profile)
    job = JobRequest(company='Example', role='Network Engineer',
                     job_description='Requirements\nNetworking, VPN and tunnel operations.')
    result = validator.validate(TailoredResume(headline='', professional_summary='', core_skills=[], experience=[]), job).resume
    expected = 'Supported router networking, as well as VPN and tunnel operations.'
    bullet = next(b for b in result.experience[0].bullets if b.text == expected)
    assert not chained_conjunctions(bullet.text)
    assert validator.catalog.get(bullet.source_fact_ids[0]).text == profile.experience[0].facts[-1]
    assert validator.validate(result, job).resume.experience == result.experience


def test_infrastructure_skill_rank_is_not_inferred_from_library_name():
    role = 'DevOps Engineer'
    assert skill_focus_score('Basic Bash', 'Bash shell scripting', role) > skill_focus_score(
        'python-docx generation', 'Python document generation', role)


def test_structured_offer_keeps_verified_complement_but_not_unrelated_library(tmp_path, profile):
    from tests.test_skills_bank import bank, resume, skill

    tools = [skill('Linux'), skill('Docker'), skill('Python'),
             skill('Bash', level='basic'), skill('python-docx generation')]
    validator = FactValidator(profile, bank(tmp_path, profile, tools))
    job = JobRequest(company='Example', role='Infrastructure Engineer',
                     job_description='Requirements\nLinux\nDocker\nPython\nAutomated deployments')
    result = validator.validate(resume([]), job).resume
    assert 'Basic Bash' in result.core_skills
    assert 'python-docx generation' not in result.core_skills
    assert len(result.selected_skill_ids) == len(result.core_skills)
