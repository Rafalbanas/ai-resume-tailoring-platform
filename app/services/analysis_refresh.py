"""Refresh stale context classifications locally, without AI or stored-data edits."""

from app.services.analysis_validator import AnalysisValidator
from app.services.job_sections import clean_source_line, extract_sections
from app.services.source_dispositions import known_source_context


def refresh_analysis_context(analysis, job, profile, skills_bank=None):
    """Revalidate only reports that scored known source context as a capability.

    The ordinary validator owns evidence, completeness and score recalculation.
    Never simply hide rows from the UI or mark a stale report reliable by fiat.
    Reading/exporting a draft does not change its saved content or call a model.
    """
    if job.workflow != "job":
        return analysis
    units, _ = extract_sections(job.job_description)
    hints = {}
    for unit in units:
        hints.setdefault(clean_source_line(unit.quote), set()).add(unit.category)
    for item in [*analysis.requirements, *analysis.role_competencies]:
        quotes = [quote for quote in dict.fromkeys([item.source_quote, *item.source_quotes]) if quote.strip()]
        if quotes and all(known_source_context({
            "text": quote, "hints": list(hints.get(clean_source_line(quote), [])),
        }) for quote in quotes):
            return AnalysisValidator(profile, skills_bank).validate(
                analysis, f"{job.role}\n{job.job_description}",
                semantic=analysis.analysis_method == "llm_validated",
            )
    return analysis
