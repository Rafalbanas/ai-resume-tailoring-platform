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
from app.services.job_search import JobSearchService, deduplicate, filter_offer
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


async def test_handoff_does_not_analyze_eldorado_metadata_as_a_full_description():
    from types import SimpleNamespace

    service = JobSearchService(main.get_settings())
    eld = normalize({'url': 'https://czyjesteldorado.pl/praca/475875-synthetic',
                     'title': 'Application Support Engineer'}, 'eldorado')
    extract = AsyncMock(return_value=JobExtraction(
        source=eld.source_url, extraction_method='manual_required', job_description=DESCRIPTION,
    ))
    with pytest.raises(MCPError, match='complete offer description'):
        await service.prepare(eld, SimpleNamespace(extract=extract), 10_000)
    assert not service.imports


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
