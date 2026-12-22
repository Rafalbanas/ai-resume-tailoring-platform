"""Presentation decisions on validated evidence. Never create candidate facts."""
import re
from datetime import date

from app.services.evidence_matching import _month
from app.services.fact_catalog import normalized_tokens

_GROUPS = [
    ('Linux & deployment', r'linux|unix|ubuntu|debian|ssh|systemd|docker|kubernetes|k3s|git(?:hub)?|ci/cd|terraform|ansible|devops'),
    ('Networking', r'network\w*|tcp|dns|dhcp|vpn|mikrotik|vlan|wireshark|firewall\w*|routing|ospf|bgp'),
    ('Infrastructure', r'windows|microsoft|active directory|entra|vmware|virtual\w*|esxi|hyper-v|azure|aws|cloud|gcp'),
    ('Data & ML', r'data\w*|sql\w*|postgres\w*|mysql|pandas|numpy|scikit-learn|ml|ai|machine learning|llm\w*|power bi|tensorflow|pytorch'),
    ('Development', r'python|java\w*|typescript|bash|powershell|fastapi|apis?|rest|html|css|n8n|automation|scripting|programming|react|node\.js|golang'),
    ('Support & operations', r'support|troubleshooting|incident\w*|logs?|jira|salesforce|servicenow|wave|tickets?|monitoring|diagnostics'),
]
_ALIASES = {
    'ms sql server': 'microsoft sql server', 'mssql': 'microsoft sql server',
    'k8s': 'kubernetes', 'js': 'javascript', 'postgres': 'postgresql',
    'vmware esxi administration': 'esxi administration',
    'linux administration': 'linux system administration',
    'windows system administration': 'windows administration',
    'windows server system administration': 'windows server administration',
    'vm administration': 'virtual machine administration',
    'linux service troubleshooting and log analysis': 'linux service and log troubleshooting',
    'log analysis': 'log file analysis', 'tcp/ip networking': 'tcp/ip',
}
_QUALIFIER = r'basic|junior|theoretical|introductory|familiarity|currently learning'


def _bare_skill(value):
    return re.sub(rf'^(?:{_QUALIFIER})(?: with)? | \((?:{_QUALIFIER})\)$', '', value.casefold()).strip()
MARKETING = re.compile(
    r'\b(?:proven track record|results[- ]driven|highly motivated|dynamic professional|'
    r'passionate about leveraging|cutting[- ]edge solutions|seasoned professional|'
    r'exceptional ability to|thrives? in fast[- ]paced environments)\b', re.I)


def unsupported_metrics(text, entries):
    """Even a signed paraphrase may not add figures or turn counts into percentages."""
    number = re.compile(r'(?<![\w.])\d+(?:[.,]\d+)*(?:\+|[ \t]*%)?(?!\w)')
    def values(value):
        return {s.replace(' ', '') for s in number.findall(value)}
    return values(text) - values(' '.join(e.text for e in entries))


def polish_owned_fact(text, company):
    """One idempotent pass on an exact employment citation in its own scope."""
    if company:
        text = re.sub(r'^(Used [^.!?;]+?) at ' + re.escape(company) + r'(?= to )', r'\1', text, count=1)
    # Preserve the shared object “operations”; do not globally replace “and”.
    return re.sub(r'^(Supported [^.!?;,]+? networking) and ([A-Z]{2,6} and [a-z]+ operations\.)$',
                  r'\1, as well as \2', text, count=1)


def skill_groups(skills, profile=None):
    groups = {}
    for skill in skills:
        category = next((name for name, pattern in _GROUPS
                         if re.search(rf'\b(?:{pattern})\b', skill, re.I)), 'Other skills')
        if profile:
            # Only exact, unambiguous technology names qualify for a scope label.
            scopes = {p.context for p in profile.projects if skill.casefold() in
                      {tech.casefold() for tech in p.technologies}}
            if len(scopes) == 1 and not any(skill.casefold() in fact.casefold()
                                           for e in profile.experience for fact in e.facts):
                scope = next(iter(scopes))
                if scope in {'personal', 'academic', 'training'}:
                    category += f' ({scope})'
        groups.setdefault(category, []).append(skill)
    if len(skills) < 5 or len(groups) < 2:
        return {'': skills}
    return groups


def distinct_skills(resume, *, semantic=False):
    """Keep the original wording, proficiency qualifier and ID together."""
    retained = {}
    for index, value in enumerate(resume.core_skills):
        key = ' '.join(value.lower().split())
        bare = re.sub(r'^(?:basic|junior|theoretical) | \((?:basic|junior|theoretical)\)$', '', key)
        family = _ALIASES.get(bare, bare)
        if family not in retained or bare != key:
            retained[family] = index
    indexes = list(retained.values())
    if semantic:
        # A composite source-backed label can cover a narrow label, but only
        # if it actually spells out the tool; never erase a level distinction.
        covers = {
            'ssh administration': r'\bssh\b',
            'systemd service administration': r'\bsystemd\b',
            'linux vps administration': r'\bvps\b',
        }
        def redundant(index):
            value = resume.core_skills[index]
            pattern = covers.get(_bare_skill(value))
            if not pattern:
                return False
            level = re.findall(rf'\b(?:{_QUALIFIER})\b', value.casefold())
            return any(other != index and re.search(r'\blinux\b.*\badministration\b', label, re.I)
                       and re.search(pattern, label, re.I)
                       and re.findall(rf'\b(?:{_QUALIFIER})\b', label.casefold()) == level
                       for other in indexes for label in [resume.core_skills[other]])
        indexes = [i for i in indexes if not redundant(i)]
    if len(resume.core_skills) == len(resume.selected_skill_ids):
        resume.selected_skill_ids = [resume.selected_skill_ids[i] for i in indexes]
    resume.core_skills = [resume.core_skills[i] for i in indexes]


def confirmed_terms(analysis):
    """A missing branch of an OR/group cannot contribute to ranking."""
    if analysis:
        for req in analysis.requirements:
            if req.duplicate_of or req.status not in {'strong', 'partial'}:
                continue
            for item in req.components or [req]:
                if item.status == 'strong' and item.source_fact_ids:
                    yield item, 3 if req.priority == 'mandatory' else 1


def section_plan(resume, job, analysis, catalog):
    """Prefer the section demonstrating the most distinct requested capabilities."""
    if not resume.projects or not resume.experience or job.tailoring_level >= .75:
        return
    sections = {
        'projects': resume.projects,
        'experience': [b for e in resume.experience for b in e.bullets],
    }
    terms = normalized_tokens(job.role) - {'engineer', 'specialist', 'associate', 'junior', 'senior',
                                           'support', 'technical', 'developer', 'manager', 'it'}
    scores = {}
    for section, rows in sections.items():
        ids = {i for row in rows for i in row.source_fact_ids}
        evidence = normalized_tokens(' '.join(
            row.text if section == 'experience' else row.name + ' ' + row.description for row in rows))
        # A specific title term backed by a named project can be more
        # diagnostic than multiple citations for generic support duties.
        score = 6 * len(terms & evidence)
        if section == 'projects':
            score += 6 * len(terms & normalized_tokens(' '.join(p.name for p in rows)))
        for item, weight in confirmed_terms(analysis):
            if ids.intersection(e.source_id for e in catalog.valid(item.source_fact_ids)):
                score += weight
        scores[section] = score
    if max(scores.values()) and scores['projects'] != scores['experience']:
        first, second = sorted(scores, key=scores.get, reverse=True)
        order = resume.section_order
        if first in order and second in order and order.index(first) > order.index(second):
            order.remove(first)
            order.insert(order.index(second), first)


def grounded_intro(catalog, job, analysis, *, evidence_first=False):
    """Concise fallback when the profile supplies identity, dated work and a separate activity."""
    from app.services.professional_summary import _ACTIVITY_VERBS, activity_clause
    from app.services.role_focus import role_focus_score
    entries = catalog.prompt_entries
    identity = next((e for e in entries if e.kind == 'summary' and len(e.text) <= 135
                     and re.search(r'\bwith (?:over |more than )?[\w-]+ years? (?:of |in )', e.text, re.I)
                     and not MARKETING.search(e.text)), None)
    if (not identity and not evidence_first) or not analysis or not analysis.requirements:
        return None
    terms = [(normalized_tokens(item.name), weight) for item, weight in confirmed_terms(analysis)]
    requested = normalized_tokens(job.relevance_text) - {
        'requirements', 'experience', 'knowledge', 'skills', 'preferred', 'basic', 'understanding',
        'support', 'technical', 'issues', 'systems', 'tools', 'application', 'applications', 'data',
        'multiple', 'and', 'or', 'in', 'platforms', 'environments', 'through', 'use'}
    preferred_only = set().union(*(normalized_tokens(req.name) for req in analysis.requirements
                                   if req.priority == 'preferred')) - set().union(*(
        normalized_tokens(req.name) for req in analysis.requirements if req.priority == 'mandatory'))
    requested -= preferred_only
    title = normalized_tokens(job.role)
    specific = title - {'engineer', 'support', 'technical', 'specialist', 'associate', 'developer', 'it'}
    generic = {'it', 'engineer', 'specialist', 'associate', 'developer', 'analyst', 'junior', 'senior',
               'experience', 'knowledge', 'understanding', 'proficiency', 'familiarity', 'tools',
               'platforms', 'systems', 'use', 'work', 'using', 'requirements', 'skills'}
    requirements = [(normalized_tokens(item.name) - generic, weight) for item, weight in confirmed_terms(analysis)]
    offer_terms = requested | (set().union(*(keys for keys, _ in requirements)) if requirements else set())
    def relevance(entry):
        words = normalized_tokens(entry.text)
        coverage = sum(weight for keys, weight in requirements if keys and keys <= words)
        role_fit = role_focus_score(entry.text, job.role)
        return min(5, coverage) + min(4, role_fit) + min(2, len(words & offer_terms)) + 2 * bool(words & specific)
    def rank(entry):
        words = normalized_tokens(entry.text)
        if evidence_first:
            return (relevance(entry), len(words & title), -(entry.owner_index or 0), -len(entry.text), entry.source_id)
        return (len(words & specific), len(words & requested), sum(weight for keys, weight in terms if keys & words),
                role_focus_score(entry.text, job.role), len(words & title), -(entry.owner_index or 0), -len(entry.text))
    actions = [e for e in entries if len(e.text) <= (240 if evidence_first else 170) and not MARKETING.search(e.text)
               and not re.search(r'\b(?:never|not|planned|one-off|once|no)\b|[.!?]\s+', e.text, re.I)]
    work = [e for e in actions if e.kind == 'experience' and ':fact:' in e.source_id
            and catalog.profile.experience[e.owner_index].ended
            and e.text.partition(' ')[0].lower() in {*_ACTIVITY_VERBS, 'worked', 'handled'}
            and re.match(r'^(?:\w+ed|built|troubleshot)\s', e.text, re.I)]
    def personal_action(entry):
        if catalog.profile.projects[entry.owner_index].context != 'personal':
            return None
        verb = r'(Deploy|Maintain|Use|Administer|Test|Monitor|Manage|Develop|Run|Build|Implement)'
        match = re.fullmatch(verb + r's(?: and ' + verb.lower() + r's)? (.+)', entry.text.rstrip('.'))
        if not match or re.search(r'\b(?:and|or) [a-z]+(?:s|ed)\b(?!-)', match[3]):
            return None
        return match[1].lower() + (f' and {match[2]}' if match[2] else '') + ' ' + match[3]

    def project_sentence(entry):
        context = catalog.profile.projects[entry.owner_index].context
        if action := personal_action(entry):
            return f'Outside work, I {action}.'
        scope = {'personal': 'My personal projects include', 'academic': 'My academic work includes',
                 'training': 'My training includes', 'professional': 'My work projects include'}.get(context, 'My project work includes')
        if clause := activity_clause(entry.text):
            return f'{scope} {clause}.'
        if evidence_first and context and re.match(r'^(?:\w+ed|Built) ', entry.text):
            if context == 'academic' and re.search(r'\b(?:academic|thesis|coursework)\b', entry.text, re.I):
                return f'I {entry.text[0].lower()}{entry.text[1:].rstrip(".")}.'
            origin = {'personal': 'In a personal project', 'academic': 'In an academic project',
                      'training': 'During training', 'professional': 'In a work project'}[context]
            return f'{origin}, I {entry.text[0].lower()}{entry.text[1:].rstrip(".")}.'
    activities = [e for e in actions if e.kind == 'project' and ':fact:' in e.source_id
                  and project_sentence(e) and (relevance(e) >= 2 if evidence_first else any(rank(e)[:2]))]
    if not work and (not evidence_first or not activities):
        return None
    intro = re.sub(r'^[\w /-]+ with ((?:over |more than )?[\w-]+ years? of experience in .+)',
                   r'I have \1', identity.text.rstrip('.')) if identity else ''
    def professional(entry):
        company = catalog.profile.experience[entry.owner_index].company
        text = polish_owned_fact(entry.text, company) if evidence_first else entry.text
        verb, _, rest = text.partition(' ')
        prefix = '' if company.casefold() in text.casefold() else f'At {company}, '
        return f'{prefix}I {verb.lower()} {rest.rstrip(".")}.'
    if evidence_first:
        # A broad tenure statement is relevant only when its original scope
        # overlaps the role itself, not just incidental words in the posting.
        tenure_scope = normalized_tokens(intro.partition(' experience in ')[2]) - generic
        use_tenure = bool(intro and tenure_scope & (title - generic))
        best = max([*work, *activities], key=rank)
        eligible = [e for e in sorted([*work, *activities], key=rank, reverse=True)
                    if relevance(e) >= max(2, relevance(best) - 3)
                    and (e.kind != 'project' or e == best or relevance(e) >= 3)]
        chosen = []
        if use_tenure:
            chosen.append((intro + '.', identity.source_id))
        for entry in eligible:
            if len(chosen) >= 3:
                break
            if chosen and any(catalog.get(i).kind == entry.kind and catalog.get(i).owner_index == entry.owner_index
                              for _, i in chosen if catalog.get(i).kind in {'project', 'experience'}):
                continue
            sentence = professional(entry) if entry.kind == 'experience' else project_sentence(entry)
            if len(sentence) + sum(len(text) + 1 for text, _ in chosen) <= 425:
                chosen.append((sentence, entry.source_id))
        customer_context = re.search(r'\b(?:support|helpdesk|customer|client)\b|wsparci', job.role, re.I) or re.search(
            r'\b(?:customer|client|partner)[ -]facing\b|\b(?:support|assist|serve) (?:our )?(?:customers|clients|partners)\b',
            job.relevance_text, re.I)
        if customer_context and len(chosen) >= 1:
            geography = next((e for e in work if re.search(r'\b(?:especially|particularly)\b', e.text, re.I)
                              and re.search(r'\b(?:customers?|clients?|partners?|EMEA|countries)\b', e.text, re.I)), None)
            if geography and geography.source_id not in {i for _, i in chosen}:
                sentence = professional(geography)
                if len(chosen) < 3 and sum(len(text) + 1 for text, _ in chosen) + len(sentence) <= 425:
                    prior = catalog.get(chosen[-1][1])
                    if prior.kind == 'experience' and prior.owner_index == geography.owner_index:
                        sentence = 'I ' + geography.text[0].lower() + geography.text[1:].rstrip('.') + '.'
                    chosen.append((sentence, geography.source_id))
                elif len(chosen) == 3 and all(catalog.get(i).kind != 'project' for _, i in chosen):
                    chosen[-1] = (sentence, geography.source_id)
        if chosen:
            rendered = []
            previous = None
            for sentence, source_id in chosen:
                entry = catalog.get(source_id)
                if entry.kind == 'experience' and previous == entry.owner_index:
                    prefix = f'At {catalog.profile.experience[entry.owner_index].company}, I '
                    if sentence.startswith(prefix):
                        sentence = 'I also ' + sentence[len(prefix):]
                rendered.append(sentence)
                previous = entry.owner_index if entry.kind == 'experience' else None
            return ' '.join(rendered), [i for _, i in chosen]
        return None
    duty = max(work, key=rank)
    base = f'{intro}. {professional(duty)}'
    ids = [identity.source_id, duty.source_id]
    if not activities:
        others = [e for e in work if e.owner_index != duty.owner_index and any(rank(e)[:3])]
        if not others:
            return (base, ids) if evidence_first else None
        detail = max(others, key=rank)
        return f'{base} {professional(detail)}', [*ids, detail.source_id]
    detail = max(activities, key=rank)
    context = catalog.profile.projects[detail.owner_index].context
    scope = {'personal': 'My personal projects include', 'academic': 'My academic work includes',
             'training': 'My training includes', 'professional': 'My work projects include'}.get(context, 'My project work includes')
    clause = activity_clause(detail.text)
    last = f'{scope} {clause}.'
    if action := personal_action(detail):
        last = f'Outside work, I {action}.'
    text = f'{base} {last}'
    if len(text) <= 450:
        return text, [*ids, detail.source_id]


def editorial_issues(resume, profile, *, include_summary_overlap=True):
    issues = []
    today = date.today()
    previous = None
    for item in resume.experience:
        role = next((e for e in profile.experience if (e.company, e.title, e.display_dates)
                     == (item.company, item.title, item.dates)), None)
        if role is None:
            issues.append(f'Check employment identity and dates against the profile: {item.company}.')
            continue
        def period(value):
            if re.fullmatch(r'\d{4}', value):
                return int(value), 0
            parsed = _month(value[:7] if re.fullmatch(r'\d{4}-\d\d-\d\d', value) else value,
                            end=False, as_of=today)
            return (parsed.year, parsed.month) if parsed else None
        start, end = period(role.start), period(role.end)
        if start and end and start > end and (start[0] != end[0] or end[1]):
            issues.append(f'Employment ends before it starts: {item.company}.')
        if previous and start and start > previous and (start[0] != previous[0] or previous[1]):
            issues.append(f'Check reverse chronological order: {item.company}.')
        previous = start
    texts = [resume.professional_summary, *(b.text for e in resume.experience for b in e.bullets),
             *(p.description for p in resume.projects)]
    for text in texts:
        if MARKETING.search(text):
            issues.append('Replace promotional wording with a documented action or result.')
        if (re.search(r'\b(?:I (?:has|is|was responsible for to)|I (?:uses|manages|works|supports|maintains) (?:the|a|an)|'
                      r'(the|and|to|with|for|a|in|of|I)\s+\1)\b|[,;:]\s*[.,;]', text, re.I)
                or text.count('(') != text.count(')')):
            issues.append('Check grammar, punctuation or repeated words: ' + text[:90])
    from app.services.content_quality import concepts, project_sentences
    for label, text in [('summary', resume.professional_summary), *(
            (p.name, p.description) for p in resume.projects)]:
        sentences = project_sentences(text)
        for left, right in zip(sentences, sentences[1:], strict=False):
            a, b = concepts(left), concepts(right)
            if len(a & b) >= 5 and len(a & b) / len(a | b) > .66:
                issues.append(f'Adjacent sentences in {label} may repeat the same point.')
        if chained_conjunctions(text):
            issues.append(f'Review chained conjunctions in {label}.')
    for item in resume.experience:
        company = item.company.strip()
        if company and any(re.search(r'\bat\s+' + re.escape(company) + r'(?=\W|$)', b.text, re.I) for b in item.bullets):
            issues.append(f'Employer repeated inside the experience section: {company}.')
        for bullet in item.bullets:
            if chained_conjunctions(bullet.text):
                issues.append(f'Review chained conjunctions in {company}: {bullet.text}')
            if (include_summary_overlap and set(bullet.source_fact_ids) & set(resume.summary_source_fact_ids)
                    and repeats_summary(resume.professional_summary, bullet.text)):
                issues.append(f'Summary repeats a cited experience detail in {company}: {bullet.text}')
    for word in ('administration', 'troubleshooting'):
        if len(re.findall(rf'\b{word}\b', ' '.join(texts + resume.core_skills), re.I)) >= 5:
            issues.append(f'The document repeats “{word}”; review overlapping phrases.')
    return list(dict.fromkeys(issues))


def chained_conjunctions(text):
    return bool(re.search(r'\band\s+[\w/+.-]{1,28}\s+and\b|\band\b[^.!?]+\band\b[^.!?]+\band\b', text, re.I))


def repeats_summary(summary, detail):
    from app.services.professional_summary import summary_contains_clause

    plain = ' '.join(detail.casefold().rstrip('.!?').split())
    return (summary_contains_clause(summary, detail) or bool(plain and re.search(
        r'\bi\s+(?:also\s+)?' + re.escape(plain) + r'(?=[.!?]|$)', ' '.join(summary.casefold().split()))))
