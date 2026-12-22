import re
from calendar import month_abbr
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, model_validator

_ONGOING = {"present", "current", "now", "obecnie"}


class Personal(BaseModel):
    name: str = ""
    location: str = ""
    email: EmailStr | str = ""
    secondary_email: EmailStr | Literal[""] = ""
    phone: str = ""
    linkedin: str = ""
    website: str = ""
    github: str = ""


class Experience(BaseModel):
    company: str
    title: str
    start: str = ""
    end: str = ""
    employment_note: str = ""
    # Exact fact text -> any posting term required before including it in a CV.
    cv_fact_conditions: dict[str, list[str]] = Field(default_factory=dict)
    facts: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def legacy_current_flag(cls, value):
        if isinstance(value, dict):
            end = str(value.get("end") or "").strip().casefold()
            if not end or end in _ONGOING:
                # Legacy records encode current employment in the end marker;
                # explicit false clears that marker, not a real end date.
                ongoing = value.get("current", value.get("is_current", end in _ONGOING))
                return {**value, "end": "Present" if ongoing is True else ""}
        return value

    @property
    def ended(self) -> bool:
        return bool(self.end.strip()) and self.end.strip().casefold() not in _ONGOING

    @property
    def display_dates(self) -> str:
        def display(value):
            match = re.fullmatch(r"(\d{4})-(0[1-9]|1[0-2])(?:-\d{2})?", value.strip())
            return f"{month_abbr[int(match[2])]} {match[1]}" if match else value.strip()
        return " – ".join(filter(None, [display(self.start), display(self.end) if self.ended
                                        else ("Present" if self.end.strip() else "")]))


class Education(BaseModel):
    institution: str
    qualification: str = ""
    dates: str = ""
    degree: str = ""
    university: str = ""
    year: str = ""
    specialisation: str = ""
    thesis_title: str = ""
    thesis_summary: str = ""
    thesis_project_id: str = ""
    facts: list[str] = Field(default_factory=list)


class Project(BaseModel):
    name: str
    context: Literal["personal", "academic", "training", "professional", ""] = Field(
        default="", exclude_if=lambda value: not value)
    description: str = ""
    technologies: list[str] = Field(default_factory=list)
    facts: list[str] = Field(default_factory=list)
    url: str = ""


class Certification(BaseModel):
    name: str
    issuer: str = ""
    date: str = ""


class Interest(BaseModel):
    id: str
    name: str
    verified: bool = True
    allowed_in_cv: bool = True
    enabled: bool = True


class CandidateProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    personal: Personal
    summary_facts: list[str] = Field(default_factory=list)
    skills: dict[str, list[str]] = Field(default_factory=dict)
    experience: list[Experience] = Field(default_factory=list)
    education: list[Education] = Field(default_factory=list)
    projects: list[Project] = Field(default_factory=list)
    certifications: list[Certification] = Field(default_factory=list)
    interests: list[Interest] = Field(default_factory=list)

    def skill_set(self) -> set[str]:
        return {skill.casefold() for values in self.skills.values() for skill in values}
