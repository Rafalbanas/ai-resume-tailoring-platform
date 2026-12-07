"""Select concise source sentences; job text influences order, never candidate facts."""
import re
from datetime import date

from app.services.fact_catalog import FactCatalog, normalized_tokens
from app.services.wording_utils import apply_past_tense_if_finished

_ACTIVITY_VERBS = {
    'integrated': 'integrating', 'integrates': 'integrating',
    'used': 'using', 'uses': 'using', 'automated': 'automating', 'automates': 'automating',
    'implemented': 'implementing', 'implements': 'implementing',
    'developed': 'developing', 'develops': 'developing',
    'supported': 'supporting', 'supports': 'supporting',
    'provided': 'providing', 'provides': 'providing',
    'analyzed': 'analyzing', 'analyzes': 'analyzing',
    'built': 'building', 'maintained': 'maintaining', 'maintains': 'maintaining',
    'tested': 'testing', 'tests': 'testing', 'deployed': 'deploying', 'deploys': 'deploying',
    'completed': 'completing', 'evaluated': 'evaluating', 'compared': 'comparing',
    'administers': 'administering', 'administered': 'administering',
    'configures': 'configuring', 'configured': 'configuring',
    'monitors': 'monitoring', 'monitored': 'monitoring',
    'troubleshoots': 'troubleshooting', 'troubleshot': 'troubleshooting',
    'investigates': 'investigating', 'investigated': 'investigating',
    'resolves': 'resolving', 'resolved': 'resolving',
    'triages': 'triaging', 'triaged': 'triaging',
    'diagnoses': 'diagnosing', 'diagnosed': 'diagnosing',
    'documents': 'documenting', 'documented': 'documenting',
    'onboards': 'onboarding', 'onboarded': 'onboarding',
    'delivers': 'delivering', 'delivered': 'delivering',
}
_FINITE_COORDINATION = {
    'was', 'were', 'is', 'are', 'has', 'have', 'had', 'did', 'does', 'can', 'could',
    'will', 'would', 'should', 'may', 'might', 'must', 'wrote', 'ran', 'made', 'led',
    'read', 'set', 'kept', 'sent', 'took', 'chose', 'drove', 'gave', 'found', 'knew',
    'went', 'got', 'met', 'put', 'let', 'cut', 'hit', 'held', 'grew', 'saw',
}


def activity_clause(text: str) -> str | None:
    """Inflect a known initial verb chain with a shared object, never guess syntax.

    Unknown subjects, negations, plans and conditional clauses remain verbatim.
    """
    text = text.strip().rstrip('.!?')
    verb, separator, rest = text.partition(' ')
    if not separator or verb.casefold() not in _ACTIVITY_VERBS:
        return None
    activity = _ACTIVITY_VERBS[verb.casefold()]
    # Adjacent verbs before their shared object are unambiguous. Do not convert
    # just Built in "Built and tested ...", producing "building and tested".
    while coordinated := re.match(r'^(and|or)\s+([A-Za-z]+)\s+(.+)$', rest, re.I):
        connector, next_verb, remainder = coordinated.groups()
        if next_verb.casefold() not in _ACTIVITY_VERBS:
            return None
        activity += ' ' + connector.lower() + ' ' + _ACTIVITY_VERBS[next_verb.casefold()]
        rest = remainder
    if (not rest or rest.startswith(',') or re.match(r'(?:to|by)\b', rest, re.I)
            or re.search(r'\b(?:not|never|without|but|then|while|unless|if)\b|[.!?]\s+', rest, re.I)):
        return None
    # Coordination after an object is ambiguous: "and tested packages" could
    # name an action or an adjective/object. Preserve the complete source clause
    # instead of inflecting one verb or inventing an action on those packages.
    for match in re.finditer(r'(?:\b(?:and|or)\b|,)\s+([A-Za-z]+)\b', rest, re.I):
        word = match[1]
        if (word.casefold() in _ACTIVITY_VERBS or word.casefold() in _FINITE_COORDINATION
                or (word.islower() and word.endswith(('ed', 's')))):
            return None
    return activity + ' ' + rest


def summary_contains_clause(summary: str, text: str) -> bool:
    """Compare complete literal/activity clauses, not fuzzy semantic overlap."""
    variants = [text.strip().rstrip('.!?'), activity_clause(text)]
    if text.startswith('Experienced in '):
        variants.append(text[len('Experienced in '):].strip().rstrip('.!?'))
    return any(value and _contains_summary_clause(summary, value) for value in variants)


def _contains_summary_clause(summary: str, value: str) -> bool:
    activities = '|'.join(sorted(set(_ACTIVITY_VERBS.values())))
    start = r'(?:^|[.!?;:]\s*|\b(?:includes|involved|and)\s+)'
    end = r'(?=[.!?;]|$| and (?:' + activities + r')\b)'
    return bool(re.search(start + re.escape(value) + end, summary, re.I))


def broken_activity_summary(summary: str, entries) -> bool:
    """Reject the old first-verb-only transformation of cited source clauses.

    This checks a known source-bound failure, not arbitrary English grammar.
    Unknown syntax is rebuilt verbatim rather than approved by a model signature.
    """
    for entry in entries:
        text = entry.text.strip().rstrip('.!?')
        verb, separator, rest = text.partition(' ')
        if not separator or verb.casefold() not in _ACTIVITY_VERBS:
            continue
        legacy = _ACTIVITY_VERBS[verb.casefold()] + ' ' + rest
        if legacy != activity_clause(text) and _contains_summary_clause(summary, legacy):
            return True
    return False


def employment_scope_issue(value: str, entries, profile) -> bool:
    """An employer introduction cannot borrow another employer's cited duties.

    This is a conservative presentation check, not a semantic entailment judge.
    General background without a named current employer is left to normal review.
    """
    if not profile.experience:
        return False
    current = profile.experience[0]
    if current.end.casefold() not in {'present', 'current', 'now', 'obecnie'}:
        return False
    if not re.search(r'(?<!\w)' + re.escape(current.company) + r'(?!\w)', value, re.I):
        return False
    if re.search(r'\b(?:previous(?:ly)?|earlier|former|prior|past roles|poprzedni\w*|wcześniej)\b', value, re.I):
        return False
    for entry in entries:
        if entry.kind != 'experience' or entry.owner_index in {None, 0}:
            continue
        owner = profile.experience[entry.owner_index]
        if not re.search(r'(?<!\w)' + re.escape(owner.company) + r'(?!\w)', value, re.I):
            return True
    return False


def deduplicate_summary(value: str, catalog: FactCatalog) -> str:
    """Fuse repeated verified clauses; preserve the identity and every detail.

    Only verbatim source sentences qualify. Similar model paraphrases, negations,
    differing numbers and unknown wording remain subject to normal Truth Lock.
    """
    verified = {e.text.strip().rstrip(".!?") for e in catalog.prompt_entries}
    sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z])", value.strip())
    result: list[str] = []
    for sentence in sentences:
        raw = sentence.rstrip(".!?")
        merged = False
        if raw in verified:
            prefix, separator, detail = raw.partition(", ")
            tokens = normalized_tokens(prefix) - {"technical"}
            for index, previous in enumerate(result):
                prior = previous.rstrip(".!?")
                if prior not in verified or ", " in prior:
                    continue
                prior_tokens = normalized_tokens(prior) - {"technical"}
                # Additional identity information in the shorter source is kept.
                # No fuzzy threshold: every token of the repeated clause must exist.
                if (tokens and tokens <= prior_tokens
                        and re.findall(r"\d+", prefix) == re.findall(r"\d+", prior)
                        and re.findall(r"\b(?:not|never|no|without)\b", prefix, re.I)
                        == re.findall(r"\b(?:not|never|no|without)\b", prior, re.I)):
                    if "technical support" in prefix and "technical support" not in prior:
                        prior = prior.replace("support", "technical support", 1)
                    result[index] = prior + (separator + detail if separator else "") + "."
                    merged = True
                    break
        if not merged:
            result.append(sentence)
    return " ".join(result)


def build_summary(catalog: FactCatalog, role: str, *, compact: bool = False, priorities: dict[str, float] | None = None,
                  tailoring_level: float = 0, focus=None) -> tuple[str, list[str]]:
    """Build concise, provenance-scoped sentences from attested clauses.

    Only punctuation/capitalization and provenance labels are composed. The one L1/L2 historical clause
    is extracted from an explicit employment support statement, never a title.
    Projects can supply integration evidence, but cannot become job experience.
    """
    from app.services.role_focus import role_family, role_focus_score
    from app.services.support_editorial import customer_application_support, support_signals
    tailored = bool(focus and focus.evidence_led and tailoring_level < 1)
    customer_support = bool(tailored and customer_application_support(focus))
    family = focus.family if tailored else role_family(role)
    score = focus.score if tailored else lambda text: role_focus_score(text, role)
    entries = [e for e in catalog.prompt_entries
               if e.kind == "summary" or (e.kind in {"experience", "project"} and ":fact:" in e.source_id)
               or (e.kind == 'project' and ':description:' in e.source_id and score(e.text))]
    entries = [e for e in entries if not re.search(r"\byears?\b|\blat\b", e.text, re.I)]
    entries = [e for e in entries if not re.search(r"^\s*(?:plans?|planned|intends?|aims?|will)\b", e.text, re.I)
               or (priorities or {}).get(e.source_id)]
    from app.services.content_quality import _sql_query_subsumed, evidence_specificity, generic_duty
    entries = [e for e in entries if not any(
        other is not e and other.kind == e.kind and other.owner_index == e.owner_index
        and _sql_query_subsumed(e.text, other.text) and not _sql_query_subsumed(other.text, e.text)
        for other in entries)]
    from app.services.job_sections import relevance_text
    tokens = focus.terms if tailored else normalized_tokens(relevance_text(role))
    # A support duty mentioned in a different job must not force a support-first
    # summary. Legacy support composition is retained for actual support roles.
    support = bool(not tailored and tailoring_level < 1 and normalized_tokens(
        role.splitlines()[0] if role.splitlines() else role) & {"support", "troubleshooting", "incident"})
    if support:
        tokens |= {"support", "troubleshooting", "incident", "sql", "api", "automation", "english", "logs"}
    selected_ids: list[str] = []
    used = set()
    selected_project_entries = []
    groups: list[list[str]] = [[], [], [], []]

    def compose(values):
        # Keep projects in one dedicated block: never repeat the label and never
        # let a following employment fact inherit the project's scope.
        def clauses(parts):
            return '; '.join(part[0].lower() + part[1:]
                             if i and part.startswith(('Analyzes ', 'Integrates ', 'Integrated ', 'Automates ', 'Used ', 'Provided '))
                             else part for i, part in enumerate(parts))

        sentences = []
        def scoped(label, parts):
            if label == 'Background: ' and len(parts) == 1 and parts[0].startswith('Experienced in '):
                return 'Broader experience includes ' + parts[0][len('Experienced in '):] + '.'
            activities = [activity_clause(part) for part in parts]
            lead = {'Project work: ': 'Project work includes ',
                    'Previous roles: ': 'Previous roles involved ',
                    'Background: ': 'Broader experience includes '}[label]
            # Keep one scope block. A clause outside this small inflection map
            # retains its original wording and scope rather than being guessed.
            return ((lead + ' and '.join(activities)) if all(activities)
                    else label + clauses(parts)) + '.'

        for index, group in enumerate(values):
            if not group:
                continue
            if index == 1:
                scopes = {'': [], 'Previous roles: ': [], 'Background: ': []}
                for clause in group:
                    label = next((prefix for prefix in scopes if prefix and clause.startswith(prefix)), '')
                    scopes[label].append(clause[len(label):])
                for label, parts in scopes.items():
                    if parts:
                        if label:
                            sentences.append(scoped(label, parts))
                        elif support and compact:
                            # Support composition can include background,
                            # languages and projects as separate scope sentences.
                            # Keep its duty block compact rather than making a
                            # six-sentence catalogue.
                            sentences.append(clauses(parts) + '.')
                        else:
                            # Current duties read as short sentences, not a list
                            # joined by semicolons with inconsistent capitalization.
                            sentences.extend(part + '.' for part in parts)
            elif index == 2:
                if compact or len(group) == 1:
                    sentences.append(scoped('Project work: ', group))
                else:
                    sentences.append(scoped('Project work: ', group[:1]))
                    extra = scoped('Project work: ', group[1:])
                    sentences.append(extra.replace('Project work includes ', 'Project experience also includes ', 1)
                                     .replace('Project work: ', 'Additional project evidence: ', 1))
            elif index == 0 and customer_support:
                sentences.extend(part + '.' for part in group)
            else:
                sentences.append(clauses(group) + '.')
        return ' '.join(sentences)

    def add(index, entry, text=None, *, reuse=False):
        if not entry or (entry.source_id in used and not reuse):
            return
        clause = (text or entry.text).strip().rstrip(".!?")
        if entry.kind == 'project':
            # Prefer one attested clause per repeated topic within a project.
            # This is selection, not fusion/paraphrasing: provenance and levels
            # remain in the complete chosen source sentence.
            topics = (r'\b(?:pipeline|pipelines)\b', r'\b(?:machine learning|ML) models?\b')
            if any(old.owner_index == entry.owner_index and any(
                re.search(topic, old.text, re.I) and re.search(topic, entry.text, re.I)
                for topic in topics) for old in selected_project_entries):
                return
            index = 2
        elif index and entry.kind == 'experience':
            index = 1
            current = catalog.profile.experience[0] if catalog.profile.experience else None
            if entry.owner_index != 0 or not current or current.end.casefold() not in {'present', 'current', 'now', 'obecnie'}:
                clause = 'Previous roles: ' + clause
        elif index in {1, 2} and entry.kind == 'summary':
            index = 1
            # A global profile sentence does not establish a current-employer duty.
            clause = 'Background: ' + clause
        candidate = [list(g) for g in groups]
        candidate[index].append(clause)
        result = compose(candidate)
        if len(result) <= (500 if compact else 1100) and len(re.split(r"(?<=[.!?])\s+(?=[A-Z])", result)) <= 5:
            groups[index].append(clause)
            selected_ids.append(entry.source_id)
            used.add(entry.source_id)
            if entry.kind == 'project':
                selected_project_entries.append(entry)

    def first(pattern, *, kinds=None):
        return next((e for e in entries if e.source_id not in used
                     and (not kinds or e.kind in kinds) and re.search(pattern, e.text, re.I)), None)

    # A current employer must be explicitly named in an attested summary, or its
    # identity comes directly from the dated employment record.
    identity = first(r"(?:provides|providing).*support", kinds={"summary"}) if support else None
    if identity:
        add(0, identity)
        # Merge only repeated verbatim, attested identity clauses. Keep the
        # additional detail and both original evidence IDs.
        for entry in ([] if compact else entries):
            if entry.kind != "experience" or entry.owner_index != 0 or entry.source_id in used:
                continue
            merged = deduplicate_summary(identity.text + " " + entry.text, catalog)
            if len(merged) < len(identity.text + " " + entry.text) and merged != identity.text:
                groups[0][0] = merged.rstrip(".!?")
                selected_ids.append(entry.source_id)
                used.add(entry.source_id)
                break
    elif catalog.profile.experience and support:
        current = catalog.profile.experience[0]
        fact = next((e for e in entries if e.kind == "experience" and e.owner_index == 0), None)
        if fact:
            add(0, fact, f"{current.title} at {current.company}" if current.end.casefold() in {"present", "current", "now", "obecnie"} else f"Experience as {current.title} at {current.company}")
            used.discard(fact.source_id)
    elif support:
        add(0, next(iter(entries), None))
    if support:
        historical = next((e for e in entries if e.kind == 'experience' and e.owner_index != 0
                           and e.source_id not in used and re.search(r'\bL1\s*(?:and|/)\s*L2\s+(?:user\s+)?support', e.text, re.I)), None)
        if historical and not compact:
            add(0, historical, "previous roles included L1 and L2 support")
        elif not compact:
            # The same duty at the current employer stays current, rather than
            # being dropped or relabelled as historical experience.
            add(0, next((e for e in entries if e.kind == 'experience' and e.owner_index == 0
                         and e.source_id not in used and re.search(
                             r'\bL1\s*(?:and|/)\s*L2\s+(?:user\s+)?support', e.text, re.I)), None))
        add(1, first(r"(?:application.*network|network.*application).*troubleshoot|troubleshoot.*(?:application.*network|network.*application)"))
        if not groups[1]:
            add(1, first(r"troubleshoot|incident", kinds={"summary", "experience"}))
        if not compact:
            add(1, first(r"(?:analy[sz].*logs|logs.*root causes)", kinds={"summary", "experience"}))
        # English has its own last sentence; avoid incident clauses taking all room.
        add(3, first(r"English.*(?:B2|professional|daily)|(?:documentation|communication).*English", kinds={"summary", "experience"}))
        add(2, first(r"(?:SQL|T-SQL).*(?:queries|troubleshooting|verification)", kinds={"experience"}))
        add(2, first(r"(?:REST.*(?:HTTPX|JSON)|HTTPX.*(?:REST|JSON))", kinds={"project"}))
        if not compact:
            add(2, first(r"(?:automates|automated).*Python", kinds={"summary", "experience"}))
    else:
        if family == 'data_science' or tokens & {"degree", "education", "science", "bachelor", "master"}:
            education = next((e for e in catalog.prompt_entries if e.kind == "education"
                              and "computer science" in e.text.casefold() and ":fact:" not in e.source_id
                              and ":thesis:" not in e.source_id), None)
            if education:
                source = catalog.profile.education[education.owner_index]
                add(3, education, f"{source.qualification}, {source.institution} ({source.dates})")
        # Introduce the actual dated occupation before technical details. The
        # advertised title cannot confer a new occupation, even in a fallback.
        if catalog.profile.experience:
            current = catalog.profile.experience[0]
            latest = [e for e in entries if e.kind == 'experience' and e.owner_index == 0]
            opening = None
            if customer_support:
                # Put the verified remit up front instead of repeating the
                # job title already shown in the heading and experience.
                for entry in sorted(latest, key=lambda e: len(support_signals(e.text)), reverse=True):
                    activity = activity_clause(entry.text)
                    if len(support_signals(entry.text)) >= 2 and not generic_duty(entry.text):
                        clause = ('Experience includes ' + activity if activity else
                                  apply_past_tense_if_finished(entry.text, current.end, date.today()))
                        add(0, entry, clause)
                        if groups[0]:
                            opening = entry
                            break
                if opening and not re.search(r'\bescalat\w*\b', opening.text, re.I):
                    escalation = next((e for e in latest if e is not opening and len(e.text) <= 165
                                       and re.search(r'\bescalat\w*\b', e.text, re.I)), None)
                    if escalation:
                        add(0, escalation, apply_past_tense_if_finished(escalation.text, current.end, date.today()))
            if latest and not groups[0]:
                identity = f'{current.title} at {current.company}' if current.end.casefold() in {'present', 'current', 'now', 'obecnie'} else f'Experience as {current.title} at {current.company}'
                add(0, latest[0], identity)
                # Identity cites this owner, but has not displayed the duty.
                used.discard(latest[0].source_id)
        def summary_rank(entry):
            topical = score(entry.text)
            overlap = len(normalized_tokens(entry.text) & tokens)
            priority = (priorities or {}).get(entry.source_id, 0)
            thesis = bool(family == 'data_science' and entry.kind == 'project'
                          and re.search(r'\b(?:MSc|master.?s?) thesis\b', entry.text, re.I))
            if tailored:
                employment = entry.kind == 'experience'
                return (not generic_duty(entry.text),
                        employment and focus.professional_required and bool(topical or overlap or priority),
                        topical > 0, priority, min(overlap, 4), topical, thesis, employment,
                        evidence_specificity(entry.text))
            weight = 1 - tailoring_level
            return (weight * bool(topical), weight * min(2, topical), weight * thesis,
                    weight * priority, weight * (entry.kind == 'experience'),
                    -weight * (len(entry.text) if entry.kind == 'project' else 0), weight * overlap)

        ranked = sorted(entries, key=summary_rank, reverse=True)
        used_priorities = set()
        detail_owners = set()
        details = 2 if customer_support and len(groups[0]) > 1 else 0
        focused = any(score(e.text) for e in ranked)
        for entry in ranked:
            if entry.source_id in used:
                continue
            if tailored and generic_duty(entry.text):
                continue
            if tailored and not ((priorities or {}).get(entry.source_id) or focus.direct_terms(entry.text)):
                continue
            owner = (entry.kind, entry.owner_index)
            if tailored and focus.duties and entry.kind == 'experience' and owner in detail_owners:
                # Keep one representative statement per employer in the
                # fallback overview; the work-history section has the details.
                continue
            if (tailoring_level < 1 and focused and not score(entry.text)
                    and not (tailored and ((priorities or {}).get(entry.source_id) or normalized_tokens(entry.text) & tokens))):
                continue
            # The structured target serves as an overview, not a second list
            # of employment bullets. Leave implementation detail to the CV body.
            if details >= (2 if compact or tailored else 3):
                break
            if not compact and entry.kind == 'project' and len(selected_project_entries) >= 2:
                continue
            if (not compact and entry.kind == 'project' and catalog.profile.experience
                    and any(old.owner_index == entry.owner_index for old in selected_project_entries)
                    and not (priorities or {}).get(entry.source_id)):
                continue
            priority = (priorities or {}).get(entry.source_id, 0)
            if priority and priority in used_priorities:
                # Several sentences citing the same leading requirement should
                # not consume the summary at the expense of other evidence.
                continue
            add(min(details + 1, 2), entry)
            if entry.source_id in used:
                details += 1
                detail_owners.add(owner)
                if priority:
                    used_priorities.add(priority)
        if not compact and not tailored:
            employment = sorted((e for e in entries if e.kind == 'experience' and e.source_id not in used),
                                key=lambda e: (priorities or {}).get(e.source_id, 0)
                                + len(normalized_tokens(e.text) & tokens), reverse=True)
            if employment and normalized_tokens(employment[0].text) & tokens:
                add(1, employment[0])
    # Sparse pattern matching must not erase distinct, relevant employment
    # evidence (e.g. engineering collaboration). No quotas on sparse profiles.
    if support and not compact:
        ranked = sorted(entries, key=lambda e: (1 - tailoring_level) * (
            (priorities or {}).get(e.source_id, 0) + len(normalized_tokens(e.text) & tokens)), reverse=True)
        for entry in ranked:
            if entry.kind == 'experience' and entry.source_id not in used:
                if normalized_tokens(entry.text) & tokens:
                    add(1, entry)
            if len(re.split(r"(?<=[.!?])\s+(?=[A-Z])", compose(groups))) >= 4:
                break
    text = compose(groups)
    text = deduplicate_summary(text, catalog)
    return text, list(dict.fromkeys(selected_ids))
