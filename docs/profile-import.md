# Intelligent CV import and Quick Start

Sign in to your private CVTailor workspace. An unconfigured workspace opens the
import wizard automatically; an existing account can use **Profile → Import CV
into Master Profile**. The private workspace still needs a configured owner
login. This is not a public registration or BYOK service.

[Mobile upload](images/profile-import-mobile.webp) ·
[Desktop confirmation](images/profile-import-review.webp) ·
[Ready screen](images/profile-import-ready.webp). All screenshots use synthetic data.

1. Choose one PDF, DOCX or TXT, paste text, or create a minimal profile manually.
2. Select Ollama, Gemini or Mock. Confirm the processing location before sending
   text to a model server. The status shows actual queue and processing stages.
3. Check source quotes. Clear selections to skip, or correct values explicitly;
   corrections are your declarations, not quotes from the document. Clear items
   are preselected for bulk review. Approve an explicit level for each new skill
   you want to keep. Existing verified skill settings are preserved.
4. Preview the changes, resolve conflicts and confirm. Use **Find matching jobs**,
   **Analyze a job offer** or **Open Master Profile**. Job Search is optional.

## Architecture and reuse audit

| Existing component | Use in onboarding |
|---|---|
| Candidate models, profile loader, Skills Bank, `bootstrap_skills.py` | Retain standard profile and skill models. Use the existing Skills Bank validators and generate evidence from real catalog entries rather than copying the bootstrap script's curated skill mappings. |
| FactCatalog, fact retrieval and Truth Lock | Resolve valid owner-specific evidence IDs and reuse retrieval and Truth Lock after confirmation. Missing evidence is not inferred. |
| Custom CV Editor and processing worker | Reuse the isolated `reference` operation for PDF and DOCX. Do not create a Custom CV Editor record or ingest the document as a reference by default. |
| Ollama, Gemini, Mock and task manager | Reuse schema-constrained provider calls, quotas, document workers, token telemetry and the account queue. Choose exactly one provider; **no fallback**. Mock is a limited deterministic development mode. |
| Profile enrichment | Reuse the existing profile files and adopt a shared lock and durable recovery journal for paired writes. Existing evidence is validated against the prospective profile before commit. |
| Auth, CSRF and account routing | Use the same signed-session and mutation checks. The demo has no access to the owner's imports. |

```mermaid
flowchart TD
    U[Authenticated wizard] --> Q[Existing task manager]
    Q --> D[Isolated PDF and DOCX reader or local TXT decoder]
    D --> R[Remove detectable contact details and index source lines]
    R --> AI[Explicit Ollama, Gemini or Mock selection]
    AI --> V[Pydantic and exact source checks]
    V --> F[Private draft with source quotes]
    F --> H[Edit, review conflicts and explicitly confirm]
    H --> W[Lock, journal and validate]
    W --> MP[Master Profile and Skills Bank]
    MP --> J[FactCatalog, Job Search and job analysis]
    J --> T[Truth Lock and existing PDF, DOCX and HTML exports]
```

### Which workflow should I use?

- **Custom CV Editor:** edit or export a standalone CV without changing trusted profile data.
- **Initial profile import:** seed Master Profile and generate confirmed Skills Bank entries.
- **Incremental import:** add source-backed facts from another user-provided document.
  Existing facts are not removed just because the new document omits them. Ambiguous
  matches are skipped; known conflicts need an explicit choice.
- **Tailoring:** match a specific job and generate a new document using the saved
  profile. It is not a profile import, and it does not apply for jobs.

## Privacy, limits and recovery

- Ollama runs on the configured server, which is not necessarily local. Gemini
  sends minimized text to Google; no secret, original file or configured Master
  Profile is added to the model prompt. Name/address and contact patterns are
  removed where detectable, **not** guaranteed anonymization. Work history or
  identifying text in prose can remain. Review the provider before consenting.
- Temporary originals are removed after the extraction attempt. Drafts, quotes
  and undo snapshots expire after 24 hours and are cleaned by the worker and at
  startup. Use **Discard import** to remove a draft immediately. A provider call
  already in flight may finish, but later calls and draft publication stop.
- **Undo import** restores the prior pair only if neither document has changed
  since confirmation. Journal recovery restores the previous pair after an
  interrupted write. Keep normal private backups; do not copy draft or undo data
  into public bug reports. Backups have their own retention policy.
- PDF is limited to 30 pages and requires a text layer; image-only or damaged
  files can be replaced with pasted text. There is no OCR. Limit: 10 MB per
  upload (or the configured smaller limit), 48,000 characters, 1,600 text lines.
  TXT is UTF-8 (optional BOM) or UTF-16 with BOM.
- A literal quote is not proof of correct classification. Multi-column reading
  order, ambiguous employment changes, unsupported encodings and incomplete
  structured output can require review or manual input. Skill levels are never
  inferred from an unqualified technology list.
- Keep independent account directories and the existing single application
  runtime per account. Do not edit the profile files out of band during a review
  or deployment. `PROFILE_ONBOARDING_ENABLED=false` restores strict production
  startup validation and disables the wizard for the private owner.

## Test locally

```bash
pytest -q tests/test_profile_import.py tests/test_profile_import_ui.py tests/test_profile_enrichment.py
```

The browser test requires Chromium (`python -m playwright install chromium`).
Tests use synthetic documents and do not require API keys.

### Measurements

Local Ollama with `gemma4:12b-it-q4_K_M`, 8,192 context and 4,096 output token
budget. Each synthetic TXT used one call. Times cover extraction from prepared
text, not review time or end-to-end onboarding.

| Fixture | Time | Input/output tokens | Validated proposals | Rejected proposals |
|---|---:|---:|---:|---:|
| English | 19.9 s | 616 / 942 | 27 | 6 |
| Polish | 14.3 s | 679 / 982 | 27 | 6 |

Validated proposals include deterministic extraction and are not an accuracy
score; some remain unchecked for review. In an automated Chromium run with
Mock, upload through confirmation took 3.8 s. This does not measure a person
reviewing their real CV. Live Gemini, OCR and large-scale extraction quality
were not validated.
