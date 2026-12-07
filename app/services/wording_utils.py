import re
from datetime import date

from app.services.employment_dates import employment_boundary, exact_date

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
    "communicate": "communicated",
    "communicates": "communicated",
    "automate": "automated",
    "automates": "automated",
    "deploy": "deployed",
    "deploys": "deployed",
    "investigate": "investigated",
    "investigates": "investigated",
    "analyze": "analyzed",
    "analyzes": "analyzed",
}


def is_finished_job(end_date: str, as_of: date) -> bool:
    if not end_date or end_date.strip().lower() in {"present", "current", "now", "obecnie"}:
        return False

    if exact := exact_date(end_date):
        return exact < as_of
    parsed_date = employment_boundary(end_date, end=True, as_of=as_of)
    if not parsed_date:
        return False

    return parsed_date <= as_of


def apply_past_tense_if_finished(text: str, end_date: str, as_of: date, *, reviewed: bool = False) -> str:
    if not is_finished_job(end_date, as_of):
        return text

    # Use a non-greedy match to find the first word starting with a letter.
    # Everything before it is the prefix.
    match = re.match(r'^(.*?)([a-zA-Z][a-zA-Z0-9]*)(.*)', text, re.DOTALL)
    if match:
        prefix, verb_part, rest = match.groups()
        clean_word = verb_part.lower()

        if clean_word in VERB_MAP or clean_word in VERB_MAP.values():
            target_past = VERB_MAP.get(clean_word, clean_word)
            transformed = target_past.capitalize() if verb_part[0].isupper() else target_past
            # Only conjugated third-person verbs after a conjunction. Do not
            # rewrite infinitives ("to use") or noun phrases ("use cases").
            third_person = {word: past for word, past in VERB_MAP.items() if word.endswith('s')}
            if reviewed:
                # "Documents", "uses", "monitors", "supports" etc. can be
                # nouns mid-sentence. Do not change those in a reviewed claim.
                third_person = {word: past for word, past in third_person.items() if word in {
                    'troubleshoots', 'provides', 'utilizes', 'escalates', 'collaborates',
                    'administers', 'configures', 'communicates', 'maintains', 'manages',
                    'automates', 'deploys', 'investigates', 'analyzes',
                }}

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
