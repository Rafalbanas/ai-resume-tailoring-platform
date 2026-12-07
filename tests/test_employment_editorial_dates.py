from datetime import date

from app.models.candidate import Experience
from app.services.employment_dates import covered_employment_years
from app.services.wording_utils import is_finished_job


def test_is_finished_job_true():
    assert is_finished_job('2026-11-19', date(2026, 11, 20)) is True

def test_is_finished_job_false_future_present():
    # Future date is not finished
    assert is_finished_job('2027-01-01', date(2026, 1, 1)) is False
    # Present is not finished
    assert is_finished_job('Present', date(2026, 1, 1)) is False

def test_covered_employment_years_union_and_overlap():
    # Union of [2020-01-01, 2022-01-01] and [2021-01-01, 2023-01-01]
    # is [2020-01-01, 2023-01-01] which is 3 years.
    experience_list = [
        Experience(company="A", title="T1", start="2020-01-01", end="2022-01-01"),
        Experience(company="B", title="T2", start="2021-01-01", end="2023-01-01"),
    ]
    as_of = date(2026, 1, 1)
    assert covered_employment_years(experience_list, as_of=as_of) == 3

def test_covered_employment_years_naked_year():
    as_of = date(2026, 1, 1)
    for start, end in [('2020', '2022-01-01'), ('2020-01-01', '2022'), ('2020-01-01', '')]:
        experience = Experience(company='A', title='T1', start=start, end=end)
        assert covered_employment_years([experience], as_of=as_of) == 0

def test_covered_employment_years_present_count():
    # 2024-01-01 to Present (as of 2026-01-01) should be 2 years.
    experience_list = [
        Experience(company="B", title="T2", start="2024-01-01", end="Present"),
    ]
    as_of = date(2026, 1, 1)
    assert covered_employment_years(experience_list, as_of=as_of) == 2

def test_covered_employment_years_exact_overlap():
    # Exact overlap should not double count
    experience_list = [
        Experience(company="A", title="T1", start="2020-01-01", end="2021-01-01"),
        Experience(company="B", title="T2", start="2020-01-01", end="2021-01-01"),
    ]
    as_of = date(2026, 1, 1)
    assert covered_employment_years(experience_list, as_of=as_of) == 1
