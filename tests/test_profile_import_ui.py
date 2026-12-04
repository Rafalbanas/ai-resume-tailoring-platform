import os
import socket
from pathlib import Path
from threading import Thread
from time import monotonic

import uvicorn
from playwright.sync_api import expect, sync_playwright

import app.main as main


def test_mobile_profile_import_in_real_browser():
    settings = main.get_settings()
    settings.master_profile_path.unlink()
    settings.skills_path.unlink()
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    sock.listen()
    url = f'http://127.0.0.1:{port}'
    settings.base_url = url
    app = main.create_app(settings)
    server = uvicorn.Server(uvicorn.Config(app, lifespan='on', log_level='error'))
    thread = Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True)
    thread.start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={'width': 390, 'height': 844}, is_mobile=True, has_touch=True)
            page.goto(url + '/login', wait_until='networkidle')
            page.locator('[name=username]').fill('audit-tests')
            page.locator('[name=password]').fill('isolated-test-password')
            page.locator('button[type=submit]').first.click()
            page.wait_for_url('**/profile/import')
            expect(page.get_by_role('heading', name='Build your profile')).to_be_visible()
            assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
            artifacts = Path(path) if (path := os.environ.get('PROFILE_IMPORT_TEST_ARTIFACTS')) else None
            if artifacts:
                artifacts.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(artifacts / 'profile-import-mobile.png'))
            started = monotonic()
            fixture = Path(__file__).parent / 'fixtures/profile_import/en.txt'
            page.locator('input[type=file]').set_input_files(fixture)
            page.locator('#import-provider').select_option('mock')
            page.get_by_role('button', name='Extract my CV').click()
            page.wait_for_url('**/profile/import/*')
            expect(page.get_by_role('heading', name='Review your profile')).to_be_visible(timeout=15000)
            page.get_by_text('Skills & evidence', exact=True).click()
            window_skill = page.locator('.import-item').filter(has_text='Name: Windows Server').first
            window_skill.get_by_role('checkbox').check()
            window_skill.get_by_label('Confirmed level').select_option('hands_on')
            page.get_by_role('button', name='Preview selected changes').click()
            expect(page.get_by_role('heading', name='Confirm profile changes')).to_be_visible()
            assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
            if artifacts:
                page.set_viewport_size({'width': 1366, 'height': 950})
                page.screenshot(path=str(artifacts / 'profile-import-review.png'), full_page=True)
            page.get_by_role('button', name='Confirm and save profile').click()
            expect(page.get_by_role('heading', name='Your profile is ready')).to_be_visible()
            expect(page.get_by_role('link', name='Find matching jobs')).to_have_attribute('href', '/job-search')
            assert app.state.skills_bank.find('Windows Server').verified
            if artifacts:
                print(f'Synthetic browser time (automated, mock): {monotonic() - started:.1f} s')
                page.screenshot(path=str(artifacts / 'profile-import-ready.png'))
            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=10)
