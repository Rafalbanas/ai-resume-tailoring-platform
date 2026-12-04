"""Build a prospective profile and its evidence without writing trusted data."""

import re
import unicodedata
from collections import defaultdict
from hashlib import sha256

from app.models.candidate import CandidateProfile, Certification, Education, Experience, Interest, Project
from app.models.skills import SkillEvidence, SkillsDocument, VerifiedSkill
from app.services.fact_catalog import FactCatalog

ALIASES = {'k8s': 'Kubernetes', 'js': 'JavaScript', 'postgres': 'PostgreSQL',
           'postgresql': 'PostgreSQL', 'nodejs': 'Node.js', 'node.js': 'Node.js'}
SKILL_CATEGORIES = {
    'kubernetes': 'Platforms', 'docker': 'Platforms', 'linux': 'Platforms', 'windows server': 'Platforms',
    'python': 'Programming', 'javascript': 'Programming', 'powershell': 'Programming',
    'postgresql': 'Databases', 'sql': 'Databases', 'active directory': 'Identity',
}
GROUPS = {
    'experience': ('experience', Experience, 'company', 'title'),
    'education': ('education', Education, 'institution', 'qualification'),
    'project': ('projects', Project, 'name', None),
    'certification': ('certifications', Certification, 'name', None),
}


def key(text):
    return ' '.join(unicodedata.normalize('NFKC', text).casefold().split())


def same(a, b):
    return key(a) == key(b)


def append_unique(values, value):
    if not any(same(v, value) for v in values):
        values.append(value)


def merge(profile, bank, draft, accepted, levels, *, replacements=frozenset(), keep=frozenset()):
    prior = FactCatalog(profile)
    profile, bank = profile.model_copy(deep=True), bank.model_copy(deep=True)
    conflicts, skipped, groups, skills, evidence_candidates = [], [], defaultdict(list), [], []

    def assign(target, field, value, item):
        existing = getattr(target, field)
        if not existing or item.id in replacements:
            setattr(target, field, value)
        elif not same(existing, value) and item.id not in keep:
            conflicts.append({'id': item.id, 'field': field, 'current': existing, 'imported': value})

    for item in draft.items:
        if item.id not in accepted:
            continue
        if item.section == 'personal':
            field = item.field
            if field == 'email' and profile.personal.email and not same(profile.personal.email, item.value):
                if not profile.personal.secondary_email:
                    field = 'secondary_email'
            assign(profile.personal, field, item.value, item)
        elif item.section == 'summary':
            append_unique(profile.summary_facts, item.value)
        elif item.section in GROUPS:
            groups[item.section, item.group].append(item)
        elif item.section in {'skill', 'language'}:
            skills.append(item)
        elif item.section == 'interest' and not any(same(x.name, item.value) for x in profile.interests):
            profile.interests.append(Interest(id='interest-import-' + item.id, name=item.value))

    for (section, _), items in groups.items():
        collection, cls, primary, secondary = GROUPS[section]
        fields = {}
        for item in items:
            if item.field != 'fact':
                if item.field in fields and not same(fields[item.field].value, item.value):
                    raise ValueError('Conflicting selected values in one imported entry. Select only one.')
                fields[item.field] = item
        if primary not in fields:
            skipped.append('Entry skipped because its heading was not selected.')
            continue
        entry = getattr(profile, collection)
        owners = [x for x in entry if same(getattr(x, primary), fields[primary].value)]
        if secondary and secondary in fields:
            matching = [x for x in owners if same(getattr(x, secondary), fields[secondary].value)]
            if matching:
                owners = matching
        if section == 'experience' and 'start' in fields:
            matching = [x for x in owners if same(x.start, fields['start'].value)]
            if matching:
                owners = matching
        if len(owners) > 1:
            skipped.append('Ambiguous existing entry; add or edit it manually.')
            continue
        mapping = {'text': 'description', 'website': 'url'}
        if owners:
            target = owners[0]
            count = len(conflicts)
            for field, item in fields.items():
                assign(target, mapping.get(field, field), item.value, item)
            if len(conflicts) != count:
                continue
        else:
            data = {mapping.get(field, field): item.value for field, item in fields.items()}
            if section == 'experience':
                data.setdefault('title', '')
            target = cls.model_validate(data)
            entry.append(target)
        for item in items:
            if item.field == 'fact':
                append_unique(target.facts, item.value)
                if not item.user_edited:
                    evidence_candidates.append((section, entry.index(target), item.value))
        if section == 'project' and 'text' in fields and not fields['text'].user_edited:
            evidence_candidates.append((section, entry.index(target), fields['text'].value))

    # Date/title corrections can change content-addressed IDs. Preserve only
    # links whose source kind, existing owner position and exact text survive.
    current = FactCatalog(profile)
    preserved = {(f.kind, f.owner_index, f.text): f.source_id for f in current.entries.values()}
    for skill in bank.skills:
        for link in skill.evidence:
            if link.source_type != 'manual_verified' and not current.get(link.source_id):
                old = prior.get(link.source_id)
                replacement = preserved.get((old.kind, old.owner_index, old.text)) if old else None
                if not replacement:
                    raise ValueError('This change invalidates existing evidence. Keep the current value.')
                link.source_id = replacement

    # Levels are user decisions only. A CV keyword has no inferred proficiency.
    for item in skills:
        raw = item.value
        name = ALIASES.get(key(raw), raw) if item.section == 'skill' else raw
        category = 'languages' if item.section == 'language' else SKILL_CATEGORIES.get(key(name), 'Imported')
        if len(name) > 120:
            skipped.append('An imported skill name exceeded the Skills Bank limit.')
            continue
        level = levels.get(item.id)
        existing = next((s for s in bank.skills if any(
            same(ALIASES.get(key(v), v), name) for v in [s.name, *s.aliases])), None)
        if not existing and not level:
            skipped.append(f'No level confirmed: {name}')
            continue
        if not existing:
            append_unique(profile.skills.setdefault(category, []), name)
        catalog = FactCatalog(profile)
        evidence = []
        aliases = {raw, name, *(existing.aliases if existing else [])}
        for fact in (() if item.user_edited else catalog.entries.values()):
            if (fact.kind, fact.owner_index, fact.text) not in evidence_candidates:
                continue
            if not any(re.search(rf'(?<!\w){re.escape(alias)}(?!\w)', fact.text, re.I) for alias in aliases):
                continue
            source_type = {'experience': 'employment', 'project': 'project', 'education': 'education'}[fact.kind]
            record = SkillEvidence(source_type=source_type, source_id=fact.source_id, description=fact.text[:500])
            if record not in evidence:
                evidence.append(record)
        if existing:
            existing.evidence.extend(e for e in evidence if e not in existing.evidence and len(existing.evidence) < 30)
            continue
        if not evidence:
            fact = next(f for f in catalog.entries.values() if f.kind == 'skill' and f.text == name)
            evidence = [SkillEvidence(source_type='master_profile', source_id=fact.source_id, description=raw)]
        bank.skills.append(VerifiedSkill(
            id='skill_import_' + sha256(key(name).encode()).hexdigest()[:16], name=name, category=category,
            level=level, verified=level != 'learning', allowed_in_cv=level != 'learning',
            aliases=[raw] if not same(raw, name) else [], evidence=evidence[:30],
        ))
    return (CandidateProfile.model_validate(profile.model_dump()), SkillsDocument.model_validate(bank.model_dump()),
            conflicts, skipped)
