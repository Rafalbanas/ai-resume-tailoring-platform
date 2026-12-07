# Job Search

The private workspace can search external job boards without sending them profile or CV
data. Search results are informational, and clicking **Analyze & Tailor CV** prepares
the normal **New match** form. Review the imported details and click **Analyze job**.
Existing model selection, evidence checks, summary review, Truth Lock and exports
continue to apply. Marking a job **Applied** is a local note, not an application.

Select more than one **Experience level** (for example, **Junior** and **Mid**).
The filters for the next search are shown as removable chips. Use the date
shortcuts or enter a custom number of days, then click **Search jobs** to apply
the changes. **Reset to defaults** starts a fresh search form.

To prepare CVs for several offers, tick up to 10 results and click **Generate
selected CVs** beneath the list. Load additional results before ticking offers:
paging or running another search clears the selection. The queue uses automatic model
selection without fallback and the ATS Classic template. Once finished, the
batch page shows PDF/DOCX links, analyses to review, and any offers that could
not be imported. A missing description or required confirmation does not
produce an automatic export. This does not submit job applications.

[Desktop screenshot](images/job-search-desktop.webp) · [Mobile screenshot](images/job-search-mobile.webp)
(synthetic listings and profile).

```mermaid
flowchart LR
    UI[Job Search · Jinja] --> ROUTE[Authenticated routes · CSRF]
    ROUTE --> SERVICE[JobSearchService]
    SERVICE --> REG[Provider registry]
    REG --> B[bezrobocie.co]
    REG --> E[CzyJestEldorado]
    B & E --> HTTP[Allowlisted MCP · HTTPX]
    HTTP --> N[Normalize · validate · deduplicate]
    N --> R[Local filters and evidence ranking]
    CV[Private profile and Skills Bank] --> R
    R --> UI
    ROUTE --> LOCAL[Account-local JSON · saved offers and searches]
    UI -->|select one| HANDOFF[Review prefilled New match]
    HANDOFF --> ANALYSIS[Existing match and CV pipeline]
    ANALYSIS --> LOCK[Truth Lock · editor · confirmation]
    LOCK --> EXPORT[PDF · DOCX · HTML]
```

## Configure and run

Add these values to the app's private `.env` (Docker Compose already supplies it to
the app). For local development, follow the normal [quick start](quickstart.md).

```dotenv
BEZROBOCIE_MCP_ENABLED=true
BEZROBOCIE_MCP_URL=https://bezrobocie.co/api/mcp/public
ELDORADO_MCP_ENABLED=true
```

Start the app normally; open **Job Search → Job Providers settings → Test connection**.
For bearer mode change the URL to `https://bezrobocie.co/api/mcp` and inject
`BEZROBOCIE_MCP_TOKEN` on the server. Use the provider's own account settings and only
the `offers:read` scope where selectable. Do not copy the token into chat, screenshots,
shell arguments, commits or a ConfigMap. CVTailor does not create, refresh or manage
OAuth credentials. A failed bearer request does not silently switch to the public endpoint.

For production K3s set the nonsecret flags and URL in `cvtailor-config` using the
normal reviewed deployment process. For bearer mode the app reads optional Secret
`cvtailor-job-providers`, key `bezrobocie-mcp-token`. Use your approved secret
management process to populate it (or `kubectl create secret generic
cvtailor-job-providers --namespace cvtailor-prod
--from-file=bezrobocie-mcp-token=/private/path/to/token`, where the protected file
contains the token alone without a newline). The application's environment is read
at startup. Do not add the token to document/browser workers. No provider is enabled
by default; the demo runtime does not make these calls.

## Provider contracts

Verification on 2026-12-04:

| Provider | Verified live | Limit / pagination |
|---|---|---|
| [bezrobocie.co public](https://bezrobocie.co/mcp) | JSON Streamable HTTP `2025-03-26`, no session ID; `tools/list`, `search_jobs` (`items`) and `get_job` (`id`, `includeDescription`) | Documentation: 10 results, 20 tool calls/min, no pagination |
| bezrobocie.co bearer | `401` without credentials; with an injected token: `tools/list`, two pages of `search_jobs` (20 rows each, distinct IDs), and `get_job` with full description | Documentation: 60 tool calls/min, cursor pagination. CVTailor only sends a cursor if the tool advertises it and the preceding response provides one |
| [CzyJestEldorado](https://czyjesteldorado.pl/) | `/_mcp` negotiated `2025-03-26` with session ID. `tools/list` advertised `search_jobs` with `phrase`, `sortOrder`, `minSalary`, `workModes`, `contractTypes`, `workloadTypes`, `seniority`, `postedWithin`; search returned `jobs` | Up to 50 results and no pagination, as documented in its live tool description. The single-URL importer still supports MCP lookup by `#ID` through the shared client |

Public bezrobocie tests found that the server lists profile and application tools too.
CVTailor ignores those tools, even if they are visible or authorized. It passes
`useMyProfile: false` to its search tool. Eldorado advertises only `search_jobs`.
Its live `#493426` response (PAS-X MES L2 Support Engineer, ALGOTEQUE Innovation Hub)
had neither a full description nor an external posting URL, in either response envelope.
The Eldorado page returned HTTP 403 to the application. The same posting in
bezrobocie.co matched employer, title, publication timestamp, mode and technology;
its `get_job` returned the complete description and the No Fluff Jobs source URL.
The existing No Fluff Jobs extractor also recovered the full text directly.

Search merges metadata from unique cross-posts already present in the results
and records which provider contributed each field. It matches either an explicit
posting link plus consistent title/employer, or exact title/employer plus a
sub-second publication timestamp, compatible cities, shared work mode and
technology. Ambiguous peers are left separate. Known salary ranges retain their
individual tax basis and contract. The Sources disclosure shows both links and
field provenance when several records contributed.

On selection, CVTailor prefers a full MCP description when available. It can recover a
strictly matching posting using enabled bezrobocie.co, then use an existing source
portal extractor or the selected offer URL. It never uses a similar title alone.
Repeated or concurrent lookups share a bounded per-account cache (up to 10 minutes
for successful lookups, 15 seconds for provider failures). Newly verified metadata
is used in subsequent searches and saved-result views during that window. No detail
requests are made for every result. If all allowed paths fail, New match opens with
metadata only and asks for the full description, not portal tags.

## Behavior and limits

- Provider results can be truncated. Use narrower searches for complete coverage of a
  subject. Search title/keywords are passed to selected providers; profile data is not.
- `POST /api/v1/job-search` takes a `JobSearchQuery` JSON body, requires an authenticated
  session and `X-CSRF-Token`, and returns results and provider notices. If `has_next`
  is true, call again with the same JSON and `?previous_id=<batch_id>` to continue.
  The HTML UI exposes the same continuation without displaying provider cursors.
- Use `seniorities`, for example `["junior", "mid"]`, to match any selected level.
  An empty list means no level filter. Legacy JSON and saved searches with a
  single `seniority` still work. Eldorado accepts the list natively; with
  multiple levels, bezrobocie.co results are filtered locally from its bounded
  result set instead of making a separate provider call for every level.
- Some filters use verified native parameters; the rest apply only to fetched offers.
  The local UI labels unknown fields separately from known mismatches. Salary
  threshold tests whether disclosed monthly PLN figures can reach it. Unknown periods
  or unmatched contract bands are not treated as zeros. Without a selected
  contract, salary sorting only uses the provider's nominal summary. With a
  contract, gross, net and unknown tax bases are sorted in separate groups.
- Work modes and comma-separated locations are OR filters within each group.
  Radius is straight-line distance around each named city; it is not driving
  distance. The default work country is `PL` and can be changed or cleared.
  **Include remote jobs regardless of location** bypasses only city and radius;
  offers explicitly restricted to other countries are excluded. Undisclosed
  work-country eligibility is listed separately, not called a confirmed match.
  Providers' search results often omit this field; bezrobocie details can expose
  it even for postings without cities. The published country is a work-location
  signal, not a check of residence, tax or work-permit eligibility.
- Verified native filters: Eldorado accepts a `workModes` array but no city or
  radius parameters; bezrobocie accepts one `workplace`, one `city` and one
  `radiusKm`. For mixed searches with the remote option, a dedicated first-page
  remote query does not send city/radius, and the main query preserves the local
  branch. Multiple cities are checked locally against bounded results. Neither
  branch guarantees exhaustive coverage; continuation follows the main query.
- The offline Polish city index is derived from [GeoNames `cities500`](https://download.geonames.org/export/dump/)
  (2026-12-04, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)).
  It keeps Polish populated-place names and coordinates, with no external geocoding
  calls. Regenerate with `python scripts/refresh_job_cities.py cities500.zip`.
  Uncovered or ambiguous cities are not assigned a guessed distance.
- Matching compares job tags against eligible Skills Bank entries and looks for
  related profile roles. Location, working mode, level, and salary choices are
  per-search filters, not inferred candidate facts. It is not ATS scoring. Examples
  of search phrases: Application Support Engineer, Production Support Engineer,
  Technical Support Engineer, IT Systems Administrator, Cloud Support Engineer,
  Junior DevOps Engineer.
- Sources are retained when offers share an ID or satisfy the cross-provider
  identity checks. An outage never expires an offer. Explicit expiry or
  inactivity can block import; undisclosed expiration is unknown.
- Saved offers, recorded statuses, saved searches and bounded seen IDs are in
  `job-search.json` in the account's data directory. Search batches/import handoffs
  expire after 30 minutes and are in-process, not durable. Pagination stops after
  eight pages or 150 aggregated offers.
- The MCP client has a fixed endpoint allowlist, no redirects or ambient proxies,
  response-size and total-time limits, bounded concurrency/calls, and a single retry
  on temporary gateway errors. The transport supports JSON and bounded, finite SSE
  responses; no persistent SSE listener is used. It never gives MCP tools to an LLM.

## Add a provider

Implement `JobProvider` (`probe`, `search`, `details`) and normalize verified fields to
`JobOffer`/`ProviderPage`. Add the ID and registration, explicitly permit the trusted
endpoint and read-only tool set, and test discovery and result mapping with synthetic
fixtures. Keep credentials server-side and reuse the existing analysis form for import.

## Verification

- CI tests use mocked providers and synthetic accounts. The workflow test searches
  with one source down, saves a rejection and reruns the saved search, then checks
  that a selected offer reaches the existing analysis and Truth Lock export
  (PDF, DOCX and HTML).
- Live public smoke checks covered both providers, Eldorado lookup by `#ID`, and
  a bezrobocie.co offer exposing separate gross UoP and net B2B bands. The live
  Bearer test covered discovery, pagination and one details lookup; it did not
  call profile or application tools.
- Screenshots were captured locally with Playwright, using synthetic data. The
  mobile viewport was 390 px wide and had no horizontal page overflow.
