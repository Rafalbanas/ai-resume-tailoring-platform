# Infrastructure and support CV editorial changes

## What the regression showed

The saved W.KRUK offer (`1005201422`) and its export provided the regression
case, including the Polish duties and requirements. Selection was applying the
literal requirement score as a hard allowlist. That is correct for claiming an
exact requirement match, but too restrictive for choosing verified CV content.
The resume validator independently forced the most recent historical title
into the headline, ranked older employment primarily by overlap, and used a
generic project relevance score. A reviewed bullet skipped the tense pass;
the date parser also did not understand a full ISO date. The editor and exports
mostly reflected those downstream decisions rather than causing them.

## Changes and boundaries

- **Evidence and matching:** requirement results are still computed from the
  original quote and cited evidence. Editorial relevance can select verified
  related skills for infrastructure roles; it does not mark equivalent vendor
  products as matched. Skills Bank eligibility and proficiency remain binding.
- **Headline:** a descriptive systems/infrastructure label requires documented
  employment evidence. `Target: Junior DevOps` announces the direction, not a
  job previously held. Experience titles and dates still come from their owners.
- **Summary and history:** support and infrastructure have separate editorial
  rules. Infrastructure can cite older duties and explicitly scoped projects.
  Complete years are computed from the union of documented IT employment
  periods; unknown endpoints are excluded. Past-tense repair preserves the
  accepted source IDs and does not infer a job ended from a blank date.
- **Projects and layout:** evidenced deployment and operations rank higher for
  infrastructure. Experience remains chronological; relevant projects may
  precede education. Core skill labels are stored individually and grouped
  consistently for HTML/PDF/DOCX. One-page fitting tries optional interests
  first, then keeps extra pages rather than removing documented infrastructure
  evidence just to make the page count.
- **Profile audit:** current records contain Windows Server/VMware at Farby
  Kabe, Active Directory/MikroTik/VPN/automation at Elmiko, and separately
  documented personal VPS and container delivery work. No profile change was
  made for claims not present in the corresponding employment source.

## Reproduce

```bash
pytest -q tests/test_infrastructure_editorial.py tests/test_customer_support_editorial.py \
  tests/test_editorial_attested_tense.py tests/test_employment_editorial_dates.py
```

Fixtures do not contain the owner's contact details, real profile files, or
published private exports. A live local-model run should use separately
authorized source data and never include private profile material in a PR.
