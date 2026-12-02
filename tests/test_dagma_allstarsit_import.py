import pytest

from app.core.config import Settings
from app.services.job_extractors import JobExtractorService


@pytest.mark.parametrize(('url', 'selector', 'heading', 'labels', 'company'), [
    ('https://join.dagma.eu/pl/offer/193412', 'offer', 'h4',
     ('Twoje zadania:', 'Nasze oczekiwania:'), 'DAGMA IT'),
    ('https://www.allstarsit.com/job-posts/example', 'card-job-post-content-bottom', 'h3',
     ('Scope of work:', 'Required skills:'), 'ALLSTARSIT'),
])
def test_extract_employer_posting_sections_without_application_form(url, selector, heading, labels, company):
    extractor = JobExtractorService(Settings(_env_file=None))
    duties = 'Investigate network incidents and document the resolution for technical partners.'
    requirements = 'Experience providing customer support and troubleshooting applications on Windows.'
    html = (f'<h1>Example Support Engineer</h1><div class="{selector}">'
            f'<{heading}>{labels[0]}</{heading}><ul><li>{duties}</li></ul>'
            f'<{heading}>{labels[1]}</{heading}><ul><li>{requirements}</li></ul>'
            f'<{heading}>Application form</{heading}><form>Attach your CV</form>'
            '<p>Recruitment instructions</p></div>')
    result, method = extractor._extract_html(url, html)
    assert method == 'html' and result.usable
    assert (result.company, result.role) == (company, 'Example Support Engineer')
    assert duties in result.job_description and requirements in result.job_description
    assert 'Attach your CV' not in result.job_description and 'Recruitment instructions' not in result.job_description
    assert not extractor._extract_html(url, html.replace(labels[1], 'Other vacancies'))[0].usable
