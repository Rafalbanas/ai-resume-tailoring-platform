"""Reconcile explicit source lists with validated, individually cited assessments."""
import re

from app.models.job import JobRequirement, RequirementComponent
from app.models.job import RequirementStatus as Status
from app.services.fact_catalog import normalized_tokens
from app.services.job_sections import clean_source_line

QUALIFICATIONS = {'mandatory', 'preferred', 'nice_to_have'}
_COUNT = re.compile(
    r'\b(?:at least |any )?(?P<count>[1-9]\d?|one|two|three|four|five)(?: or more)? of'
    r'(?: (?P<total>[1-9]\d?)| the following(?: (?:skills|technologies|areas))?)?\s*:?\s*(?P<body>.*)$',
    re.I,
)


def ranked_evidence(req):
    """Prefer documented use and relevant details to bare skill declarations."""
    weight = {'operational_result': 5, 'documented_use': 4, 'implementation': 3,
              'academic_use': 2, 'declaration': 0}
    strengths = {s['fact']: weight.get(s.get('strength'), 1)
                 for s in req.evidence_sources if 'fact' in s}
    tokens = normalized_tokens(req.name)
    unique = {}
    for fact in req.evidence:
        unique.setdefault(' '.join(fact.casefold().split()).rstrip('.'), fact)
    return sorted(unique.values(), reverse=True, key=lambda fact: (
        strengths.get(fact, 1), len(tokens & normalized_tokens(fact))))


def _choices(units, index, match):
    body = match['body'].strip(' .')
    if body:
        # A mixed trailing clause is not another alternative.
        if re.search(r'\band\b(?!/or)|[()]', body, re.I):
            return [], []
        parts = re.split(r'\s*(?:,\s*(?:or\s+)?|;|\bor\b)\s*', body, flags=re.I)
        return [p for p in parts if p], []
    items = []
    header = units[index]
    for unit in units[index + 1:]:
        if unit.section != header.section or unit.category != header.category:
            break
        # Flat HTML loses nested bullets. Stop at a new predicate or prose,
        # not at commas inside a parenthetical example list.
        label = unit.quote.partition('(')[0].strip()
        if (len(label.split()) > 7 or label.endswith((':', '.')) or ',' in label
                or re.match(r'^(?:ability|strong|you|must|experience|knowledge|familiarity|willingness|required)\b', label, re.I)):
            break
        items.append(unit.quote)
        if match['total'] and len(items) == int(match['total']):
            break
    return items, items


def threshold_lists(units):
    for index, unit in enumerate(units):
        if unit.category not in QUALIFICATIONS:
            continue
        match = _COUNT.search(unit.quote)
        if not match or not (match['total'] or ':' in match[0] or ',' in match['body'] or ' or ' in match['body'].lower()):
            continue
        choices, following = _choices(units, index, match)
        if not choices and match['body']:
            continue
        yield unit, match, choices, following


def combine_thresholds(validator, units, requirements, issues):
    from app.services.grounded_requirements import verify_requirement

    for unit, match, choices, following in threshold_lists(units):
        minimum = dict(one=1, two=2, three=3, four=4, five=5).get(match['count'].lower())
        minimum = minimum or int(match['count'])
        quotes = [unit.quote, *following]
        labels = [v.partition('(')[0].strip() for v in choices]
        if (len(set(v.casefold() for v in labels)) != len(labels) or not all(labels)
                or len(labels) < max(2, minimum) or match['total'] and len(labels) != int(match['total'])):
            issues.append('Check the number of distinct alternatives for: ' + unit.quote)
            continue
        members = [r for r in requirements if clean_source_line(r.source_quote) in quotes
                   and r.priority == unit.category]
        if not members:
            continue
        group = JobRequirement(
            id=members[0].id, group_id=unit.group, priority=unit.category,
            name=unit.quote.rstrip(':'), source_quote=unit.quote, source_quotes=quotes,
            source_section=unit.section, classification_basis='Explicit minimum in the source list',
            operator='any' if minimum == 1 else 'single', minimum_required=minimum,
            scoring_key='threshold:' + '|'.join(quotes).casefold(), interpretation_origin='source_review',
        )
        prefix = unit.quote[:match.start()].strip()
        for choice, label in zip(choices, labels, strict=True):
            # Keep shared tenure/proficiency constraints on each alternative.
            query = label
            if prefix and not re.fullmatch(r'knowledge or basic hands.on experience on|knowledge of', prefix, re.I):
                query = f'{prefix} {label}'
            status, evidence, ids, reason = verify_requirement(validator, query)
            # A VPS is a server. VM administration demonstrates virtualization
            # basics, not cloud proficiency or every named platform.
            if re.fullmatch(r'knowledge or basic hands.on experience on', prefix, re.I):
                narrower = {'linux server administration': 'Linux VPS administration',
                            'virtualization / cloud computing concepts': 'Virtual machine administration'}
                example = narrower.get(label.casefold())
                if example and status in {Status.MISSING, Status.PARTIAL}:
                    scope, facts, sources, why = verify_requirement(validator, example)
                    if scope == Status.STRONG and sources:
                        status, evidence, ids = scope, facts, sources
                        reason = f'{example} demonstrates basic knowledge in this area. {why}'
            reviewed = []
            for row in members:
                if row.interpretation_origin != 'llm' or row.interpretation_uncertain:
                    continue
                if row.source_quote == choice and not row.minimum_required:
                    reviewed.append(row)
                else:
                    reviewed.extend(c for c in row.components if c.name == choice)
            # Missing citations are not negative evidence. Keep independent
            # verification when a model omitted a documented alternative.
            if (len(reviewed) == 1 and query == label and status != Status.ABSENT
                    and reviewed[0].status != Status.MISSING and reviewed[0].source_fact_ids):
                row = reviewed[0]
                status, evidence, ids, reason = row.status, row.evidence, row.source_fact_ids, row.reason
            group.components.append(RequirementComponent(
                name=choice, status=status, evidence=evidence, source_fact_ids=ids,
                evidence_sources=validator.matcher.sources(ids), reason=reason))
        confirmed = sum(c.status == Status.STRONG for c in group.components)
        possible = sum(c.status != Status.ABSENT for c in group.components)
        group.status = (Status.STRONG if confirmed >= minimum else Status.ABSENT if possible < minimum
                        else Status.PARTIAL if any(c.status in {Status.STRONG, Status.PARTIAL} for c in group.components)
                        else Status.MISSING)
        group.reason = f'{confirmed} of {len(choices)} confirmed; at least {minimum} required.'
        if group.status != Status.STRONG:
            group.clarification_needed = group.reason
        group.source_fact_ids = list(dict.fromkeys(i for c in group.components for i in c.source_fact_ids))
        group.evidence_sources = validator.matcher.sources(group.source_fact_ids)
        group.evidence = list(dict.fromkeys(f for c in group.components for f in c.evidence))
        position = requirements.index(members[0])
        requirements[:] = [r for r in requirements if r not in members]
        requirements.insert(position, group)
