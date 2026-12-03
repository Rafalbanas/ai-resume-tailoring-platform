import re
from datetime import date

from app.services.evidence_matching import _month

VERB_MAP = {
    "troubleshoot": "troubleshot",
    "troubleshoots": "troubleshot",
    "provide": "provided",
    "provides": "provided",
    "handle": "handled",
    "handles": "handled",
    "collaborate": "collaborated",
    "collaborates": "collaborated",
    "use": "used",
    "uses": "used",
    "utilize": "utilized",
    "utilizes": "utilized",
    "escalate": "escalated",
    "escalates": "escalated",
    "resolve": "resolved",
    "resolves": "resolved",
    "administer": "administered",
    "administers": "administered",
    "manage": "managed",
    "manages": "managed",
    "maintain": "maintained",
    "maintains": "maintained",
    "document": "documented",
    "documents": "documented",
    "monitor": "monitored",
    "monitors": "monitored",
    "configure": "configured",
    "configures": "configured",
    "support": "supported",
    "supports": "supported",
}

def is_finished_job(end_date: str, as_of: date) -> bool:
    if not end_date or end_date.strip().lower() in {"present", "current", "now", "obecnie"}:
        return False

    parsed_date = _month(end_date, end=True, as_of=as_of)
    if not parsed_date:
        return False

    return parsed_date <= as_of

def apply_past_tense_if_finished(text: str, end_date: str, as_of: date) -> str:
    if not is_finished_job(end_date, as_of):
        return text

    # Use a non-greedy match to find the first word starting with a letter.
    # Everything before it is the prefix.
    match = re.match(r'^(.*?)([a-zA-Z][a-zA-Z0-9]*)(.*)', text, re.DOTALL)
    if match:
        prefix, verb_part, rest = match.groups()
        clean_word = verb_part.lower()

        if clean_word in VERB_MAP:
            target_past = VERB_MAP[clean_word]
            transformed = target_past.capitalize() if verb_part[0].isupper() else target_past
            # Only conjugated third-person verbs after a conjunction. Do not
            # rewrite infinitives ("to use") or noun phrases ("use cases").
            third_person = {word: past for word, past in VERB_MAP.items() if word.endswith('s')}

            def coordinated(match):
                verb = match['verb']
                past = third_person[verb.casefold()]
                return match['join'] + (past.capitalize() if verb[0].isupper() else past)

            rest = re.sub(
                r'(?P<join>\b(?:and|or)\s+)(?P<verb>' + '|'.join(third_person) + r')\b',
                coordinated, rest, flags=re.I,
            )
            return f"{prefix}{transformed}{rest}"

    return text
