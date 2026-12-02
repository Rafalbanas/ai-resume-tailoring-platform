from itertools import takewhile
from typing import ClassVar
from urllib.parse import urlsplit

from bs4 import Tag

from app.services.job_extractors.base import (
    BaseExtractor,
    ExtractionCandidate,
    cleaned_soup,
    first_text,
    normalized_text,
)


class EmployerSectionsExtractor(BaseExtractor):
    """Extract posting sections, not the application form or other vacancies."""

    allow_generic_fallback = False
    path_prefix: ClassVar[str]
    container: ClassVar[str]
    company: ClassVar[str]
    required: ClassVar[frozenset[str]]
    optional: ClassVar[frozenset[str]] = frozenset()
    headings: ClassVar[dict[str, str]] = {}

    def matches(self, url: str) -> bool:
        path = urlsplit(url).path
        return super().matches(url) and path.startswith(self.path_prefix) and bool(path[len(self.path_prefix):].strip('/'))

    def extract(self, html: str) -> ExtractionCandidate:
        soup = cleaned_soup(html)
        role = first_text(soup, ('h1',))
        container = soup.select_one(self.container)
        if not role or not container:
            return ExtractionCandidate()
        sections = {}
        for heading in container.select('h2, h3, h4'):
            label = normalized_text(heading)
            key = label.rstrip(':').casefold()
            if key not in self.required | self.optional:
                continue
            blocks = takewhile(
                lambda node: node.name not in {'h2', 'h3', 'h4', 'a', 'form'}
                and node.find(['h2', 'h3', 'h4']) is None,
                (node for node in heading.next_siblings if isinstance(node, Tag)),
            )
            text = '\n'.join(filter(None, map(normalized_text, blocks)))
            if text:
                if key in sections:
                    return ExtractionCandidate(ambiguous=True)
                sections[key] = f'{self.headings.get(key, label)}\n{text}'
        if not self.required <= sections.keys():
            return ExtractionCandidate()
        return ExtractionCandidate(company=self.company, role=role, job_description='\n\n'.join(sections.values()))


class DagmaExtractor(EmployerSectionsExtractor):
    domains = ('join.dagma.eu',)
    path_prefix = '/pl/offer/'
    container = '.offer'
    company = 'DAGMA IT'
    required = frozenset({'twoje zadania', 'nasze oczekiwania'})
    optional = frozenset({'mile widziane'})


class AllstarsitExtractor(EmployerSectionsExtractor):
    domains = ('allstarsit.com',)
    path_prefix = '/job-posts/'
    container = '.card-job-post-content-bottom'
    company = 'ALLSTARSIT'
    required = frozenset({'required skills', 'scope of work'})
    headings = {'scope of work': 'RESPONSIBILITIES'}
