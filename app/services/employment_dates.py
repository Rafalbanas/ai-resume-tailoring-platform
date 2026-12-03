import re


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
