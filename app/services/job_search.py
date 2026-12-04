"""Account-local aggregation, screening and bounded workflow state."""

import asyncio
import hashlib
import re
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import uuid4

from app.models.job_search import JobOffer, JobSearchQuery, ProviderID
from app.services.job_mcp import BEZ_PRIVATE, ELDORADO, MCPClient, MCPError
from app.services.job_providers import JobProvider, MCPJobProvider, web_url

PROVIDER_NAMES = {'bezrobocie': 'bezrobocie.co', 'eldorado': 'CzyJestEldorado'}


def canonical_url(url):
    p = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
             if not k.lower().startswith('utm_')]
    return urlunsplit((p.scheme, p.netloc.lower().removeprefix('www.'), p.path.rstrip('/'), urlencode(sorted(query)), ''))


def identities(offer):
    return {offer.key, *(canonical_url(s.url) for s in offer.sources)}


def _fingerprint(offer):
    # Secondary signal only for explicitly cross-provider duplicates, with
    # identical dated posting/location/work mode. Do not merge undated listings.
    if not (offer.published_at and offer.company and offer.locations and offer.work_modes):
        return None
    norm = lambda s: ' '.join(s.casefold().split())  # noqa: E731
    return (norm(offer.title), norm(offer.company), tuple(sorted(map(norm, offer.locations))),
            tuple(sorted(offer.work_modes)), offer.published_at.date())


def deduplicate(offers):
    groups = []
    for offer in offers:
        keys, fingerprint = identities(offer), _fingerprint(offer)
        matches = [group for group in groups if keys & group[1] or (
            fingerprint and fingerprint == group[2] and offer.provider not in group[3])]
        if not matches:
            groups.append((offer, keys, fingerprint, {offer.provider}))
            continue
        primary = max([offer, *(g[0] for g in matches)], key=lambda x: (
            bool(x.description), x.status == 'active', x.provider == 'bezrobocie'))
        sources = {(s.provider, s.url): s for x in [*matches, (offer,)] for s in x[0].sources}
        for group in matches:
            groups.remove(group)
        groups.append((primary.model_copy(update={'sources': list(sources.values())}), keys.union(
            *(g[1] for g in matches)), fingerprint, {offer.provider}.union(*(g[3] for g in matches))))
    return [g[0] for g in groups]


def offer_id(offer):
    return hashlib.sha256(offer.key.encode()).hexdigest()[:32]


def filter_offer(offer, query, now):
    """Keep unknowns visible, but exclude known mismatches."""
    unknown = []
    checks = [
        ('location', query.city, offer.locations, query.city.casefold() in {c.casefold() for c in offer.locations}),
        ('work mode', query.work_mode, offer.work_modes, query.work_mode in offer.work_modes),
        ('seniority', query.seniority, offer.seniority, query.seniority == offer.seniority),
        ('contract', query.contract, offer.employment_types, query.contract in offer.employment_types),
        ('technologies', query.technologies, offer.technologies,
         {t.casefold() for t in query.technologies} <= {t.casefold() for t in offer.technologies}),
        ('publication date', query.posted_days, offer.published_at, bool(query.posted_days and offer.published_at
          and offer.published_at >= now - timedelta(days=query.posted_days))),
    ]
    bands = [s for s in offer.monthly_pln if not query.contract or s.contract == query.contract]
    salary_known = [s.maximum if s.maximum is not None else s.minimum for s in bands
                    if s.maximum is not None or (s.minimum is not None and s.minimum >= (query.salary_min or 0))]
    checks.append(('monthly salary', query.salary_min is not None, salary_known,
                   any(v >= (query.salary_min or 0) for v in salary_known)))
    for label, requested, observed, matches in checks:
        if requested and not observed:
            unknown.append(label)
        elif requested and not matches:
            return None
    return unknown


def screening(offer, bank, profile):
    from app.services.role_focus import role_family

    matches, gaps = [], []
    for name in offer.technologies:
        skill = bank.find(name)
        (matches if skill and bank.eligible(skill) else gaps).append(name)
    family = role_family(offer.title)
    relevant = any(role_family(e.title) == family for e in profile.experience) if family != 'other' else False
    return {'matched': matches, 'unverified': gaps, 'relevant_experience': relevant,
            'score': (100 * len(matches) // len(offer.technologies) if offer.technologies else 0) + 10 * relevant}


@dataclass
class SearchBatch:
    query: JobSearchQuery
    offers: dict[str, JobOffer]
    cursors: dict[str, str] = field(default_factory=dict)
    notices: dict[str, str] = field(default_factory=dict)
    fresh: set[str] | None = None
    pages: int = 1


class JobSearchService:
    def __init__(self, settings):
        self.providers: dict[ProviderID, JobProvider] = {}
        self.status = {}
        self.config_errors = {}
        self.batches = {}
        self.imports = {}
        self.slots = asyncio.Semaphore(2)
        self.limits = {p: deque() for p in PROVIDER_NAMES}
        self.bez_mode = 'Bearer' if settings.bezrobocie_mcp_url == BEZ_PRIVATE else 'public'
        if settings.demo_mode:
            return
        if settings.bezrobocie_mcp_enabled:
            try:
                token = settings.bezrobocie_mcp_token.get_secret_value() if settings.bezrobocie_mcp_url == BEZ_PRIVATE else ''
                self.providers['bezrobocie'] = MCPJobProvider('bezrobocie', MCPClient(settings.bezrobocie_mcp_url, token=token))
            except MCPError as exc:
                self.config_errors['bezrobocie'] = str(exc)
        if settings.eldorado_mcp_enabled:
            self.providers['eldorado'] = MCPJobProvider('eldorado', MCPClient(ELDORADO))

    async def perform(self, provider_id, action, *args):
        provider = self.providers.get(provider_id)
        if provider is None:
            raise MCPError('Provider not configured.')
        now = time.monotonic()
        calls = self.limits[provider_id]
        while calls and calls[0] <= now - 60:
            calls.popleft()
        cap = 9 if provider_id == 'bezrobocie' and provider.caps.auth == 'public' else 24
        if len(calls) >= cap or self.slots.locked():
            message = 'Local job provider budget reached. Try again shortly.'
            self.status[provider_id] = {**self.status.get(provider_id, {}), 'error': message}
            raise MCPError(message)
        calls.append(now)
        async with self.slots:
            try:
                result = await getattr(provider, action)(*args)
            except MCPError as exc:
                self.status[provider_id] = {**self.status.get(provider_id, {}), 'error': str(exc)}
                raise
            self.status[provider_id] = {'last_success': datetime.now(UTC), 'error': None,
                                       'caps': result if action == 'probe' else self.status.get(provider_id, {}).get('caps')}
            return result

    @staticmethod
    def _cache(cache, value):
        for key, (stamp, _) in list(cache.items()):
            if stamp < time.monotonic() - 1800:
                del cache[key]
        if len(cache) >= 24:
            del cache[next(iter(cache))]
        key = uuid4().hex
        cache[key] = (time.monotonic(), value)
        return key

    @staticmethod
    def lookup(cache, key):
        entry = cache.get(key)
        return entry[1] if entry and time.monotonic() - entry[0] < 1800 else None

    async def search(self, query, previous=None):
        selected = dict.fromkeys(query.providers or self.providers)
        if previous:
            selected = previous.cursors

        async def fetch(p):
            try:
                return await self.perform(p, 'search', query, previous.cursors[p] if previous else None)
            except MCPError as exc:
                return str(exc)

        pages = await asyncio.gather(*(fetch(p) for p in selected))
        offers = list(previous.offers.values()) if previous and not query.new_only else []
        batch = SearchBatch(query, {}, pages=(previous.pages + 1 if previous else 1))
        for provider, page in zip(selected, pages, strict=True):
            if isinstance(page, str):
                batch.notices[provider] = page
                if previous:
                    batch.cursors[provider] = previous.cursors[provider]
                continue
            offers.extend(page.offers)
            if page.cursor:
                batch.cursors[provider] = page.cursor
            if page.truncated:
                batch.notices[provider] = 'Results limited by provider; refine filters or load the next page if offered.'
        batch.offers = {offer_id(o): o for o in deduplicate(offers)[:150]}
        if batch.cursors and (len(batch.offers) >= 150 or batch.pages >= 8):
            for provider in batch.cursors:
                batch.notices[provider] = 'Local pagination limit reached. Refine the search to see other offers.'
            batch.cursors.clear()
        return self._cache(self.batches, batch), batch

    async def prepare(self, offer, extractor, max_chars):
        if offer.is_expired:
            raise MCPError('Offer is no longer active.')
        if offer.provider == 'bezrobocie' and offer.provider in self.providers:
            detail = await self.perform(offer.provider, 'details', offer)
            offer = detail.model_copy(update={'expires_at': detail.expires_at or offer.expires_at})
        if offer.is_expired:
            raise MCPError('Offer is no longer active.')
        company, title, description, expiry = offer.company, offer.title, offer.description, offer.expires_at
        salary = ''
        if not description or len(description) < 80:
            imported = await extractor.extract(offer.source_url)
            if imported.extraction_method == 'manual_required':
                raise MCPError('A complete offer description is unavailable; open the offer and paste it into New match.')
            company = company or imported.company
            title = title or imported.role
            description = imported.job_description
            expiry = expiry or imported.offer_valid_until
            salary = imported.salary_range
        if expiry and expiry < datetime.now(UTC).date():
            raise MCPError('Offer is no longer active.')
        if not description or not 80 <= len(description) <= max_chars:
            raise MCPError('A complete offer description is unavailable; open the offer and paste it into New match.')
        if not salary:
            bands = [s for s in offer.salaries if s.basis and s.currency and s.period]
            salary = ' / '.join(
                f'{s.minimum if s.minimum is not None else "?"}–{s.maximum if s.maximum is not None else "?"} '
                f'{s.currency}/{s.period} {s.basis} {s.contract or ""}'.strip() for s in bands)[:500]
        if not web_url(offer.source_url) or not re.fullmatch(r'[\s\S]{1,150}', title):
            raise MCPError('Offer cannot be imported.')
        return self._cache(self.imports, {'company': company or '', 'role': title, 'job_description': description,
                                         'job_url': offer.source_url, 'offer_valid_until': expiry.isoformat() if expiry else '',
                                         'salary_range': salary})
