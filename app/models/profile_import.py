from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Section = Literal['personal', 'summary', 'experience', 'education', 'project', 'skill', 'certification', 'language', 'interest']
FieldName = Literal['name', 'location', 'email', 'phone', 'linkedin', 'github', 'website', 'text',
                    'company', 'title', 'start', 'end', 'fact', 'institution', 'qualification', 'dates', 'issuer', 'date']
SourceText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class ExtractedItem(BaseModel):
    """Untrusted model output. A value must be copied verbatim from one indexed line."""

    model_config = ConfigDict(extra='forbid')
    section: Section
    group: int = Field(ge=0, le=5000)
    field: FieldName
    line: int = Field(ge=0, le=5000)
    value: SourceText


class ProfileExtraction(BaseModel):
    model_config = ConfigDict(extra='forbid')
    items: list[ExtractedItem] = Field(max_length=220)


class ImportSourceEvidence(BaseModel):
    document_id: str
    line: int
    quote: SourceText
    start: int
    end: int


class ProfileImportItem(ExtractedItem):
    id: str
    evidence: ImportSourceEvidence
    requires_review: bool = False
    user_edited: bool = False


class ProfileImportDraft(BaseModel):
    document_id: str
    items: list[ProfileImportItem]
    rejected: int = 0
    calls: int = 0
    ai_seconds: float = 0
