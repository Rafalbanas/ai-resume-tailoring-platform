"""Offer relevance of already verified skills; never proof of a qualification."""
import re
from collections.abc import Sequence

from app.services.job_sections import TECH_LIST, SourceUnit

CATEGORY_PRIORITY = {
    'mandatory': 3,
    'preferred': 2,
    'nice_to_have': 2,
    'responsibility': 1,
    # Unheaded ads can establish relevance, never a mandatory requirement.
    'unspecified': 1,
}

# Controlled activity equivalents, shared by every role. These rank existing
# evidence only: eligibility, skill wording and proficiency remain bank-owned.
# Do not equate products (SQL != SQLite, AD != Entra, Java != JavaScript).
ACTIVITY_PATTERNS = tuple((re.compile(candidate, re.I), re.compile(posting, re.I))
                         for candidate, posting in (
    (r'(?:incident handling|incident management)',
     r'\b(?:incidents?|incydent\w*|zgłosze\w*)\b'),
    (r'(?:troubleshooting|technical troubleshooting|diagnostics)',
     r'\b(?:troubleshoot\w*|diagnostic\w*|diagnoz\w*)\b'),
    (r'network troubleshooting',
     r'(?=.*\b(?:network\w*|sieci\w*)\b)(?=.*\b(?:incident\w*|incydent\w*|investigat\w*|troubleshoot\w*|diagnos\w*|diagnoz\w*)\b)'),
    (r'(?:(?:application|linux|service|system) (?:log analysis|service logs|logs)|log analysis)',
     r'\b(?:logs?|logów|logi|dziennik\w*)\b'),
    (r'(?:technical documentation|documentation|runbooks?)',
     r'\b(?:technical documentation|documentation|dokumentac\w*|runbooks?)\b'),
))


def _tokens(text: str) -> list[str]:
    # Unicode words must stay whole: "CI" is not a token in Polish "jakości".
    # Preserve the punctuation that distinguishes C, C++, C# and .NET.
    # Polish "np." means "for example", not the NumPy import alias. Preserve
    # actual expressions such as np.ndarray (no whitespace after the dot).
    text = re.sub(r'\bnp\.(?=\s|$)', '', text, flags=re.I)
    return re.findall(r'\.?[^\W_]+(?:[+#]+)?', text.casefold())


def _contains(phrase: list[str], text: list[str]) -> bool:
    return bool(phrase) and any(text[i:i + len(phrase)] == phrase
                               for i in range(len(text) - len(phrase) + 1))


def _ranking_aliases(alias: str) -> list[str]:
    # Strip presentation-level qualifiers for relevance only. The original
    # label (including Basic/academic) is still emitted and validated unchanged.
    plain = re.sub(r'^(?:(?:basic|academic|theoretical|advanced|intermediate|hands-on)\s+)+',
                   '', alias, flags=re.I)
    plain = re.sub(r'\s*\((?:basic|academic|theoretical|advanced|intermediate)\)\s*$',
                   '', plain, flags=re.I)
    plain = re.sub(r'\s+knowledge$', '', plain, flags=re.I)
    values = [alias, plain]
    product = re.fullmatch(
        rf'({TECH_LIST}|REST APIs?)\s+(?:administration|integration|programming|scripting|troubleshooting)',
        plain, re.I,
    )
    if product:
        values.append(product[1])
    return list(dict.fromkeys(values))


def calculate_skill_relevance(aliases: Sequence[str], units: Sequence[SourceUnit]) -> int:
    """Return max mandatory/optional/duty priority, or zero without a match.

    Unknown passages and portal tags cannot confer mandatory priority. Match a
    unit's assessed name rather than its entire quote: split optional clauses
    retain the full original quote for provenance, not for priority escalation.
    """
    phrases = [_tokens(value) for alias in aliases for value in _ranking_aliases(alias)]
    activities = [posting for candidate, posting in ACTIVITY_PATTERNS
                  if any(candidate.fullmatch(alias) for alias in aliases)]
    # A documented SQL dialect is relevant to generic SQL work. The converse
    # does not verify a specific database; SQLite/ORM skills are not dialects.
    sql_dialect = bool(aliases and re.search(
        r'^(?:MS SQL(?: Server)?|Microsoft SQL Server|T-SQL|Transact-SQL|'
        r'SQL troubleshooting / operational queries)$', aliases[0], re.I))
    best = 0
    for unit in units:
        priority = CATEGORY_PRIORITY.get(unit.category, 0)
        if priority <= best:
            continue
        text = unit.name
        tokens = _tokens(text)
        if (any(_contains(phrase, tokens) for phrase in phrases)
                or any(pattern.search(text) for pattern in activities)
                or (sql_dialect and 'sql' in tokens)):
            best = priority
    return best
