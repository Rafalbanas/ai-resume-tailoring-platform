from app.models.candidate import Project
from app.models.job import JobRequest
from app.services.content_quality import project_sentences
from app.services.fact_validator import FactValidator


def test_same_project_has_a_role_specific_budget(profile):
    project = Project(name='Delivery lab', description='Built a Linux application.',
                      facts=['Tested Linux deployment.', 'Published Docker images.', 'Configured Linux rollback.'])
    profile.projects = [project]
    validator = FactValidator(profile)

    def sentences(role):
        job = JobRequest(company='Example', role=role, job_description='Requirements\nLinux deployment Docker rollback')
        return project_sentences(validator._project_content(project, job)[0])

    assert 1 <= len(sentences('Technical Support Engineer')) <= 2
    assert len(sentences('DevOps Engineer')) > 2
