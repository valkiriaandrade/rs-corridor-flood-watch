"""Daily corridor forecast: frozen study rules applied to ECMWF / GFS deterministic runs.

Rainfall of each municipality is the area-weighted mean over its upstream basin (ANA ottobacias, floodwatch.upstream):
  observed  MERGE daily (V07B final to 2024, IMERG late/early afterwards, product flagged per day)
  forecast  Open-Meteo single-runs API, latest 12 UTC run, hourly totals on a 0.25-degree grid covering every
            upstream basin, summed over the 12-12 UTC window (MERGE convention) and aggregated to each basin by area
EDI (calibration 1999-2012) and API (k = 0.90) are computed on observed + forecast rainfall and classified with
floodwatch.rules (Watch / Warning thresholds plus the frozen 3-day trigger).

Catch-up: days without a run (computer off) are reconstructed first, each from that day's 12 UTC runs (Open-Meteo
keeps past runs) and the observed rainfall up to that day, so the verification archive has no gaps. Their metadata
says `backfill: true`; the observed rainfall used is the version available when they were processed.

Issue date: an issuance is the pair of ECMWF and GFS runs initialised on the same day. Today's issue date is the newest
12 UTC initialisation published by either model. If one model has not published it yet (ECMWF's 12 UTC run reaches
Open-Meteo hours after GFS's), today's run uses that model's previous run: the run is flagged `mixed_init` (run log,
metadata.json, latest.json, dashboard) and does not count as the issuance of its day, so a later run reconstructs that
issuance from both 12 UTC runs, as soon as both are published (a failed reconstruction is retried while the day is in
the catch-up window). A run made too early therefore never shifts the archive by one day. The ensembles (ECMWF ENS,
GEFS) are checked too: one initialised on another day sets `mixed_init` in latest.json and the dashboard, but past
ensemble runs are not fetched again, so it never triggers a reconstruction.

Cycle of every system: each one asks for the issue day's 12 UTC run (ECMWF ENS from ECMWF Open Data, GEFS from NOAA's
files on AWS, both pinned by cycle, so a run that starts late still gets that run). A system that had to fall back to
another run is listed in `off_cycle` (latest.json, metadata.json) and in the run log; latest.json also records when the
run started (`run_started_utc`) and what started it (`run_trigger`: schedule, workflow_dispatch, repository_dispatch or
local).
    python -m floodwatch.forecast                 # catch up missing days (up to 14), then today's run
    python -m floodwatch.forecast --no-catchup    # today's run only
"""

import json
import os
import time
from datetime import UTC, datetime
from urllib.parse import urlencode

import geopandas as gpd
import numpy as np
import pandas as pd
import requests

from . import indices, rules, study, upstream
from .paths import FORECAST as OUT, FORECAST_RAW as RAWF, ROOT

MODELS = {'ECMWF': ('ecmwf_ifs', 'ecmwf_ifs'), 'GFS': ('gfs_global', 'ncep_gfs013')}  # Open-Meteo model, metadata id
FORECAST_DAYS = 10
BACKFILL_DAYS = 14  # how far back missing issuances are reconstructed
OBSERVED_DAYS_KEPT = 3  # last observed days stored with each run (verification of earlier forecasts)
OBSERVED_LEVELS_DAYS = 75  # today's run also writes the rule on observed rain for this many days (official records)


def daily_12utc(hourly):
    """Hourly totals (value at hour h accumulates (h-1, h], UTC index) -> 24-h totals for windows ending 12 UTC.

    The window labelled D covers 13 UTC of D-1 .. 12 UTC of D (the MERGE convention). Incomplete windows are NaN.
    """
    t = hourly.index
    label = (t - pd.Timedelta(hours=12, minutes=1)).floor('D') + pd.Timedelta(days=1)
    g = hourly.groupby(label.tz_localize(None))
    return g.sum(min_count=24).where(g.count() == 24)


def latest_run(meta_id):
    """Most recent 12 UTC initialisation already published by Open-Meteo for this model."""
    # 404 here is transient (seen 2026-11-14 while Open-Meteo republished the file): retried like a 5xx
    meta = _get(f'https://api.open-meteo.com/data/{meta_id}/static/meta.json', timeout=20, retry_on=(404,)).json()
    latest = pd.Timestamp(meta['last_run_initialisation_time'], unit='s', tz='UTC')
    run = latest.floor('D') + pd.Timedelta(hours=12)
    return run if run <= latest else run - pd.Timedelta(days=1)


def latest_runs():
    """{model: latest 12 UTC run published at Open-Meteo}."""
    return {model: latest_run(meta_id) for model, (_, meta_id) in MODELS.items()}


def intended_issue(latest=None):
    """Today's issue date (as its 12 UTC initialisation): the newest 12 UTC run published by either model."""
    return max((latest or latest_runs()).values())


def _utc_naive(value):
    """Initialisation time as a naive UTC timestamp; None if missing."""
    if value is None or value != value:
        return None
    t = pd.Timestamp(value)
    return t.tz_convert(None) if t.tzinfo else t


def _init_day(value):
    """UTC day (naive, midnight) of an initialisation time; None if missing."""
    t = _utc_naive(value)
    return None if t is None else t.normalize()


def issue_day(ecmwf_run, gfs_run=None):
    """Issuance day of a run: the common UTC day of its ECMWF and GFS initialisations (06/00 UTC fallbacks count for
    their day). None when they differ (a mixed run is not the issuance of either day). Without a GFS run (older
    archive rows) the ECMWF day."""
    e, g = _init_day(ecmwf_run), _init_day(gfs_run)
    if e is None:
        return None
    return e if g is None or g == e else None


def init_check(runs, ensembles=None):
    """Initialisations of one forecast: runs = {ECMWF, GFS: init (ISO)}, ensembles = {ECMWF ENS, GEFS: init} when
    archived. issue_date = the newest deterministic initialisation day (ISO); off_day = the models initialised on
    another day (a 06/00 UTC fallback or an ensemble run at another hour of the same day is the same day); mixed_init =
    any model off the day; off_cycle = the models not on the issue day's 12 UTC run (fallbacks and other days);
    inits = every initialisation used."""
    issue = max(_init_day(r) for r in runs.values())
    inits = {**runs, **{m: r for m, r in (ensembles or {}).items() if r}}
    off = [m for m, r in inits.items() if _init_day(r) != issue]
    cycle = issue + pd.Timedelta(hours=12)
    off_cycle = [m for m, r in inits.items() if _utc_naive(r) != cycle]
    return {
        'issue_date': str(issue.date()),
        'mixed_init': bool(off),
        'off_day': off,
        'off_cycle': off_cycle,
        'inits': inits,
    }


def mixed_warning(check):
    """Run-log line for a forecast whose models were initialised on different days."""
    used = ', '.join(f'{m} {pd.Timestamp(r):%Y-%m-%dT%HZ}' for m, r in check['inits'].items())
    det = [m for m in check['off_day'] if m in MODELS]
    ens = [m for m in check['off_day'] if m not in MODELS]
    parts = []
    if det:
        parts.append(
            f'not counted as the issuance of {check["issue_date"]}; a later run reconstructs it once both 12 UTC runs '
            'are published'
        )
    if ens:
        parts.append(f'{" and ".join(ens)} from another day (past ensemble runs cannot be reconstructed)')
    return f'WARNING mixed initialisation days ({used}): ' + '; '.join(parts) + '.'


def report_mixed(check):
    """Print the warning; on GitHub Actions also as an annotation, so it shows on the run summary."""
    print(mixed_warning(check))
    if os.environ.get('GITHUB_ACTIONS') == 'true':
        print('::warning title=Mixed initialisation days::' + mixed_warning(check))


def cycle_warning(check):
    """Run-log line for the systems that are on the issue day but not on its 12 UTC run (a 06/00 UTC fallback); ''
    when there are none (systems from another day are reported by mixed_warning)."""
    same_day = [m for m in check.get('off_cycle', []) if m not in check['off_day']]
    if not same_day:
        return ''
    used = ', '.join(f'{m} {pd.Timestamp(check["inits"][m]):%Y-%m-%dT%HZ}' for m in same_day)
    return f'WARNING not on the 12 UTC run of {check["issue_date"]} ({used}): that run was not available.'


def report_cycles(check):
    """Every warning about the initialisations of one forecast (other day, other hour of the issue day)."""
    if check['mixed_init']:
        report_mixed(check)
    if line := cycle_warning(check):
        print(line)
        if os.environ.get('GITHUB_ACTIONS') == 'true':
            print('::warning title=Fallback run::' + line)


RUN_STARTED = datetime.now(UTC)  # when this process started (latest.json `run_started_utc` unless the workflow sets it)


def run_info():
    """When and how this run started: FLOODWATCH_RUN_STARTED (set by the workflow at the job's start) or the process
    start, and the GitHub event that started it (`local` outside GitHub Actions)."""
    started = os.environ.get('FLOODWATCH_RUN_STARTED') or RUN_STARTED.strftime('%Y-%m-%dT%H:%M:%SZ')
    return {'run_started_utc': started, 'run_trigger': os.environ.get('GITHUB_EVENT_NAME') or 'local'}


def write_latest(run_dir, check):
    """latest.json: the run the dashboard shows, its issue date, the initialisations, the mixed_init / off_cycle flags
    and when the run started."""
    latest = {'run': run_dir.relative_to(ROOT).as_posix(), **check, **run_info()}
    (OUT / 'latest.json').write_text(json.dumps(latest, indent=1, default=str), encoding='utf-8')


def publish_inits(run_dir, ensembles):
    """After the ensembles are archived: latest.json with the initialisations of all four models, the source of each
    and the ensembles' member counts; a warning when an ensemble comes from another day (a deterministic mix was
    already reported by run()). ensembles = ensemble.archive(): {model: {'init', 'source', 'members'}} (or, as
    before the source switch, {model: init})."""
    meta = json.loads((run_dir / 'metadata.json').read_text(encoding='utf-8'))
    info = {m: e if isinstance(e, dict) else {'init': e} for m, e in (ensembles or {}).items()}
    check = init_check(meta['runs'], {m: e.get('init') for m, e in info.items()})
    ens_check = {
        **check,
        'off_day': [m for m in check['off_day'] if m not in MODELS],
        'off_cycle': [m for m in check['off_cycle'] if m not in MODELS],
    }
    ens_check['mixed_init'] = bool(ens_check['off_day'])
    report_cycles(ens_check)  # the deterministic runs were already reported by run()
    # the run folder carries the cycle of every system too (metadata.json `ensemble_runs`, `off_cycle`)
    meta['ensemble_runs'] = {m: e.get('init') for m, e in info.items()}
    meta['off_cycle'] = check['off_cycle']
    (run_dir / 'metadata.json').write_text(json.dumps(meta, indent=1, default=str), encoding='utf-8')
    check['sources'] = {
        **{m: 'open-meteo' for m in meta['runs']},
        **{m: e['source'] for m, e in info.items() if 'source' in e},
    }
    check['members'] = {m: e['members'] for m, e in info.items() if 'members' in e}
    write_latest(run_dir, check)
    return check


def _get(url, tries=4, timeout=90, retry_on=()):
    """GET with polite pacing: honours 429/5xx by waiting (Retry-After when given), never hammers the server.
    Dropped connections / timeouts are retried the same way (seen from cloud runners: connection reset)."""
    for attempt in range(tries):
        try:
            r = requests.get(url, timeout=timeout)
        except (requests.ConnectionError, requests.Timeout):
            if attempt == tries - 1:
                raise
            time.sleep(20 * (attempt + 1))
            continue
        if r.status_code in (429, 500, 502, 503, 504, *retry_on) and attempt < tries - 1:
            time.sleep(float(r.headers.get('Retry-After', 20 * (attempt + 1))))
            continue
        r.raise_for_status()
        return r


FALLBACK_HOURS = (6, 12)  # 12 UTC run missing -> 06 UTC, then 00 UTC of the same day (never a later run)


def _run_missing(r):
    """Open-Meteo answers 400 'The requested model run is not available' for a run it never received
    (seen 2026-11-24: GFS 2026-11-23T12Z missing while 06Z and 18Z existed)."""
    if r.status_code != 400:
        return False
    try:
        return 'not available' in r.json().get('reason', '')
    except ValueError:
        return False


def forecast_daily(points, model, stamp, run=None, batch_size=50, pause=1.0):
    """Daily 12-12 UTC forecast rainfall (date x point id) for `points` (columns point, lat, lon); raw JSON archived.

    run: initialisation time (UTC); default = the latest 12 UTC run published for the model. If that run is not
    available, the earlier runs of the same day are used (FALLBACK_HOURS); the run actually used is returned. The
    forecast windows stay those of the nominal 12 UTC issuance."""
    identifier, meta_id = MODELS[model]
    nominal = latest_run(meta_id) if run is None else pd.Timestamp(run)
    candidates = [nominal] + [nominal - pd.Timedelta(hours=h) for h in FALLBACK_HOURS]
    pts = list(zip(points.point, points.lat, points.lon))
    rows = []
    run = None
    for off in range(0, len(pts), batch_size):
        if off:
            time.sleep(pause)
        batch = pts[off : off + batch_size]
        params = {
            'latitude': ','.join(f'{p[1]:.4f}' for p in batch),
            'longitude': ','.join(f'{p[2]:.4f}' for p in batch),
            'hourly': 'precipitation',
            'models': identifier,
            'forecast_days': FORECAST_DAYS,
            'timezone': 'UTC',
        }
        url = 'https://single-runs-api.open-meteo.com/v1/forecast?'
        for cand in candidates if run is None else [run]:  # first batch picks the run; the others reuse it
            try:
                r = _get(url + urlencode({**params, 'run': cand.strftime('%Y-%m-%dT%H:%M')}))
                break
            except requests.HTTPError as error:
                if run is not None or not _run_missing(error.response):
                    raise
                print(f'{model} run {cand:%Y-%m-%dT%HZ} not available at Open-Meteo')
        else:
            raise RuntimeError(f'{model}: no run available among ' + ', '.join(f'{c:%Y-%m-%dT%HZ}' for c in candidates))
        run = cand
        path = RAWF / stamp / f'{model}_{off}.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(r.content)
        bodies = r.json()
        bodies = bodies if isinstance(bodies, list) else [bodies]
        if len(bodies) != len(batch):
            raise ValueError('Open-Meteo: incomplete response')
        for (point, _, _), body in zip(batch, bodies):
            t = pd.to_datetime(body['hourly']['time'], utc=True)
            for day, val in daily_12utc(pd.Series(body['hourly']['precipitation'], index=t, dtype=float)).items():
                rows.append({'point': point, 'date': day, 'rain_mm': val})
    df = pd.DataFrame(rows).pivot(index='date', columns='point', values='rain_mm')
    df.columns.name = None
    first_full = (nominal + pd.Timedelta(days=1)).tz_localize(None).normalize()
    return df.loc[first_full:].dropna(how='all'), run


def basin_mean(point_rain, weights):
    """Point forecasts (date x point) -> basin rainfall (date x codarea), area-weighted; NaN if any point is missing."""
    out = {}
    for code, w in weights.groupby('codarea'):
        v = point_rain[w.point.to_numpy()]
        mean = (v * w.area.to_numpy()).sum(axis=1) / w.area.sum()
        out[code] = mean.where(v.notna().all(axis=1))
    return pd.DataFrame(out)


def index_table(series):
    """Windowed predictors (P1..P30, PE, EDI, API) for observed + forecast rainfall, long format."""
    pe, edi, api = {}, {}, {}
    for code in series.columns:
        r, _ = indices.compute(series[code], study.CAL[0], study.CAL[1], series.index.max())
        pe[code], edi[code], api[code] = r.pe_mm.to_numpy(), r.edi.to_numpy(), indices.api(series[code])
    frame = lambda d: pd.DataFrame(d, index=series.index)
    return study.predictors(series, frame(pe), frame(edi), frame(api))


def refresh_merge(days):
    """Refresh recent MERGE files (missing days, 'early' -> newer versions); offline keeps the local files."""
    try:
        from .fetch import merge as fetch_merge

        today = pd.Timestamp.now(tz='UTC').tz_localize(None).normalize()
        fetch_merge(today - pd.Timedelta(days=days), today)
    except Exception as error:
        print('Recent MERGE not updated:', type(error).__name__)


def observed_rain():
    """Observed basin rainfall: study series to 2024 + recomputed MERGE from 2025; and the MERGE product per day."""
    hist = study.study_rain('2024-12-31')
    # 2 workers: each spawned worker re-imports this module (~600 MB on Windows); 6 workers ran out of memory on an
    # 8 GB machine (MemoryError, 2026-11-05) and were no faster (28 s vs 24 s for ~700 days).
    recent, states = upstream.compute_rain('2025-01-01', workers=2)
    return pd.concat([hist, recent[hist.columns]]), states


def run(issue=None, observed=None, states=None):
    """One forecast run. issue=None: today's run (latest 12 UTC runs, every observed day). issue=date: reconstructs
    the issuance of that date (its 12 UTC runs, observed rainfall up to that day); latest.json is not touched."""
    stamp = datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')
    while (OUT / 'runs' / stamp).exists():
        time.sleep(1)
        stamp = datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')
    units = gpd.read_file(study.OUT / 'units.geojson')
    units['codarea'] = units.codarea.astype(str)
    if observed is None:
        refresh_merge(BACKFILL_DAYS)
        observed, states = observed_rain()
    if issue is not None:
        issue = pd.Timestamp(issue).normalize()
        observed = observed.loc[:issue]
    cutoff = observed.index.max()
    init = None if issue is None else (issue + pd.Timedelta(hours=12)).tz_localize('UTC')
    points, point_weights = upstream.forecast_grid()
    rule = rules.load_rules()
    tables, runs = [], {}
    for model in MODELS:
        fc_points, model_init = forecast_daily(points, model, stamp, run=init)
        runs[model] = model_init.isoformat()
        fc = basin_mean(fc_points, point_weights)
        fc = fc.loc[fc.index > cutoff, observed.columns]
        gap = pd.date_range(cutoff + pd.Timedelta(days=1), fc.index.min() - pd.Timedelta(days=1)) if len(fc) else []
        series = pd.concat([observed, pd.DataFrame(np.nan, index=gap, columns=observed.columns), fc])
        table = index_table(series)
        # daily basin rainfall of the day itself (the predictors take the max over d-1 and d)
        table['rain_mm'] = (
            series.stack(future_stack=True).reindex(pd.MultiIndex.from_frame(table[['date', 'codarea']])).to_numpy()
        )
        if issue is None and not tables:  # the rule on observed rain, for the official-records section (s2id_records)
            o = table[(table.date <= cutoff) & (table.date > cutoff - pd.Timedelta(days=OBSERVED_LEVELS_DAYS))].copy()
            o['level'] = rules.classify(o.EDI, o.P3, rule['EDI'])
            o['level_api'] = rules.classify(o.API, o.P3, rule['API'])
            o[['date', 'codarea', 'rain_mm', 'P3', 'EDI', 'API', 'level', 'level_api']].to_csv(
                OUT / 'observed_levels.csv', index=False
            )
        table = table[table.date > cutoff - pd.Timedelta(days=OBSERVED_DAYS_KEPT)].copy()
        table['model'] = model
        table['source'] = np.where(table.date > cutoff, 'previsão', 'observado')
        table['level'] = rules.classify(table.EDI, table.P3, rule['EDI'])
        table['level_api'] = rules.classify(table.API, table.P3, rule['API'])
        tables.append(table)
    result = pd.concat(tables).merge(units[['codarea', 'nome', 'corridors']], on='codarea', how='left')
    check = init_check(runs)
    report_cycles(check)
    run_dir = OUT / 'runs' / stamp
    run_dir.mkdir(parents=True)
    result.to_csv(run_dir / 'municipal_levels.csv', index=False)
    last30 = pd.Series(states)
    last30 = last30[
        (last30.index >= str((cutoff - pd.Timedelta(days=29)).date())) & (last30.index <= str(cutoff.date()))
    ]
    meta = {
        'created_utc': stamp,
        'runs': runs,
        'observed_cutoff': str(cutoff.date()),
        'rainfall': f'upstream-basin mean (ANA ottobacias); forecast on a 0.25-degree grid of {len(points)} points',
        'antecedent_product_last_30d': last30.value_counts().to_dict(),
        'rules': {ix: r.as_dict() for ix, r in rule.items()},
        'api_k': indices.API_K,
        'units': len(units),
        'backfill': issue is not None,
        **{k: v for k, v in check.items() if k != 'inits'},
        'note': 'Rules validated with observed rainfall (MERGE V07B final, 2013-2024); with forecast rainfall they inherit the model error.',
    }
    (run_dir / 'metadata.json').write_text(json.dumps(meta, indent=1, default=str), encoding='utf-8')
    if issue is None:
        write_latest(run_dir, check)
    try:  # archive for later verification (sql/validation.sql); never blocks the forecast itself
        from .forecast_db import ingest

        ingest(run_dir)
    except Exception as error:
        print('forecast_db ingest failed:', error)
    print(('backfill ' if issue is not None else '') + f'run {stamp}: observed to {cutoff.date()}, models {runs}')
    return run_dir


def missing_issues(today_run):
    """Issue dates without an archived issuance, up to the day before today_run (today's intended issue,
    intended_issue()), at most BACKFILL_DAYS back: every day after the last issuance, plus earlier days whose only runs
    are mixed (ECMWF and GFS initialised on different days, e.g. a reconstruction that failed). Mixed runs do not count
    as an issuance. Days before the last issuance with no run at all are not redone."""
    from .forecast_db import connect

    con = connect()
    rows = con.execute('SELECT ecmwf_run, gfs_run FROM runs WHERE ecmwf_run IS NOT NULL').fetchall()
    con.close()
    if not rows:
        return []  # a fresh archive starts today; nothing to reconstruct
    have = {issue_day(e, g) for e, g in rows} - {None}
    mixed = {max(_init_day(e), _init_day(g)) for e, g in rows if g is not None and issue_day(e, g) is None} - have
    last = pd.Timestamp(today_run).tz_convert(None).normalize()
    oldest = last - pd.Timedelta(days=BACKFILL_DAYS)
    start = max(max(have) + pd.Timedelta(days=1), oldest) if have else oldest
    days = set(pd.date_range(start, last - pd.Timedelta(days=1))) | {d for d in mixed if oldest <= d < last}
    return sorted(d for d in days if d not in have)


def catchup_days(latest):
    """Issuances to reconstruct now: missing_issues up to today's intended issue, only for days whose 12 UTC run both
    models have published (a reconstruction never falls back to the 06/00 UTC run of a 12 UTC run that is only late)."""
    ready = min(latest.values()).tz_convert(None)
    return [d for d in missing_issues(intended_issue(latest)) if d + pd.Timedelta(hours=12) <= ready]


def daily(catchup=True):
    """What the scheduled task runs: reconstruct the missing issuances, then today's run; refresh the summaries."""
    todo = catchup_days(latest_runs()) if catchup else []
    if todo:
        print('reconstructing', [str(d.date()) for d in todo])
    refresh_merge(BACKFILL_DAYS + 2)
    observed, states = observed_rain()
    for d in todo:
        try:
            run(issue=d, observed=observed, states=states)
        except Exception as error:  # a missing past run never blocks today's forecast
            print(f'backfill {d.date()} failed:', type(error).__name__, error)
    run_dir = run(observed=observed, states=states)
    ensembles = {}
    try:  # ensemble probabilities (protocol §9.7): archived only, verified after a year; never blocks the forecast
        from . import ensemble

        ensembles = ensemble.archive(run_dir=run_dir, observed=observed) or {}
    except Exception as error:
        print('ensemble archive failed:', type(error).__name__, error)
    try:
        publish_inits(run_dir, ensembles)
    except Exception as error:
        print('initialisation check failed:', type(error).__name__, error)
    try:
        from . import official_records

        official_records.update()  # weekly: new Atlas Digital release
        official_records.update_s2id()  # daily: recent S2iD records (headless export of the public report)
    except Exception as error:
        print('official records not updated:', type(error).__name__, error)
    try:
        from .forecast_db import write_summary

        write_summary()  # forecast vs observed (and reported floods) -> verification.json, published with the run
    except Exception as error:
        print('verification summary failed:', type(error).__name__, error)


if __name__ == '__main__':
    import sys

    daily(catchup='--no-catchup' not in sys.argv)
