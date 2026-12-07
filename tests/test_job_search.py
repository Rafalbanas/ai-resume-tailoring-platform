import asyncio
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from bs4 import BeautifulSoup
from starlette.testclient import TestClient

import app.main as main
from app.models.job import JobExtraction
from app.models.job_search import JobSearchQuery
from app.services.job_mcp import BEZ_PRIVATE, BEZ_PUBLIC, ELDORADO, MCPError
from app.services.job_providers import MCPJobProvider, ProviderCapabilities, ProviderPage, normalize
from app.services.job_search import JobSearchService, deduplicate, filter_offer, matching_cross_post
from app.services.task_manager import TaskManager, TaskStatus
from tests.test_queue_controls import login

URL = 'https://bezrobocie.co/oferta/synthetic'
DESCRIPTION = ('Responsibilities:\nSupport business applications and investigate incidents.\n'
               'Requirements:\nExperience with Python automation and Linux support.')


def offer(**fields):
    return normalize({'id': 'synthetic', 'detailUrl': URL, 'title': 'Application Support Engineer',
                      'company': 'Synthetic Lab', 'technologies': ['Python', 'Linux', '<script>alert(1)</script>'],
                      **fields}, 'bezrobocie', detail='description' in fields)


def provider():
    from types import SimpleNamespace
    caps = ProviderCapabilities(True, True, False, 'public', 10)
    return SimpleNamespace(caps=caps, probe=AsyncMock(return_value=caps),
                           search=AsyncMock(return_value=ProviderPage([offer()])),
                           details=AsyncMock(return_value=offer(active=True, description=DESCRIPTION)))


def test_normalization_keeps_contract_salary_basis_and_unknowns():
    data = offer(description=DESCRIPTION, active=False, salaries=[
        {'contractType': 'permanent', 'minAmount': 7000, 'maxAmount': 9500, 'currency': 'PLN',
         'period': 'month', 'isGross': True},
        {'contractType': 'b2b', 'minAmount': 9000, 'maxAmount': 11500, 'currency': 'PLN', 'period': 'month',
         'isGross': False},
    ], application={'url': 'javascript:alert(1)'})
    assert data.status == 'expired' and data.application_url is None and data.published_at is None
    assert [(s.contract, s.basis) for s in data.salaries] == [('employment', 'gross'), ('b2b', 'net')]
    query = JobSearchQuery(salary_min=10000, contract='employment')
    assert filter_offer(data, query, datetime.now(UTC)) is None
    assert 'monthly salary' in filter_offer(offer(), query, datetime.now(UTC))


def test_seniorities_are_or_filters_and_legacy_queries_still_work():
    query = JobSearchQuery(seniorities=['mid', 'junior', 'junior'], work_country='')
    now = datetime.now(UTC)
    assert query.seniorities == ['junior', 'mid']
    assert filter_offer(offer(seniority='junior'), query, now) == []
    assert filter_offer(offer(seniority='mid'), query, now) == []
    assert filter_offer(offer(seniority='senior'), query, now) is None
    assert filter_offer(offer(), query, now) == ['seniority']
    assert JobSearchQuery.model_validate({'seniority': 'senior'}).seniorities == ['senior']
    assert JobSearchQuery.model_validate({'seniority': 'senior', 'seniorities': []}).seniorities == []


@pytest.mark.parametrize(('levels', 'bez_value', 'eld_value'), [
    ([], None, None),
    (['junior'], 'junior', ['junior']),
    (['junior', 'mid'], None, ['junior', 'mid']),
])
async def test_providers_receive_supported_seniority_shapes(levels, bez_value, eld_value):
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    tools = {'search_jobs': {'inputSchema': {'properties': dict.fromkeys(
        ['query', 'phrase', 'seniority', 'useMyProfile'])}, 'annotations': {'readOnlyHint': True}}}
    call = AsyncMock(return_value={'items': [], 'jobs': []})

    @asynccontextmanager
    async def connect():
        yield SimpleNamespace(tools=AsyncMock(return_value=tools), call=call)

    for pid, url, expected in [('bezrobocie', BEZ_PUBLIC, bez_value), ('eldorado', ELDORADO, eld_value)]:
        adapter = MCPJobProvider(pid, SimpleNamespace(url=url, connect=connect))
        await adapter.search(JobSearchQuery(seniorities=levels))
        args = call.await_args.args[-1]
        assert ('seniority' in args) == (expected is not None)
        assert args.get('seniority') == expected


def test_deduplicates_cross_links_without_losing_source_urls():
    eld = normalize({'url': 'https://czyjesteldorado.pl/praca/475875-synthetic?utm_source=mcp',
                     'company': 'Synthetic Lab', 'title': 'Application Support Engineer'}, 'eldorado')
    duplicate = offer(sources=[{'source': 'eldorado', 'url': 'https://czyjesteldorado.pl/praca/475875-synthetic'}])
    assert len(deduplicate([eld, offer()])) == 2  # similar titles are not enough
    result, = deduplicate([eld, duplicate])
    assert result.provider == 'bezrobocie' and len(result.sources) == 3


@pytest.mark.parametrize('url,expected_cursor', [(BEZ_PUBLIC, None), (BEZ_PRIVATE, 'more')])
async def test_job_provider_cursor_and_disables_remote_profile(url, expected_cursor):
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    tools = {'search_jobs': {'inputSchema': {'properties': dict.fromkeys(
        ['query', 'limit', 'sort', 'cursor', 'useMyProfile'])}, 'annotations': {'readOnlyHint': True}}}
    call = AsyncMock(return_value={'items': [{'title': 'Linux Engineer', 'id': 'synthetic', 'detailUrl': URL}],
                                   'hasMore': True, 'nextCursor': 'more'})

    @asynccontextmanager
    async def connect():
        yield SimpleNamespace(tools=AsyncMock(return_value=tools), call=call)

    provider = MCPJobProvider('bezrobocie', SimpleNamespace(url=url, connect=connect))
    result = await provider.search(JobSearchQuery(phrase='Linux'), 'previous')
    assert result.cursor == expected_cursor and result.truncated and len(result.offers) == 1
    args = call.await_args.args[-1]
    assert args['query'] == 'Linux' and args['useMyProfile'] is False
    assert args.get('cursor') == ('previous' if expected_cursor else None)


async def test_pagination_preserves_results_and_cursor_failure(monkeypatch):
    service = JobSearchService(main.get_settings())
    query = JobSearchQuery(phrase='Cloud Support Engineer', providers=['bezrobocie'])
    first, second = offer(), offer(id='second', detailUrl='https://bezrobocie.co/oferta/second')
    perform = AsyncMock(side_effect=[ProviderPage([first], 'cursor', True), MCPError('Timeout.'),
                                     ProviderPage([second])])
    monkeypatch.setattr(service, 'perform', perform)
    _, batch = await service.search(query)
    _, failed = await service.search(query, batch)
    assert len(failed.offers) == 1 and failed.cursors == {'bezrobocie': 'cursor'}
    _, finished = await service.search(query, failed)
    assert len(finished.offers) == 2 and not finished.cursors


async def test_handoff_opens_existing_form_without_eldorado_metadata_as_description():
    from types import SimpleNamespace

    service = JobSearchService(main.get_settings())
    eld = normalize({'url': 'https://czyjesteldorado.pl/praca/475875-synthetic',
                     'title': 'Application Support Engineer'}, 'eldorado')
    extract = AsyncMock(return_value=JobExtraction(
        source=eld.source_url, extraction_method='manual_required', job_description=DESCRIPTION,
    ))
    key = await service.prepare(eld, SimpleNamespace(extract=extract), 10_000)
    form = service.lookup(service.imports, key)
    assert form['offer_manual_description'] and form['job_description'] == ''
    assert form['job_url'] == eld.source_url and form['role'] == eld.title


@pytest.mark.parametrize('details_available', [True, False])
async def test_handoff_recovers_only_a_strong_cross_post_and_tries_published_portal(details_available):
    from types import SimpleNamespace

    eld = normalize({'url': 'https://czyjesteldorado.pl/praca/493426-synthetic',
                     'title': 'MES Support Engineer', 'company': 'Synthetic Lab',
                     'posted_at': '2026-12-02T15:02:59Z', 'keywords': ['MES'], 'work_modes': ['remote']}, 'eldorado')
    source = 'https://nofluffjobs.com/pl/job/synthetic'
    cross = offer(title=eld.title, publishedAt='2026-12-02T15:02:59.186Z', technologies=['MES'], workplace='remote',
                  sources=[{'source': 'nofluffjobs', 'url': source}])
    unrelated = cross.model_copy(update={'published_at': None})
    assert not matching_cross_post(eld, unrelated)
    assert matching_cross_post(eld, cross)
    combined, = deduplicate([eld, cross])
    assert combined.provider == 'bezrobocie' and len(combined.sources) == 3
    assert {s.provider for s in combined.provenance['title']} == {'eldorado', 'bezrobocie'}
    bez = provider()
    bez.search.return_value = ProviderPage([cross])
    if details_available:
        bez.details.return_value = cross.model_copy(update={'description': DESCRIPTION, 'work_countries': ['PL']})
    else:
        bez.details.side_effect = MCPError('Details unavailable')
    service = JobSearchService(main.get_settings())
    service.providers['bezrobocie'] = bez
    extract = AsyncMock(return_value=JobExtraction(source=source, extraction_method='html',
                                                    job_description=DESCRIPTION))
    key = await service.prepare(eld, SimpleNamespace(extract=extract), 10_000)
    form = service.lookup(service.imports, key)
    assert form['job_description'] == DESCRIPTION and not form['offer_manual_description']
    if details_available:
        extract.assert_not_awaited()
    else:
        extract.assert_awaited_once_with(source)
        assert form['job_url'] == source
    enriched = service.enriched_offer(eld)
    assert enriched.description == DESCRIPTION
    assert enriched.provenance['description'][0].url == (URL if details_available else source)


async def test_several_plausible_cross_posts_are_not_combined_or_used_as_description():
    from types import SimpleNamespace

    eld = normalize({'url': 'https://czyjesteldorado.pl/praca/493426-synthetic',
                     'title': 'MES Support Engineer', 'company': 'Synthetic Lab',
                     'posted_at': '2026-12-02T15:02:59Z', 'keywords': ['MES'], 'work_modes': ['remote']}, 'eldorado')
    candidates = [
        offer(title=eld.title, id=str(i), detailUrl=f'https://bezrobocie.co/oferta/synthetic-{i}',
              publishedAt='2026-12-02T15:02:59.186Z', technologies=['MES'], workplace='remote')
        for i in range(2)
    ]
    assert len(deduplicate([eld, *candidates])) == 3
    service = JobSearchService(main.get_settings())
    bez = provider()
    service.providers['bezrobocie'] = bez
    extract = AsyncMock(return_value=JobExtraction(source=eld.source_url, extraction_method='manual_required'))
    key = await service.prepare(eld, SimpleNamespace(extract=extract), 10_000, candidates)
    bez.details.assert_not_awaited()
    result = service.lookup(service.imports, key)
    assert result['offer_manual_description'] and result['job_description'] == ''


async def test_parallel_detail_requests_share_one_provider_call():
    from types import SimpleNamespace

    service = JobSearchService(main.get_settings())
    bez = provider()
    service.providers['bezrobocie'] = bez
    candidate = offer()
    results = await asyncio.gather(*(service.prepare(candidate, SimpleNamespace(), 10_000) for _ in range(4)))
    assert len(set(results)) == 4  # each browser gets its own handoff
    bez.details.assert_awaited_once()


async def test_country_discovered_on_selection_blocks_ineligible_remote_offer():
    from types import SimpleNamespace

    service = JobSearchService(main.get_settings())
    bez = provider()
    candidate = offer(workplace='remote')
    bez.details.return_value = candidate.model_copy(update={'work_countries': ['DE'], 'description': DESCRIPTION})
    service.providers['bezrobocie'] = bez
    with pytest.raises(MCPError, match='selected work country'):
        await service.prepare(candidate, SimpleNamespace(), 10_000, work_country='PL')
    assert service.enriched_offer(candidate).work_countries == ['DE']
    assert not service.imports


def test_combined_locations_radius_modes_and_remote_override():
    now = datetime.now(UTC)
    query = JobSearchQuery(cities=['Katowice', 'Krakow'], radius_km=20, work_modes=['remote', 'hybrid'], work_country='')
    assert filter_offer(offer(workplace='hybrid', cities=['Sosnowiec']), query, now) == []
    assert filter_offer(offer(workplace='hybrid', cities=['Kraków']), query, now) == []
    assert filter_offer(offer(workplace='remote', cities=['Gdańsk']), query, now) == []
    assert filter_offer(offer(workplace='remote'), query, now) == []
    assert filter_offer(offer(workplace='office', cities=['Katowice']), query, now) is None
    assert filter_offer(offer(workplace='hybrid', cities=['Gdańsk']), query, now) is None
    assert filter_offer(offer(workplace='hybrid', cities=['Synthetic Hamlet']), query, now) == ['location / distance']
    strict = query.model_copy(update={'remote_anywhere': False})
    assert filter_offer(offer(workplace='remote', cities=['Gdańsk']), strict, now) is None
    hybrid_only = query.model_copy(update={'work_modes': ['hybrid']})
    assert filter_offer(offer(workplace='remote', cities=['Gdańsk']), hybrid_only, now) is None
    poland = query.model_copy(update={'work_country': 'PL'})
    remote = offer(workplace='remote', cities=['Gdańsk'])
    assert filter_offer(remote.model_copy(update={'work_countries': ['DE']}), poland, now) is None
    assert filter_offer(remote.model_copy(update={'work_countries': ['PL']}), poland, now) == []
    assert filter_offer(remote, poland, now) == ['work country']
    legacy = JobSearchQuery.model_validate({'city': 'Katowice', 'work_mode': 'remote'})
    assert legacy.cities == ['Katowice'] and legacy.work_modes == ['remote'] and not legacy.remote_anywhere


async def test_remote_boost_is_independent_of_location_and_preserves_partial_results():
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    tools = {'search_jobs': {'inputSchema': {'properties': dict.fromkeys(
        ['query', 'city', 'radiusKm', 'workplace', 'limit', 'sort', 'useMyProfile'])},
        'annotations': {'readOnlyHint': True}}}
    call = AsyncMock(side_effect=[{'items': [{'title': 'Linux Engineer', 'id': 'synthetic', 'detailUrl': URL}]},
                                 MCPError('Remote unavailable')])

    @asynccontextmanager
    async def connect():
        yield SimpleNamespace(tools=AsyncMock(return_value=tools), call=call)

    provider = MCPJobProvider('bezrobocie', SimpleNamespace(url=BEZ_PUBLIC, connect=connect))
    result = await provider.search(JobSearchQuery(phrase='Linux', cities=['Katowice'], radius_km=25,
                                                work_modes=['remote', 'hybrid']))
    first, second = [entry.args[-1] for entry in call.await_args_list]
    assert 'workplace' not in first and second['workplace'] == 'remote'
    assert first['city'] == 'Katowice' and first['radiusKm'] == 25
    assert 'city' not in second and 'radiusKm' not in second
    assert len(result.offers) == 1 and result.warning


def test_search_ui_saved_states_and_export_use_existing_pipeline(monkeypatch):
    monkeypatch.setattr(TaskManager, 'start_worker', lambda *args: None)
    app = main.create_app(main.get_settings())
    with TestClient(app) as client:
        assert client.get('/job-search', follow_redirects=False).status_code == 303
        assert client.post('/api/v1/job-search', json={}).status_code == 401
        login(client)
        csrf = {'csrf_token': client.cookies.get('csrf_token')}
        app.state.job_search.providers['bezrobocie'] = bez = provider()
        other = provider()
        other.search.side_effect = MCPError('Provider timed out.')
        app.state.job_search.providers['eldorado'] = other
        assert client.post('/api/v1/job-search', json={}).status_code == 403
        found = client.post('/job-search/search', data=csrf | {'phrase': 'Application Support Engineer',
                            'providers': ['bezrobocie', 'eldorado'], 'hide_rejected': True})
        assert found.status_code == 200 and 'Synthetic Lab' in found.text and 'Provider timed out.' in found.text
        assert '<script>alert(1)</script>' not in found.text
        assert '&lt;script&gt;alert(1)&lt;/script&gt;' in found.text
        soup = BeautifulSoup(found.text, 'html.parser')
        keys = {k: soup.select_one(f'input[name={k}]')['value'] for k in ('offer_key', 'batch_key')}
        new = client.post('/api/v1/job-search', json={'new_only': True, 'providers': ['bezrobocie']},
                          headers={'X-CSRF-Token': csrf['csrf_token']})
        assert new.status_code == 200 and new.json()['results'] == []
        imported = client.post('/job-search/select', data=csrf | keys, follow_redirects=False)
        assert imported.status_code == 303
        page = BeautifulSoup(client.get(imported.headers['location']).text, 'html.parser')
        assert page.select_one('input[name=company]')['value'] == 'Synthetic Lab'
        assert page.select_one('textarea[name=job_description]').get_text().strip() == DESCRIPTION
        assert bez.details.await_count == 1
        assert not app.state.task_manager.activity_for()['queued_tasks']
        created = client.post('/analyze', data=csrf | {'company': 'Synthetic Lab', 'role': 'Application Support Engineer',
                              'job_description': DESCRIPTION, 'job_url': URL, 'llm_provider': 'mock'},
                              headers={'Accept': 'application/json'})
        assert created.status_code == 202
        manager = app.state.task_manager
        task = manager.get_task(created.json()['task_id'])
        task.status = TaskStatus.RUNNING
        task.started_at = task.created_at
        manager._save_task(task)
        asyncio.run(manager._execute_task(task, app.state))
        done = manager.get_task(task.task_id)
        assert done.status == TaskStatus.COMPLETED
        draft_id = done.result['draft_id']
        job, draft = app.state.storage.load_draft(draft_id)
        assert job.company == 'Synthetic Lab' and str(job.job_url) == URL
        assert draft.analysis.company == 'Synthetic Lab' and draft.resume.headline
        report = client.get(f'/analysis/{draft_id}')
        assert report.status_code == 200
        report_html = BeautifulSoup(report.text, 'html.parser')
        assert report_html.select_one('form[data-document-export]')
        confirmation = report_html.select_one('input[name=summary_token]')
        form = csrf | {'template_name': 'ats_classic'}
        if confirmation:
            form.update(summary_confirmed='on', summary_token=confirmation['value'])
        exported = client.post(f'/generate/{draft_id}', data=form, follow_redirects=False)
        assert exported.status_code == 303, exported.text
        slug = exported.headers['location'].split('/')[-1]
        assert app.state.storage.load_application(slug)[3]['truth_lock_enabled']
        assert client.get(f'/download/{slug}/pdf').content.startswith(b'%PDF')
        assert client.get(f'/download/{slug}/docx').content.startswith(b'PK')
        assert '<html' in client.get(f'/download/{slug}/html').text
        saved = client.post('/job-search/job/save', data=csrf | keys | {'status': 'rejected'})
        assert saved.status_code == 200
        saved_search = client.post('/job-search/search', data=csrf | {'action': 'save', 'phrase': 'Junior DevOps Engineer',
                                   'seniorities': ['junior', 'mid'],
                                   'hide_rejected': True, 'providers': 'bezrobocie'})
        saved_id = BeautifulSoup(saved_search.text, 'html.parser').select_one('input[name=saved_id]')['value']
        rerun = client.post('/job-search/search', data=csrf | {'saved_id': saved_id})
        assert 'Search results (0)' in rerun.text and 'Synthetic Lab' in rerun.text  # in saved offers only
        assert bez.search.await_args.args[0].phrase == 'Junior DevOps Engineer'
        assert bez.search.await_args.args[0].seniorities == ['junior', 'mid']
        assert len(BeautifulSoup(rerun.text, 'html.parser').select('input[name=seniorities][checked]')) == 2


def test_search_selection_queues_only_visible_offers_and_reuses_import_and_export(monkeypatch):
    monkeypatch.setattr(TaskManager, 'start_worker', lambda *args: None)
    exporter = AsyncMock(return_value='synthetic-export')
    monkeypatch.setattr('app.services.batch.export_draft', exporter)
    app = main.create_app(main.get_settings())
    with TestClient(app) as client:
        login(client)
        csrf = {'csrf_token': client.cookies.get('csrf_token')}
        app.state.job_search.providers['bezrobocie'] = bez = provider()
        good = offer(seniority='junior')
        missing = offer(id='missing', detailUrl='https://bezrobocie.co/oferta/missing',
                        title='Offer without description', seniority='mid')
        ineligible = offer(id='ineligible', detailUrl='https://bezrobocie.co/oferta/ineligible',
                           title='Offer restricted to Germany', seniority='mid')
        excluded = offer(id='excluded', detailUrl='https://bezrobocie.co/oferta/excluded', seniority='senior')
        bez.search.return_value = ProviderPage([good, missing, ineligible, excluded])
        bez.details.side_effect = lambda candidate: candidate.model_copy(
            update={'description': None if candidate.key == missing.key else DESCRIPTION,
                    'work_countries': ['DE'] if candidate.key == ineligible.key else ['PL']})
        app.state.job_extractor.extract = AsyncMock(
            side_effect=lambda url: JobExtraction(source=url, extraction_method='manual_required'))
        found = client.post('/job-search/search', data=csrf | {'seniorities': ['junior', 'mid'], 'work_country': 'PL'})
        soup = BeautifulSoup(found.text, 'html.parser')
        batch_id = soup.select_one('#job-batch-form [name=batch_key]')['value']
        keys = [field['value'] for field in soup.select('[name=offer_keys][form=job-batch-form]')]
        assert len(keys) == 3
        excluded_key = next(k for k, v in app.state.job_search.batches[batch_id][1].offers.items() if v.key == excluded.key)
        path = '/job-search/generate'
        data = csrf | {'batch_key': batch_id}
        assert client.post(path, data={'batch_key': batch_id, 'offer_keys': keys}).status_code == 403
        assert client.post(path, data=data).status_code == 422
        assert client.post(path, data=data | {'offer_keys': keys * 4}).status_code == 422
        assert client.post(path, data=data | {'offer_keys': [keys[0], excluded_key]}).status_code == 422
        manager = app.state.task_manager
        assert not manager.activity_for()['queued_tasks']
        created = client.post(path, data=data | {'offer_keys': keys}, follow_redirects=False)
        assert created.status_code == 303, created.text
        view = created.headers['location']
        repeat = client.post(path, data=data | {'offer_keys': keys[::-1]}, follow_redirects=False)
        assert repeat.headers['location'] == view
        task = manager.get_task(view.split('/')[-2])
        assert set(task.payload['batch']['urls']) == {good.source_url, missing.source_url, ineligible.source_url}
        assert task.payload['batch']['allow_fallback'] is False
        bez.details.assert_not_awaited()
        app.state.job_search.batches.clear()  # No dependency on an in-memory search after admission.
        task.status = TaskStatus.RUNNING
        task.started_at = task.created_at
        manager._save_task(task)
        asyncio.run(manager._execute_task(task, app.state))
        done = manager.get_task(task.task_id)
        assert done.status == TaskStatus.COMPLETED
        items = {item['url']: item for item in done.result['items']}
        assert items[good.source_url]['status'] == 'completed'
        assert items[missing.source_url]['status'] == 'manual_required'
        assert items[ineligible.source_url]['status'] == 'failed'
        assert 'selected work country' in items[ineligible.source_url]['error']
        job, _ = app.state.storage.load_draft(items[good.source_url]['draft_id'])
        assert job.job_description == DESCRIPTION
        assert items[missing.source_url].get('draft_id') is None
        exporter.assert_awaited_once()
        assert exporter.await_args.kwargs['require_reliable_analysis']
        results = client.get(view, follow_redirects=False)
        assert results.status_code == 200 and 'Results for selected offers' in results.text
        assert 'Download PDF' in results.text and 'Could not import automatically' in results.text
