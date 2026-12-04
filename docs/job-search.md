# Job Search

The private workspace can search external job boards without sending them profile or CV
data. Search results are informational, and clicking **Analyze & Tailor CV** prepares
the normal **New match** form. Review the imported details and click **Analyze job**.
Existing model selection, evidence checks, summary review, Truth Lock and exports
continue to apply. Marking a job **Applied** is a local note, not an application.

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
`useMyProfile: false` to its search tool. For Eldorado, which does not advertise an
MCP details tool, choosing a job invokes the existing URL importer.

## Behavior and limits

- Provider results can be truncated. Use narrower searches for complete coverage of a
  subject. Search title/keywords are passed to selected providers; profile data is not.
- `POST /api/v1/job-search` takes a `JobSearchQuery` JSON body, requires an authenticated
  session and `X-CSRF-Token`, and returns results and provider notices. If `has_next`
  is true, call again with the same JSON and `?previous_id=<batch_id>` to continue.
  The HTML UI exposes the same continuation without displaying provider cursors.
- Some filters use verified native parameters; the rest apply only to fetched offers.
  The local UI labels unknown fields separately from known mismatches. Salary
  threshold tests whether disclosed monthly PLN figures can reach it. Unknown periods
  or unmatched contract bands are not treated as zeros. Without a selected
  contract, salary sorting only uses the provider's nominal summary. With a
  contract, gross, net and unknown tax bases are sorted in separate groups.
- Matching compares job tags against eligible Skills Bank entries and looks for
  related profile roles. Location, working mode, level, and salary choices are
  per-search filters, not inferred candidate facts. It is not ATS scoring. Examples
  of search phrases: Application Support Engineer, Production Support Engineer,
  Technical Support Engineer, IT Systems Administrator, Cloud Support Engineer,
  Junior DevOps Engineer.
- Sources are retained when offers share an ID/URL or match a conservative
  cross-provider fingerprint. An outage never expires an offer. Explicit expiry or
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
