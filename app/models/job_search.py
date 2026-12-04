from datetime import UTC, date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

ProviderID = Literal['bezrobocie', 'eldorado']
WorkMode = Literal['remote', 'hybrid', 'office']
Contract = Literal['b2b', 'employment', 'mandate', 'internship']
JobState = Literal['reviewed', 'interested', 'rejected', 'applied']
FilterText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=80)]


class JobSearchQuery(BaseModel):
    phrase: str = Field(default='', max_length=160)
    city: FilterText = ''
    work_mode: WorkMode | None = None
    seniority: Literal['intern', 'junior', 'mid', 'senior', 'c_level'] | None = None
    contract: Contract | None = None
    salary_min: int | None = Field(default=None, ge=0, le=1_000_000)
    technologies: list[FilterText] = Field(default_factory=list, max_length=10)
    posted_days: int | None = Field(default=None, ge=1, le=365)
    providers: list[ProviderID] = Field(default_factory=list, max_length=2)
    sort: Literal['match', 'newest', 'salary'] = 'match'
    hide_rejected: bool = True
    new_only: bool = False


class SalaryBand(BaseModel):
    minimum: int | None = Field(default=None, ge=0)
    maximum: int | None = Field(default=None, ge=0)
    currency: str | None = None
    period: str | None = None
    basis: Literal['gross', 'net'] | None = None
    contract: str | None = None


class OfferSource(BaseModel):
    provider: str
    url: str


class JobOffer(BaseModel):
    external_id: str
    provider: ProviderID
    title: str
    company: str | None = None
    locations: list[str] = Field(default_factory=list)
    work_modes: list[str] = Field(default_factory=list)
    employment_types: list[str] = Field(default_factory=list)
    seniority: str | None = None
    salaries: list[SalaryBand] = Field(default_factory=list)
    technologies: list[str] = Field(default_factory=list)
    description: str | None = None
    requirements: list[str] | None = None
    responsibilities: list[str] | None = None
    benefits: list[str] | None = None
    published_at: datetime | None = None
    expires_at: date | None = None
    fetched_at: datetime
    source_url: str
    application_url: str | None = None
    sources: list[OfferSource] = Field(default_factory=list)
    status: Literal['active', 'expired', 'unknown'] = 'unknown'

    @property
    def key(self):
        return f'{self.provider}:{self.external_id}'

    @property
    def monthly_pln(self):
        return [s for s in self.salaries if s.currency == 'PLN' and s.period == 'month']

    @property
    def is_expired(self):
        return self.status == 'expired' or bool(self.expires_at and self.expires_at < datetime.now(UTC).date())
