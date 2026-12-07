"""Transferable editorial relevance, separate from requirement matching."""

import re

FAMILIES = {'devops', 'infrastructure', 'system_administration'}
GROUPS = {name: re.compile(pattern, re.I) for name, pattern in {
    'systems': r'\b(?:Linux|Ubuntu|Windows Server|Active Directory|SSH|systemd)\b',
    'containers': r'\b(?:Docker|Kubernetes|K8s|containers?)\b',
    'delivery': r'\b(?:GitHub Actions|CI/CD|GHCR|Git|container registry)\b',
    'web': r'\b(?:Nginx|reverse proxy|REST API|HTTPX?|JSON(?!-)|FastAPI)\b',
    'automation': r'\b(?:Python(?!-)|PowerShell|Bash)\b',
    'virtualization': r'\b(?:VMware|ESXi|Hyper-V|virtuali[sz]\w*|virtual machines?)\b',
    'networking': r'\b(?:TCP/IP|DNS|DHCP|VPN|MikroTik|FortiGate|network troubleshooting)\b',
    'monitoring': r'\b(?:Zabbix|Prometheus|Grafana|monitoring|health checks|service logs)\b',
}.items()}

_PROJECT_ACTION = re.compile(r'\b(?:deploy\w*|maintain\w*|configur\w*|self.host\w*|publish\w*|'
                             r'rollback|automat\w*|run\w*)\b', re.I)
_EMPLOYMENT_ACTION = re.compile(r'\b(?:administ\w*|deploy\w*|configur\w*|automat\w*|maintain\w*|'
                                r'monitor\w*|troublesh\w*|diagnos\w*|support\w*)\b', re.I)


def groups(text):
    return {name for name, pattern in GROUPS.items() if pattern.search(text)}


def employment_relevance(text):
    return min(3, len(groups(text))) if _EMPLOYMENT_ACTION.search(text) else 0


def project_relevance(text):
    topics = groups(text)
    operational = topics & {'systems', 'containers', 'delivery', 'virtualization', 'monitoring', 'networking'}
    return min(4, len(operational)) if _PROJECT_ACTION.search(text) else 0


def target_headline(focus, role, employment):
    if focus.family not in FAMILIES:
        return ''
    topics = set().union(*(groups(entry.text) for entry in employment if employment_relevance(entry.text)))
    if len(topics) < 2 or not (topics & {'systems', 'virtualization', 'networking'}):
        return ''
    if focus.family == 'devops':
        junior = re.search(r'\b(?:junior|młodsz\w*|mlodsz\w*)\b', role, re.I)
        direction = ('Platform Engineering' if re.search(r'\bplatform engineer', role, re.I) else
                     'Site Reliability Engineering' if re.search(r'\b(?:SRE|site reliability)\b', role, re.I) else
                     'DevOps')
        return f"IT Infrastructure & Systems | Target: {'Junior ' if junior else ''}{direction}"
    direction = 'Systems Administration' if focus.family == 'system_administration' else 'Infrastructure Engineering'
    return 'IT Infrastructure & Systems | Target: ' + direction


def infrastructure_summary(catalog, focus, priorities):
    from datetime import date

    from app.services.employment_dates import covered_employment_years
    from app.services.professional_summary import activity_clause
    from app.services.wording_utils import apply_past_tense_if_finished

    entries = catalog.prompt_entries
    professional = [e for e in entries if e.kind == 'experience' and employment_relevance(e.text)]
    if not professional:
        return '', []
    today = date.today()
    tenure_sources = {}
    for entry in entries:
        if entry.kind == 'experience' and entry.owner_index is not None and employment_relevance(entry.text):
            tenure_sources.setdefault(entry.owner_index, entry.source_id)
    years = covered_employment_years([catalog.profile.experience[i] for i in tenure_sources], as_of=today)
    sentences = [f'IT professional with {years}+ years in documented IT roles.'] if years else []
    source_ids, seen = [], set()

    def add(text, entry, maximum=490):
        phrase = text.strip().rstrip('.!?') + '.'
        if sum(map(len, sentences)) + len(phrase) <= maximum:
            sentences.append(phrase)
            source_ids.append(entry.source_id)
            return True
        return False

    for entry in sorted(professional, key=lambda e: (employment_relevance(e.text), focus.score(e.text),
                                                     priorities.get(e.source_id, 0)), reverse=True):
        if entry.owner_index in seen or len(seen) == 2:
            continue
        employer = catalog.profile.experience[entry.owner_index]
        if add(apply_past_tense_if_finished(entry.text, employer.end, today), entry, 325):
            seen.add(entry.owner_index)
    if not source_ids:
        return '', []
    project = sorted((e for e in entries if e.kind == 'project' and len(e.text) <= 235
                      and project_relevance(e.text)), key=lambda e: (
        project_relevance(e.text), focus.score(e.text), priorities.get(e.source_id, 0)), reverse=True)
    for entry in project:
        activity = activity_clause(entry.text)
        if add('Project work includes ' + activity if activity else 'Project work: ' + entry.text, entry, 560):
            break
    education = [e for e in entries if e.kind == 'education' and e.source_id.count(':') == 1
                 and e.owner_index is not None and re.search(
                     r'\b(?:computer science|information technology|engineering|informatics|informatyk\w*)\b', e.text, re.I)]
    if education:
        entry = max(education, key=lambda e: (focus.score(e.text), priorities.get(e.source_id, 0), -e.owner_index))
        record = catalog.profile.education[entry.owner_index]
        if degree := record.qualification or record.degree:
            add(degree, entry)
    return ' '.join(sentences), list(dict.fromkeys([*source_ids, *(tenure_sources.values() if years else ())]))


def grouped_skill_rows(values):
    """Only combine whole canonical labels. Never strip proficiency qualifiers."""
    rows = {}
    for index, value in enumerate(values):
        topics = groups(value)
        topic = next(iter(topics)) if len(topics) == 1 else None
        key = topic if topic and len(rows.get(topic, ())) < 3 else index
        rows.setdefault(key, []).append(value)
    return [' / '.join(items) for items in rows.values()]
