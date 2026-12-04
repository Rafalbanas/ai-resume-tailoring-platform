# Architecture

```mermaid
flowchart LR
    B[Mobile / desktop browser] --> F[FastAPI + Jinja2]
    F -->|single supplied URL| E[SSRF-safe job extractor]
    F -->|explicit search| S[Job Search service]
    S --> MCP[Read-only MCP provider registry]
    S -->|local screening and deduplication| F
    S -->|selected offer only| E
    E --> H[httpx + JSON-LD / HTML adapters]
    E -. JavaScript fallback .-> PW[Safe Playwright renderer]
    F -->|router / fallback| R[ResilientAIProvider]
    R -->|direct local API| O[OllamaProvider]
    R -->|direct Google API| G[GeminiProvider]
    R -. optional webhook .-> N[N8NGeminiProvider]
    R -. mock provider .-> M[MockAIProvider]
    O -->|structured JSON| P[Pydantic validation]
    G -->|structured JSON| P
    N -. structured JSON .-> P
    M -. structured JSON .-> P
    P --> V[Fact Validator / Truth Lock]
    V --> J[Jinja2 templates]
    REF[Private reference CV index] --> O
    REF --> G
    REF --> J
    J --> PDF[WeasyPrint PDF]
    V --> DOCX[python-docx DOCX]
    V --> FS[Local application history]
```

See [Job Search](job-search.md) for the MCP transport boundary, provider contracts and
account-local saved searches. Only a selected offer reaches the existing analysis form.
See [Profile import](profile-import.md) for the separate onboarding pipeline feeding
the existing Master Profile, evidence catalog and Skills Bank after explicit confirmation.

The provider boundary is `AIProvider` coordinated by `ResilientAIProvider`. Supported providers include:
- `OllamaProvider`: direct local Ollama inference via `POST /api/chat`.
- `GeminiProvider`: direct Google Gemini API integration using `GEMINI_API_KEY`.
- `N8NGeminiProvider`: optional webhook integration calling an external n8n instance.
- `MockAIProvider`: deterministic offline provider for development and testing.

Bidirectional automatic fallback (Ollama <-> Gemini) is configurable and guarded by an operation budget. Using the direct Gemini provider transmits job and profile analysis data to Google's Generative Language API.

Reference PDFs/DOCX and their derived index live in ignored `data/reference_cvs/`. They influence example wording, density, and section ordering, but never candidate facts. Resumes support two themes:
- `ats_classic`: single-column, standard layout without photo, natural multi-page flow.
- `modern_sidebar`: two-column layout with navy sidebar, optional photo/initials, natural multi-page flow.

## Candidate retrieval

An optional default-off [hybrid semantic extension](hybrid-semantic-matching.md)
adds local LangChain/Ollama embeddings and an alternative bounded LangGraph analysis
path. Existing validation remains authoritative; all analysis evidence stays available.

After requirement analysis, direct Ollama and Gemini generation use request-local BM25 retrieval over canonical `FactCatalog` documents. `build_compact_tailor_payload` supplies selected source IDs/facts and identity metadata. No persisted retrieval cache or additional service is used. Full-profile analysis and independent export validation remain in place. See [RAG audit, ranking, lifecycle and fallback](rag.md).

## Truth Lock

The AI provider selects source IDs (`summary:0`, `experience:0:fact:1`, `project:0:fact:0`) and eligible skill IDs from the verified skills bank. The independent Python validator resolves those IDs back to exact profile facts, canonicalizes skills, companies, roles, dates, projects, education, and certifications, and removes unsupported objects. This is deliberately stricter than semantic LLM checking: only exact referenced source sentences are accepted for automatic bullet export. Professional summaries select source sentences by role, with education and explicitly labelled project work. Source requirement clauses preserve AND, qualifiers and priorities; uncertain scope is partial and mandatory gaps block APPLY. Editing rejects unsupported wording without replacing the saved CV. Export updates render in staging first, back up previous versions, and roll back write errors.

## Storage

Each completed application is stored under `data/generated/YYYY-MM-DD_company_role/`. The directory contains the original job description, validated analysis and resume JSON, metadata, PDF, and DOCX.
