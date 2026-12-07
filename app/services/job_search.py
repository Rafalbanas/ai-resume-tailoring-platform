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

from app.models.job_search import JobOffer, JobSearchQuery, OfferSource, ProviderID
from app.services.job_locations import location_match
from app.services.job_mcp import BEZ_PRIVATE, ELDORADO, MCPClient, MCPError
from app.services.job_providers import JobProvider, MCPJobProvider, web_url

PROVIDER_NAMES = {'bezrobocie': 'bezrobocie.co', 'eldorado': 'CzyJestEldorado'}


def canonical_url(url):
    p = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
             if not k.lower().startswith('utm_')]
    return urlunsplit((p.scheme, p.netloc.lower().removeprefix('www.'), p.path.rstrip('/'), urlencode(sorted(query)), ''))


def identities(offer):
    return {offer.key, *offer.provider_keys, canonical_url(offer.source_url),
            *(canonical_url(s.url) for s in offer.sources if _posting_link(s.url))}


def _posting_link(url):
    p = urlsplit(url)
    parts = [part for part in p.path.split('/') if part]
    if len(parts) < 2:
        return False
    # Do not let a company website or the portal's generic Careers page make
    # two different postings equivalent.
    tail = parts[-1]
    return bool(re.search(r'\d{5,}', tail) or (len(tail) >= 12 and '-' in tail))


def _norm(s):
    return ' '.join(s.casefold().split())


def _unique(values):
    return list({(value.provider, value.url): value for value in values}.values())


def merge_offers(primary, secondary):
    """Keep the selected identity while adding source-labeled data without overwrites."""
    updates = {'sources': _unique([*primary.sources, *secondary.sources]),
               'provider_keys': list(dict.fromkeys([primary.key, secondary.key,
                                                   *primary.provider_keys, *secondary.provider_keys]))}
    provenance = {}
    for attribute in ('title', 'company', 'description', 'published_at', 'expires_at', 'locations',
                      'work_modes', 'work_countries', 'employment_types', 'seniority', 'salaries', 'technologies',
                      'application_url'):
        left, right = getattr(primary, attribute), getattr(secondary, attribute)
        if attribute in {'salaries', 'technologies'} and left and right:
            values = list(left)
            for value in right:
                if value not in values:
                    values.append(value)
            updates[attribute] = values
            contributors = [primary, secondary]
        elif left:
            contributors = [primary, secondary] if left == right else [primary]
        elif right:
            updates[attribute] = right
            contributors = [secondary]
        else:
            continue
        provenance[attribute] = _unique([source for offer in contributors for source in offer.provenance.get(
            attribute, [OfferSource(provider=offer.provider, url=offer.source_url)],
        )])
    if primary.status == 'unknown' and secondary.status != 'unknown':
        updates['status'] = secondary.status
    status_owner = primary if primary.status != 'unknown' else secondary
    if status_owner.status != 'unknown':
        provenance['status'] = status_owner.provenance.get(
            'status', [OfferSource(provider=status_owner.provider, url=status_owner.source_url)])
    return primary.model_copy(update=updates | {'provenance': provenance})


def deduplicate(offers):
    exact = {}
    for offer in offers:
        if prior := exact.get(offer.key):
            offer = merge_offers(offer, prior)
        exact[offer.key] = offer
    rows = list(exact.values())
    matches = {o.key: [other for other in rows if matching_cross_post(o, other)] for o in rows}
    seen, groups = set(), []
    for offer in rows:
        if offer.key in seen:
            continue
        pairs = matches[offer.key]
        if len(pairs) == 1 and len(matches[pairs[0].key]) == 1:
            other = pairs[0]
            primary, secondary = sorted((offer, other), key=lambda o: (
                bool(o.description), o.status == 'active', o.provider == 'bezrobocie'), reverse=True)
            groups.append(merge_offers(primary, secondary))
            seen.update((offer.key, other.key))
        else:
            groups.append(offer)
    return groups


def offer_id(offer):
    return hashlib.sha256(offer.key.encode()).hexdigest()[:32]


def matching_cross_post(a, b):
    """Strong signal used only for recovery of an inaccessible source listing."""
    if a.provider == b.provider or _norm(a.title) != _norm(b.title):
        return False
    shared = identities(a) & identities(b)
    if shared and any(key.startswith(('https://', 'http://')) for key in shared):
        return not a.company or not b.company or _norm(a.company) == _norm(b.company)
    if not a.company or not b.company or _norm(a.company) != _norm(b.company):
        return False
    return bool(a.published_at and b.published_at
                and abs((a.published_at - b.published_at).total_seconds()) < 1
                and set(a.work_modes) & set(b.work_modes)
                and (not a.locations or not b.locations or {_norm(c) for c in a.locations} & {_norm(c) for c in b.locations})
                and {_norm(s) for s in a.technologies} & {_norm(s) for s in b.technologies})


def filter_offer(offer, query, now):
    """Keep unknowns visible, but exclude known mismatches."""
    unknown = []
    eligible_modes = set(offer.work_modes) & set(query.work_modes or ['remote', 'hybrid', 'office'])
    if not (query.remote_anywhere and 'remote' in eligible_modes):
        location = location_match(query.cities, offer.locations, query.radius_km)
        if location is False:
            if not (query.remote_anywhere and not offer.work_modes and
                    (not query.work_modes or 'remote' in query.work_modes)):
                return None
            unknown.append('location (remote eligibility unknown)')
        elif location is None:
            unknown.append('location / distance' if query.radius_km else 'location')
    checks = [
        ('work mode', query.work_modes, offer.work_modes, bool(eligible_modes)),
        ('work country', query.work_country, offer.work_countries, query.work_country in offer.work_countries),
        ('seniority', query.seniorities, offer.seniority, offer.seniority in query.seniorities),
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
        self.enrichment = {}
        self.enrichment_queries = {}
        self.enrichment_inflight = {}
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
        cap = (5 if provider.caps.auth == 'public' else 15) if provider_id == 'bezrobocie' else 24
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
            if page.warning:
                batch.notices[provider] = ' '.join(filter(None, (batch.notices.get(provider), page.warning)))
        batch.offers = {offer_id(o): o for o in deduplicate(offers)[:150]}
        if batch.cursors and (len(batch.offers) >= 150 or batch.pages >= 8):
            for provider in batch.cursors:
                batch.notices[provider] = 'Local pagination limit reached. Refine the search to see other offers.'
            batch.cursors.clear()
        return self._cache(self.batches, batch), batch

    @staticmethod
    def remember(cache, key, value, limit=96, ttl=600):
        if key in cache:
            del cache[key]
        while len(cache) >= limit:
            del cache[next(iter(cache))]
        cache[key] = (time.monotonic() + ttl, value)

    @staticmethod
    def remembered(cache, key):
        item = cache.get(key)
        return item if item and item[0] > time.monotonic() else None

    async def _lazy(self, key, factory):
        if item := self.remembered(self.enrichment_queries, key):
            return item[1]
        task = self.enrichment_inflight.get(key)
        if task is None:
            if len(self.enrichment_inflight) >= 8:
                raise MCPError('Too many offer lookups. Please try again.')

            async def run():
                try:
                    value = await factory()
                    self.remember(self.enrichment_queries, key, value)
                    return value
                except MCPError as exc:
                    # Do not keep serving stale failures in an outage.
                    self.remember(self.enrichment_queries, key, exc, ttl=15)
                    return exc
                finally:
                    self.enrichment_inflight.pop(key, None)

            task = asyncio.create_task(run())
            self.enrichment_inflight[key] = task
        value = await asyncio.shield(task)
        if isinstance(value, MCPError):
            raise MCPError(str(value))
        return value

    def enriched_offer(self, offer):
        if offer.is_expired:
            return offer
        if item := self.remembered(self.enrichment, offer.key):
            return merge_offers(item[1], offer)
        return offer

    async def _recover_cross_post(self, offer, candidates=()):
        if offer.provider != 'eldorado' or 'bezrobocie' not in self.providers:
            return None
        candidates = tuple(candidates)
        matching = [o for o in candidates if matching_cross_post(offer, o)]
        if not matching:
            try:
                phrase = offer.title[:160]
                page = await self._lazy(('cross-search', phrase.casefold()), lambda: self.perform(
                    'bezrobocie', 'search', JobSearchQuery(phrase=phrase),
                ))
            except MCPError:
                return None
            matching = [o for o in page.offers if matching_cross_post(offer, o)]
        unique = {o.key: o for o in matching}
        if len(unique) != 1:
            return None
        candidate = next(iter(unique.values()))
        if any(other.key != offer.key and matching_cross_post(other, candidate) for other in candidates):
            return None
        return candidate

    @staticmethod
    def _source_links(offer):
        """Only published links for supported portals; the extractor still applies SSRF guards."""
        supported = ('nofluffjobs.com', 'justjoin.it', 'pracuj.pl', 'theprotocol.it',
                     'myworkdayjobs.com', 'workday.com', 'join.dagma.eu', 'allstarsit.com')
        for source in offer.sources:
            if not web_url(source.url):
                continue
            url = urlsplit(source.url)
            host = url.hostname or ''
            if url.scheme == 'https' and any(host == d or host.endswith('.' + d) for d in supported):
                yield source.url

    async def _extract_source(self, extractor, url):
        async def extract():
            try:
                async with asyncio.timeout(12):
                    result = await extractor.extract(url)
            except TimeoutError:
                raise MCPError('Offer source timed out.') from None
            if result.extraction_method == 'manual_required':
                raise MCPError('Offer source has no complete description.')
            return result

        return await self._lazy(('extract', url), extract)

    async def prepare(self, offer, extractor, max_chars, candidates=(), work_country=''):
        values = await self.resolve_offer(offer, extractor, max_chars, candidates, work_country)
        return self._cache(self.imports, values)

    async def resolve_offer(self, offer, extractor, max_chars, candidates=(), work_country=''):
        if offer.is_expired:
            raise MCPError('Offer is no longer active.')
        original = self.enriched_offer(offer)
        if original.is_expired:
            raise MCPError('Offer is no longer active.')
        offer = original
        recovery = await self._recover_cross_post(offer, candidates) if not offer.description else None
        if recovery:
            offer = recovery
        index_offer = offer
        if offer.provider == 'bezrobocie' and offer.provider in self.providers and not offer.description:
            try:
                detail = await self._lazy(('details', offer.key), lambda: self.perform(offer.provider, 'details', offer))
            except MCPError:
                pass  # The normal URL importer can still recover a description.
            else:
                offer = merge_offers(detail, offer)
        if offer.is_expired:
            raise MCPError('Offer is no longer active.')
        if work_country and offer.work_countries and work_country not in offer.work_countries:
            enriched = merge_offers(original, offer)
            self.remember(self.enrichment, original.key, enriched)
            raise MCPError(f'The offer is not listed for your selected work country ({work_country}).')
        company, title = original.company or offer.company, original.title
        description, expiry = offer.description, offer.expires_at or original.expires_at
        salary = ''
        resolved_url = offer.source_url
        if not description or not 80 <= len(description) <= max_chars:
            description = ''
            source_links = [*self._source_links(offer), *self._source_links(index_offer), *self._source_links(original)]
            portals = list(dict.fromkeys(source_links))[:2]
            for url in dict.fromkeys([*portals, index_offer.source_url, original.source_url]):
                try:
                    imported = await self._extract_source(extractor, url)
                except MCPError:
                    continue
                if not 80 <= len(imported.job_description) <= max_chars:
                    continue
                company = company or imported.company
                description = imported.job_description
                expiry = expiry or imported.offer_valid_until
                salary = imported.salary_range
                resolved_url = url
                provenance = dict(offer.provenance)
                source = next((s for s in offer.sources if s.url == url), OfferSource(provider=offer.provider, url=url))
                provenance['description'] = [source]
                offer = offer.model_copy(update={'description': description, 'provenance': provenance})
                break
        if expiry and expiry < datetime.now(UTC).date():
            raise MCPError('Offer is no longer active.')
        manual_description = not description or not 80 <= len(description) <= max_chars
        if not salary:
            bands = [s for s in offer.salaries if s.basis and s.currency and s.period]
            salary = ' / '.join(
                f'{s.minimum if s.minimum is not None else "?"}–{s.maximum if s.maximum is not None else "?"} '
                f'{s.currency}/{s.period} {s.basis} {s.contract or ""}'.strip() for s in bands)[:500]
        if not web_url(resolved_url) or not re.fullmatch(r'[\s\S]{1,150}', title):
            raise MCPError('Offer cannot be imported.')
        enriched = merge_offers(original, offer)
        self.remember(self.enrichment, original.key, enriched)
        if offer.key != original.key:
            self.remember(self.enrichment, offer.key, merge_offers(offer, original))
        return {'company': company or '', 'role': title, 'job_description': '' if manual_description else description,
                'offer_manual_description': manual_description,
                'job_url': original.source_url if manual_description else resolved_url,
                'offer_valid_until': expiry.isoformat() if expiry else '', 'salary_range': salary}
