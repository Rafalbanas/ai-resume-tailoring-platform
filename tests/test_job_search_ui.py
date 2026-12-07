import socket
from threading import Thread
from types import SimpleNamespace
from unittest.mock import AsyncMock

import uvicorn
from playwright.sync_api import expect, sync_playwright

import app.main as main
from app.services.job_providers import ProviderPage, normalize
from tests.test_job_search import DESCRIPTION, offer, provider


def test_job_search_multiple_filters_and_cross_source_handoff_in_browser():
    settings = main.get_settings()
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    sock.listen()
    base = f'http://127.0.0.1:{port}'
    settings.base_url = base
    app = main.create_app(settings)
    server = uvicorn.Server(uvicorn.Config(app, lifespan='on', log_level='error'))
    thread = Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True)
    thread.start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={'width': 390, 'height': 850})
            page.goto(base + '/login', wait_until='networkidle')
            page.locator('[name=username]').fill('audit-tests')
            page.locator('[name=password]').fill('isolated-test-password')
            page.locator('button[type=submit]').first.click()
            page.wait_for_url(base + '/')
            title = 'Synthetic MES Support Engineer'
            remote = offer(title=title, seniority='junior', workplace='remote', cities=['Gdańsk'], technologies=['MES'],
                           publishedAt='2026-12-02T15:02:59.186Z')
            hybrid = offer(id='hybrid', detailUrl='https://bezrobocie.co/oferta/hybrid',
                           title='Hybrid Support', seniority='mid', workplace='hybrid', cities=['Sosnowiec'])
            foreign = offer(id='foreign', detailUrl='https://bezrobocie.co/oferta/foreign',
                            title='Foreign Support', workplace='remote').model_copy(update={'work_countries': ['DE']})
            eld = normalize({'url': 'https://czyjesteldorado.pl/praca/493426-synthetic', 'title': title,
                             'company': remote.company, 'keywords': ['MES'], 'work_modes': ['remote'],
                             'cities': ['Gdańsk'], 'posted_at': '2026-12-02T15:02:59Z'}, 'eldorado')
            bez = provider()
            bez.search.return_value = ProviderPage([remote, hybrid, foreign])
            bez.details.return_value = remote.model_copy(update={'description': DESCRIPTION, 'work_countries': ['PL']})
            app.state.job_search.providers.update(
                bezrobocie=bez, eldorado=SimpleNamespace(caps=bez.caps, search=AsyncMock(return_value=ProviderPage([eld]))))
            page.goto(base + '/job-search')
            keywords = page.get_by_label('Job title / keywords')
            keywords.fill('X' * 160)
            expect(page.get_by_role('button', name='Remove filter: Keywords:', exact=False)).to_be_visible()
            assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
            keywords.fill('')
            page.get_by_label('Cities').fill('Katowice, Kraków')
            page.get_by_label('Radius (km)').fill('25')
            page.get_by_role('checkbox', name='Remote', exact=True).check()
            page.get_by_role('checkbox', name='Hybrid', exact=True).check()
            page.get_by_role('checkbox', name='Junior', exact=True).check()
            page.get_by_role('checkbox', name='Mid', exact=True).check()
            page.get_by_role('checkbox', name='Senior', exact=True).check()
            page.get_by_role('button', name='Remove filter: Senior', exact=True).click()
            expect(page.get_by_role('checkbox', name='Senior', exact=True)).not_to_be_checked()
            page.get_by_role('button', name='Last 7 days').click()
            expect(page.get_by_label('Posted in the last N days')).to_have_value('7')
            page.get_by_role('button', name='Last 7 days').click()
            expect(page.get_by_label('Posted in the last N days')).to_have_value('')
            expect(page.get_by_label('Include remote jobs regardless of location')).to_be_checked()
            page.get_by_role('button', name='Search jobs').click()
            expect(page.get_by_role('heading', name='Search results (2)')).to_be_visible()
            expect(page.get_by_role('heading', name='Hybrid Support')).to_be_visible()
            expect(page.get_by_role('heading', name='Foreign Support')).to_have_count(0)
            card = page.locator('article').filter(has=page.get_by_role('heading', name=title))
            expect(card.get_by_text('Sources:', exact=False)).to_contain_text('CzyJestEldorado')
            generate = page.get_by_role('button', name='Generate selected CVs')
            expect(generate).to_be_disabled()
            page.locator('[name=offer_keys]').first.check()
            page.locator('[name=offer_keys]').last.check()
            expect(page.locator('[data-selection-count]')).to_have_text('2 selected')
            expect(generate).to_be_enabled()
            page.get_by_role('button', name='Clear selection').click()
            expect(generate).to_be_disabled()
            assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
            card.get_by_role('button', name='Analyze & Tailor CV').click()
            page.wait_for_url('**/?from_offer=*')
            expect(page.locator('#job-description')).to_have_value(DESCRIPTION)
            expect(page.get_by_text('Open the original offer')).to_have_count(0)

            app.state.task_manager.set_paused(True)
            page.goto(base + '/job-search')
            page.get_by_role('button', name='Search jobs').click()
            expect(page.locator('[name=offer_keys]')).to_have_count(2)
            for checkbox in page.locator('[name=offer_keys]').all():
                checkbox.check()
            page.get_by_role('button', name='Generate selected CVs').click()
            page.wait_for_url('**/tasks/*/view')
            expect(page.get_by_role('heading', name='Processing selected job offers')).to_be_visible()
            expect(page.get_by_role('button', name='Cancel remaining offers')).to_be_visible()
            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=10)
