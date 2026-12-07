import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from app.models.candidate import CandidateProfile
from app.models.skills import SkillEvidence, SkillsDocument, VerifiedSkill
from app.services.fact_catalog import FactCatalog, normalized_tokens
from app.services.languages import is_language_skill
from app.services.skill_relevance import calculate_skill_relevance

GENERATED_CV_SKILL_TARGET = 10


class SkillsConfigurationError(RuntimeError):
    pass


@dataclass(frozen=True)
class SkillsStatus:
    source: str
    bank_kind: str
    valid: bool
    total: int
    verified: int
    learning: int

    def public(self) -> dict[str, str | bool | int]:
        return self.__dict__.copy()


def _normal(value: str) -> str:
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode().casefold()
    return " ".join(re.findall(r"[a-z0-9+#]+", value))


class SkillsBank:
    """Private, deterministic trust boundary for CV skills and their evidence."""

    def __init__(self, path: Path, profile: CandidateProfile, profile_mode: str = "production", *, document=None):
        self.path = path
        self.profile = profile
        self.catalog = FactCatalog(profile)
        self.profile_mode = profile_mode
        self.document = self._load() if document is None else document
        self._disk_version = path.read_bytes() if path.is_file() else None
        self._validate_evidence()
        self.status = SkillsStatus(
            source=str(path),
            bank_kind="example" if path.name.endswith(".example.json") else "production",
            valid=True,
            total=len(self.document.skills),
            verified=sum(skill.verified for skill in self.document.skills),
            learning=sum(skill.level == "learning" for skill in self.document.skills),
        )
        if profile_mode == "production" and self.status.bank_kind != "production":
            raise SkillsConfigurationError("Production cannot use an example skills bank")

    def learning_for_job(self, job_text: str):
        """User-attested learning, separately from verified practical competence."""
        from app.models.resume import ResumeLearningSkill

        result = []
        for skill in sorted(self.skills, key=lambda s: (-s.priority, s.name.casefold())):
            declarations = [e for e in skill.evidence
                            if e.source_type == "manual_verified" and e.description.strip()]
            if not (skill.enabled and skill.level == "learning" and declarations
                    and self.mentioned(skill, job_text)):
                continue
            course = any(e.source_id.startswith("manual:learning-course:") for e in declarations)
            result.append(ResumeLearningSkill(skill_id=skill.id, name=skill.name,
                status="Course in progress" if course else "Learning in progress"))
        return result[:8]

    def _load(self) -> SkillsDocument:
        if not self.path.exists():
            raise SkillsConfigurationError(
                f"Skills bank is missing at {self.path}. Create the private production skills.json first."
            )
        try:
            return SkillsDocument.model_validate_json(self.path.read_text(encoding="utf-8"))
        except (OSError, ValidationError, ValueError) as exc:
            raise SkillsConfigurationError(f"Skills bank at {self.path} is invalid") from exc

    def _validate_evidence(self) -> None:
        expected = {"employment": "experience", "project": "project", "education": "education"}
        for skill in self.document.skills:
            for evidence in skill.evidence:
                if evidence.source_type == "manual_verified":
                    continue
                entry = self.catalog.get(evidence.source_id)
                if not entry:
                    raise SkillsConfigurationError(f"Unknown evidence source for {skill.id}: {evidence.source_id}")
                required_kind = expected.get(evidence.source_type)
                if required_kind and entry.kind != required_kind:
                    raise SkillsConfigurationError(f"Wrong evidence type for {skill.id}: {evidence.source_id}")

    @property
    def skills(self) -> list[VerifiedSkill]:
        return self.document.skills

    def get(self, skill_id: str) -> VerifiedSkill | None:
        return next((skill for skill in self.skills if skill.id == skill_id), None)

    def eligible(self, skill: VerifiedSkill) -> bool:
        return (skill.enabled and skill.verified and skill.allowed_in_cv
                and skill.level != "learning" and bool(skill.evidence)
                and (self.confirmed_profile_skill(skill) or any(self.evidence_supports(skill, e) for e in skill.evidence)))

    def confirmed_profile_skill(self, skill: VerifiedSkill) -> bool:
        names = [normalized_tokens(value.replace(" (basic)", "")) for values in self.profile.skills.values() for value in values]
        return any(normalized_tokens(alias) in names for alias in self.aliases_for(skill))

    def evidence_supports(self, skill: VerifiedSkill, evidence: SkillEvidence) -> bool:
        if evidence.source_type == "manual_verified":
            return bool(evidence.description.strip())
        entry = self.catalog.get(evidence.source_id)
        if not entry:
            return False
        # A valid source ID is not proof of the named skill. In particular, a
        # PowerShell automation bullet cannot verify SQL troubleshooting.
        generic = {"hands", "basic", "administration", "support", "operational", "queries", "troubleshooting", "service", "logs", "technical", "workflow", "automation"}
        source_tokens = normalized_tokens(entry.text)
        names = [skill.name, *skill.aliases]
        return any((tokens := normalized_tokens(name) - generic) and tokens <= source_tokens for name in names)


    def aliases_for(self, skill: VerifiedSkill) -> list[str]:
        return list(dict.fromkeys([skill.name, *skill.aliases]))

    def find(self, value: str) -> VerifiedSkill | None:
        raw_key = _normal(value)
        for skill in self.skills:
            if raw_key == _normal(skill.name):
                return skill
        for skill in self.skills:
            if raw_key in {_normal(item) for item in skill.aliases}:
                return skill
            if skill.cv_wording and raw_key == _normal(skill.cv_wording):
                return skill

        stripped = value
        for prefix in ("Hands-on ", "Basic ", "Advanced ", "hands-on ", "basic ", "advanced "):
            if stripped.startswith(prefix):
                stripped = stripped[len(prefix):]
                break
        stripped_key = _normal(stripped)
        if stripped_key != raw_key:
            for skill in self.skills:
                if stripped_key == _normal(skill.name):
                    return skill
            for skill in self.skills:
                if stripped_key in {_normal(item) for item in skill.aliases}:
                    return skill
                if skill.cv_wording and stripped_key == _normal(skill.cv_wording):
                    return skill
        return None

    def mentioned(self, skill: VerifiedSkill, text: str) -> bool:
        haystack = f" {_normal(text)} "
        return any(f" {_normal(alias)} " in haystack for alias in self.aliases_for(skill) if _normal(alias))

    def evidence_labels(self, skill: VerifiedSkill) -> list[str]:
        labels = []
        for evidence in skill.evidence:
            if not self.evidence_supports(skill, evidence):
                continue
            entry = self.catalog.get(evidence.source_id)
            from app.services.cv_content_policy import internal_annotation
            label = (entry.owner_name or entry.text) if entry else evidence.description
            if internal_annotation(label):
                label = skill.name
            if label and label not in labels:
                labels.append(label)
        if not labels and self.confirmed_profile_skill(skill):
            for alias in self.aliases_for(skill):
                for source_id in self.catalog.direct_sources(alias):
                    entry = self.catalog.get(source_id)
                    label = entry.owner_name or entry.text
                    if label not in labels:
                        labels.append(label)
        return labels

    def wording(self, skill: VerifiedSkill) -> str:
        if skill.cv_wording:
            dangerous = re.search(r"\b(?:expert|advanced|senior|fluent|native)\b|\d+", skill.cv_wording, re.I)
            if not dangerous or skill.cv_wording.casefold() == skill.name.casefold():
                return re.sub(r"^hands[- ]on\s+", "", skill.cv_wording, flags=re.I)
        if skill.level == "basic":
            return f"Basic {skill.name}"
        if skill.level == "hands_on":
            return skill.name
        if skill.level == "advanced":
            return f"Advanced {skill.name}"
        return skill.name

    def select_for_job(
        self, requested_ids: list[str], job_text: str, *, minimum: int = 0, maximum: int = 16,
        requested_only: bool = False, tailoring_level: float = 0, source_units=None
    ) -> list[VerifiedSkill]:
        if maximum <= 0:
            return []
        minimum = min(max(0, minimum), maximum)
        requested = {value for value in requested_ids}
        eligible = [skill for skill in self.skills if self.eligible(skill) and not is_language_skill(skill.name, self.profile)]
        # None retains the legacy standalone API; an explicit offer selection
        # (even empty) must never be padded with unrelated verified skills.
        structured = not requested_only and source_units is not None
        source_scores = {s.id: calculate_skill_relevance(self.aliases_for(s), source_units or []) for s in eligible} if structured else {}
        from app.services.infrastructure_editorial import FAMILIES, groups
        from app.services.job_sections import relevance_text
        from app.services.role_focus import target_focus
        title, _, description = job_text.partition('\n')
        focus = target_focus(title, description)
        transfer = {}
        if structured and tailoring_level <= .5 and focus.family in FAMILIES and re.search(r'\bdevops\b', title, re.I):
            for skill in eligible:
                # This is presentation relevance, never a substitution for the
                # tool named in a requirement. Keep domain-specific ML out.
                if 'ml' in skill.category.casefold() or 'machine learning' in skill.name.casefold():
                    continue
                topics = groups(skill.name)
                if topics:
                    transfer[skill.id] = topics
                else:
                    # A generic alias such as Python or API can be used to
                    # retrieve related evidence but should not elevate a
                    # specific library above the systems skills.
                    source_scores[skill.id] = calculate_skill_relevance(
                        [skill.name, self.wording(skill)], source_units or [],
                    )
        if structured:
            eligible = [s for s in eligible if source_scores[s.id] > 0 or s.id in transfer]
        if focus.evidence_led and not requested_only:
            job_text = relevance_text(job_text)
        normalized_job = _normal(job_text)
        category_terms = {
            "Windows / Microsoft": ("windows", "microsoft", "active directory", "desktop", "workstation"),
            "Automation / Scripting": ("automation", "scripting", "platform", "devops", "python", "powershell"),
            "Linux": ("linux", "unix", "platform", "devops", "server", "vps"),
            "Networking": ("network", "tcp", "dns", "dhcp", "vpn", "support", "platform"),
            "Virtualisation": ("virtual", "vmware", "hyper v", "proxmox", "platform", "infrastructure"),
            "Data / Databases": ("data", "database", "sql", "etl", "analytics"),
            "Support / Operations": ("support", "operations", "incident", "troubleshoot", "service desk"),
            "Tools": ("tools", "jira", "salesforce", "docker", "devops", "platform"),
            "AI / ML": ("ai", "machine learning", "llm", "model", "ollama", "data", "python"),
        }

        generic_names = {
            "troubleshooting",
            "technical troubleshooting",
            "network troubleshooting",
            "windows troubleshooting",
            "technical documentation",
            "documentation",
            "runbooks",
            "operational runbooks",
            "incident handling",
            "tier 2 support",
            "tier 1 support",
            "user support",
            "customer support",
        }

        def technical_specificity(skill: VerifiedSkill) -> int:
            name_norm = skill.name.casefold()
            if name_norm in generic_names or skill.category == "Support / Operations":
                return 10
            spec_map = {
                "Linux": 55,
                "Automation / Scripting": 55,
                "Data / Databases": 50,
                "Windows / Microsoft": 45,
                "Virtualisation": 45,
                "Networking": 40,
                "Tools": 40,
                "AI / ML": 35,
            }
            return spec_map.get(skill.category, 25)

        def evidence_strength(skill: VerifiedSkill) -> int:
            score_val = 0
            for ev in skill.evidence:
                if ev.source_type == "employment":
                    score_val += 12
                elif ev.source_type == "project":
                    score_val += 10
                else:
                    score_val += 6
            level_score = {"advanced": 15, "hands_on": 10, "intermediate": 8, "basic": 4}.get(skill.level, 5)
            return score_val + level_score

        def score(skill: VerifiedSkill) -> tuple[int, int, str]:
            direct = self.mentioned(skill, job_text)
            category_score = 35 if any(f" {term} " in f" {normalized_job} " for term in category_terms.get(skill.category, ())) else 0
            relevance = (100 if direct else 0) + category_score
            spec = technical_specificity(skill)
            ev = evidence_strength(skill)
            prio = skill.priority * 3
            total = relevance + spec + ev + prio
            return (
                total,
                skill.priority,
                skill.name,
            )

        # CRM relevance includes independently confirmed CRM products in the bank.
        def role_relevance(skill):
            aliases = " ".join(self.aliases_for(skill)).casefold()
            direct = self.mentioned(skill, job_text)
            semantic = (
                (re.search(r"\bsql\b", normalized_job) and _normal(skill.name) in {"sql", "ms sql", "sql server", "microsoft sql server", "t sql", "transact sql", "sql troubleshooting operational queries"})
                or (re.search(r"\b(?:api|apis|rest)\b", normalized_job) and _normal(skill.name) in {"httpx", "json", "rest api integration", "rest api"})
                or (re.search(r"\b(?:code|programming|automation|scripting)\b", normalized_job) and skill.name.casefold() in {"python", "powershell", "bash"})
                or ("troubleshoot" in normalized_job and re.search(r"\b(?:log analysis|network troubleshooting|application troubleshooting)\b", aliases))
                or
                ("crm" in normalized_job and any(x in aliases for x in ("salesforce", "crm")))
                or ("support" in normalized_job and (skill.name.casefold() in {"troubleshooting", "technical troubleshooting", "technical documentation", "operational runbooks", "incident handling", "application support", "tier 2 support", "l1/l2 support"} or (skill.category == "Support / Operations" and "support" in aliases)))
                or ("problem solving" in normalized_job and skill.name.casefold() in {"troubleshooting", "technical troubleshooting"})
                or ("documentation" in normalized_job and any(x in aliases for x in ("documentation", "runbook")))
            )
            operational = "support" in normalized_job and _normal(skill.name) in {"incident handling", "application support", "application log analysis", "network troubleshooting"}
            return 2 if direct or operational or ("crm" in normalized_job and "salesforce" in aliases) or (semantic and _normal(skill.name) in {"ms sql", "sql server", "microsoft sql server", "t sql", "httpx", "json"}) else 1 if semantic else 0

        requested_order = {skill_id: index for index, skill_id in enumerate(dict.fromkeys(requested_ids))}
        focused_role = focus.evidence_led or focus.family in {'ai', 'software', 'automation', 'data_engineering',
                                                               'data_science', 'devops', 'system_administration'}

        def focus_relevance(skill):
            aliases = ' '.join(self.aliases_for(skill))
            return focus.score(aliases) if focused_role and not requested_only else 0

        ranked = sorted(eligible, key=lambda skill: (source_scores.get(skill.id, 0),
            role_relevance(skill) if focus.evidence_led else 0,
            focus_relevance(skill),
            role_relevance(skill), score(skill)[0], skill.id in requested_order), reverse=True)
        if tailoring_level and not requested_only:
            target_order = {s.id: i for i, s in enumerate(ranked)}
            source_order = {s.id: i for i, s in enumerate(eligible)}
            weight = tailoring_level ** 2
            # Keep explicitly relevant skills visible at the midpoint even
            # when the profile has a long skills bank in an unrelated order.
            ranked.sort(key=lambda s: (-source_scores.get(s.id, 0), tailoring_level <= .5 and role_relevance(s) == 0,
                                      (1 - weight) * target_order[s.id] + weight * source_order[s.id]))
        if transfer:
            explicit = [s for s in ranked if source_scores[s.id] > 0]
            covered = set().union(*(transfer.get(s.id, set()) for s in explicit))
            inferred = [s for s in ranked if source_scores[s.id] == 0]
            inferred.sort(key=lambda s: any(e.source_type == 'employment' and self.evidence_supports(s, e)
                                            for e in s.evidence), reverse=True)
            complementary, extra = [], []
            for skill in inferred:
                topics = transfer[skill.id]
                if topics - covered:
                    complementary.append(skill)
                    covered.update(topics)
                else:
                    extra.append(skill)
            counts = Counter(topic for s in [*explicit, *complementary] for topic in transfer.get(s.id, ()))
            balanced = []
            while extra:
                # Expand topic coverage evenly. A long list of verified
                # networking tools must not displace every delivery skill.
                index = min(range(len(extra)), key=lambda i: min(counts[t] for t in transfer[extra[i].id]))
                skill = extra.pop(index)
                balanced.append(skill)
                counts.update(transfer[skill.id])
            ranked = [*explicit, *complementary, *balanced]
        chosen: list[VerifiedSkill] = []
        ai_dev_count = 0
        chosen_labels: set[str] = set()
        families = set()
        for skill in ranked:
            if requested_only and skill.id not in requested:
                continue
            family = skill.name.casefold().replace("windows administration", "windows")
            if family in {"technical documentation", "operational runbooks", "runbooks"}:
                family = "technical documentation"
            if family in {"tier 2 support", "l1/l2 support"}:
                family = "support levels"
            if family == "sql troubleshooting / operational queries" and any(re.search(r"\bsql\b", s.name, re.I) for s in chosen):
                continue
            label = _normal(self.wording(skill))
            if family in families or label in chosen_labels:
                continue
            relevant = (structured or role_relevance(skill) > 0 or (requested_only and skill.id in requested)
                        or focus_relevance(skill) > 0)
            # Do not pad practical strengths with unrelated introductory tools.
            # Relevant Basic skills and explicit manual choices remain intact.
            if (not requested_only and tailoring_level < 1 and not relevant and skill.level == 'basic'
                    and any(s.level in {'hands_on', 'intermediate', 'advanced'}
                            and (role_relevance(s) > 0 or focus_relevance(s) > 0) for s in chosen)):
                continue
            # Relevant skills rank first. Fill a sparse generated CV from the
            # remaining verified bank without weakening eligibility or deduplication.
            if not relevant and len(chosen) >= minimum and tailoring_level < 1:
                continue
            if skill.subcategory == "AI-Assisted Development":
                if ai_dev_count >= 1:
                    continue
                ai_dev_count += 1
            chosen.append(skill)
            families.add(family)
            chosen_labels.add(label)
            if len(chosen) >= maximum:
                break
        return chosen

    def for_prompt(self) -> list[dict]:
        return [
            {
                "id": skill.id,
                "name": skill.name,
                "category": skill.category,
                "subcategory": skill.subcategory,
                "level": skill.level,
                "verified": skill.verified,
                "allowed_in_cv": skill.allowed_in_cv,
                "enabled": skill.enabled,
                "aliases": skill.aliases,
                "evidence_count": len(skill.evidence),
            }
            for skill in self.skills
        ]

    def save(self) -> None:
        from app.services.profile_pair import atomic_write, locked_pair

        self.path.parent.mkdir(parents=True, exist_ok=True)
        with locked_pair(self.path.parent):
            previous = self.path.read_bytes() if self.path.is_file() else None
            if previous != self._disk_version:
                self.__init__(self.path, self.profile, self.profile_mode)
                raise ValueError('Skills Bank changed during editing. Reload before saving.')
            atomic_write(self.path, (self.document.model_dump_json(indent=2) + '\n').encode())
            self.__init__(self.path, self.profile, self.profile_mode)

    def add(self, skill: VerifiedSkill) -> None:
        self.document = SkillsDocument(skills=[*self.skills, skill])
        self._validate_evidence()
        self.save()

    def update(self, skill_id: str, replacement: VerifiedSkill) -> None:
        if not self.get(skill_id):
            raise KeyError(skill_id)
        self.document = SkillsDocument(skills=[replacement if skill.id == skill_id else skill for skill in self.skills])
        self._validate_evidence()
        self.save()

    def delete(self, skill_id: str) -> None:
        if not self.get(skill_id):
            raise KeyError(skill_id)
        self.document = SkillsDocument(skills=[skill for skill in self.skills if skill.id != skill_id])
        self.save()

    def toggle(self, skill_id: str) -> None:
        skill = self.get(skill_id)
        if not skill:
            raise KeyError(skill_id)
        self.update(skill_id, skill.model_copy(update={"enabled": not skill.enabled}))

    def add_evidence(self, skill_id: str, evidence: SkillEvidence) -> None:
        skill = self.get(skill_id)
        if not skill:
            raise KeyError(skill_id)
        self.update(skill_id, skill.model_copy(update={"evidence": [*skill.evidence, evidence]}))

    def remove_evidence(self, skill_id: str, index: int) -> None:
        skill = self.get(skill_id)
        if not skill or index < 0 or index >= len(skill.evidence):
            raise KeyError(skill_id)
        evidence = [item for position, item in enumerate(skill.evidence) if position != index]
        verified = skill.verified and bool(evidence)
        self.update(skill_id, skill.model_copy(update={"evidence": evidence, "verified": verified}))
