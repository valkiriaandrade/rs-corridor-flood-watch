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
failure is printed but never blocks the forecast; ECMWF ENS from ECMWF Open Data and GEFS from NOAA's files on AWS,
both pinned to the issue day's 12 UTC run, see *ECMWF ENS source* and *GEFS source* below); this run's probabilities also go to
`runs/<utc>/ensemble_levels.csv` for the dashboard. Last, `forecast_db.write_summary` writes `verification.json`
and `verification_daily.csv` (the same verification for ECMWF, GFS, Consensus, the multi-model consensus, ECMWF ENS
and GEFS, per day, model, lead and index; the multi-model consensus is derived from the archived runs each time,
decision log 2026-12-06), and `official_records.json` (the S2iD export vs the rule on observed rainfall and the archived
forecasts, `floodwatch.s2id_records`), all published with the run. Today's run also writes
`data/processed/forecast/observed_levels.csv` (the frozen rule on observed MERGE rainfall for the last 75 days; not
published, used for that summary). A cloud run takes about 20 min in total.

- **Where it runs (since 2026-11-07).** `.github/workflows/daily-forecast.yml` (windows-latest, cron 20:10 UTC = 17:10
  Brasília since 2026-12-07, 20:00 UTC before; also `workflow_dispatch` and `repository_dispatch`, see *Starting the
  run*) runs `scripts/daily_update.ps1` in the cloud. State between runs: MERGE files in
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
- **Starting the run (since 2026-12-10).** GitHub often starts the cron late: the runs of 7, 8 and 9 Dec 2026 started
  at 06:36, 04:42 and 08:48 UTC the next day, 8–13 h after 20:10 UTC. The workflow can therefore be started from
  outside at 20:10 UTC, and the cron stays as a backup. Every run first runs the job `due` (`python -m
  floodwatch.run_due`, standard library only, on ubuntu-latest). It reads `latest.json` on `main` and skips the forecast
  job when today's issuance is already published with all four systems on its 12 UTC run. Today's issuance is the
  newest 12 UTC run of ECMWF or GFS at Open-Meteo. So a late backup run does not redo what an external trigger already
  did, but it does run when the published issuance is older or has a system off the 12 UTC run. When in doubt (no
  `latest.json`, Open-Meteo unreachable) the run goes ahead. Two runs never overlap (concurrency group
  `daily-forecast`), and a run queued behind another sees the `latest.json` that one pushed. Ways to start it:
  - `gh workflow run daily-forecast.yml --repo valkiriaandrade/rs-corridor-flood-watch` (`workflow_dispatch`; add
    `-f force=true` to run even when the issuance is already published). Over the REST API: `POST
    https://api.github.com/repos/valkiriaandrade/rs-corridor-flood-watch/actions/workflows/daily-forecast.yml/dispatches`
    with the body `{"ref": "main"}`, using a fine-grained token for this repository with **Actions: read and write**.
  - `repository_dispatch`: `POST https://api.github.com/repos/valkiriaandrade/rs-corridor-flood-watch/dispatches` with
    the body `{"event_type": "daily-forecast"}` (optionally `"client_payload": {"force": true}`), using a fine-grained
    token for this repository with **Contents: read and write**. It always runs the workflow of `main`.
  - From the project PC's Task Scheduler (not set up; to be decided): a daily task at 17:10 Brasília time (20:10 UTC),
    for example
    `schtasks /Create /TN "RS Corridor Flood Watch - start daily forecast" /SC DAILY /ST 17:10 /TR "gh workflow run daily-forecast.yml --repo valkiriaandrade/rs-corridor-flood-watch"`
    with `gh` logged in for the user who runs the task (or an `Invoke-RestMethod` call with the token above, kept out
    of the repository). The PC must be on at 17:10; on other days the cron backup runs.
  - `latest.json` records when the run started (`run_started_utc`: the start of the `due` job; for a local run, the
    start of `python -m floodwatch.forecast`) and what started it (`run_trigger`: `schedule`, `workflow_dispatch`,
    `repository_dispatch`, or `local`).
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
  - *Cycles.* Each run records the run (date and hour, the "cycle") of the four systems it used: ECMWF and GFS in
    `metadata.json` (`runs`) and the runs table; ECMWF ENS and GEFS in `metadata.json` (`ensemble_runs`) and in each
    row of the `ensemble` table (`init_utc`, with `source`); all four in `latest.json` (`inits`, written after the
    ensembles are archived). Every system asks for the issue day's 12 UTC run. One that fell back to another run is
    listed in `off_cycle` (`latest.json`, `metadata.json`); a fallback on the issue day (06 or 00 UTC) prints
    `WARNING not on the 12 UTC run of <day> (…)`. The dashboard header always shows one chip per system with its
    cycle (ECMWF, GFS, ECMWF ENS, GEFS, e.g. "ECMWF ENS 09/12 12 UTC" on the PT-BR page, "ECMWF ENS 09 Dec 12 UTC" on
    the English page; source in the tooltip); a chip not on the issue day's 12 UTC run has an amber border.
  - *Card note.* `verification.json` lists, per ensemble, the issue days whose run was not the issue day's 12 UTC run
    (`off_cycle`, from `ensemble.init_utc` of the issuances the verification uses). The GEFS, multi-model and ECMWF
    ENS accuracy cards show a short note until the last of those issue days + 30 days (the last day it can be in the
    30-day window), then drop it by themselves. The note says "later … which favours" only when every such run still
    in the window was a later one (the multi-model card carries the GEFS note). No score changes.
  - *Mixed initialisation days.* When the systems are not all from the issue day, the run log prints
    `WARNING mixed initialisation days (ECMWF …, GFS …, ECMWF ENS …, GEFS …)`, which is also a warning annotation on
    the GitHub run summary; `latest.json` has `mixed_init: true` with `off_day` (the models from another day); the
    dashboard header adds a chip "runs from different days" that names them, in the page's language (details in its
    tooltip), and the PDF briefing a note.
  - *What the warning means.* The run started before one model's 12 UTC run reached its source, so that model's
    previous run was used and its levels are a day older. If it was ECMWF or GFS, the run is not counted as the
    issuance of its day and a later run reconstructs it from both 12 UTC runs. If it was an ensemble, nothing is
    redone: the ensemble probabilities of that run stay from another day. Since both ensembles are pinned to the
    issue day's 12 UTC run (ECMWF Open Data, NOAA AWS), this happens only when their download failed and Open-Meteo's
    latest run was used (the log says `falling back to Open-Meteo`). An occasional warning is harmless; one every
    day means the schedule is too early or a source is failing.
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
- **GEFS source (since 2026-12-10, protocol §9.7 note, decision log 2026-12-10).** The GEFS is the issue day's 12 UTC
  run from NOAA's files on AWS (`floodwatch.gefs_aws`: bucket `noaa-gefs-pds`, 0.25° `pgrb2s` files, the 6-h APCP
  buckets of steps 6–168 h fetched by byte ranges from each file's `.idx`, cropped to RS; control plus 30 members =
  31, as Open-Meteo's `gfs025`; about 240 MB and 40 s). Open-Meteo serves only its latest GEFS run and cannot be asked
  for a given run, which is why a late start used to get the next day's run. NOAA's 12 UTC run is complete at about
  17:00 UTC and stays available. If it is not complete, the log says `… not complete on NOAA AWS` and the same day's
  06, then 00 UTC run is used (flagged, `off_cycle`); if the download fails, `NOAA AWS failed (…); falling back to
  Open-Meteo` and Open-Meteo's latest run is used. Success prints `ensemble GEFS from NOAA AWS: 868 fields, … MB, … s`;
  `sources` in `latest.json` says `noaa-aws`. Fetch one run by hand: `python -m floodwatch.gefs_aws 20261209`.
- **Flood occurrences.** Preliminary reports go in `data/raw/reports/preliminary_reports.csv`
  (columns `date,municipality,type,source,url,note`; types `urban flooding`, `flash flood`, `riverine flood`; files in
  the Portuguese format used before 2026-12-08 are still read). Each run checks, at most once a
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
