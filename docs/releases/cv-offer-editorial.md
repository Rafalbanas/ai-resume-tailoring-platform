# Offer-driven CV selection

## Causes

- The skills quota could fill a generated CV with eligible but irrelevant tools.
- ASCII token boundaries split Polish words: `CI` could match the end of
  `jakości`, and the NumPy alias `np` could match Polish `np.` (“for example”).
- Some Polish qualification headings stayed inside the preceding duties section.
- Priority matching against a full provenance quote could promote an optional
  parenthetical technology to mandatory.
- Section ordering compared employment and project topic scores on different
  scales, and included bare project technology labels as narrative evidence.
- Generated project descriptions could retain five sentences, including repeated
  delivery-pipeline detail. Finished employment retained present-tense verbs.

## Behavior

- Automatic job selection ranks mandatory, optional, then duty matches. It does
  not pad to a minimum, including unheaded ads and the profile-only fallback.
  Unheaded text can establish relevance but never mandatory priority.
- Matching uses Unicode word boundaries, technical punctuation, verified bank
  aliases and bounded activity equivalents. It never grants a skill or level:
  the existing bank eligibility and evidence checks still apply.
- Section ordering defaults to employment; projects lead only with a clear
  narrative advantage on a common scoring scale. There are no company- or
  job-family-specific exceptions.
- Automatic projects have a two-sentence budget. Custom descriptions and manual
  preservation retain their previous policy. Omitted substantive project facts
  receive source-ID coverage review warnings rather than disappearing silently.
- Deterministic past-tense normalization uses the source employer's end date.
  It preserves source IDs and accepts the exact normalized wording on later
  export revalidation. Manual/custom and reviewed bullet text is not rewritten.
  Unknown verbs are left unchanged rather than guessed.
- Month formatting remains `Apr 2026 – Nov 2026`; private source dates are not
  migrated. No changes to providers, dependencies, storage format or deployment.

## Validation and release gate

Focused export/selection validation: **141 passed, 2 skipped**. After integrating
unheaded/profile-only no-padding and coverage review, the affected richness,
slider, quality and skills tests pass: **107 passed, 2 skipped**. Repository-wide Ruff and
`git diff --check` pass. Tests include six role families with structured skill
selection and actual HTML/PDF rendering, Polish headings/aliases, optional-clause
priority, canonical export content, dates, source preservation and revalidation.

Private local previews of four saved offers used the current validator,
`prepare_resume`, layout fitting, HTML rendering and actual PDF generation:

| Offer | Pages before → after | Skills before → after |
|---|---:|---:|
| Monitoring/support | 2 → 1 | 14 → 7 |
| Technical support | 2 → 2 | 16 → 7 |
| Application support | 2 → 2 | 16 → 11 |
| Infrastructure | 2 → 2 | 16 → 14 |

All previews retained the expected month range, valid employment source IDs,
employment before projects, and at most two sentences per project. Optional
one-page fitting was unavailable for three previews; the full two-page CV was
retained, not forcibly compressed.

These are **local re-exports**, not new AI-provider generations or deployment
evidence. Private artifacts are outside the repository. No historical exports,
profile files, confirmations or application submissions were changed.

Before release, run the full current test suite and CI, review the private
HTML/PDF previews, and obtain any required GitHub deployment approval. After
deployment, verify the running revision and new standard generations. Never
automatically confirm a changed professional summary.

An earlier full run returned 2644 passed, 4 failed and 3 skipped. The failures
were reviewed: the old three-sentence/word-count requirements and unrelated
source-order padding conflict with the new policy. Export checks now assert
the selected source text survives, not an arbitrary minimum word count. The
DevOps midpoint fixture contains relevant commercial Linux operations, so its
small project advantage should not override employment; a separate case checks
that a clear project-only advantage still leads without a role exception.
That earlier full run is not evidence that the final revision passes.

The first PR CI run passed both image jobs but returned 2629 passed, 16 failed
and 7 skipped in the test job. It exposed qualified profile labels being
filtered despite explicit technology requirements. Matching now removes
presentation qualifiers only for relevance, retaining the exact Basic/academic
wording in the CV. It also exposed the old ten-skill floor in optional layout
selection; unrelated skills are now omittable below that floor while required
evidence stays protected. Headline fixtures explicitly state their selected
skills in the synthetic offer so they still test label length rather than
unrelated-skill padding. Browser pagination checks retain geometry and exact
visible-content checks instead of a fixed number of text boxes.

The focused reproduction set covering all first-CI failures passes after these
corrections: **86 passed**, including browser pagination and PDF/DOCX/headlines.
The replacement full CI run remains the release gate.

Rollback is the existing immutable-image release rollback; no data migration is
required. Existing files are not regenerated by deploying this code.
