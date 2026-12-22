from playwright.sync_api import expect

from tests.test_job_form_ui import job_page as job_page


def test_pasted_restriction_prevents_submission_and_offers_manual_mode(job_page):
    page, errors = job_page
    page.locator('#company').fill('Example')
    page.locator('#role').fill('Engineer')
    page.locator('#job-description').fill('Requirements: Linux and SSH.\nNie używaj AI podczas rekrutacji.')
    expect(page.locator('#recruitment-notice')).to_be_visible()
    page.locator('#submit').click()
    expect(page.locator('[name=policy_reviewed]')).to_be_focused()
    page.locator('#manual-cv').click()
    expect(page.locator('#pasted-cv')).to_be_visible()
    expect(page.locator('#recruitment-notice')).to_be_hidden()
    assert not errors


def test_application_declaration_pauses_automatic_url_submission(job_page):
    page, errors = job_page
    page.route('**/api/extract-job-url', lambda route: route.fulfill(json={
        'company': 'Example', 'role': 'Engineer', 'extraction_method': 'html',
        'job_description': 'Requirements: Windows and Linux user support.',
        'recruitment_notice': 'Do not use AI to write an application.',
    }))
    page.locator('#job-description').fill('')
    page.locator('#job-url').fill('https://example.org/career')
    page.locator('#submit').click()
    expect(page.locator('#recruitment-notice')).to_be_visible()
    expect(page.locator('#submit')).to_be_enabled()
    expect(page.locator('[name=policy_reviewed]')).not_to_be_checked()
    assert not errors
