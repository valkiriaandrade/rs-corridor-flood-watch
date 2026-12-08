# Changelog

All notable changes to this project. Versions are archived on Zenodo under the concept DOI
[10.5281/zenodo.24508671](https://doi.org/10.5281/zenodo.24508671), which always resolves to the latest version.

## [1.1.0] — 2026-12-08

### Results of the registered supplementary analyses

The rules, thresholds and samples of v1.0 are unchanged. The analyses below were registered in docs/protocol.md on
2026-11-24, before they were run.

- **§9.5 Forecast-level hindcast.** The frozen rules on archived ECMWF IFS and GFS runs, March 2024 – December 2025,
  170 events. TSS of the API rule with both years pooled (2024 was used to fit the thresholds, so its absolute scores
  are in-sample):
  - observed rain: 0.60;
  - ECMWF: 0.47 / 0.46 / 0.52 at D+1 / D+3 / D+5;
  - GFS: 0.40 / 0.27 / 0.25.

  On 2025 alone, the independent year: observed 0.56; ECMWF 0.40 / 0.34 / 0.43; GFS 0.40 / 0.26 / 0.28. Skill loss over
  D+1–D+3, pooled: ECMWF −0.13 (95 % CI −0.21 to −0.05), GFS −0.28 (−0.33 to −0.14); on 2025: ECMWF −0.19 (−0.27 to
  −0.002), GFS −0.23 (−0.39 to −0.08).
- **§9.6 Bias correction.** Quantile mapping does not help (TSS change −0.006 to −0.025). Not adopted.
- **§9.7 Forecast grid check, 0.5° vs 0.25°.** Basin rainfall on the 0.5° forecast points (ensembles and hindcast)
  against the 0.25° points (deterministic forecasts), same ECMWF and GFS runs, November 2026. The criterion was stated
  in the decision log on 2026-11-28, before computing (level agreement ≥ 90 % and |relative bias| ≤ 10 %) and is met for both
  models and both indices: bias +3 %, levels agree on 98–99 % of municipality-days. The 0.5° grid is acceptable for
  the ensemble display.
- **§9.8 GloFAS benchmark.** River discharge does not beat the rainfall rule. Leave-one-year-out TSS is 0.51 for
  GloFAS and 0.56 for the API rule; the API − GloFAS difference is +0.05 (−0.01 to +0.10). On 2025: 0.33 vs 0.56.
- **§9.11 Soil moisture.** ERA5-Land soil moisture is worse than the API alone (−0.18, −0.29 to −0.10). Adding it to
  the rule changes nothing (−0.003). Negative result.

### Dashboard

- **Model accuracy first.**
  - Five accuracy cards: ECMWF, GFS, Consensus, ECMWF ENS and GEFS (Consensus first since #19; a sixth card, the
    multi-model consensus, with #21). Each shows the event hit rate (CSI) at D+1–D+3
    over the last 30 days, a sparkline, and a detection / false-alarm line.
  - A single filter bar for index, model and day. The API is the default index; the index selector carries its full
    name, "Índice de potencial de inundação" / "Flood-potential index". The model selector shows each model's 30-day
    event hit rate (in v1.0 it showed the 2024–2026 heavy-rain hit rate, now in its help text).
  - The map and the corridor status are on the first screen.
- **Ensembles selectable.** The ECMWF ENS and GEFS level is the highest level with P ≥ 0.5. This is a fixed display
  rule, never tuned.
- **"Acerto dos modelos em detalhe" / model accuracy in detail.**
  - Full table and highlighted trend chart, with 30-day, common-period and all windows.
  - Brier scores of the ensembles.
  - How the scores are computed.
  - The last verified day.
- **Official records section.**
  - S2iD flood records since the forecast archive started, and the registration lag.
  - For every corridor record: the rule level with observed rain, and the archived forecasts of each model at
    D+1–D+3.
  - Next to "X of Y records at Watch or Warning" with observed rain, the base rate: the share of all corridor
    municipality-days of the same period at Watch or Warning. A rule that told nothing apart would catch about that
    share of the records.
  - Alarms without an official record, kept apart from the false-alarm rate.
- **PDF briefing.** Current accuracy of the models at the top of page 1; the reliability note cites the §9.5 hindcast
  instead of saying forecast-level skill was not measured.

### Pipeline and data

- Continuous verification of all five models, exported for the deployed app:
  - `verification.json`;
  - `verification_daily.csv`;
  - `ensemble_levels.csv` per run.
- Official records summary `official_records.json`, built from the weekly S2iD export and the rule on observed rain,
  with the base rate of the rule over the same period (`observed_base_rate`).
- Forecast archive safeguard: before branch `archive` is replaced, `python -m floodwatch.forecast_db check` requires
  SQLite integrity and that no table loses rows; the archive as it was before each run is kept 30 days as the
  workflow artifact `forecast-archive-before-<run id>`.
- Copernicus downloads, one request at a time with patient retries:
  - ERA5-Land soil moisture: hourly, at 00/06/12/18 UTC;
  - GloFAS v4.0 reanalysis.

### Protocol and decision log

- §9.7 dated correction: the ensemble archive starts on 25 Nov 2026, with no back-fill, because Open-Meteo serves no past
  ensemble runs. The registered text is kept.
- Ensemble display and continuous-monitoring rule.
- Data-source changes made before any result: GloFAS from the CEMS EWDS (`cems-glofas-historical` v4.0) instead of
  the registered Open-Meteo flood API; soil moisture from the Copernicus CDS, first daily statistics, then hourly
  ERA5-Land at 00/06/12/18 UTC (4-hour vs 24-hour mean checked on January–March 1999).
- Fixes in the v1.1 analysis code (v1.0 had neither analysis):
  - soil moisture (§9.11): basins partly over lagoons or sea had been dropped. Found after the first evaluation and
    fixed (basin means over land cells only); both runs are reported, and both are negative;
  - GloFAS (§9.8): longitudes 0–360 and the day of each 24-hour mean. Found when the first run stopped with no rows,
    before any result.
- Grid-check criterion (decision log 2026-11-28, stated before computing) and its result note in §9.7.
- Known limitation on forecast-level skill updated: now measured by the §9.5 hindcast.

### CI, tests and dependencies

- Tests workflow on every pull request and every push to `main` (data-only forecast commits skipped).
  Least-privilege permissions in all workflows; one Playwright version for the keep-alive job.
  - The tests block the network.
  - They cover the daily job (run fallback, catch-up dates, archive writes and check, verification pairing), both
    dashboard pages in Portuguese and English, the continuous verification, the S2iD records and their base rate,
    the GloFAS file alignment, the grid check, the ECMWF Open Data download and source switch, and the multi-model
    consensus with its pre-registered comparison.
  - 121 tests in total.
- Lint and format with ruff 0.17.6, also in pre-commit. Formatting-only commit listed in `.git-blame-ignore-revs`.
  Error and log messages in English; the dashboard stays bilingual.
- Dependabot for GitHub Actions. Bumps:
  - actions/checkout 4 → 7;
  - actions/setup-python 5 → 7;
  - actions/cache 4 → 6;
  - actions/upload-artifact 4 → 7.

### Docs

- README:
  - dashboard link and badge;
  - results of §§9.5, 9.6, 9.8 and 9.11, and the §9.7 grid check;
  - dashboard section in the new order;
  - module table, architecture diagram and data layout.
- Runbook and data sources brought up to date (soil moisture from hourly ERA5-Land; the §9.5 hindcast uses the
  deterministic runs). The runbook has a checklist for when the hosted app looks out of date:
  the app follows `main`; some merges change nothing visible; an open browser tab keeps its old session; GitHub can
  start the scheduled daily run hours late.

### Pull requests merged after the first draft

- #16 Daily run: mixed initialisation days flagged over all four models (log warning, `latest.json`, dashboard chip,
  PDF note), and the catch-up keyed on the issue day.
- #17 Accuracy cards: the overall hit rate named next to its number, Detected and False on one line, the window stated
  once; the model selector by name only.
- #18 Forecast page: current status cards right below the accuracy cards and above the map, in one compact row.
- #19 Forecast page: Consensus first and selected by default, with its definition as a "?" tooltip.
- #20 ECMWF ENS from ECMWF Open Data (the issue day's 12 UTC run, 50 perturbed members; Open-Meteo as fallback), after a
  pre-registered source check met all five conditions; daily run at 20:10 UTC.
- #21 Multi-model consensus (ECMWF, GFS, ECMWF ENS and GEFS, equal weight) as a separate model after GEFS, with its
  comparison against the current Consensus pre-registered in the decision log.

## [1.0.0] — 2026-11-24

First archived version ([10.5281/zenodo.24508672](https://doi.org/10.5281/zenodo.24508672)).

- **Thresholds.** Flood-potential thresholds (EDI, API) for the BR-116, BR-386 and BR-290 corridors:
  - calibrated and validated out of sample against S2iD records (2013–2024);
  - tested on 2025, on gauged river floods and on road impacts.
- **Protocol.** Pre-registered protocol with the decision log, including §§9.5–9.12, registered before they were run.
- **Supplementary checks:**
  - SEDI, relative economic value and minimum detectable effect (§9.10);
  - PRF water-on-road accidents, the corridor display rule and Copernicus EMS (§9.9).
- **Forecasts.** Daily ECMWF/GFS forecast pipeline, a prospective verification archive, and ensemble probabilities
  (§9.7, prospective).
