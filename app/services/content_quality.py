"""Conservative presentation cleanup; similarity alone never deletes evidence."""
import re

from app.services.employment_dates import format_employment_dates
from app.services.fact_catalog import STOP_WORDS

_FORMS = {
    'deploys': 'deploy', 'deployed': 'deploy', 'deploying': 'deploy', 'deployment': 'deploy',
    'maintains': 'maintain', 'maintained': 'maintain', 'maintenance': 'maintain',
    'builds': 'build', 'built': 'build', 'building': 'build',
    'creates': 'create', 'created': 'create', 'creation': 'create',
    'implements': 'implement', 'implemented': 'implement',
    'monitors': 'monitor', 'monitored': 'monitor', 'monitoring': 'monitor',
    'tests': 'test', 'tested': 'test', 'testing': 'test',
    'services': 'service', 'models': 'model', 'workflows': 'workflow',
    'applications': 'application', 'systems': 'system', 'containers': 'container',
    'automates': 'automate', 'automated': 'automate', 'automation': 'automate',
}
_ACTIONS = {'deploy', 'maintain', 'build', 'create', 'implement', 'monitor', 'test', 'support', 'administer', 'analyse', 'resolve', 'integrate', 'automate'}
_CREATION = {'build', 'create', 'implement'}
_QUALIFIER = re.compile(r'\b(?:using|including|via|with)\s+.+?(?=\s+(?:on|for|in)\b|[.;]|$)', re.I)
_SENTENCES = re.compile(r'(?<=[.!?])\s+(?=[A-Z])')


def concept_sequence(text):
    values = []
    for match in re.finditer(r'[\w+#]+', text):
        raw, word = match[0], match[0].casefold()
        identifier = len(raw) == 1 and raw.isupper() and match.start() > 0
        if word not in STOP_WORDS or identifier:
            values.append(_FORMS.get(word, word))
    return values


def concepts(text):
    return set(concept_sequence(text))


def _subsumed(short, long):
    small, large = concepts(short), concepts(long)
    if not small or not large:
        return False
    protected = {'no', 'not', 'never', 'without', 'basic', 'junior', 'advanced', 'expert', 'theoretical', 'planned', 'experimental', 'production', 'local', 'locally'}
    if (small & protected != large & protected
            or re.findall(r'(?<!\w)\d+(?:\.\d+)?(?!\w)', short) != re.findall(r'(?<!\w)\d+(?:\.\d+)?(?!\w)', long)):
        return False
    actions, other_actions = small & _ACTIONS, large & _ACTIONS
    # Nominal artifact descriptions already express the artifact's existence;
    # testing/monitoring/administration are separate activities, never boilerplate.
    if actions <= _CREATION and not other_actions:
        small -= _CREATION
    elif actions != other_actions:
        return False
    if not small <= large:
        return False
    # Preserve action/object binding, not just a bag of words. Swapping actors
    # or what they acted on must not turn a different proposition into a repeat.
    short_sequence = [v for v in concept_sequence(short) if v in small]
    remaining = iter(concept_sequence(long))
    return all(any(v == expected for v in remaining) for expected in short_sequence)


def _merge_qualifiers(first, second):
    if re.findall(r'(?<!\w)\d+(?:\.\d+)?(?!\w)', first) != re.findall(r'(?<!\w)\d+(?:\.\d+)?(?!\w)', second):
        return None
    base_a, base_b = concepts(_QUALIFIER.sub('', first)), concepts(_QUALIFIER.sub('', second))
    if (base_a != base_b or not (base_a & _ACTIONS)
            or concept_sequence(_QUALIFIER.sub('', first)) != concept_sequence(_QUALIFIER.sub('', second))):
        return None
    # Same action/object core; attach only literal, distinct source qualifiers.
    # Negation, levels, numbers and production/local scope remain in the core.
    additions = [m[0].strip(' ,;') for m in _QUALIFIER.finditer(second) if not concepts(m[0]) <= concepts(first)]
    if not additions:
        return first
    return first.rstrip('.!?') + ', ' + ', '.join(additions) + '.'


def deduplicate_text(value):
    sentences = _SENTENCES.split(value.strip()) if value.strip() else []
    result = []
    numbers = []
    for sentence in sentences:
        signature = re.findall(r'(?<!\w)\d+(?:\.\d+)?(?!\w)', sentence)
        for index, prior in enumerate(result):
            # Both subsumption and qualifier merging require identical numbers.
            # Cache that necessary condition instead of tokenizing every pair in
            # long imported/manual CVs (distinct dates/metrics must be retained).
            if numbers[index] != signature:
                continue
            if _subsumed(sentence, prior):
                break
            if _subsumed(prior, sentence):
                result[index] = sentence
                break
            merged = _merge_qualifiers(prior, sentence)
            if merged:
                result[index] = merged
                numbers[index] = re.findall(r'(?<!\w)\d+(?:\.\d+)?(?!\w)', merged)
                break
        else:
            result.append(sentence)
            numbers.append(signature)
    return ' '.join(result)


_MODEL_OBJECT = r'(?:multiple|several) machine[ -]learning models'
_THESIS_SCOPE = r'\s+(?:as part of|for|in) (?:the )?(?:MSc|Master[’\x27]?s) thesis'
_MODEL_COMPARISON = re.compile(
    r'\bcomparison of (?P<object>' + _MODEL_OBJECT + r')(?P<scope>' + _THESIS_SCOPE + r')?[.!?]?$', re.I)
_MODEL_EVALUATION = re.compile(
    r'^(?:Compared|Evaluated) (?P<object>' + _MODEL_OBJECT + r')(?P<scope>' + _THESIS_SCOPE + r')?[.!?]?$', re.I)
_COMPARISON_QUALIFIERS = re.compile(
    r'\b(?:no|not|never|without|only|basic|junior|intermediate|advanced|expert|academic|theoretical|planned|plans|experimental|'
    r'production|commercial|local|locally|will|would|could|failed|failure|unsuccessful|incomplete|'
    r'attempted|attempts|aims|intends|intended|proposed|potential)\b|\b\w+[’\x27]t\b', re.I)


def _merge_model_comparison(nominal, action):
    """One narrow nominal/action repetition, preserving the literal thesis scope.

    No general evaluation/comparison synonym rule: metrics, named models,
    differing objects, qualifiers and extra methods must stay separate.
    """
    comparison, evaluation = _MODEL_COMPARISON.search(nominal), _MODEL_EVALUATION.fullmatch(action)
    if not comparison or not evaluation or comparison['object'].casefold() != evaluation['object'].casefold():
        return None
    if _COMPARISON_QUALIFIERS.search(nominal) or _COMPARISON_QUALIFIERS.search(action):
        return None
    if re.findall(r'\d+(?:\.\d+)?', nominal) != re.findall(r'\d+(?:\.\d+)?', action):
        return None
    old_scope, new_scope = comparison['scope'], evaluation['scope']
    if old_scope and new_scope and old_scope.casefold() != new_scope.casefold():
        return None
    return nominal.rstrip('.!?') + (new_scope if not old_scope and new_scope else '') + '.'


def deduplicate_project_text(value):
    """Keep project detail, merging only a bounded repeated model-comparison clause."""
    value = deduplicate_text(value)
    result = []
    for sentence in _SENTENCES.split(value) if value else []:
        for index, prior in enumerate(result):
            merged = _merge_model_comparison(prior, sentence) or _merge_model_comparison(sentence, prior)
            if merged:
                result[index] = merged
                break
        else:
            result.append(sentence)
    return ' '.join(result)


def compact_academic_project(value):
    """Prefer a methods sentence over a nominal repeat of the same thesis."""
    sentences = project_sentences(value)
    if len(sentences) < 2:
        return value
    leader = sentences[0]
    if not re.search(r'\b(?:MSc|master.s|bachelor.s) thesis\b', leader, re.I):
        return value
    for detail in sentences[1:]:
        if (re.match(r'^Used\b', detail)
                and re.search(r'\b(?:MSc|master.s|bachelor.s) thesis\b', detail, re.I)
                and re.search(r'\bmodel comparison\b', detail, re.I)
                and re.search(r'\bcomparison of (?:multiple )?(?:machine learning )?models\b', leader, re.I)
                and not re.search(r'\b(?:not|only|no|experimental|planned|without)\b|\d', leader, re.I)):
            subject = re.search(r'\bpipeline for (.*?) and comparison of', leader, re.I)
            if subject and subject[1].casefold() in detail.casefold() and 'pipeline' in detail.casefold():
                return ' '.join(sentences[1:])
    return value


def project_sentences(value):
    """Use complete source sentences for selection; never trim words to a budget."""
    return [sentence.strip() for sentence in _SENTENCES.split(value.strip()) if sentence.strip()]


def unfinished(value):
    return bool(value.strip() and (re.search(r'\b(?:and|or|including|such as|using|with|to)[.!?]?$', value.strip(), re.I)
                                 or value.count('(') != value.count(')')))


_GENERIC_DUTY = re.compile(
    r'(?:(?:responsible for|assisted with|helped with|handled|supported|provided|worked on|performed|participated in)\s+)?'
    r'(?:(?:day.to.day|daily|routine|general|various|assigned|technical|IT|operational|support|maintenance)\s+)*'
    r'(?:tasks?|duties|operations|activities|work|support|issues?|requests?|systems?)\b[.!]?$', re.I)
_SCALE = re.compile(
    r'\b(?:\d+(?:[,.]\d+)*\s*\+?|one|two|three|four|five|six|seven|eight|nine|ten|hundreds? of|thousands? of)\s*'
    r'(?:users?|locations?|sites?|endpoints?|servers?|workstations?|devices?|customers?|tenants?|'
    r'tickets?|incidents?|deployments?|applications?|integrations?|requests?)\b', re.I)
_OUTCOME = re.compile(
    r'\b(?:reduced|decreased|increased|cut|saved|shortened|eliminated|restored|recovered|prevented|'
    r'resolved|improved|lowered)\b.{0,70}'
    r'(?:\b\d+(?:[.,]\d+)?\s*(?:%|minutes?\b|hours?\b|days?\b)|'
    r'\b(?:service|access|availability|data)\b)', re.I)
_RESPONSIBILITY = re.compile(
    r'\b(?:administer\w*|configur\w*|monitor\w*|deploy\w*|troublesh\w*|investigat\w*|'
    r'diagnos\w*|resolv\w*|triag\w*|escalat\w*|onboard\w*|implement\w*|maintain\w*|'
    r'document\w*|automat\w*|develop\w*|validat\w*|evaluat\w*|compar\w*|train\w*|test\w*|restor\w*|coordinat\w*|'
    r'collaborat\w*|analy[sz]\w*|built|deployed|wrote)\b', re.I)


def generic_duty(text):
    """Recognize empty duty shells, not short, concrete bullets."""
    return bool(_GENERIC_DUTY.fullmatch(text.strip()))


def high_value_detail(text):
    """Editorial signal, not evidence of business impact or proficiency."""
    if re.search(r'\b(?:not|never|without|planned|aimed|estimated|projected|would|could)\b', text, re.I):
        return False
    return bool(_SCALE.search(text) or _OUTCOME.search(text))


def scope_mentions(text):
    """Complete quantity/unit pairs, so a user count cannot replace a site count."""
    return {' '.join(match[0].casefold().split()) for match in _SCALE.finditer(text)}


def evidence_specificity(text):
    if generic_duty(text):
        return -2
    return 2 * high_value_detail(text) + bool(_RESPONSIBILITY.search(text))


def editorial_review_issues(resume, catalog, *, relevant=None):
    """Non-blocking signals. Never discard or approve a claim from these hints."""
    from app.services.professional_summary import summary_contains_clause

    summary = resume.professional_summary
    if not summary.strip() and any(
            e.kind in {'summary', 'experience', 'project'} for e in catalog.prompt_entries):
        yield 'Editorial review: summary is empty despite available source material.'
    elif re.search(r'\b(?:results.driven professional|dynamic professional|proven track record|'
                   r'passionate team player|detail.oriented professional)\b', summary, re.I):
        yield 'Editorial review: replace résumé clichés with a documented activity or outcome.'
    facts = {}
    for exp in resume.experience:
        facts[exp.company, exp.title, exp.dates] = exp
        if any(generic_duty(b.text) for b in exp.bullets):
            yield f'Editorial review: generic duty in {exp.company}; consider a source-backed task or result.'
        if len(exp.bullets) > 1 and sum(
                summary_contains_clause(summary, b.text) for b in exp.bullets
        ) / len(exp.bullets) > 0.5:
            yield f'Editorial review: summary repeats most visible duties from {exp.company}.'
        for bullet in exp.bullets:
            if len(re.split(r'[,;|•]', bullet.text)) >= 6 and evidence_specificity(bullet.text) <= 0:
                yield f'Editorial review: tool list in {exp.company} lacks activity context.'
                break
    if relevant:
        relevant_experience = [e for e in catalog.prompt_entries if e.kind == 'experience' and relevant(e)]
        for index, owner in enumerate(catalog.profile.experience):
            shown = facts.get((owner.company, owner.title, format_employment_dates(owner.start, owner.end)))
            if shown and len(shown.bullets) <= 1 and sum(
                    e.owner_index == index and evidence_specificity(e.text) > 0 for e in relevant_experience) >= 3:
                yield f'Editorial review: {owner.company} has additional relevant duties worth reviewing.'
        visible = {i for exp in resume.experience for b in exp.bullets for i in b.source_fact_ids
                   if (e := catalog.get(i)) and e.text.rstrip('.!?').casefold() in b.text.casefold()}
        for entry in relevant_experience:
            if entry.source_id not in visible and high_value_detail(entry.text):
                yield f'Editorial review: verify that scope or results from {entry.owner_name} are visible in experience.'
        for project in resume.projects:
            omitted = [
                entry.source_id for entry in catalog.prompt_entries
                if entry.kind == 'project' and entry.owner_name == project.name
                and ':fact:' in entry.source_id and (relevant(entry) or evidence_specificity(entry.text) > 0)
                and not summary_contains_clause(project.description, entry.text)
                and not summary_contains_clause(summary, entry.text)
            ]
            if omitted:
                # The description budget is not proof that every important
                # detail was shown. Retain an auditable, non-blocking review.
                yield (f'Editorial review: additional verified project evidence from {project.name} '
                       f'needs coverage review: {", ".join(omitted)}.')


def _sql_query_subsumed(short, long):
    """Canonical aliases only for an explicitly shared SQL/T-SQL query activity."""
    def canonical(text):
        text = text.casefold()
        if not re.match(r'^(?:used|uses)\s', text):
            return None
        if not re.search(r'\bquer(?:y|ies)\b', text) or not re.search(r'\bt[- ]sql\b', text):
            return None
        text = re.sub(r'\b(?:(?:microsoft|ms)\s+)?sql\s+server\b', 'sql', text)
        text = re.sub(r'\bt[- ]sql\b', 'tsql', text)
        if not re.search(r'\bsql\b', text):
            return None
        # Same query/object binding despite the alternative noun phrase order.
        return re.sub(r'\bfor operational queries\b', 'queries for operational', text)
    left, right = canonical(short), canonical(long)
    return left is not None and right is not None and _subsumed(left, right)


def _deduplicate_sql_sentences(text):
    retained = []
    for sentence in _SENTENCES.split(text):
        for index, prior in enumerate(retained):
            if _sql_query_subsumed(prior, sentence):
                retained[index] = sentence
                break
            if _sql_query_subsumed(sentence, prior):
                break
        else:
            retained.append(sentence)
    return ' '.join(retained)


def deduplicate_bullets(bullets):
    kept = []
    for original in bullets:
        bullet = original.model_copy(deep=True)
        bullet.text = _deduplicate_sql_sentences(deduplicate_text(bullet.text))
        for prior in kept:
            if _sql_query_subsumed(prior.text, bullet.text) or _sql_query_subsumed(bullet.text, prior.text):
                if _sql_query_subsumed(prior.text, bullet.text):
                    prior.text = bullet.text
                prior.source_fact_ids = list(dict.fromkeys([*prior.source_fact_ids, *bullet.source_fact_ids]))
                break
            combined = deduplicate_text(prior.text + ' ' + bullet.text)
            if len(_SENTENCES.split(combined)) == 1:
                prior.text = combined
                prior.source_fact_ids = list(dict.fromkeys([*prior.source_fact_ids, *bullet.source_fact_ids]))
                break
        else:
            kept.append(bullet)
    return kept


def quality_issues(resume, profile, *, include_summary_overlap=True):
    from app.services.resume_editorial import editorial_issues
    issues = editorial_issues(resume, profile, include_summary_overlap=include_summary_overlap)
    blocks = [('summary', resume.professional_summary)]
    blocks += [(f'experience: {e.company}', b.text) for e in resume.experience for b in e.bullets]
    blocks += [(f'project: {p.name}', p.description) for p in resume.projects]
    for name, text in blocks:
        if name.startswith('experience:') and not text.strip():
            issues.append(f'Empty fragment in {name}.')
        if unfinished(text):
            issues.append(f'Unfinished fragment in {name}.')
        if text and deduplicate_text(text) != text.strip():
            issues.append(f'Repeated source statement in {name}.')
    for experience in resume.experience:
        if len(deduplicate_bullets(experience.bullets)) < len(experience.bullets):
            issues.append(f'Repeated evidence within experience: {experience.company}.')
        for index, left in enumerate(experience.bullets):
            for right in experience.bullets[index+1:]:
                shared_evidence = set(left.source_fact_ids) & set(right.source_fact_ids)
                if shared_evidence and concepts(left.text) == concepts(right.text) and left.text != right.text:
                    issues.append(f'Similar wording cites the same evidence in {experience.company}; distinct scope retained for review.')
    # Cross-section overlap is a review hint, not a deletion instruction. Repeating
    # a key qualification in summary/experience can be useful and truthful.
    for i, (name, text) in enumerate(blocks):
        for other_name, other in blocks[i+1:]:
            if name != other_name and text and other and concepts(text) == concepts(other):
                issues.append(f'Repeated evidence across {name} and {other_name}; review emphasis.')
    for values in profile.skills.values():
        for source in values:
            match = re.fullmatch(r'(?:Basic|Junior|Theoretical)\s+(.+)|(.+?)\s*\((?:basic|junior|theoretical)\)', source, re.I)
            if not match:
                continue
            name = (match[1] or match[2]).strip()
            for value in [*resume.core_skills, resume.professional_summary, resume.headline]:
                matches = re.finditer(r'\b(?:expert|advanced|senior)\s+(?:(?:knowledge|experience|expertise)\s+(?:of|in|with)\s+)?' + re.escape(name) + r'\b|\b' + re.escape(name) + r'\s+(?:expert|expertise|advanced)\b', value, re.I)
                if any(not re.search(r'\b(?:not|no|never|without)\b[\w\s-]{0,20}$', value[max(0, m.start()-30):m.start()], re.I) for m in matches):
                    issues.append(f'Unsupported proficiency increase for {name}.')
    from app.services.languages import profile_languages
    ranks = {'A1': 1, 'A2': 2, 'B1': 3, 'B2': 4, 'C1': 5, 'C2': 6, 'NATIVE': 7}
    for declaration in profile_languages(profile):
        name = declaration.split()[0]
        level = re.search(r'\b([ABC][12]\+?|Native)(?!\w)', declaration, re.I)
        if not level:
            continue
        observed = level[1].upper()
        for value in [resume.professional_summary, *resume.core_skills]:
            claims = re.findall(r'\b' + re.escape(name) + r'\s*(?:at\s+)?(?:level\s+)?([ABC][12]\+?|native)(?!\w)', value, re.I)
            claims += re.findall(r'\b([ABC][12]\+?|native)\s+' + re.escape(name) + r'\b', value, re.I)
            if re.search(r'\bfluen\w*\s+(?:in\s+)?' + re.escape(name) + r'\b', value, re.I):
                claims.append('C1')
            if any(ranks.get(c.upper().rstrip('+'), 9) > ranks[observed.rstrip('+')]
                   or (c.endswith('+') and c.rstrip('+').upper() == observed and not observed.endswith('+')) for c in claims):
                issues.append(f'Unsupported proficiency increase for {name}.')
    return list(dict.fromkeys(issues))
