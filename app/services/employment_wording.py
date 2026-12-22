"""Narrow presentation transforms; do not modify source facts or their IDs."""
import re

_PAST = dict(provides="provided", supports="supported", troubleshoots="troubleshot",
             manages="managed", handles="handled", investigates="investigated", uses="used",
             analyzes="analyzed", diagnoses="diagnosed", collaborates="collaborated",
             escalates="escalated", communicates="communicated", resolves="resolved",
             documents="documented", maintains="maintained", administers="administered",
             configures="configured", automates="automated", monitors="monitored", works="worked")


def historical_action(text: str) -> str:
    # Only a known leading action and subsequent coordinated verbs. Do not
    # conjugate tool names, arbitrary subjects, project facts or global skills.
    verbs = "|".join(_PAST)
    text = re.sub(rf"^Currently\s+({verbs})\b", lambda m: m[1].capitalize(), text, flags=re.I)
    if not re.match(rf"^(?:{verbs})\b", text, re.I):
        return text

    def past(match):
        value = _PAST[match[2].lower()]
        return match[1] + (value.capitalize() if match[2][0].isupper() else value)
    return re.sub(rf"(^|\band\s+|,\s*)({verbs})\b", past, text, flags=re.I)


def unscoped_case(claim, entries):
    """When the only citation for a tool is a single case, keep that scope."""
    for entry in entries:
        case = re.search(r"\b(?:one-off|once|(?:one|single)\s+(?:diagnostic\s+)?"
                         r"(?:task|incident|case|analysis|investigation))\b", entry.text, re.I)
        if not case:
            continue
        tool = re.search(r"\b(?i:used|using|with)\s+([A-Z][\w+-]+)\b", entry.text)
        if not tool:
            continue
        pattern = r"(?<!\w)" + re.escape(tool[1]) + r"(?!\w)"
        for clause in re.split(r"[.;]", claim):
            if re.search(pattern, clause, re.I) and (
                    re.search(r"\b(?:regularly|routinely|daily|advanced|expert)\b", clause, re.I)
                    or not re.search(r"\b(?:one|once|single|one-off|a diagnostic (?:case|task))\b", clause, re.I)):
                if not any(other is not entry and re.search(pattern, other.text, re.I)
                           and re.search(r"\b(?:regularly|routinely|daily|advanced|expert)\b", other.text, re.I)
                           for other in entries):
                    return True
    return False
