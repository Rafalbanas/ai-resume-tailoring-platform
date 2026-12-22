"""Use the normal queued mock analysis, draft validation, editor and downloads."""
import io
import re
import time
import zipfile

import pytest
from bs4 import BeautifulSoup
from docx import Document
from fastapi.testclient import TestClient
from pypdf import PdfReader

from app.models.candidate import Experience, Project
from tests.test_recording_demo import sign_in


@pytest.mark.parametrize(('fields', 'expected'), [
    ({'current': True, 'end': '2024-11'}, 'Apr 2023 – Nov 2024'),
    ({'end': 'Present'}, 'Apr 2023 – Present'),
    ({'is_current': True}, 'Apr 2023 – Present'),
    ({'current': False, 'end': 'Present'}, 'Apr 2023'),
    ({}, 'Apr 2023')])
def test_end_date_precedence(fields, expected):
    assert Experience(company='Example A', title='Support', start='Apr 2023', **fields).display_dates == expected


def test_one_off_evidence_is_not_routine(profile):
    from app.models.resume import ResumeBullet
    from app.services.cv_content_policy import reviewable_bullet
    from app.services.fact_catalog import FactCatalog
    from app.services.professional_summary import employment_scope_issue
    fact = 'In one diagnostic task, used Wireshark to inspect packets.'
    profile.experience[0].facts = [fact]
    ids = ['experience:0:fact:0']
    unsafe = 'Routinely used Wireshark to inspect packets.'
    entries = FactCatalog(profile).valid(ids)
    assert employment_scope_issue(unsafe, entries, profile)
    assert not reviewable_bullet(ResumeBullet(text=unsafe, source_fact_ids=ids), profile)
    assert reviewable_bullet(ResumeBullet(text=fact, source_fact_ids=ids), profile)


@pytest.mark.parametrize(('fact', 'detailed'), [
    ('Diagnosed Linux issues using SSH, systemd and logs.', True),
    ('Diagnosed Linux issues using SSH and logs.', False),
    ('Diagnosed Linux issues using SSH and logs without systemd.', False)])
def test_specific_skill_label_round_trips_only_with_evidence(profile, tmp_path, fact, detailed):
    from tests.test_skills_bank import bank, skill
    profile.summary_facts = [fact]
    source = skill('Linux')
    source.cv_wording = 'Linux troubleshooting'
    store = bank(tmp_path, profile, [source])
    wording = store.wording(source)
    assert ('(SSH, systemd, logs)' in wording) == detailed
    assert store.find(wording) == source


def test_older_role_can_supply_more_relevant_evidence_without_borrowing(profile):
    from app.models.job import JobRequest
    from app.models.resume import TailoredResume
    from app.services.fact_validator import FactValidator
    profile.experience.extend([Experience(company='Earlier example', title='Technician',
        start='2020-04', end='2021-11', facts=[
            'Prepared invoices.', 'Diagnosed VPN and DNS connectivity issues.',
            'Documented Windows troubleshooting procedures.', 'Supported Microsoft 365 and Active Directory.'])])
    job = JobRequest(company='Example', role='Technical Support Engineer',
                     job_description='Requirements\nVPN, DNS, Windows, Active Directory, Microsoft 365 and documentation.')
    draft = TailoredResume(headline='Support', professional_summary='', core_skills=[], experience=[])
    result = FactValidator(profile).validate(draft, job).resume
    newer, older = result.experience
    assert newer.company == profile.experience[0].company and older.company == 'Earlier example'
    assert all('VPN' not in b.text for b in newer.bullets)
    assert len(older.bullets) > len(newer.bullets)
    assert any('VPN' in b.text for b in older.bullets)
    assert all('invoices' not in b.text for b in older.bullets)


def generate(client):
    sign_in(client)
    form = {'csrf_token': client.cookies.get('csrf_token')}
    task = client.post('/analyze', headers={'accept': 'application/json'}, data=form | {
        'company': 'Example Network Services', 'role': 'Technical Support Engineer',
        'job_description': ('Requirements\nTier 2 application support, network diagnostics (VPN, DNS, DHCP), '
                            'Windows, Active Directory, Microsoft 365, Linux and incident documentation.'),
        'llm_provider': 'mock'})
    assert task.status_code == 202, task.text
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        status = client.get(task.json()['status_url']).json()
        if status['status'] in {'completed', 'failed', 'cancelled'}:
            break
        time.sleep(0.1)
    assert status['status'] == 'completed', status.get('error')
    url = status['result']['redirect_url']
    review = BeautifulSoup(client.get(url).text, 'html.parser').select_one('input[name="summary_token"]')
    if review:
        form.update(summary_token=review['value'], summary_confirmed='on')
    response = client.post(url.replace('/analysis/', '/generate/'), data=form, follow_redirects=False)
    assert response.status_code == 303, response.text
    return response.headers['location'].split('/')[-1]


def outputs(client, slug):
    def download(fmt):
        response = client.get(f'/download/{slug}/{fmt}')
        assert response.status_code == 200, (fmt, response.status_code)
        return io.BytesIO(response.content)
    def text(html):
        return BeautifulSoup(html, 'html.parser').get_text(' ', strip=True)
    pdf = ' '.join(page.extract_text() for page in PdfReader(download('pdf')).pages)
    doc = ' '.join(p.text for p in Document(download('docx')).paragraphs)
    with zipfile.ZipFile(download('zip')) as archive:
        zipped = text(archive.read(next(n for n in archive.namelist() if n.endswith('.html'))))
    response = client.get('/edit/' + slug)
    assert response.status_code == 200
    return [text(response.text), pdf, doc, text(download('html').read()), zipped]


def test_network_support_generation_and_all_downloads(profile):
    import app.main as main
    settings = main.get_settings()
    profile.experience = [
        Experience(company='Example A', title='Support technician', start='Apr 2023', end='2024-11',
                   current=True, facts=['Provides Tier 2 technical support for partners.']),
        Experience(company='Example B', title='Lab assistant', start='2022-01', current=True,
                   facts=['Documented VPN diagnostics on Linux.'])]
    profile.projects = [Project(name='Support lab', description='Investigated Linux network incidents.',
                                facts=['Tested Linux deployment.', 'Tested Linux deployment.'])]
    settings.master_profile_path.write_text(profile.model_dump_json())
    with TestClient(main.create_app(settings)) as client:
        slug = generate(client)
        for value in outputs(client, slug):
            value = re.sub(r'\s+', ' ', value)
            assert 'Apr 2023 – Nov 2024' in value and 'Jan 2022 – Present' in value
            section = value[value.index('Apr 2023 – Nov 2024'):]
            assert section.index('Provided Tier 2') < section.index('Example B') < section.index('Documented VPN')
            assert value.count('Tested Linux deployment.') <= 1
