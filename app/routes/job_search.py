import hashlib
from datetime import UTC, datetime
from typing import Annotated
from urllib.parse import urldefrag
from uuid import uuid4

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import HttpUrl, ValidationError
from starlette.concurrency import run_in_threadpool

from app.models.batch import BatchRequest
from app.models.job_search import JobOffer, JobSearchQuery, JobState, ProviderID, Seniority, WorkMode
from app.routes.batches import enqueue_batch
from app.routes.web import context, guard
from app.services.job_mcp import MCPError
from app.services.job_search import PROVIDER_NAMES, filter_offer, identities, screening

router = APIRouter()
MAX_SELECTED_OFFERS = 10


def _state(request):
    guard(request)
    if request.app.state.settings.demo_mode:
        raise HTTPException(403, 'Job providers are disabled for the demo account.')
    return request.app.state


def _batch(state, key):
    batch = state.job_search.lookup(state.job_search.batches, key)
    if not batch:
        raise HTTPException(404, 'Search results expired. Search again.')
    return batch


def _offer(state, batch_key, key, storage):
    if batch_key:
        offer = _batch(state, batch_key).offers.get(key)
    elif record := storage['jobs'].get(key):
        offer = JobOffer.model_validate(record['offer'])
    else:
        offer = None
    if not offer:
        raise HTTPException(404, 'Offer not found.')
    return offer


def _hashes(offer):
    return {hashlib.sha256(key.encode()).hexdigest() for key in identities(offer)}


def _salary_rank(offer, contract):
    bands = offer.monthly_pln
    if not contract:
        # If no contract was selected, do not rank contractual bands against
        # each other. Only rank provider-supplied nominal summary values.
        bands = [band for band in bands if band.contract is None and band.basis is None]
    else:
        bands = [band for band in bands if band.contract == contract]
    basis, amount = {'gross': 3, 'net': 2, None: 1}, {}
    for band in bands:
        value = band.maximum if band.maximum is not None else band.minimum
        if value is not None:
            group = basis[band.basis]
            amount[group] = max(value, amount.get(group, -1))
    return max(amount.items(), default=(0, -1))


def _rows(state, batch, *, remember=False):
    store = state.job_search_storage
    data = store.read()
    now = datetime.now(UTC)
    rows, seen, fresh_keys = [], set(), set()
    saved = [(key, record, identities(JobOffer.model_validate(record['offer'])))
             for key, record in data['jobs'].items()]
    for key, offer in batch.offers.items():
        offer = state.job_search.enriched_offer(offer)
        unknown = filter_offer(offer, batch.query, now)
        if unknown is None or offer.is_expired:
            continue
        matching = next((record for saved_key, record, keys in saved if saved_key == key or keys & identities(offer)), {})
        hashes = _hashes(offer)
        fresh = (key in batch.fresh if batch.fresh is not None
                 else not matching and hashes.isdisjoint(data['seen']))
        if fresh:
            fresh_keys.add(key)
        if (batch.query.new_only and not fresh) or (batch.query.hide_rejected and matching.get('status') == 'rejected'):
            continue
        seen.update(hashes)
        rows.append(dict(key=key, offer=offer, unknown=unknown, match=screening(offer, state.skills_bank, state.profile),
                         fresh=fresh, state=matching.get('status'),
                         geography_unverified=any(label.startswith(('location', 'work country')) for label in unknown)))
    def rank(row):
        offer = row['offer']
        posted = offer.published_at.timestamp() if offer.published_at else 0
        if batch.query.sort == 'newest':
            return (posted,)
        if batch.query.sort == 'salary':
            return (*_salary_rank(offer, batch.query.contract), posted)
        return (row['match']['score'], -len(row['unknown']), posted)
    if remember:
        batch.fresh = fresh_keys
    if remember and seen:
        with store.edit() as data:
            data['seen'].update(dict.fromkeys(sorted(seen), now.isoformat()))
            data['seen'] = dict(sorted(data['seen'].items(), key=lambda row: row[1])[-3000:])
    return sorted(rows, key=rank, reverse=True)


def _view(request, state, *, query=None, rows=(), key='', batch=None, error=None):
    service = state.job_search
    data = state.job_search_storage.read()
    saved = [dict(key=k, offer=JobOffer.model_validate(r['offer']), state=r['status']) for k, r in data['jobs'].items()]
    return state.templates.TemplateResponse(request=request, name='job_search.html', context=context(
        request, providers=PROVIDER_NAMES, enabled=service.providers, config_errors=service.config_errors,
        query=query or JobSearchQuery(), results=rows, batch_key=key, batch=batch, job_error=error,
        searches=data['searches'], saved=saved, max_selected_offers=MAX_SELECTED_OFFERS,
    ))


@router.get('/job-search')
async def job_search_page(request: Request):
    return _view(request, _state(request))


@router.post('/job-search/search')
async def search_page(
    request: Request,
    phrase: Annotated[str, Form(max_length=160)] = '',
    city: Annotated[str, Form(max_length=80)] = '',
    work_mode: Annotated[str, Form()] = '',
    cities: Annotated[str, Form(max_length=484)] = '',
    radius_km: Annotated[int | None, Form(ge=0, le=300)] = None,
    work_modes: Annotated[list[WorkMode] | None, Form()] = None,
    remote_anywhere: Annotated[bool, Form()] = False,
    work_country: Annotated[str, Form(max_length=2)] = '',
    seniority: Annotated[str, Form()] = '',
    seniorities: Annotated[list[Seniority] | None, Form(max_length=5)] = None,
    contract: Annotated[str, Form()] = '',
    salary_min: Annotated[str, Form(max_length=7)] = '',
    technologies: Annotated[str, Form(max_length=800)] = '',
    posted_days: Annotated[str, Form(max_length=3)] = '',
    providers: Annotated[list[ProviderID] | None, Form()] = None,
    sort: Annotated[str, Form()] = 'match',
    hide_rejected: Annotated[bool, Form()] = False,
    new_only: Annotated[bool, Form()] = False,
    saved_id: Annotated[str, Form(max_length=32)] = '',
    previous_id: Annotated[str, Form(max_length=32)] = '',
    save_name: Annotated[str, Form(max_length=80)] = '',
    action: Annotated[str, Form()] = 'search',
):
    state = _state(request)
    previous = None
    try:
        if previous_id:
            previous = _batch(state, previous_id)
            if not previous.cursors:
                raise HTTPException(422, 'The providers did not offer another page.')
            query = previous.query
        elif saved_id:
            saved = state.job_search_storage.read()['searches'].get(saved_id)
            if not saved:
                raise HTTPException(404, 'Saved search not found.')
            query = JobSearchQuery.model_validate(saved['query'])
        else:
            query = JobSearchQuery(phrase=phrase.strip(), cities=[c.strip() for c in (cities or city).split(',') if c.strip()],
                                   radius_km=radius_km, work_modes=work_modes or ([work_mode] if work_mode else []),
                                   remote_anywhere=remote_anywhere, work_country=work_country.upper(),
                                   seniorities=seniorities if seniorities is not None else ([seniority] if seniority else []),
                                   contract=contract or None, salary_min=salary_min or None,
                                   technologies=[v.strip() for v in technologies.split(',') if v.strip()],
                                   posted_days=posted_days or None, providers=providers or [], sort=sort,
                                   hide_rejected=hide_rejected, new_only=new_only)
    except ValidationError:
        raise HTTPException(422, 'Check the search filters.') from None
    if action == 'save':
        with state.job_search_storage.edit() as data:
            if len(data['searches']) >= 50:
                raise HTTPException(409, 'Saved search limit reached. Delete a search first.')
            data['searches'][uuid4().hex] = {'name': save_name.strip() or query.phrase or 'Job search',
                                            'query': query.model_dump(mode='json')}
        return _view(request, state, query=query)
    key, batch = await state.job_search.search(query, previous)
    rows = await run_in_threadpool(_rows, state, batch, remember=True)
    return _view(request, state, query=query, rows=rows, key=key, batch=batch)


@router.post('/api/v1/job-search')
async def search_api(request: Request, query: JobSearchQuery, previous_id: str | None = None):
    state = _state(request)
    previous = _batch(state, previous_id) if previous_id else None
    if previous and (previous.query != query or not previous.cursors):
        raise HTTPException(422, 'Use the same query and a batch that has a next page.')
    key, batch = await state.job_search.search(query, previous)
    rows = await run_in_threadpool(_rows, state, batch, remember=True)
    return {'batch_id': key, 'results': rows, 'notices': batch.notices, 'has_next': bool(batch.cursors)}


@router.post('/job-search/select')
async def select_offer(request: Request, offer_key: Annotated[str, Form(max_length=32)],
                       batch_key: Annotated[str, Form(max_length=32)] = ''):
    state = _state(request)
    offer = _offer(state, batch_key, offer_key, state.job_search_storage.read())
    batch = _batch(state, batch_key) if batch_key else None
    try:
        key = await state.job_search.prepare(offer, state.job_extractor, state.settings.max_job_description_chars,
                                             batch.offers.values() if batch else (), batch.query.work_country if batch else '')
    except MCPError as exc:
        batch = _batch(state, batch_key) if batch_key else None
        rows = await run_in_threadpool(_rows, state, batch) if batch else ()
        return _view(request, state, rows=rows, key=batch_key, batch=batch, query=batch.query if batch else None, error=str(exc))
    return RedirectResponse(f'{request.scope.get("root_path", "")}/?from_offer={key}', status_code=303)


@router.post('/job-search/generate')
async def generate_selected(request: Request, csrf_token: Annotated[str, Form()],
                            batch_key: Annotated[str, Form(min_length=32, max_length=32)],
                            offer_keys: Annotated[list[str] | None, Form(max_length=MAX_SELECTED_OFFERS)] = None):
    state = _state(request)
    batch = _batch(state, batch_key)
    rows = await run_in_threadpool(_rows, state, batch)
    keys = sorted(set(offer_keys or ()))
    visible = {row['key'] for row in rows}

    def selection_error(message):
        response = _view(request, state, rows=rows, key=batch_key, batch=batch, query=batch.query, error=message)
        response.status_code = 422
        return response

    if not keys:
        return selection_error('Select at least one offer to generate CVs.')
    if not set(keys) <= visible:
        return selection_error('Some selected offers are no longer available. Review the results and select again.')

    # Resolve IDs from this account's actual results, never from client URLs.
    # Snapshot offers so queued work survives expiry of the in-memory search batch.
    offers = {}
    try:
        for key in keys:
            offer = batch.offers[key]
            url = str(HttpUrl(urldefrag(offer.source_url).url))
            offers.setdefault(url, offer.model_dump(mode='json'))
        spec = BatchRequest(urls=list(offers))
    except ValueError:
        return selection_error('A selected offer has an invalid source URL.')

    client_key = 'job-search:' + hashlib.sha256(f'{batch_key}:{",".join(keys)}'.encode()).hexdigest()
    task = enqueue_batch(request, spec, csrf_token, client_key,
                         job_search={'offers': offers, 'work_country': batch.query.work_country})
    return RedirectResponse(f'{request.scope.get("root_path", "")}/tasks/{task.task_id}/view', status_code=303)


@router.post('/job-search/job/save')
async def save_offer(request: Request, offer_key: Annotated[str, Form(max_length=32)],
                     status: Annotated[JobState, Form()] = 'interested',
                     batch_key: Annotated[str, Form(max_length=32)] = ''):
    state = _state(request)
    with state.job_search_storage.edit() as data:
        offer = state.job_search.enriched_offer(_offer(state, batch_key, offer_key, data))
        keys = identities(offer)
        alias = next((k for k, record in data['jobs'].items()
                      if keys & identities(JobOffer.model_validate(record['offer']))), offer_key)
        if alias not in data['jobs'] and len(data['jobs']) >= 200:
            raise HTTPException(409, 'Saved offer limit reached. Delete an offer first.')
        data['jobs'][alias] = {'offer': offer.model_dump(mode='json'), 'status': status}
    batch = _batch(state, batch_key) if batch_key else None
    rows = await run_in_threadpool(_rows, state, batch) if batch else ()
    return _view(request, state, rows=rows, key=batch_key, batch=batch, query=batch.query if batch else None)


@router.post('/job-search/delete')
async def delete_saved(request: Request, key: Annotated[str, Form(max_length=32)],
                       kind: Annotated[str, Form()]):
    state = _state(request)
    if kind not in {'jobs', 'searches'}:
        raise HTTPException(422, 'Invalid saved object type.')
    with state.job_search_storage.edit() as data:
        data[kind].pop(key, None)
    return RedirectResponse(f'{request.scope.get("root_path", "")}/job-search', status_code=303)


@router.get('/job-search/providers')
async def providers_page(request: Request):
    state = _state(request)
    service = state.job_search
    return state.templates.TemplateResponse(request=request, name='job_providers.html', context=context(
        request, providers=PROVIDER_NAMES, enabled=service.providers, status=service.status,
        config_errors=service.config_errors, bez_mode=service.bez_mode))


@router.post('/job-search/providers/test')
async def test_connection(request: Request, provider: Annotated[ProviderID, Form()]):
    state = _state(request)
    if provider not in state.job_search.providers:
        raise HTTPException(422, 'Provider not enabled.')
    try:
        await state.job_search.perform(provider, 'probe')
    except MCPError:
        pass  # The service records the redacted status.
    return await providers_page(request)
