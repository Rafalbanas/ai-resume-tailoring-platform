"""Provider-specific contracts; never pass arbitrary MCP tools or profile data."""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol
from urllib.parse import urlsplit

from app.models.job_search import JobOffer, JobSearchQuery, OfferSource, ProviderID, SalaryBand
from app.services.job_extractors.eldorado import extract_job_id
from app.services.job_mcp import BEZ_PRIVATE, ELDORADO, MCPClient, MCPError
from app.services.job_sections import extract_sections


def web_url(value):
    if (not isinstance(value, str) or not value or len(value) > 2000
            or any(ord(c) < 33 or ord(c) == 127 or c.isspace() or c in '\\<>' for c in value)):
        return None
    try:
        u = urlsplit(value)
        if u.scheme in {'http', 'https'} and u.hostname and not (u.username or u.password):
            return value
    except ValueError:
        pass
    return None


def _text(x, limit=200):
    return x.strip()[:limit] or None if isinstance(x, str) else None


def _list(x):
    return x if isinstance(x, list) else []


def _words(x):
    return list(dict.fromkeys(t for s in _list(x)[:80] if (t := _text(s))))


def _when(x):
    try:
        d = datetime.fromisoformat(x)
        return d if d.tzinfo else d.replace(tzinfo=UTC)
    except (TypeError, ValueError):
        return None


def _amount(x):
    return int(x) if type(x) in {int, float} and 0 <= x <= 100_000_000 and x == int(x) else None


_CONTRACTS = {'permanent': 'employment', 'employment_contract': 'employment', 'mandate_contract': 'mandate'}


def _contract(x):
    return _CONTRACTS.get(x, x) if isinstance(x, str) else None


def _salary(a, b, currency='PLN', period='month', basis=None, contract=None):
    a, b = _amount(a), _amount(b)
    if (a is None and b is None) or (a is not None and b is not None and a > b):
        return []
    return [SalaryBand(minimum=a, maximum=b, currency=currency, period=period, basis=basis, contract=contract)]


def normalize(row, provider: ProviderID, *, detail=False):
    if not isinstance(row, dict):
        return None
    bez = provider == 'bezrobocie'
    url = web_url(row.get('detailUrl' if bez else 'url'))
    title = _text(row.get('title'), 150)
    if not url or not title:
        return None
    parsed = urlsplit(url)
    expected_host = 'bezrobocie.co' if bez else 'czyjesteldorado.pl'
    if parsed.scheme != 'https' or parsed.netloc.lower() not in {expected_host, 'www.' + expected_host}:
        return None
    oid = _text(row.get('id'), 160) if bez else extract_job_id(url)
    if not oid:
        return None
    status = 'unknown'
    countries = []
    expires = None
    if bez:
        labels = _list(row.get('technologies'))
        tags = _words([t.get('name') if isinstance(t, dict) else t for t in labels[:80]])
        workplace = _words([row.get('workplace')])
        cities = _words([loc.get('city') for loc in _list(row.get('locations'))[:80] if isinstance(loc, dict)]
                        if detail else row.get('cities'))
        if detail:
            countries = [code for code in _words([loc.get('country') for loc in _list(row.get('locations'))[:80]
                                                 if isinstance(loc, dict)])
                         if len(code) == 2 and code.isascii() and code.isalpha() and code.isupper()]
        salary = []
        monthly = row.get('salaryMonthlyPln')
        # Aggregate display values do not identify a tax basis or contract.
        bands = _list(row.get('salaries'))[:16]
        for band in bands:
            if isinstance(band, dict):
                gross = band.get('isGross')
                salary.extend(_salary(band.get('minAmount'), band.get('maxAmount'),
                                      _text(band.get('currency'), 8), _text(band.get('period'), 20),
                                      ('gross' if gross else 'net') if type(gross) is bool else None,
                                      _contract(band.get('contractType'))))
        if not salary and isinstance(monthly, dict):
            salary.extend(_salary(monthly.get('min'), monthly.get('max')))
        contracts = _words(row.get('contracts')) or list(dict.fromkeys(s.contract for s in salary if s.contract))
        source_links = row.get('sourceLinks' if detail else 'sources')
        active = row.get('active')
        status = 'active' if active is True else 'expired' if active is False else 'unknown'
        if expiry := _when(row.get('expiresAt')):
            expires = expiry.date()
        published = _when(row.get('publishedAt'))
        application = row.get('application')
        apply_url = web_url(application.get('url')) if isinstance(application, dict) else None
    else:
        tags = _words(row.get('keywords'))
        workplace = _words(row.get('work_modes'))
        cities = _words(row.get('cities'))
        contracts = _words(row.get('contract_types'))
        # Eldorado lists PLN ranges without tax basis or explicit pay period.
        salary = _salary(row.get('salary_from'), row.get('salary_to'), period=None)
        source_links, apply_url = [], None
        published = _when(row.get('posted_at'))
    if expires and expires < datetime.now(UTC).date():
        status = 'expired'
    sources = [OfferSource(provider=provider, url=url)]
    for link in _list(source_links)[:20]:
        if isinstance(link, dict) and (link_url := web_url(link.get('url'))):
            sources.append(OfferSource(provider=_text(link.get('source'), 40) or provider, url=link_url))
    raw_description = row.get('description') if detail else None
    description = raw_description.strip() or None if isinstance(raw_description, str) else None
    sections = extract_sections(description)[0] if description and len(description) <= 30_000 else []
    offer = JobOffer(external_id=oid, provider=provider, title=title, company=_text(row.get('company'), 150),
                    locations=cities, work_countries=countries, work_modes=workplace,
                    employment_types=[_contract(t) for t in contracts],
                    seniority=_text(row.get('seniority')), salaries=salary, technologies=tags,
                    description=description,
                    requirements=[u.name for u in sections if u.category in {'mandatory', 'preferred', 'nice_to_have'}
                                  and not u.uncertain] or None,
                    responsibilities=[u.name for u in sections if u.category == 'responsibility'] or None,
                    benefits=[u.name for u in sections if u.category == 'benefits'] or None,
                    published_at=published, expires_at=expires, status=status, fetched_at=datetime.now(UTC),
                    source_url=url, application_url=apply_url, sources=sources)
    fields = ('title', 'company', 'description', 'published_at', 'expires_at', 'locations', 'work_modes',
              'work_countries', 'employment_types', 'seniority', 'salaries', 'technologies', 'application_url')
    offer.provenance = {field: sources[:1] for field in fields if getattr(offer, field)}
    if status != 'unknown':
        offer.provenance['status'] = sources[:1]
    return offer


@dataclass(frozen=True)
class ProviderCapabilities:
    search: bool
    details: bool
    pagination: bool
    auth: str
    result_limit: int


@dataclass
class ProviderPage:
    offers: list[JobOffer]
    cursor: str | None = None
    truncated: bool = False
    warning: str | None = None


class JobProvider(Protocol):
    id: ProviderID
    caps: ProviderCapabilities

    async def probe(self) -> ProviderCapabilities: ...
    async def search(self, query: JobSearchQuery, cursor: str | None = None) -> ProviderPage: ...
    async def details(self, offer: JobOffer) -> JobOffer: ...


class MCPJobProvider:
    def __init__(self, provider: ProviderID, client: MCPClient):
        self.id = provider
        self.client = client
        self.private = client.url == BEZ_PRIVATE
        bez = client.url != ELDORADO
        self.caps = ProviderCapabilities(True, bez, self.private, 'Bearer' if self.private else 'public',
                                         20 if self.private else 10 if bez else 50)

    def _checked_search(self, tools):
        tool = tools.get('search_jobs', {})
        schema = tool.get('inputSchema')
        expected = 'query' if self.id == 'bezrobocie' else 'phrase'
        properties = schema.get('properties') if isinstance(schema, dict) else None
        annotations = tool.get('annotations')
        if not (isinstance(annotations, dict) and annotations.get('readOnlyHint') is True
                and isinstance(properties, dict) and expected in properties):
            raise MCPError('Provider does not advertise a supported search schema.')
        if self.id == 'bezrobocie' and 'useMyProfile' not in properties:
            raise MCPError('Provider does not allow disabling its profile matching.')
        return properties

    async def probe(self):
        async with self.client.connect() as session:
            tools = await session.tools()
            properties = self._checked_search(tools)
            detail = tools.get('get_job', {})
            ann, inp = detail.get('annotations'), detail.get('inputSchema')
            has_details = (isinstance(ann, dict) and ann.get('readOnlyHint') is True and isinstance(inp, dict)
                           and isinstance(inp.get('properties'), dict)
                           and {'id', 'includeDescription'} <= inp['properties'].keys())
            return ProviderCapabilities(True, self.caps.details and has_details,
                                        self.private and 'cursor' in properties, self.caps.auth, self.caps.result_limit)

    async def search(self, query, cursor=None):
        async with self.client.connect() as session:
            tools = await session.tools()
            props = self._checked_search(tools)
            mode_param = 'workplace' if self.id == 'bezrobocie' else 'workModes'
            modes = query.work_modes
            remote_boost = bool(not cursor and query.cities and query.remote_anywhere and
                                (not modes or 'remote' in modes) and modes != ['remote'] and mode_param in props)
            includes_remote = not modes or 'remote' in modes
            # A single eligible city can narrow the bounded main bezrobocie
            # page if a separate unrestricted remote branch accounts for it.
            city_filter = (len(query.cities) == 1 and
                           (not query.remote_anywhere or not includes_remote or
                            (modes != ['remote'] and mode_param in props)))
            page = await self._search_page(session, tools, props, query, modes, cursor, local=city_filter)
            if remote_boost:
                try:
                    remote = await self._search_page(session, tools, props, query, ['remote'], None)
                except MCPError:
                    page.warning = 'The separate remote search failed; the main results are still available.'
                else:
                    # Preserve the main results/continuation, plus a bounded
                    # first page dedicated to remote offers without a city.
                    page.offers = remote.offers + page.offers
                    page.truncated |= remote.truncated
            return page

    async def _search_page(self, session, tools, props, query, modes, cursor, *, local=False):
        if self.id == 'bezrobocie':
            args = {'query': query.phrase, 'useMyProfile': False,
                    'sort': 'salary' if query.sort == 'salary' else 'newest', 'limit': self.caps.result_limit}
            if len(modes) == 1:
                args['workplace'] = modes[0]
            if local and 'city' in props and (not query.radius_km or 'radiusKm' in props):
                args['city'] = query.cities[0]
                if query.radius_km:
                    args['radiusKm'] = query.radius_km
            # The provider accepts only one level. For multiple choices keep
            # the request broad and apply OR locally, without multiplying calls.
            if len(query.seniorities) == 1:
                args['seniority'] = query.seniorities[0]
            if query.contract:
                args['contract'] = [{'employment': 'permanent'}.get(query.contract, query.contract)]
            if len(query.technologies) == 1:
                args['skill'] = query.technologies[0]
            if cursor and self.private and 'cursor' in props:
                args['cursor'] = cursor
            data = await session.call(tools, 'search_jobs', {
                k: v for k, v in args.items() if k in props and v != ''})
            items = data.get('items')
            truncated = data.get('truncated') is True or data.get('hasMore') is True
            continuation = self.private and 'cursor' in props and data.get('hasMore') is True
            next_cursor = _text(data.get('nextCursor'), 2000) if continuation else None
        else:
            args = {'phrase': query.phrase,
                    'sortOrder': {'salary': 'best_paid', 'newest': 'newest', 'match': 'recommended'}[query.sort]}
            if modes:
                args['workModes'] = modes
            if query.contract:
                args['contractTypes'] = [{'employment': 'employment_contract', 'mandate': 'mandate_contract'}
                                         .get(query.contract, query.contract)]
            if query.seniorities:
                args['seniority'] = query.seniorities
            if query.posted_days in {1, 3, 7, 14, 30}:
                args['postedWithin'] = '24h' if query.posted_days == 1 else f'{query.posted_days}d'
            data = await session.call(tools, 'search_jobs', {k: v for k, v in args.items() if k in props})
            items = data.get('jobs')
            total, shown = data.get('total_results'), data.get('shown_results')
            truncated = type(total) is int and type(shown) is int and total > shown
            next_cursor = None
        if not isinstance(items, list):
            raise MCPError('Provider returned an invalid offer list.')
        offers = [offer for row in items[:self.caps.result_limit] if (offer := normalize(row, self.id))]
        if items and not offers:
            raise MCPError('Provider returned no readable offer records.')
        return ProviderPage(offers, next_cursor if next_cursor != cursor else None,
                            truncated or len(items) > len(offers))

    async def details(self, offer):
        if self.id != 'bezrobocie':
            return offer
        async with self.client.connect() as session:
            tools = await session.tools()
            data = await session.call(tools, 'get_job', {'id': offer.external_id, 'includeDescription': True})
        detail = normalize(data, self.id, detail=True)
        if detail is None or detail.key != offer.key:
            raise MCPError('Provider returned details for an invalid or different offer.')
        return detail
