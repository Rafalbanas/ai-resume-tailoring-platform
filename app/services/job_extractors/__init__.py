import logging
from urllib.parse import urlsplit, urlunsplit

import httpx

from app.core.config import Settings
from app.models.job import JobExtraction
from app.services.job_extractors.base import BaseExtractor, ExtractionCandidate
from app.services.job_extractors.deadline import html_deadlines, same_posting
from app.services.job_extractors.eldorado import EldoradoExtractor
from app.services.job_extractors.employer_sites import AllstarsitExtractor, DagmaExtractor
from app.services.job_extractors.fetcher import JobFetchError, SafeHttpFetcher
from app.services.job_extractors.generic import GenericHtmlExtractor
from app.services.job_extractors.jsonld import JsonLdExtractor
from app.services.job_extractors.justjoin import JustJoinExtractor
from app.services.job_extractors.nofluff import NoFluffExtractor
from app.services.job_extractors.playwright_renderer import BrowserRenderError, SafePlaywrightRenderer
from app.services.job_extractors.pracuj import PracujExtractor
from app.services.job_extractors.security import UnsafeUrlError
from app.services.job_extractors.theprotocol import TheProtocolExtractor, UnsupportedBrowserError
from app.services.job_extractors.workday import WorkdayExtractor

logger = logging.getLogger(__name__)


def canonical_job_url(url: str) -> str:
    """Map the known NFJ entrypoint alias; preserve the offer path and parameters."""
    try:
        parts = urlsplit(url)
        if (parts.hostname or '').casefold() != 'entrypoint-prod.nofluffjobs.com' or parts.username or parts.password:
            return url
        if parts.scheme.casefold() not in {'http', 'https'}:
            return url
        port = f':{parts.port}' if parts.port is not None else ''
        return urlunsplit((parts.scheme, 'nofluffjobs.com' + port, parts.path, parts.query, parts.fragment))
    except ValueError:
        return url  # The existing URL guard reports malformed or unsafe addresses.


class JobExtractorService:
    def __init__(self, settings: Settings):
        self.max_description_chars = settings.max_job_description_chars
        self.fetcher = SafeHttpFetcher(
            timeout_seconds=settings.job_fetch_timeout_seconds,
            max_bytes=settings.job_fetch_max_bytes,
            max_redirects=settings.job_fetch_max_redirects,
        )
        self.playwright_enabled = settings.job_fetch_playwright_enabled
        self.renderer = SafePlaywrightRenderer(
            guard=self.fetcher.guard,
            timeout_seconds=settings.job_fetch_timeout_seconds,
            max_bytes=settings.job_fetch_max_bytes,
            max_redirects=settings.job_fetch_max_redirects,
        )
        self.jsonld = JsonLdExtractor()
        self.adapters: tuple[BaseExtractor, ...] = (
            JustJoinExtractor(),
            NoFluffExtractor(),
            WorkdayExtractor(),
            PracujExtractor(),
            TheProtocolExtractor(),
            EldoradoExtractor(),
            DagmaExtractor(),
            AllstarsitExtractor(),
        )
        self.generic = GenericHtmlExtractor()

    def _extract_html(self, url: str, html: str) -> tuple[ExtractionCandidate, str]:
        adapter = next((candidate for candidate in self.adapters if candidate.matches(url)), None)
        structured = self.jsonld.extract(html)
        if structured.ambiguous:
            return structured, "manual_required"
        if adapter and adapter.prefer_over_jsonld:
            extracted = adapter.extract(html)
            if extracted.usable:
                extracted.company = extracted.company or structured.company
                extracted.role = extracted.role or structured.role
                self._attach_deadline(extracted, structured, html, adapter)
                return extracted, "html"
        if structured.usable:
            if isinstance(adapter, PracujExtractor):
                cleaned = adapter.extract_text(structured.job_description)
                if cleaned.usable:
                    cleaned.company, cleaned.role = structured.company, structured.role
                    self._attach_deadline(cleaned, structured, html, adapter)
                    return cleaned, "jsonld"
                # A plain JobPosting description without section labels is still
                # useful; it is supplied by the publisher, not the full page UI.
            self._attach_deadline(structured, structured, html, adapter)
            return structured, "jsonld"
        extracted = adapter.extract(html) if adapter else self.generic.extract(html)
        if not extracted.usable and adapter and adapter.allow_generic_fallback:
            extracted = self.generic.extract(html)
        self._attach_deadline(extracted, structured, html, adapter)
        return extracted, "html"

    @staticmethod
    def _attach_deadline(candidate, structured, html, adapter):
        dates = html_deadlines(html, justjoin=isinstance(adapter, JustJoinExtractor))
        matching = same_posting(candidate, structured)
        if matching and structured.offer_valid_until:
            dates.add(structured.offer_valid_until)
        candidate.deadline_conflict = len(dates) > 1 or (matching and structured.deadline_conflict)
        candidate.offer_valid_until = next(iter(dates)) if len(dates) == 1 and not candidate.deadline_conflict else None

    def _result(self, candidate: ExtractionCandidate, source: str, method: str, *, page_html='', pasted='') -> JobExtraction:
        from bs4 import BeautifulSoup

        from app.services.offer_salary import extract_offer_salary
        from app.services.recruitment_ai import ai_restrictions
        # Application declarations often live outside the job description.
        # Keep them out of the model's evidence and qualification scoring.
        blocks = [candidate.job_description, pasted]
        if page_html:
            soup = BeautifulSoup(page_html, 'html.parser')
            blocks.extend(node.get_text(' ', strip=True) for node in soup.select(
                'label, legend, p, li, [role="checkbox"], form small, form .description'))
        notice = '\n'.join(ai_restrictions('\n'.join(blocks)))[:3000]
        if candidate.ambiguous or len(candidate.role) > 150 or len(candidate.company) > 150 or len(candidate.job_description) > self.max_description_chars:
            return JobExtraction(source=source, extraction_method="manual_required", recruitment_notice=notice)
        return JobExtraction(
            recruitment_notice=notice,
            company=candidate.company[:150],
            role=candidate.role[:150],
            job_description=candidate.job_description[: self.max_description_chars],
            offer_valid_until=candidate.offer_valid_until,
            salary_range=extract_offer_salary(candidate.job_description),
            source=source,
            extraction_method=method,
        )

    async def extract(self, url: str) -> JobExtraction:
        url = canonical_job_url(url)
        source = url
        adapter = next((candidate for candidate in self.adapters if candidate.matches(url)), None)
        metadata = None
        failure_reason = "description_unavailable"
        if isinstance(adapter, EldoradoExtractor):
            try:
                candidate = await adapter.fetch_remote(
                    url,
                    guard=self.fetcher.guard,
                    timeout=self.fetcher.timeout_seconds,
                    transport=self.fetcher.transport,
                )
                if candidate and candidate.usable:
                    metadata = candidate
            except UnsafeUrlError:
                return JobExtraction(source=url, extraction_method="manual_required", failure_reason="unsafe_url")
            except Exception:
                logger.info("Eldorado remote extraction failed", extra={"stage": "job_fetch_eldorado"})

        try:
            page = await self.fetcher.fetch(url)
            source = page.url
            candidate, method = self._extract_html(page.url, page.html)
            if candidate.usable or candidate.ambiguous:
                return self._result(candidate, source, method, page_html=page.html)
        except UnsafeUrlError:
            return JobExtraction(source=url, extraction_method="manual_required", failure_reason="unsafe_url")
        except UnsupportedBrowserError:
            failure_reason = "unsupported_browser"
        except JobFetchError as exc:
            cause = exc.__cause__
            if isinstance(cause, httpx.HTTPStatusError) and cause.response.status_code in {403, 429}:
                failure_reason = "blocked"
            elif isinstance(cause, (httpx.TimeoutException, TimeoutError)):
                failure_reason = "timeout"
            else:
                failure_reason = "fetch_failed"
            logger.info("Static job page fetch failed", extra={"stage": "job_fetch"})

        if self.playwright_enabled:
            try:
                page = await self.renderer.render(url)
                source = page.url
                if failure_reason not in {"blocked", "unsupported_browser"}:
                    failure_reason = "description_unavailable"
                candidate, _ = self._extract_html(page.url, page.html)
                if candidate.usable or candidate.ambiguous:
                    return self._result(candidate, source, "playwright", page_html=page.html)
            except UnsupportedBrowserError:
                failure_reason = "unsupported_browser"
            except (UnsafeUrlError, BrowserRenderError):
                logger.info("Browser job page extraction failed", extra={"stage": "job_fetch_browser"})
        if metadata:
            return self._result(metadata, source, "manual_required")
        return JobExtraction(source=source, extraction_method="manual_required", failure_reason=failure_reason)


__all__ = ["JobExtractorService"]
