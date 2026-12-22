"""Synthetic regressions for collapsed employer lists and component repairs."""

import json

import pytest

from app.core.config import Settings
from app.models.job import JobRequest
from app.services.analysis_validator import AnalysisValidator
from app.services.indexed_analysis import indexed_interpretation
from app.services.job_sections import extract_sections, normalize_source_layout
from app.services.ollama_analysis import (
    AnalysisInventory,
    CompactAssessment,
    CompactInterpretation,
    OllamaAnalysisError,
    needs_assessment,
)
from app.services.ollama_provider import OllamaProvider
from app.services.source_dispositions import known_source_context

COLLAPSED_OFFER = """Responsibilities:
- Providing on-site IT support to customers.
Must-haves:
- Practical experience in IT support for 3+ years. - Hands-on Linux administration experience is mandatory. - Proficiency in the relevant local language.
Nice-to-have:
- Experience supporting printers. - Flexible availability.
Reasons why this job would be interesting to you:
- The most important thing that we value in our employees is a commitment to continuous learning. The company supports them with educational platforms and a knowledge base.
"""


@pytest.mark.parametrize("heading", ["Must-haves:", "Must-have:", "Must haves:", "Must have:"])
def test_hyphenated_mandatory_heading_ends_responsibilities(heading):
    source = f"Responsibilities:\nProviding technical assistance.\n{heading}\nPractical experience with Linux."
    units, headings = extract_sections(source)
    assert heading.rstrip(":") in [value.rstrip(":") for value in headings]
    assert next(unit for unit in units if "Practical" in unit.quote).category == "mandatory"


def test_collapsed_bullets_are_separate_literal_conditions(profile):
    job = JobRequest(company="Synthetic", role="Support Technician", job_description=COLLAPSED_OFFER)
    inv = AnalysisInventory.build(job, profile)
    required = [p for p in inv.passages.values() if p["hints"] == ["mandatory"]]
    assert len(required) == 3
    assert all(needs_assessment(p) and p["text"] in COLLAPSED_OFFER for p in required)
    assert all(" - " not in p["text"] for p in required)
    learning = next(p for p in inv.passages.values() if "knowledge base" in p["text"])
    assert learning["hints"] == ["benefits"]
    assert not needs_assessment(learning)
    assert known_source_context(learning)
    assert normalize_source_layout(normalize_source_layout(COLLAPSED_OFFER)) == normalize_source_layout(COLLAPSED_OFFER)


@pytest.mark.parametrize("source", [
    "- Hands-on Linux support - including logs, permissions, and ownership.",
    "- English – from Upper-Intermediate and above.",
    "- Linux kernel version 6.1 - Stable branch.",
    "Knowledge of Linux. - Windows is a separate example in prose.",
])
def test_layout_preserves_technical_and_prose_dashes(source):
    assert normalize_source_layout(source) == source


@pytest.mark.asyncio
async def test_employer_learning_paragraph_is_not_an_unassessed_qualification(profile):
    job = JobRequest(company="Synthetic", role="Support Technician", job_description=COLLAPSED_OFFER)
    inv = AnalysisInventory.build(job, profile)
    calls = []

    class Provider:
        async def _chat(self, model, prompt, payload, **kwargs):
            calls.append(payload)
            return CompactInterpretation(rows=[
                CompactAssessment(p=p["id"], k="requirement", n=p["text"], s="missing",
                                  why="Not confirmed by the supplied synthetic profile.")
                if needs_assessment(inv.passages[p["id"]]) else
                CompactAssessment(p=p["id"], k=(
                    "responsibility" if inv.passages[p["id"]]["hints"] == ["responsibility"] else "context"
                ), n=p["text"][:120])
                for p in payload["passages"]
            ])

    result = await indexed_interpretation(Provider(), inv)
    assert len(calls) == 1
    assert any("knowledge base" in row["source_quote"] for row in result.source_context)
    assert not any("knowledge base" in requirement.name for requirement in result.requirements)
    validated = AnalysisValidator(profile).validate(
        result.to_analysis(job), f"{job.role}\n{job.job_description}", semantic=True,
    )
    assert validated.is_reliable
    assert not validated.unassessed_source_passages
    assert validated.requirement_counts["mandatory"] == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("repairs_evidence", [True, False])
@pytest.mark.parametrize("component_name", ["IT support experience", "Local language proficiency"])
async def test_component_evidence_error_repairs_only_owning_passage(
    profile, monkeypatch, repairs_evidence, component_name,
):
    support_case = component_name == "IT support experience"
    scope = "IT support" if support_case else "relevant local language proficiency"
    job = JobRequest(company="Synthetic", role="Support Technician", job_description=(
        f"Requirements\nExperience with PhotonStack and {scope}.\nExperience with OtherTool."
    ))
    inv = AnalysisInventory.build(job, profile)
    unrelated = next(fid for fid, entry in inv.evidence.items() if entry.kind == "experience")
    target = next(pid for pid, passage in inv.passages.items() if "PhotonStack" in passage["text"])
    calls = []
    provider = OllamaProvider(Settings(_env_file=None, ollama_analysis_recovery_calls=1))

    async def chat(model, prompt, payload, **kwargs):
        calls.append((prompt, payload))
        repaired = repairs_evidence and len(calls) > 1
        rows = []
        for passage in payload["passages"]:
            pid = passage["id"]
            if pid == target:
                rows.append(CompactAssessment(
                    p=pid, k="requirement", n=passage["text"], s="missing", op="all",
                    why="Each condition needs its own evidence.",
                    c=[
                        {"n": "PhotonStack", "s": "missing", "f": [], "why": "Not documented."},
                        {"n": component_name,
                         "s": "missing" if repaired else "partial" if support_case else "strong",
                         "f": [unrelated] if support_case and not repaired else [],
                         "why": "Not confirmed by relevant facts."},
                    ],
                ))
            elif "OtherTool" in passage["text"]:
                rows.append(CompactAssessment(p=pid, k="requirement", n=passage["text"],
                                              why="Not documented.", s="missing"))
            else:
                rows.append(CompactAssessment(p=pid, k="context"))
        return CompactInterpretation(rows=rows)

    monkeypatch.setattr(provider, "_chat", chat)
    if repairs_evidence:
        result = await provider.analyze_job(job, profile)
        assert result.is_reliable
        assert not result.evidence_issues
        assert all(req.status.value == "missing" for req in result.requirements)
        support = next(component for req in result.requirements for component in req.components
                       if component.name == component_name)
        assert support.status.value == "missing" and not support.source_fact_ids
    else:
        with pytest.raises(OllamaAnalysisError):
            await provider.analyze_job(job, profile)
    assert len(calls) == 2
    prompt, payload = calls[1]
    assert [p["id"] for p in payload["passages"]] == [target]
    issue = "Invalid or irrelevant evidence removed" if support_case else "Unsupported model confirmation corrected"
    assert f"{issue}: {component_name}." in prompt
    feedback = json.loads(prompt.split("VALIDATION FEEDBACK (correct these source/evidence errors): ", 1)[1])
    checked = next(item for item in feedback if isinstance(item, dict))
    child = next(c for c in checked["components"] if c["name"] == component_name)
    assert child["validated_status"] == "missing"
    assert child["retained_evidence_ids"] == []
