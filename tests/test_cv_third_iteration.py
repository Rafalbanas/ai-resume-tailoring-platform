from app.models.candidate import CandidateProfile
from app.models.job import JobAnalysis, JobRequest, JobRequirement
from app.services.fact_catalog import FactCatalog
from app.services.resume_editorial import chained_conjunctions, grounded_intro, repeats_summary


def test_summary_uses_scope_and_ranks_projects_independently_of_input_order():
    profile = CandidateProfile.model_validate({
        'personal': {'name': 'Sample', 'email': 'sample@example.test'},
        'summary_facts': ['IT technician with more than three years of experience in support.'],
        'experience': [{'company': 'Example', 'title': 'Support Technician', 'start': '2020', 'end': '2024',
                        'facts': ['Supported Windows workstations.', 'Worked with customers across EMEA, especially in the UK.']}],
        'projects': [{'name': 'Portfolio', 'context': 'personal',
                      'facts': ['Implemented an API with Python.', 'Configured Docker containers with health checks.']}],
    })
    def summary(role, text, requirements):
        job = JobRequest(company='Example', role=role, job_description=text)
        analysis = JobAnalysis(company='Example', role=role, strong_matches=[], partial_matches=[],
                               missing_requirements=[], recommendation='REVIEW', match_level='LOW',
                               requirements=[JobRequirement(name=name) for name in requirements])
        return grounded_intro(FactCatalog(profile), job, analysis, evidence_first=True)[0]
    platform = ['Docker containers', 'health checks', 'Python API']
    first = summary('Platform Engineer', 'Requirements\n' + '\n'.join(platform), platform)
    profile.projects[0].facts.reverse()
    assert first == summary('Platform Engineer', 'Requirements\n' + '\n'.join(platform), platform)
    assert 'personal' in first and 'three years' not in first and 'EMEA' not in first
    assert 'three years of experience in support' in summary(
        'Technical Support', 'Requirements\nWindows workstations and customer support.', ['Windows workstations'])


def test_editor_detects_chain_and_exact_reused_clause():
    assert chained_conjunctions('Supported networking and VPN and tunnel operations.')
    assert not chained_conjunctions('Configured DNS and DHCP.')
    assert repeats_summary('At Example, I configured DNS and DHCP.', 'Configured DNS and DHCP.')
    assert not repeats_summary('I configured DNS here.', 'Configured DNS and DHCP.')
