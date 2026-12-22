import pytest

from app.models.job import JobAnalysis, JobRequest
from app.services.analysis_validator import AnalysisValidator
from app.services.ollama_analysis import AnalysisInventory, needs_assessment


def assess(profile, text, **kwargs):
    candidate = JobAnalysis(company='Example', role='Engineer', strong_matches=[], partial_matches=[],
                            missing_requirements=[], recommendation='REVIEW', match_level='LOW', **kwargs)
    return AnalysisValidator(profile).validate(candidate, text, semantic=bool(kwargs))


OFFER = """The role entails
Maintaining technical documentation
Participating in a regular weekend working rotation
What we are looking for in you
Knowledge or basic hands-on experience on 2 or more of:
Linux
Python
Networking (bonding, bridging)
Virtualization / Cloud computing concepts (monitoring, orchestration)
Ability to learn quickly
Ability to travel internationally twice a year
Nice-to-have skills
Docker
What we offer colleagues
Opportunity to travel to new locations
Annual compensation review"""


def test_flat_nested_list_and_conditions(profile):
    report = assess(profile, OFFER)
    assert report.is_reliable, report.reasoning_summary
    assert report.source_coverage == {'total': 7, 'assessed': 7}
    group, soft, extra = report.requirements
    assert group.minimum_required == 2 and group.status == 'strong'
    assert len(group.components) == 4 and len(group.source_quotes) == 5
    assert report.scoring_counts['mandatory_groups'] == 2
    assert soft.name == 'Ability to learn quickly' and extra.priority == 'preferred'
    assert len(report.responsibilities) == 1
    assert report.confirmation_required == ['Participating in a regular weekend working rotation',
                                            'Ability to travel internationally twice a year']
    assert not set(report.confirmation_required) & set(report.missing_requirements)
    assert JobAnalysis.model_validate_json(report.model_dump_json()) == report


@pytest.mark.parametrize(('text', 'status'), [
    ('2 of 4: Python, Linux, Azure, Docker', 'strong'),
    ('2 of 4: Python, Rust, Azure, Docker', 'partial'),
    ('At least one of: Rust, Python, Docker', 'strong'),
    ('At least one of the following:\n- Rust\n- Python\n- Docker', 'strong'),
    ('At least one of: Rust, Ruby, Docker', 'missing'),
    ('Python or Docker', 'strong'),
])
def test_one_weight_and_distinct_confirmations(profile, text, status):
    report = assess(profile, 'Requirements\n' + text)
    assert report.is_reliable, report.reasoning_summary
    assert report.scoring_counts['mandatory_groups'] == 1
    assert report.requirements[0].status == status


def test_malformed_group_requires_review(profile):
    assert not assess(profile, 'Requirements\n2 of 4: Linux, Linux, Python, Azure').is_reliable


def test_model_context_cannot_hide_qualification(profile):
    text = 'What we are looking for in you\nExceptional academic track record\nLinux server administration'
    report = assess(profile, text, source_context=[{'source_quote': q} for q in text.splitlines()])
    assert not report.is_reliable
    assert any('Linux server administration' in note for note in report.validation_corrections)
    assert any(r.name == 'Linux server administration' for r in report.requirements)


def test_inventory_requests_individual_list_evidence(profile):
    inventory = AnalysisInventory.build(JobRequest(role='Support', company='Example', job_description=OFFER), profile)
    by_text = {v['text']: v for v in inventory.passages.values()}
    assert needs_assessment(by_text['Linux'])
    assert needs_assessment(by_text['Python'])
    assert by_text['Ability to travel internationally twice a year']['context_only']


def test_revalidation_of_model_results_does_not_duplicate_or_lose_the_group(profile):
    from app.services.ollama_analysis import CompactAssessment, assessment_priority, needs_responsibility

    job = JobRequest(company='Example', role='Support', job_description=OFFER)
    inv = AnalysisInventory.build(job, profile)
    rows = [CompactAssessment(
        p=pid, k='requirement' if needs_assessment(p) else 'responsibility' if needs_responsibility(p) else 'context',
        n=p['text'], priority=assessment_priority(p) or 'preferred', s='missing', why='No evidence cited.',
    ) for pid, p in inv.passages.items()]
    candidate = inv.expand(rows).to_analysis(job)
    for _ in range(2):
        candidate = AnalysisValidator(profile).validate(candidate, job.role + '\n' + OFFER, semantic=True)
        assert candidate.is_reliable, candidate.reasoning_summary
        assert len(candidate.requirements) == 3
        group, = (r for r in candidate.requirements if r.minimum_required)
        assert group.status == 'strong' and group.source_fact_ids


def test_evidence_summary_prefers_actual_use_and_deduplicates():
    from app.models.job import JobRequirement
    from app.services.qualification_groups import ranked_evidence

    req = JobRequirement(name='Linux troubleshooting',
                         evidence=['Linux', 'SSH', 'linux.', 'Linux troubleshooting using logs'],
                         evidence_sources=[{'fact': 'Linux', 'strength': 'declaration'},
                                           {'fact': 'Linux troubleshooting using logs', 'strength': 'documented_use'}])
    facts = ranked_evidence(req)
    assert facts[0] == 'Linux troubleshooting using logs' and len(facts) == 3


def test_report_view_collapses_evidence_and_separates_conditions(profile, resume_payload):
    from bs4 import BeautifulSoup
    from fastapi.testclient import TestClient

    from app.main import app
    from app.models.resume import TailoredResume, WorkflowResponse
    from tests.test_analysis_history import login

    job = JobRequest(company='Example', role='Support', job_description=OFFER)
    report = assess(profile, OFFER)
    report.match_evidence[report.strong_matches[0]] = ['first', 'second', 'third', 'fourth']
    with TestClient(app) as client:
        login(client)
        draft = app.state.storage.save_draft(job, WorkflowResponse(
            analysis=report, resume=TailoredResume.model_validate(resume_payload)))
        page = client.get(f'/analysis/{draft}')
        assert page.status_code == 200
        soup = BeautifulSoup(page.text, 'html.parser')
        assert 'Requires user confirmation' in soup.text and '7 of 7' in soup.text
        assert 'At least 2 of 4 required' in soup.text
        chip = soup.select_one('.match-grid .chip-item')
        assert 'third' in chip.small.text and 'fourth' not in chip.small.text
        assert 'fourth' in chip.details.text and 'first' not in chip.details.text
