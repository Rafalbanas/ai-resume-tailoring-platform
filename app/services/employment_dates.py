import calendar
import re
from datetime import date


def exact_date(value: str) -> date | None:
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value.strip()):
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        return None


def employment_boundary(value: str, *, end: bool, as_of: date) -> date | None:
    """Parse precise dates or month boundaries without guessing year-only dates."""
    value = value.strip()
    if exact := exact_date(value):
        return exact
    if re.fullmatch(r'present|current|now|obecnie', value, re.I):
        return as_of if end else None
    match = re.fullmatch(r'(\d{4})[-/](\d{1,2})', value)
    if match:
        year, month = int(match[1]), int(match[2])
    else:
        match = re.fullmatch(r'([A-Za-z]+)\s+(\d{4})', value)
        if not match:
            return None
        months = {name.casefold(): i for i in range(1, 13) for name in (calendar.month_abbr[i], calendar.month_name[i])}
        month, year = months.get(match[1].casefold(), 0), int(match[2])
    if not 1 <= month <= 12 or not 1900 <= year <= 2200:
        return None
    if end:
        month, year = (1, year + 1) if month == 12 else (month + 1, year)
    return date(year, month, 1)


def covered_employment_years(experience_list, *, as_of: date) -> int:
    """Conservative whole years from the union of documented employment days."""
    intervals = []
    for experience in experience_list:
        start = employment_boundary(experience.start, end=False, as_of=as_of)
        end = employment_boundary(experience.end, end=True, as_of=as_of)
        if start and end and start < min(end, as_of):
            intervals.append((start, min(end, as_of)))
    days, boundary = 0, date.min
    for start, end in sorted(intervals):
        days += max(0, (end - max(start, boundary)).days)
        boundary = max(end, boundary)
    if not intervals:
        return 0
    anchor = min(start for start, _ in intervals)
    years = days // 365
    if years:
        try:
            anniversary = anchor.replace(year=anchor.year + years)
        except ValueError:  # February 29
            anniversary = anchor.replace(year=anchor.year + years, day=28)
        years -= (anniversary - anchor).days > days
    return years


def format_employment_dates(start_val: str, end_val: str) -> str:
    """
    Formats employment dates into a consistent MMM YYYY format
    joined by an en dash (–).

    Supports:
    - YYYY-MM (e.g., 2026-11) -> converts to MMM YYYY (e.g., Nov 2026)
    - MMM YYYY (e.g., Nov 2026) -> keeps as is
    - "Present" -> keeps as is
    - Empty or other values -> kept as is
    """

    MONTH_MAP = {
        "01": "Jan", "02": "Feb", "03": "Mar", "04": "Apr",
        "05": "May", "06": "Jun", "07": "Jul", "08": "Aug",
        "09": "Sep", "10": "Oct", "11": "Nov", "12": "Dec"
    }

    def _normalize(val: str) -> str:
        if not val or val.lower() == "present":
            return val
        if exact := exact_date(val):
            return f"{MONTH_MAP[f'{exact.month:02d}']} {exact.year}"

        # Match YYYY-MM (e.g., 2026-11)
        match_ym = re.fullmatch(r'([0-9]{4})-(0[1-9]|1[0-2])', val)
        if match_ym:
            year, month = match_ym.groups()
            month_abbr = MONTH_MAP[month]
            return f"{month_abbr} {year}"

        return val

    start_f = _normalize(start_val)
    end_f = _normalize(end_val)

    parts = [p for p in [start_f, end_f] if p]
    if len(parts) == 2:
        return f"{parts[0]} – {parts[1]}"
    return parts[0] if parts else ""
