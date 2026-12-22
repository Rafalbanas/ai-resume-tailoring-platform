"""Stale benefit rows are reclassified, not hidden or silently saved."""
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.models.job import JobRequest
from app.models.resume import TailoredResume, WorkflowResponse
from app.services.analysis_refresh import refresh_analysis_context
from app.services.ollama_analysis import AnalysisInventory, CompactAssessment
from tests.test_analysis_history import login

SOURCE = """Requirements
Knowledge of Microsoft Intune.
What can you expect from us?
Here’s what we offer:
Health and well-being
Group life insurance.
24/7 Employee Support Program.
Flexibility at work
Workation.
Perks and benefits
Sport cards.
Growth opportunities
Free e-learning platforms.
Shared costs for professional training and certifications.
"""


def poisoned_analysis(profile):
    job = JobRequest(company="Synthetic", role="Endpoint Technician", job_description=SOURCE)
    inv = AnalysisInventory.build(job, profile)
    rows = []
    for pid, passage in inv.passages.items():
        text = passage["text"]
        if text == "Knowledge of Microsoft Intune.":
            rows.append(CompactAssessment(p=pid, k="requirement", n="Microsoft Intune",
                                          s="missing", why="Not documented."))
        elif text.endswith("."):
            rows.append(CompactAssessment(p=pid, k="requirement", n=text, priority="preferred",
                                          s="missing", why="Erroneously treated as a candidate requirement."))
        else:
            rows.append(CompactAssessment(p=pid, k="context"))
    analysis = inv.expand(rows).to_analysis(job)
    analysis.validation_version = 2
    analysis.analysis_method = "llm_validated"
    analysis.is_reliable = True
    return job, analysis


def test_refresh_recalculates_stale_benefit_rows_without_mutating_source(profile):
    job, analysis = poisoned_analysis(profile)
    before = analysis.model_dump_json()
    checked = refresh_analysis_context(analysis, job, profile)
    assert checked is not analysis
    assert analysis.model_dump_json() == before
    assert checked.is_reliable
    assert [(r.name, r.status.value) for r in checked.requirements] == [("Microsoft Intune", "missing")]
    assert checked.missing_requirements == ["Microsoft Intune"]
    assert checked.requirement_counts["mandatory"] == 1
    assert checked.requirement_counts["preferred"] == 0
    assert any("Group life insurance" in row["source_quote"] for row in checked.source_context)
    assert checked.validation_corrections
    again = refresh_analysis_context(checked, job, profile)
    assert again is checked


def test_refresh_does_not_clear_unresolved_source_passages(profile):
    job, analysis = poisoned_analysis(profile)
    analysis.is_reliable = False
    analysis.unassessed_source_passages = ["Knowledge of Microsoft Intune."]
    checked = refresh_analysis_context(analysis, job, profile)
    assert not checked.is_reliable
    assert "Knowledge of Microsoft Intune." in checked.unassessed_source_passages


def test_no_refresh_for_clean_or_custom_analysis(profile, monkeypatch):
    from app.services import analysis_refresh

    job, analysis = poisoned_analysis(profile)
    analysis.requirements = [r for r in analysis.requirements if r.name == "Microsoft Intune"]

    def forbidden(*args, **kwargs):
        pytest.fail("A clean report should not need revalidation.")

    monkeypatch.setattr(analysis_refresh, "AnalysisValidator", forbidden)
    assert refresh_analysis_context(analysis, job, profile) is analysis
    custom = JobRequest(company="Synthetic", role="Endpoint Technician", workflow="custom",
                        custom_instructions="A synthetic general CV request.")
    _, contaminated = poisoned_analysis(profile)
    assert refresh_analysis_context(contaminated, custom, profile) is contaminated


def test_saved_analysis_view_refreshes_without_ai_or_persisting_changes(profile, resume_payload, monkeypatch):
    with TestClient(app) as client:
        login(client)
        job, analysis = poisoned_analysis(profile)
        response = WorkflowResponse(
            analysis=analysis, resume=TailoredResume.model_validate(resume_payload),
        )
        draft_id = app.state.storage.save_draft(job, response)
        path = app.state.storage.drafts_dir / f"{draft_id}.json"
        before = path.read_bytes()

        async def forbidden(*args, **kwargs):
            pytest.fail("Viewing an existing analysis must not call a provider.")

        monkeypatch.setattr(app.state.provider, "tailor", forbidden)
        page = client.get(f"/analysis/{draft_id}")
        assert page.status_code == 200
        assert page.context["analysis"].missing_requirements == ["Microsoft Intune"]
        assert len(page.context["analysis"].requirements) == 1
        assert path.read_bytes() == before


def test_export_preparation_uses_refreshed_analysis(profile, resume_payload, tmp_path):
    from app.services.draft_export import prepare_draft_export
    from app.services.storage import Storage

    job, analysis = poisoned_analysis(profile)
    response = WorkflowResponse(analysis=analysis, resume=TailoredResume.model_validate(resume_payload))
    storage = Storage(tmp_path)
    draft_id = storage.save_draft(job, response)
    before = (storage.drafts_dir / f"{draft_id}.json").read_bytes()
    state = SimpleNamespace(storage=storage, profile=profile, skills_bank=None,
                            settings=SimpleNamespace(csrf_secret="synthetic-review-key"),
                            auth_store=SimpleNamespace(username="synthetic"))
    _, refreshed, validator, result = prepare_draft_export(state, draft_id)
    assert refreshed.analysis.missing_requirements == ["Microsoft Intune"]
    assert len(refreshed.analysis.requirements) == 1
    assert (storage.drafts_dir / f"{draft_id}.json").read_bytes() == before
