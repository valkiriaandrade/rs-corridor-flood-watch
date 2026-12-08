# Runbook — rebuild everything from raw data

All commands run from the project root with Python 3.11.

```bash
python -m venv .venv && .venv/Scripts/activate      # Windows; bin/activate on Linux/macOS
pip install -r requirements-dev.txt
export PYTHONUTF8=1                                   # Git Bash; PowerShell: $env:PYTHONUTF8=1
export FLOODWATCH_MERGE_ARCHIVE=data/raw/merge        # folder holding the 1998-2024 MERGE GRIB2 files
```

## Full pipeline (in order)

| # | Command | Output | Time |
|---|---|---|---|
| 1 | `python -m floodwatch.fetch static` | Atlas, IBGE, DNIT SNV in `data/raw/` | ~2 min |
| 2 | `python -m floodwatch.fetch merge 1998-01-01 2024-12-31` | ~9,900 daily GRIB2 + CTL files (~4.5 GB) | 1–3 h |
| 3 | `python -m floodwatch.fetch merge-recent` | 2025 → today (IMERG late/early) | ~10 min |
| 4 | `python -m floodwatch.merge_cube` | `merge_rs_cube.npz` (RS crop, V07B final) | ~20 min |
| 5 | `python -m floodwatch.study --stage units` | corridor units, municipal cell weights, municipal rainfall | ~5 min |
| 6 | download `geoft_bho_ach_otto_nivel_06.gpkg` (1.7 GB, metadados.snirh.gov.br) to `data/raw/ana/bho/` | ANA ottobacias level 6 | ~10 min |
| 7 | `python -m floodwatch.upstream basins` | `upstream_weights.csv`, `upstream_units.csv`, `upstream_basins.geojson` | ~10 min |
| 8 | `python -m floodwatch.upstream rain` | `upstream_rain.csv.gz` (1998 → today) | ~20 min |
| 9 | `python -m floodwatch.study --stage data` | indices, events, case-control sample | ~5 min |
| 10 | `python -m floodwatch.study --stage eval` | `results.json` | ~30 min |
| 11 | `python -m floodwatch.validation_2025` | `validation_2025.json` | ~3 min |
| 12 | `python -m floodwatch.second_trigger` | `second_trigger.json` (frozen 3-day trigger) | ~5 min |
| 13 | `python -m floodwatch.figures` | ROC, risk multiplier, May-2024 timeline, event leads, road check (EDI; `_API` files) | ~3 min |
| 14 | `python -m floodwatch.ana download` then `series` | HidroWeb stages (sequential, paced), `ana_levels.csv.gz` | ~15 min |
| 15 | `python -m floodwatch.ana_validation upstream`, `rivers`, `river-predictor` | `upstream_results.json`, `river_validation.json`, `river_predictor.json` | ~40 min |
| 16 | `python -m floodwatch.forecast_skill download` then `evaluate` | ECMWF × GFS verification (paced; can take hours) | hours |
| 17 | `python -m floodwatch.forecast` | `data/processed/forecast/runs/<utc>/` + SQLite archive | ~3 min |
| 18 | `streamlit run app.py` | http://localhost:8501 | – |
| – | `pytest -q` | 78 tests (no network) | ~1 min |

### Supplementary analyses (protocol §§9.5–9.11)

Copernicus downloads need a free ECMWF account token in `~/.cdsapirc` (`url: https://cds.climate.copernicus.eu/api`,
`key: <token>`) and, once per account, the ERA5-Land licence (CDS) plus the EWDS terms and the CEMS-FLOODS licence
(EWDS). Both stores accept one request at a time per dataset; the downloaders wait 15 min and retry while the queue is full.

| Command | Output | Time |
|---|---|---|
| `python -m floodwatch.stats_extra` | `stats_extra.json` (SEDI, economic value, power; §9.10) | ~10 min |
| `python -m floodwatch.ground_truth download`, then without arguments | `ground_truth.json` (PRF, Copernicus EMS; §9.9) | ~5 min |
| `python -m floodwatch.hindcast download` | `data/raw/hindcast/` (Open-Meteo past runs, paced by the free quota) | 1–2 days |
| `python -m floodwatch.hindcast evaluate`, then `bias-correction` | `hindcast.json`, `bias_correction.json` (§9.5, §9.6) | ~1 h |
| `python -m floodwatch.glofas download` then `evaluate` | `glofas.json` (§9.8) | hours (queue) |
| `python -m floodwatch.soil_moisture download` then `evaluate` | `soil_moisture.json` (§9.11) | hours (queue) |
| `python -m floodwatch.grid_check download` then `evaluate` | `grid_check.json` (0.5° vs 0.25°, §9.7 note) | ~1 h + ~15 min |

Order matters: step 12 must follow step 10 (it needs the final thresholds), and steps 13 and 17 read the rule built from
both (`floodwatch/rules.py`).

## Daily operation

Only step 17 is needed. It refreshes the last 14 days of MERGE (missing or *early* days), recomputes the basin rainfall
from 2025 onwards, fetches the latest 12 UTC ECMWF and GFS runs on the 632-point basin grid (paced requests, `Retry-After`
honoured; if a 12 UTC run is not available yet, the 06 and then the 00 UTC run is used) and applies the frozen rules.
If CPTEC is unreachable the local MERGE files are kept; Open-Meteo is required. It then archives the ensemble
probabilities (ECMWF ENS and GEFS on the 180-point 0.5° grid, table `ensemble`, protocol §9.7; about 20 min, and a
failure is printed but never blocks the forecast; ECMWF ENS from ECMWF Open Data, see *ECMWF ENS source* below); this run's probabilities also go to
`runs/<utc>/ensemble_levels.csv` for the dashboard. Last, `forecast_db.write_summary` writes `verification.json`
and `verification_daily.csv` (the same verification for ECMWF, GFS, Consensus, the multi-model consensus, ECMWF ENS
and GEFS, per day, model, lead and index; the multi-model consensus is derived from the archived runs each time,
decision log 2026-12-06), and `official_records.json` (the S2iD export vs the rule on observed rainfall and the archived
forecasts, `floodwatch.s2id_records`), all published with the run. Today's run also writes
`data/processed/forecast/observed_levels.csv` (the frozen rule on observed MERGE rainfall for the last 75 days; not
published, used for that summary). A cloud run takes about 20 min in total.

- **Where it runs (since 2026-11-07).** `.github/workflows/daily-forecast.yml` (windows-latest, cron 20:10 UTC = 17:10
  Brasília since 2026-12-07, 20:00 UTC before; also `workflow_dispatch`) runs `scripts/daily_update.ps1` in the cloud. State between runs: MERGE files in
  the Actions cache (`merge-v1-*`, re-downloadable) and `forecasts.sqlite` on the branch `archive` (restored before the
  run, force-pushed as a single commit after it; this is the authoritative archive, a local copy is stale). The push
  only happens if `python -m floodwatch.forecast_db check` passes (SQLite integrity, no table has fewer rows than
  before the run); the copy restored at the start of each run is kept 30 days as the artifact
  `forecast-archive-before-<run id>` (download it from the run page to recover an earlier archive). Start a
  run by hand with `gh workflow run daily-forecast.yml`. S2iD blocks IP addresses outside Brazil, so the workflow does
  not export it: the project PC (in Brazil, switched on about once a week) pushes the export to the branch `s2id`
  and every run loads the latest one (`FLOODWATCH_S2ID=file`; re-loading is harmless, the 60-day registration window
  covers the weeks between exports, and the log warns when it is over 10 days old). On the PC,
  `scripts/install_s2id_task.ps1` registers the task "RS Corridor Flood Watch - S2iD export" (5 min after logon and
  12:00, skipped if the last export is under 20 h old; log `logs/s2id_export.log`); export by hand with
  `./scripts/s2id_export.ps1`. A VM in Brazil is an alternative that needs no PC: [s2id-vm.md](s2id-vm.md). When a
  browser export fails, the page the site served (`logs/s2id_failure/`) is uploaded as the run artifact
  `s2id-failure-<run id>`.
- `scripts/install_daily_task.ps1 [-Python <path to python.exe>]` registers the former local alternative, a Windows
  scheduled task (21:30 local, catches up after the PC was off) running the same `scripts/daily_update.ps1`. Its task
  is disabled; do not enable it alongside the workflow (both push to `main`). Remove it with
  `Unregister-ScheduledTask -TaskName 'RS Corridor Flood Watch - daily update'`.
- **Catch-up.** `python -m floodwatch.forecast` first reconstructs the issuances of days without a run (computer off),
  up to 14 days back, from each day's 12 UTC runs (Open-Meteo keeps past runs) and the rainfall observed up to that day
  (`backfill: true` in the run metadata), then makes today's run. `--no-catchup` skips the reconstruction.
  - *Issue date.* Today's issue date is the newest 12 UTC run published by ECMWF or GFS. An archived run counts as the
    issuance of a day only when its ECMWF and GFS runs were initialised that day (a 06/00 UTC fallback counts for its
    day). A day is reconstructed only once both models have published its 12 UTC run, so a 12 UTC run that is merely
    late is never replaced by its 06/00 UTC fallback. A day whose only run is mixed (below) is retried while it is
    within the 14 days, even after later days were archived.
  - *Mixed initialisation days.* Each run records the initialisation of the four models it used: ECMWF and GFS in
    `metadata.json` (`runs`) and the runs table, all four in `latest.json` (`inits`, written after the ensembles are
    archived). When they are not all from the issue day (another hour of the same day is fine), the run log prints
    `WARNING mixed initialisation days (ECMWF …, GFS …, ECMWF ENS …, GEFS …)`, which is also a warning annotation on
    the GitHub run summary; `latest.json` has `mixed_init: true` with `off_day` (the models from another day); the
    dashboard header shows a chip "runs from different days", in the page's language (details in its tooltip)
    and the PDF briefing a note.
  - *What the warning means.* The run started before one model's 12 UTC run reached its source, so that model's
    previous run was used and its levels are a day older. If it was ECMWF or GFS, the run is not counted as the
    issuance of its day and a later run reconstructs it from both 12 UTC runs. If it was an ensemble, nothing is
    redone: the ensemble probabilities of that run stay from another day (Open-Meteo serves no past ensemble run; a
    late ECMWF ENS from Open Data is not fetched again). An
    occasional warning after a late GitHub start is harmless; one every day means the schedule is too early.
  - *Known gap.* A mixed run stays in the verification views. A reconstruction supersedes it there only when both have
    the same observed cutoff (the usual case); when MERGE was also late, the mixed run keeps its cells. Excluding mixed
    runs from the verification would change how the prospective verification is defined, so it is left for a decision.
- **ECMWF ENS source (since 2026-12-07, protocol §9.7 note).** The ECMWF ENS is the issue day's 12 UTC run from
  ECMWF Open Data (`floodwatch.ens_opendata`: `tp` at steps 24–168 h by HTTP byte ranges from data.ecmwf.int, cropped to
  RS; 50 perturbed members; about 165 MB and 3 min). Open Data publishes it at 19:40 UTC, the latest of the four
  inputs; the cron is 30 min later (20:10 UTC), off the full hour. If the run starts before Open Data has it, or the
  download fails, the log says `not published on ECMWF Open Data yet; using Open-Meteo` or `ECMWF Open Data failed
  (…); falling back to Open-Meteo`: Open-Meteo's latest ECMWF ENS run is used (usually 00 or 06 UTC of the same day,
  until about 23:00 UTC), with the control member dropped so the run has 50 members either way. Success prints
  `ensemble ECMWF ENS from ECMWF Open Data: 350 fields, … MB, … s`. Which source a run used: `latest.json` (`sources`,
  `members`) or `SELECT run_id, source, members, init_utc FROM ensemble WHERE model = 'ECMWF ENS' GROUP BY run_id`
  (NULL source = Open-Meteo, before the switch). The comparison that justified the switch is rerun with
  `python -m floodwatch.ens_source_check evaluate` (cached runs in `data/raw/ens_opendata/`; `live YYYY-MM-DD` fetches a
  new 12 UTC run from both sources while Open-Meteo still serves it).
- **Flood occurrences.** Preliminary reports go in `data/raw/reports/preliminary_reports.csv`
  (columns `date`, `municipio`, `tipo`, `fonte`, `url`, `observacao`: date, municipality, type, source, URL, note; types `alagamento`,
  `enxurrada`, `inundação`: urban flooding, flash flood, riverine flood). Each run checks, at most once a
  week, the Atlas Digital download page (`floodwatch.official_records`); a new S2iD release is downloaded with
  provenance and loaded into the archive (`data/raw/atlas/official_release.json`). The public S2iD report "Danos
  informados" (RS, flood COBRADEs, last 60 days of registrations) is exported with a headless Microsoft Edge driven by
  Playwright (`requirements-pipeline.txt`; Edge must be installed) on the PC in Brazil (see above), saved to
  `data/raw/s2id/` (ignored by git) with provenance, and its corridor records are loaded into the archive; in the
  workflow (`FLOODWATCH_S2ID=file`) the run only loads the export restored from the branch `s2id`. A preliminary
  report counts only when no official record exists in the same municipality within ±1 day. If the export fails
  (form changed, site down) the run continues and prints `S2iD export failed`. `python -m floodwatch.official_records`
  forces both checks.
- **Publishing.** When the folder is a git repository with a remote, the same script keeps only the newest run folder
  in git (`data/processed/forecast/runs/` is ignored; the latest one is force-added), commits it as
  `Daily forecast <run id>` and pushes. Streamlit Community Cloud redeploys from the push, so the hosted app shows the
  new run a few minutes later. Pass `-NoPublish` to skip this step. The hosted app only changes on days a run
  succeeds; after 36 h without a new run the page shows a warning.
- **When the hosted app looks out of date.** The app follows `main`: a merged PR redeploys it the same way as the daily
  commit. Check three things before suspecting the deploy:
  - Did the merge change the dashboard at all? PRs that touch only the study, docs or tests change nothing visible.
  - Is the browser tab older than the deploy? An open tab keeps its old session until it is reloaded.
  - When did the daily run start? GitHub queues scheduled workflows. The runs scheduled for 20:00 UTC on 24–27 Nov
    2026 started between 02:26 and 03:17 UTC the next day, so the new forecast appeared around midnight in Brasília,
    not at 17:30 (`gh run list --workflow daily-forecast.yml`).
- Every run is ingested into `data/processed/forecast/forecasts.sqlite` (schema `sql/schema.sql`), with the rule it
  used. Each run also stores the last observed days, so later runs verify earlier forecasts (view `verification`).
  Queries: `python -m floodwatch.forecast_db report` or `sqlite3 data/processed/forecast/forecasts.sqlite < sql/validation.sql`.
  Rebuild from the run folders: `python -m floodwatch.forecast_db ingest-all` (the daily task prunes folders older
  than 30 days, so the SQLite file — not the folders — is the long-term archive; back it up before rebuilding). Load official records of a new Atlas
  release: `python -m floodwatch.forecast_db events <atlas.csv>`.
- **Multi-model consensus vs the current Consensus** (comparison pre-registered in the decision log, 2026-12-06). Run it
  by hand on the authoritative archive. It is not scheduled and switches nothing:

  ```
  git fetch origin main archive
  git show origin/archive:forecasts.sqlite > forecasts-archive.sqlite
  python -m floodwatch.multimodel_check --db forecasts-archive.sqlite
  ```

  It reads the merge time of the multi-model PR from `origin/main`; `--merged-at` overrides it. Until 30 live issue
  days with all four systems exist, and final MERGE covers the last D+3, it only prints progress. Then it appends the
  result (API, D+1–D+3: CSI and FAR of both models, the verdict, and official records as descriptive) as a row of the
  decision log in `docs/protocol.md`, once; `--dry-run` prints it without writing. Commit that row in a PR. A switch of
  the first/default model, if the criterion is met, is a separate PR after review.

## Reproducibility

- Bootstrap: seed `20261103`, 2,000 replicates (forecast verification: seed `20261104`).
- MERGE product version checked per day (V07B final required for 1998–2024).
- Every downloaded file has a sibling `.http.json` (URL, time, size, SHA-256).
- `climate-indices` is pinned to 3.0.0 and the index code refuses any other version.
