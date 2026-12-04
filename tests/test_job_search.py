import asyncio
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from bs4 import BeautifulSoup
from starlette.testclient import TestClient

import app.main as main
from app.models.job import JobExtraction
from app.models.job_search import JobSearchQuery
from app.services.job_mcp import BEZ_PRIVATE, BEZ_PUBLIC, MCPError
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
                                   'hide_rejected': True, 'providers': 'bezrobocie'})
        saved_id = BeautifulSoup(saved_search.text, 'html.parser').select_one('input[name=saved_id]')['value']
        rerun = client.post('/job-search/search', data=csrf | {'saved_id': saved_id})
        assert 'Search results (0)' in rerun.text and 'Synthetic Lab' in rerun.text  # in saved offers only
        assert bez.search.await_args.args[0].phrase == 'Junior DevOps Engineer'
