import re
from datetime import date
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, PrivateAttr, field_validator, model_validator


class MatchLevel(StrEnum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"
    UNRELIABLE = "UNRELIABLE"
    LIMITED = "LIMITED"


class Recommendation(StrEnum):
    APPLY = "APPLY"
    REASONABLE_STRETCH = "REASONABLE_STRETCH"
    SKIP = "SKIP"
    RETRY = "RETRY"
    REVIEW = "REVIEW"


class RequirementPriority(StrEnum):
    MANDATORY = "mandatory"
    PREFERRED = "preferred"
    NICE_TO_HAVE = "nice_to_have"
    UNSPECIFIED = "unspecified"


class RequirementStatus(StrEnum):
    STRONG = "strong"
    PARTIAL = "partial"
    MISSING = "missing"
    ABSENT = "absent"


class RequirementComponent(BaseModel):
    name: str
    status: RequirementStatus = RequirementStatus.MISSING
    required_level: str = ""
    source_fact_ids: list[str] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)
    evidence_sources: list[dict[str, str]] = Field(default_factory=list)
    reason: str = ""


class JobRequirement(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = ""
    name: str
    source_quote: str = ""
    source_quotes: list[str] = Field(default_factory=list)
    required_level: str = ""
    required_years: float | None = None
    observed_years: float | None = None
    operator: Literal["single", "all", "any", "ambiguous"] = "single"
    minimum_required: int = 0
    alternatives: list[str] = Field(default_factory=list)
    accepted_alternatives: list[str] = Field(default_factory=list)
    interpretation_origin: Literal["", "llm", "source_review"] = ""
    components: list[RequirementComponent] = Field(default_factory=list)
    interpretation_uncertain: bool = False
    scoring_key: str = ""
    duplicate_of: str = ""
    evidence_sources: list[dict[str, str]] = Field(default_factory=list)
    clarification_needed: str = ""
    classification_basis: str = ""
    source_section: str = ""
    group_id: str = ""
    priority: RequirementPriority = RequirementPriority.MANDATORY
    status: RequirementStatus = RequirementStatus.MISSING
    evidence: list[str] = Field(default_factory=list)
    source_fact_ids: list[str] = Field(default_factory=list)
    reason: str = ""


class JobRequest(BaseModel):
    _source_resume: dict | None = PrivateAttr(default=None)
    company: str = Field(min_length=1, max_length=150)
    role: str = Field(min_length=1, max_length=150)
    job_url: HttpUrl | None = None
    offer_valid_until: date | None = None
    salary_range: str = Field(default="", max_length=500)
    job_description: str = Field(default="", max_length=30_000)
    recruitment_notice: str = Field(default="", max_length=3000)
    tailoring_level: float = Field(default=0.0, ge=0, le=1, allow_inf_nan=False)
    workflow: Literal["job", "custom"] = "job"
    custom_instructions: str = Field(default="", max_length=30_000)
    cv_name: str = Field(default="", max_length=150)
    source_cv: str = Field(default="", max_length=241, pattern=r"^[a-z0-9_-]*$")

    @property
    def relevance_text(self) -> str:
        return self.custom_instructions if self.workflow == "custom" else self.job_description

    @model_validator(mode='before')
    @classmethod
    def recover_offer_salary(cls, value):
        # Missing fields in legacy records/API requests can be recovered locally.
        # An explicit empty value is retained, so clearing metadata stays possible.
        if isinstance(value, dict) and 'salary_range' not in value and value.get('workflow', 'job') == 'job':
            from app.services.offer_salary import extract_offer_salary
            text = value.get('job_description', '')
            value = {**value, 'salary_range': extract_offer_salary(text) if isinstance(text, str) else ''}
        return value

    @field_validator('offer_valid_until', mode='before')
    @classmethod
    def validate_offer_date(cls, value):
        if value is None or value == '':
            return None
        if type(value) is date:
            return value
        if isinstance(value, str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
            return date.fromisoformat(value)
        raise ValueError('Use a calendar date in YYYY-MM-DD format, or leave it blank.')

    @model_validator(mode="after")
    def validate_workflow(self):
        if self.workflow == 'job':
            from app.services.recruitment_ai import ai_restrictions
            self.recruitment_notice = '\n'.join(ai_restrictions(
                self.recruitment_notice + '\n' + self.job_description))[:3000]
        if self.workflow == "job" and len(self.job_description) < 30:
            raise ValueError("Paste at least 30 characters of the job description.")
        if self.workflow == "custom" and len(self.custom_instructions) < 10:
            raise ValueError("Describe your CV instructions in at least 10 characters.")
        return self


    @field_validator("company", "role", "job_description", "custom_instructions", "cv_name", "salary_range", mode="before")
    @classmethod
    def strip_text(cls, value):
        return value.strip() if isinstance(value, str) else value


class JobUrlRequest(BaseModel):
    url: str = Field(min_length=1, max_length=2048)


class JobExtraction(BaseModel):
    company: str = ""
    role: str = ""
    job_description: str = ""
    recruitment_notice: str = Field(default="", max_length=3000)
    offer_valid_until: date | None = None
    salary_range: str = Field(default="", max_length=500)
    source: str
    extraction_method: Literal["jsonld", "html", "playwright", "manual_required"]
    failure_reason: Literal["blocked", "timeout", "fetch_failed", "description_unavailable", "unsafe_url", "unsupported_browser"] | None = None


class JobAnalysis(BaseModel):
    _model_output: dict | None = PrivateAttr(default=None)
    model_config = ConfigDict(extra="ignore")

    company: str
    role: str
    strong_matches: list[str]
    partial_matches: list[str]
    missing_requirements: list[str]
    match_sources: dict[str, list[str]] = Field(default_factory=dict)
    strong_skill_ids: list[str] = Field(default_factory=list)
    partial_skill_ids: list[str] = Field(default_factory=list)
    learning_skill_ids: list[str] = Field(default_factory=list)
    learning_matches: list[str] = Field(default_factory=list)
    match_evidence: dict[str, list[str]] = Field(default_factory=dict)
    supported_keywords: list[str] = Field(default_factory=list)
    unsupported_keywords: list[str] = Field(default_factory=list)
    recommendation: Recommendation
    match_level: MatchLevel
    reasoning_summary: str = Field(default="", max_length=2000)
    requirements: list[JobRequirement] = Field(default_factory=list)
    is_reliable: bool = True
    analysis_method: Literal["legacy", "llm_validated", "source_review"] = "legacy"
    job_source: dict[str, str] = Field(default_factory=dict)
    source_context: list[dict[str, str]] = Field(default_factory=list)
    analysis_language: str = ""
    validation_version: int = 0
    classification_issues: list[str] = Field(default_factory=list)
    validation_corrections: list[str] = Field(default_factory=list)
    evidence_issues: list[str] = Field(default_factory=list)
    completeness_issues: list[str] = Field(default_factory=list)
    unassessed_source_passages: list[str] = Field(default_factory=list)
    source_sections: list[str] = Field(default_factory=list)
    responsibilities: list[dict[str, str]] = Field(default_factory=list)
    role_competencies: list[JobRequirement] = Field(default_factory=list)
    organization_context: list[dict[str, str]] = Field(default_factory=list)
    qualification_assessment: str = ""
    role_alignment_summary: str = ""
    role_competency_counts: dict[str, int] = Field(default_factory=dict)
    requirement_counts: dict[str, int] = Field(default_factory=dict)
    scoring_counts: dict[str, int] = Field(default_factory=dict)
    profile_clarifications: list[str] = Field(default_factory=list)
    confirmation_required: list[str] = Field(default_factory=list)
    source_coverage: dict[str, int] = Field(default_factory=dict)


class JobTextRequest(BaseModel):
    text: str = Field(min_length=30, max_length=50_000)
    url: str = Field(default="", max_length=2048)
