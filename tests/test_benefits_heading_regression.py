import pytest

from app.models.job import JobRequest
from app.services.job_sections import extract_sections
from app.services.ollama_analysis import AnalysisInventory, needs_assessment
from app.services.source_dispositions import known_source_context


@pytest.mark.parametrize("heading", [
    "What can you expect from us?",
    "Here’s what we offer:",
    "Here's what we offer:",
    "Perks and benefits"
])
def test_extract_sections_benefits_headings(heading):
    source = f"Requirements\nKnowledge of Intune.\n{heading}\nGroup life insurance.\nWorkation.\nShared costs for professional training and certifications."
    units, headings = extract_sections(source)

    # Check that the heading was recognized
    assert heading.rstrip(':') in headings

    assert next(unit for unit in units if unit.quote == "Knowledge of Intune.").category == "mandatory"
    # Check that the lines after the heading are categorized as 'benefits'
    benefits_labels = ["Group life insurance.", "Workation.", "Shared costs for professional training and certifications."]
    for label in benefits_labels:
        unit = next(u for u in units if label in u.quote)
        assert unit.category == "benefits"
        assert unit.section == heading.rstrip(':')


@pytest.mark.parametrize("heading", [
    "What can you expect from us?",
    "Here’s what we offer:",
    "Here's what we offer:",
    "Perks and benefits",
])
def test_inventory_benefits_logic(profile, heading):
    # Use same source as first test logic
    source = f"Requirements\nKnowledge of Intune.\n{heading}\nGroup life insurance.\nWorkation.\nShared costs for professional training and certifications."

    job = JobRequest(
        company="Synthetic",
        role="Support",
        job_description=source
    )

    # Build inventory
    inv = AnalysisInventory.build(job, profile)

    # Check fragment "Group life insurance."
    # It should be identified as context/benefit
    pid = next(pid for pid, p in inv.passages.items() if "Group life insurance." in p['text'])
    passage = inv.passages[pid]

    # Requirements from prompt: known_source_context(passage)==True and needs_assessment(passage)==False
    assert known_source_context(passage) is True
    assert passage['context_only'] is True
    assert needs_assessment(passage) is False


def test_real_qualification_under_benefit_heading(profile):
    # Even if the heading is 'Perks and benefits', a 'must have' line is still a requirement.
    source = "Perks and benefits\nYou must have experience with Intune."

    job = JobRequest(
        company="Synthetic",
        role="Support",
        job_description=source
    )

    inv = AnalysisInventory.build(job, profile)

    # The passage with Intune should be a requirement, not a benefit/context.
    pid = next(pid for pid, p in inv.passages.items() if "Intune" in p['text'])
    passage = inv.passages[pid]

    # Requirements: needs_assessment==True and known_source_context==False
    assert needs_assessment(passage) is True
    assert known_source_context(passage) is False
    assert passage['context_only'] is False
