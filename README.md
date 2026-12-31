# Signal

[![CI](https://github.com/rNLKJA/signal/actions/workflows/ci.yml/badge.svg)](https://github.com/rNLKJA/signal/actions/workflows/ci.yml)
[![Live demo](https://img.shields.io/badge/demo-live-2ea44f)](https://rnlkja--signal-api-api.modal.run)
[![Python](https://img.shields.io/badge/python-3.10%2B-3776ab)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

An interactive product over South Australian and New York City crime data, with a statistical analyst layer — Mann-Kendall trend tests, robust Sen slopes, seasonal decomposition and forecasts — and a governance log that records every AI-assisted answer in a form aligned to the Australian Government's [Policy for the responsible use of AI in government](https://www.digital.gov.au/ai/ai-in-government-policy) (DTA) and the EU AI Act.

Signal is a personal project. It uses only public open data, including the crime statistics SA Police publishes, and no information from my work at SA Police. It is not an SA Police or SA Government tool, is not approved for or used in my work, and does not speak for either.

**Live demo: https://rnlkja--signal-api-api.modal.run** — ask it something and watch the audit trail fill in. Queries are shareable links: [`/?offense=theft&region=adelaide`](https://rnlkja--signal-api-api.modal.run/?offense=theft&region=adelaide).

![Signal in use: a question is typed, an answer comes back with a trend chart and stats, and a new entry lands at the top of the live governance log](.github/demo.gif)

<sub>Ask a question → the analyst answers with a trend chart, stats and a faithfulness score → the decision lands at the top of the audit trail, live. Recorded in June 2026, so the page looks a little different now. ([still screenshot](.github/dashboard.png), also from June)</sub>

Most data products show you a chart. Signal also shows you how the answer was reached: which model ran, what data informed it, what decision followed, and whether a human signed off. Every API response carries a `decision_id`, and the audit trail is itself a public endpoint — traceability is part of the product surface, not an ops file.

```bash
curl -X POST https://rnlkja--signal-api-api.modal.run/ask \
  -H 'Content-Type: application/json' \
  -d '{"offense": "theft", "region": "adelaide"}'
```

```json
{
  "narrative": "Between 2025-07 and 2026-06, SA Police recorded 4,130 offences matching 'theft' in ADELAIDE. The trend over the window is rising. The latest month is down 19.7% on the month before. Year on year, the latest month is up 16.1%. A Mann-Kendall test finds no statistically significant trend (p=0.1499), so the movement is within normal variation. Projected next months: 2026-07 ~351, 2026-08 ~355, 2026-09 ~358 (with widening prediction intervals). Anomalous months flagged for human review: 2026-05.",
  "stats": { "trend_direction": "rising", "yoy_change_pct": 16.1, "...": "..." },
  "decision_id": "d-7fb4f81e",
  "data_source": "SA Police Crime statistics (data.sa.gov.au) — FY2024-25 + FY2025-26 YTD — bundled snapshot fetched 2026-12-02",
  "model_used": "signal-stats-v1 (deterministic)",
  "human_review_required": true
}
```

That is the answer without a model key, from the data to June 2026. On the live demo a model may word the narrative, and the figures are the same.

That `decision_id` resolves at `GET /decisions/{decision_id}` to its audit entry: model provenance, data sources, decision category, confidence, risk tier, and the human-review flag.

What's published is a copy. It holds text that Signal or its model wrote, and the offence and region a visitor asked for, which have to match all or part of a known name. Very short ones are hidden. A visitor's question, a reviewer's name and reasons, and dataset titles are left out, and the entry's `withheld` field says which. Since version 1.22.0 a visitor's question isn't stored or sent to the model at all.

## The problem

The Australian Government's [Policy for the responsible use of AI in government](https://www.digital.gov.au/ai/ai-in-government-policy) (DTA) makes AI governance mandatory for non-corporate Commonwealth entities, outside defence and the national intelligence community. **Version 2.0 took effect on 15 December 2025**, with new duties phased in from there, and version 2.1 made minor updates on 21 October 2026. Signal was mapped to version 2.0. Agencies must designate accountable officials, maintain a register of in-scope AI use cases, publish [AI transparency statements](https://www.dta.gov.au/ai-transparency-statement), and run impact assessments. The EU AI Act (2024/1689) adds risk-tier classification and traceability. Since 10 December 2026, the Privacy Act 1988 (Cth) has required Commonwealth agencies and other APP entities to say in their privacy policy when a computer program uses personal information to make, or substantially help make, decisions that could significantly affect someone (APP 1.7 to 1.9). On the crime data, Signal's analyst only ever sees aggregates, so it does not trigger that duty. South Australian agencies are not covered by the Privacy Act; their baseline is the Information Privacy Principles Instruction.

These rules are easy to nod along to and hard to actually meet, because compliance has to be captured at the moment a decision is made, not reconstructed for an auditor afterwards. Signal wires the record into the request path: the analyst cannot answer without logging, and a draft use-case register and transparency statement are generated live from that log.

The data deliberately sits in the same domain the author works in — policing — so the governance question is concrete rather than hypothetical.

## Governance design

The core is the [`signalkit.governance`](signalkit/governance/README.md) package: a Pydantic v2 schema and an append-only, hash-chained JSONL logger for AI-assisted decisions, plus the live artifacts the DTA policy requires. It is **standalone** — it depends only on Pydantic and the standard library, with no tie to the crime-data app, so it can be dropped into any AI system (`from signalkit.governance import DecisionEntry, DecisionLogger`). That reusable layer, not the crime data, is the product Signal is built to become; see [its README](signalkit/governance/README.md) and the [ROADMAP](ROADMAP.md).

How Signal maps to the DTA Policy v2.0 mandatory artifacts:

| DTA Policy v2.0 requirement | In Signal |
|---|---|
| Accountable official & use-case owner | the official and agency are set with `SIGNAL_ACCOUNTABLE_OFFICIAL` and `SIGNAL_AGENCY`; there is no field for a use-case owner yet |
| Register of in-scope AI use cases | a draft from the log at `GET /governance/register`: what was used, when and how often. A person still adds the owner, purpose and risk rating |
| AI transparency statement | generated from the log at `GET /governance/transparency` |
| AI use-case impact assessment | a draft at `GET /governance/impact-assessment`. The figures come from the log; the risks and the residual rating are fixed text, so a person has to do the real assessment |

Every decision also records *what AI ran, what was decided, what data informed it, and whether a human reviewed it* — the questions the policy turns on. For the EU AI Act, `risk_category` records the tier (`unacceptable`, `high`, `limited`, `minimal`) so high-risk uses are flagged for the logging and oversight that Annex III requires. `confidence_score` and the UTC `timestamp` support the traceability obligations. A validator enforces that any human override carries a written reason, so the record cannot claim an override without explaining it.

The analyst layer ([`signalkit/analyst/core.py`](signalkit/analyst/core.py)) applies three governance rules of its own:

- **Aggregates only.** SA Police publish already de-identified suburb-level counts; Signal aggregates further to month × region × offence × division. No incident-level rows, and no PII, ever enter the system.
- **The LLM is optional, sandboxed, and provider-agnostic.** Without an API key, narratives come from a deterministic template (`signal-stats-v1`). With `SIGNAL_LLM_API_KEY` set, any OpenAI-compatible model (DeepSeek by default) phrases the narrative — but it receives only the computed statistics, never the underlying data, and the audit entry records which provider and model actually produced the words. Swapping the model never weakens the trail; see `.env.example`.
- **Anomalies trigger human review.** Months with a z-score at or beyond 2 set `human_review_required=True` in both the response and the log. A spike should be checked by a person before anyone acts on it.

The log is plain JSONL: one decision per line, UTF-8, no special tooling needed to read or grep it, and `to_dicts()` hands it straight to pandas or DuckDB for analysis.

**The trail is tamper-evident.** Each entry carries the hash of the entry before it (`prev_hash`) and a hash of its own content (`entry_hash`), so the log is a chain. Editing or reordering decisions, or deleting any but the newest, breaks the chain, and `GET /decisions/verify` re-walks it and reports exactly where. It can't tell if entries were cut off the end. This turns the audit trail from "we wrote it down" into "we can show it was not changed" — the integrity the EU AI Act's traceability obligation expects. The dashboard shows a live `🔒 audit chain verified` badge with the head-hash digest. Entries written before this shipped carry no hash; they are reported honestly as legacy rather than failing the check. The check runs on the record itself and shows only the newest hash. Published copies leave the hashes out, because with one anyone could check a guess at the text that was left out.

A short write-up of the design and the compliance reasoning is in [CASE_STUDY.md](CASE_STUDY.md).

## The data

Monthly recorded-offence aggregates from [SA Police "Crime statistics"](https://data.sa.gov.au/data/dataset/crime-statistics) on data.sa.gov.au, published per financial year as a CKAN datastore, with the data.gov.au copy as a fallback. Two financial years, FY2024-25 and FY2025-26, are joined into one 24-month window (July 2024 to June 2026), long enough for year-on-year comparison. The July to September 2026 figures are published but not loaded yet.

SA Police revised their Offence Level 2 labels for 2025-26 (for example "THEFT AND RELATED OFFENCES" became "THEFT"; "ACTS INTENDED TO CAUSE INJURY" became "ASSAULT"). A trend that spans the change would otherwise fragment, so both vocabularies are harmonised onto one stable scheme, applied identically in the live path and the bundled snapshot. CKAN's SQL endpoint blocks `CAST` (the count column is text), so aggregation is done client-side after a plain paginated `datastore_search` — about 190,000 rows across the two years, aggregated in a few seconds.

Cold pulls still take long enough that they must never block a request, so the data layer is stale-while-revalidate: requests are answered instantly from a bundled real-data snapshot (or the last live cache) while a background thread refreshes live data for subsequent calls. The `data_source` field in every response and audit entry states exactly which was used. The long tail of small suburbs is folded into one `OTHER SA AREAS` bucket so the region axis stays comparable.

## Statistical analysis

A month-on-month percentage tells you what changed; it doesn't tell you whether the change is real. The analyst layer ([`signalkit/analyst/stats.py`](signalkit/analyst/stats.py)) computes the figures a statistician would actually trust on a short monthly crime series, and every one of them flows through the same audit log and faithfulness eval as the rest of the answer:

| Question | Method | Why this one |
|---|---|---|
| Is the trend real, or noise? | **Mann-Kendall** trend test (tie-corrected variance, two-sided *p*) | Non-parametric — assumes neither normality nor linearity, the standard for environmental and crime series. Reports significance, not just direction. |
| How steep is it, robustly? | **Sen (Theil-Sen) slope** with 95% CI | A median of pairwise slopes, so one anomalous month can't drag the estimate. |
| How much is just the calendar? | Additive **seasonal decomposition** (robust Theil-Sen detrend) | Crime is seasonal; over the two years loaded, all SA offences peak in January and are lowest in June. Flagged *indicative* when the window is under two full years. |
| What comes next, with what uncertainty? | Deseasonalised **level-plus-trend forecast** with an empirical prediction interval | Transparent and explainable on purpose: every projected figure traces to a named method, which is what lets the forecast itself be governed and faithfulness-checked. |

On the dashboard these surface as a **forecast cone** on the trend chart, a **month × year seasonal heatmap**, and a plain-language *Statistical reading* card. In the narrative they read as, for example: *"A Mann-Kendall test finds no statistically significant trend (p=0.503), so the movement is within normal variation. The series is seasonal (strength 0.78), typically peaking in January and easing in June."* The point is not the maths for its own sake — it is that a governed AI answer should state what it actually knows, and how confident it is, in terms an auditor can check.

## API

| Endpoint | What it does |
|---|---|
| `GET /` | Interactive dashboard — ask questions, see the chart, watch the audit trail fill in. One page with no framework, plus two pinned libraries for the charts and the map. |
| `POST /ask` | Ask the analyst. Filters: `offense` (every type whose name contains it), `region` (the full name of one area), `months` (2–24). Returns narrative, stats (trend, anomalies, top offences, offence-division split), and the `decision_id`. Each visitor, meaning one internet address, can ask 20 times a minute and 60 times an hour. Their first 10 in an hour are always answered, and the rest count towards 300 an hour that all visitors share. Past a limit the reply is `429` with `Retry-After`. |
| `POST /compare` | One offence scope across SA regions: aligned monthly series, totals, YoY, trend per region. Audit-logged and rate-limited like `/ask`. |
| `POST /ask/multi` | A compound question over 2–6 offences, answered as a traceable tree: each offence is its own logged, faithfulness-checked sub-decision (`parent_decision_id`), and a parent decision synthesises them. The whole tree is in the tamper-evident chain. |
| `GET /decisions` | The governance log, live. Most recent entries, `limit` up to 100. |
| `GET /decisions.csv`, `GET /decisions.ndjson` | The published log as a download. |
| `GET /decisions/verify` | Re-walk the audit log's hash chain and report whether it is intact, with the head-hash digest and the `decision_id` of any break. |
| `GET /decisions/{decision_id}` | Resolve any `decision_id` from an answer to its published audit entry. |
| `POST /decisions/{decision_id}/review` | Record a human review of a decision — reviewer, and an override with a required reason. Appended as its own audit event; the log is never mutated. Needs the review key, and is closed on the public demo. |
| `GET /governance/summary` | The governance posture, quantified: review rate, reviews recorded, outstanding reviews, risk tiers, model breakdown. |
| `GET /governance/register`, `/governance/transparency`, `/governance/impact-assessment`, `/governance/model-card` | Drafts of the governance documents, generated from the log. |
| `GET /governance/faithfulness-eval` | How well the faithfulness check itself performs: precision/recall against a labelled set, the cases it misses, and the LLM-judge second signal. |
| `GET /governance/compliance-report` | Signal's own mapping to ISO/IEC 42001, the NIST AI RMF, and the DTA Policy v2.0: each requirement with how Signal approaches it, evidence from the log, and a status. The statuses are written in the code, not worked out from the log or audited. |
| `/datasets`, `/resources/…` | The open-data explorer. Closed unless `SIGNAL_EXPLORER=1`, and closed on the public demo. |
| `GET /health` | Liveness and version. |
| `GET /docs` | OpenAPI docs. |

![Region comparison on an OpenStreetMap base map](.github/maps.png)

<sub>Comparing regions. Taken in June 2026 on version 1.7.0, so the figures and layout have changed since, and the explorer tab isn't on the public demo.</sub>

## Status and roadmap

![Signal v1.0.0, all eight pieces shipped: interactive charts, review workflow, audit export, data.sa explorer, test and freeze API, national data, scheduled refresh and map view](.github/roadmap.svg)

### Highlights

The parts worth a closer look:

- **Governance on the request path, enforced.** The analyst physically cannot answer without first writing a typed audit entry — every answer funnels through one logging choke point, and a conformance test drives each endpoint (including error paths) and fails CI if any answer's `decision_id` is not in the log. The guarantee is checked, not just asserted. Aligned to the DTA Policy v2.0 and the EU AI Act.
- **Per-step accountability for multi-step answers.** A compound question (`POST /ask/multi`) is decomposed into linked sub-decisions — each its own logged, faithfulness-checked entry pointing back to a parent that synthesises them — and the whole decision tree sits in the tamper-evident chain. Accountability that survives multi-step reasoning is the problem the Five Eyes agentic-AI guidance named hardest; this is a concrete answer to it.
- **Drafts of three DTA documents, generated live.** The use-case register, transparency statement and impact assessment take their figures from the same log the product writes, so those can't drift from what the system did. The risks, the owner and the final judgement still need a person.
- **Real statistics, not just percentages.** Mann-Kendall trend significance, robust Sen slopes with CIs, seasonal decomposition and a forecast with prediction intervals ([`stats.py`](signalkit/analyst/stats.py)) — surfaced as a forecast cone, a seasonal heatmap and a *Statistical reading* card, and stated in the narrative with their *p*-values. See [Statistical analysis](#statistical-analysis).
- **The LLM is checked — and the check is measured.** Every model-written narrative is deterministically verified against the computed figures (no fabricated numbers, no trend it contradicts); a failure is rejected, the deterministic template is served, and the rejection is logged with a faithfulness score. The check's *own* accuracy is measured against 13 hand-labelled cases (`GET /governance/faithfulness-eval`): precision 1.0 (it wrongly rejected none of the faithful ones) and recall 0.44, because it misses errors of meaning, which is why an LLM judge runs as an independent second signal. Honest about what the check can and cannot catch.
- **Two jurisdictions, one governed path.** SA Police and NYC NYPD run through the same analyst, plus a governed explorer over ~1,900 open datasets across data.sa / NSW / VIC and NYC Open Data. The explorer is off unless `SIGNAL_EXPLORER=1`, and it's off on the public demo.
- **Live and durable.** Deployed on Modal with the audit log persisted to a Volume, so the trail survives cold starts. Frozen, contract-tested API at **v1.0.0**; tests, CI, and a health-checked Docker image.

<details>
<summary><b>Full shipped changelog</b> (every increment, newest capability last)</summary>

- [x] Governance decision log (APS / EU AI Act aligned)
- [x] Data layer over SA Police open data with offline snapshot and stale-while-revalidate
- [x] Offence-taxonomy harmonisation across the SA Police 2025-26 revision
- [x] Analyst layer: trend stats, anomaly detection, every answer audit-logged
- [x] FastAPI service with the audit trail as a public endpoint
- [x] Tests and CI (suite + Docker image build/smoke-test)
- [x] Interactive dashboard at `/` (vanilla, self-contained, dark-mode aware)
- [x] Decision deep-links and governance analytics (`/decisions/{id}`, `/governance/summary`)
- [x] LLM path under test (mocked client; aggregates-only prompt enforced)
- [x] Deployed to Modal — live at https://rnlkja--signal-api-api.modal.run
- [x] Decision log persisted to a Modal Volume — the audit trail survives cold starts
- [x] LLM narrative live in deployment — DeepSeek via the provider-agnostic layer, attributed per-decision in the audit log
- [x] Visual suite: bar/line toggle, region comparison (multi-series), top offences, offence-division split — all hand-rolled SVG
- [x] Perf: LLM narrative cache (identical queries never re-spend tokens), gzip, dashboard cache headers
- [x] Interactive charts: custom hover tooltips, click a top offence or region to drill in, keyboard accessible
- [x] Human-review workflow: record a reviewer or override (with required reason) against a decision; tracked in the governance summary
- [x] data.sa.gov.au explorer: search 1,900+ datasets, preview any datastore resource, run a governed generic trend on date+numeric data, and combine several resources into one trend (large datasets are sampled at a row cap, flagged in the result)
- [x] Audit export (`/decisions.csv`) and a governance-summary panel in the dashboard
- [x] Map view: SA regions as an offline bubble map, sized by volume, click to drill in
- [x] National reach: the explorer also searches data.nsw.gov.au and discover.data.vic.gov.au — preview and analyse NSW/VIC datasets, not just SA
- [x] Scheduled monthly snapshot refresh in CI, with a "data as of" date in the dashboard
- [x] Live-path tests (mocked CKAN) and a frozen, contract-tested API — **v1.0.0**
- [x] NYC NYPD complaint data as a selectable source alongside SA Police (same model: borough→region, law category→division); agency-aware narratives and a borough map
- [x] Real base map (Leaflet + OpenStreetMap): region comparison plotted on a map with click-to-drill; explorer datasets with lat/lon columns plotted as points
- [x] NYC Open Data in the explorer via a Socrata adapter (alongside the CKAN portals) — browse, preview, generic-trend, geocode-map any NYC dataset
- [x] Plotly time-series charts: the trend (bar/line) and region-comparison charts use Plotly (basic build, deferred CDN + SRI) for zoom, pan, hover, legend toggling, PNG export and click-a-line-to-drill — with a graceful fallback to the hand-rolled SVG renderers if the CDN is unavailable
- [x] Narrative faithfulness eval + model card: every LLM-written narrative is deterministically checked against the computed statistics (no fabricated figures, no trend contradiction); a narrative that fails is rejected and the deterministic template is served instead, with the rejection logged. Faithfulness is shown on the answer and in the audit table, and the live model card (`/governance/model-card`) reports the mean score and fallback count
- [x] AI use-case impact assessment (`/governance/impact-assessment`): the third DTA Policy v2.0 artefact (mandatory from 15 Dec 2026), generated live from the audit log — one assessment per in-scope use case with affected groups, risks, mitigations (citing the faithfulness eval and human-review rate), fairness considerations and residual risk. Rendered in the dashboard governance panel alongside the register, transparency statement and model card
- [x] Fairness lens on comparisons: every region/borough comparison carries an explicit disparate-impact caveat — raw counts are not rates and may reflect population, reporting and policing intensity rather than offending, so they must not be used to rank or target places or people. Surfaced in the compare view and in the transparency statement
- [x] Statistical analysis layer (`signalkit/analyst/stats.py`, numpy + scipy): Mann-Kendall trend significance, robust Sen/Theil-Sen slope with CI, additive seasonal decomposition (with an honest under-two-years flag), and a deseasonalised level+trend forecast with empirical prediction intervals — wired into the narrative and faithfulness eval, and visualised as a forecast cone, a month × year seasonal heatmap and a *Statistical reading* card
- [x] Safer in public (**1.22.0**): the page shows every value as plain text and the browser runs only Signal's own script and its chart and map libraries; the public log leaves out visitors' questions and what reviewers typed; text fields have a maximum length and the source has to be a known one; one slow request no longer holds up everyone else; reviews need a key and the explorer is off by default; each visitor has an hourly limit, so does everything past each visitor's first 10 questions, and paid model calls have a daily one; a region counts that place only (Port Augusta used to include Port Augusta West)

</details>

### Beyond 1.0.0 — the path to a product

The sellable thing inside Signal is the governance layer, not the crime data — the crime analyst is its reference implementation. The plan runs from a portfolio project to a product worth paying for; see [ROADMAP.md](ROADMAP.md). In short: **v2** proves the governance (tamper-evident log, a logging-invariant conformance test, a measured faithfulness eval, and the governance core as its own package, all four shipped); **v3** governs a multi-step analyst and hardens the deployment (durable store, multi-tenant, auth); **v4** productises it (a drop-in SDK and a hosted compliance control plane); **v5** makes it sellable (procurement-grade controls, an auditor-ready compliance report mapped to ISO 42001 / NIST AI RMF / the DTA requirements, and the commercial assets).

- [ ] Unified cross-state crime comparison (blocked on NSW/VIC publishing queryable, not spreadsheet, data)

## API stability

As of **v1.0.0** the public response shapes for `/ask`, `/compare`, `/decisions`,
`/governance/summary`, and the catalogue endpoints are stable and covered by contract
tests. Fields may be added, but existing fields will not change meaning or disappear
without a major version bump.

1.22.0 made exceptions, to close security holes and correct a wrong total. Reviews and the
catalogue endpoints are closed unless they're switched on. `region` needs the full name of one area.
Text fields and request bodies have a maximum length, `/ask/multi` refuses an empty offence, and an
unknown `source` is refused, where it used to be read as SA. When only the offence doesn't match, the
`404` for a known region lists offences and no regions. `/ask/multi` no longer returns the question,
`422` replies no longer repeat what was sent, and published audit entries leave out some text and the
hashes.

## Architecture and scaling

Signal is deliberately small and self-contained, but the pieces are chosen so it could grow into a real agency deployment.

- **Audit store.** The decision log is append-only JSONL (one decision per line, grep-able), and on Modal it persists to a Volume so it survives cold starts. Export it as CSV (`GET /decisions.csv`) or NDJSON (`GET /decisions.ndjson`) and load it straight into DuckDB or pandas:

  ```sql
  -- DuckDB, over the NDJSON export
  SELECT use_case, count(*), round(avg(confidence_score), 2)
  FROM read_json_auto('signal-decisions.ndjson')
  GROUP BY use_case ORDER BY 2 DESC;
  ```

  At agency scale the single-writer JSONL would move behind a durable store (Postgres or object storage with an append log), keeping the same schema and the same "log on the request path" guarantee.
- **Single container by design.** The rate limiter (in-process sliding window) and the single-writer log require exactly one container (`max_containers=1`); `min_containers=1` keeps it warm. That is a correctness pin, not just a cost choice. The container takes in up to 100 requests at the same time and works on 40 of them. It gives up on one that takes over 10 seconds to arrive, and at most 20 wait for the model at once, so one slow visitor doesn't hold up the rest.
- **A ceiling on cost.** Signal makes at most 200 paid model calls in 24 hours (`SIGNAL_LLM_DAILY_LIMIT`), then answers from the fixed template. One visitor, meaning one internet address, can ask 60 questions an hour (`SIGNAL_VISITOR_LIMIT`). The first 10 are always answered. The rest count towards 300 an hour for all visitors together (`SIGNAL_SHARED_LIMIT`). Once those are used up, everyone else can still ask their first 10. A multi-step question counts once for each offence, and one that goes past the first 10 counts wholly towards the 300. The counts are kept in memory, so a restart sets them back to zero.
- **Reviews need a key.** Set `SIGNAL_API_KEY`, and callers send it as `X-API-Key` to record an official human review. Unset, as on the public demo, reviews are closed. The accountable official and agency named on the register and the statements are set with `SIGNAL_ACCOUNTABLE_OFFICIAL` and `SIGNAL_AGENCY`.
- **Honest limits.** The catalogue explorer fetches rows client-side with a cap, so very large datasets are sampled (and flagged in the result) rather than scanned whole. Full authentication, multi-tenancy and a durable store are the next production steps, not things already shipped.

## On trial: a log that writes itself

[`trial/signal_log.py`](trial/signal_log.py) keeps a plain record of what Claude Code does on one Mac: one line when a session starts and one after each reply, with no words, commands or file names. It logs nothing until someone runs it in Terminal and types yes, and it stops logging by itself after 14 days. It is the first piece of the next Signal and doesn't touch the crime demo.

```bash
python3 trial/signal_log.py on
```

## Reproduce

Requires Python 3.10 or later.

```bash
git clone https://github.com/rNLKJA/signal.git
cd signal
pip install -e ".[dev]"

pytest                                  # all offline, no network needed
uvicorn signalkit.api:app --reload     # then open http://127.0.0.1:8000/
```

Ask it something:

```bash
curl -X POST http://127.0.0.1:8000/ask \
  -H 'Content-Type: application/json' \
  -d '{"offense": "theft", "region": "adelaide", "months": 12}'
```

Then read the audit trail at `http://127.0.0.1:8000/decisions`.

Or run it in Docker (the image is built and health-checked in CI):

```bash
docker build -t signal . && docker run -p 8000:8000 signal
```

> Why `signalkit` and not `signal`? A top-level Python package named `signal` shadows the standard-library `signal` module and breaks anything that imports it (asyncio, uvicorn). The repo keeps the product name; the package keeps out of the stdlib's way.

## Licence

MIT. See [LICENSE](LICENSE).
