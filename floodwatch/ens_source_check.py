"""ECMWF ENS from ECMWF Open Data vs Open-Meteo on the same 12 UTC runs (decision log 2026-12-01; protocol §9.7 note).

Criterion, stated before comparing; amended after the archived comparison and before any live run was compared
(decision log 2026-12-01; thresholds unchanged): over leads 1-7, |relative bias of the
member-mean basin rain| <= 5 % pooled over every comparison run, and, for P(Watch) and P(Warning) with each index,
|P Open Data - P Open-Meteo| <= 0.05 on >= 95 % of municipality-day-leads pooled over the live runs (12 UTC of 1, 6 and
7 Dec 2026; 2 and 3 Dec missed and replaced, decision log 2026-12-06); all five must pass, with every planned live run present, before the operational source is switched. The
archived runs used preliminary MERGE since revised, so their P agreement is descriptive only.

Comparison runs: the archived Open-Meteo ECMWF ENS 12 UTC runs (table `ensemble`; their probabilities as stored),
against Open Data recomputed with the current MERGE files clipped to each run's observed cutoff; and live runs, with
both sources fetched for the same run and processed with the same observed series. Open Data members are cached under
data/raw/ens_opendata/ (not in git).
    python -m floodwatch.ens_source_check archived <archive.sqlite>   # the archived runs
    python -m floodwatch.ens_source_check live YYYY-MM-DD              # one live run (Open-Meteo must serve its 12 UTC)
    python -m floodwatch.ens_source_check evaluate                     # -> data/processed/study/ens_source_check.json
"""

import json
import sqlite3
import sys

import numpy as np
import pandas as pd

from . import ens_opendata as OD
from .paths import RAW, STUDY

CACHE = RAW / 'ens_opendata'
RESULTS = CACHE / 'comparisons'
BIAS_MAX, P_TOL, AGREE_MIN = 0.05, 0.05, 0.95  # criterion, stated in the decision log before comparing
PCOLS = ['p_watch', 'p_warning', 'p_watch_api', 'p_warning_api']
LEADS = range(1, OD.HORIZON_DAYS + 1)
LIVE_RUNS = ('2026120112', '2026120612', '2026120712')  # the P conditions are evaluated on these (2026-12-06 row)


def _save_members(path, members):
    path.parent.mkdir(parents=True, exist_ok=True)
    keys = sorted(members)
    ref = members[keys[0]]
    np.savez_compressed(
        path,
        rain=np.stack([members[k].reindex(index=ref.index, columns=ref.columns).to_numpy() for k in keys]),
        members=np.array(keys),
        dates=np.array(ref.index.strftime('%Y-%m-%d'), dtype='U10'),
        points=np.array(ref.columns.astype(str), dtype=str),
    )


def _load_members(path):
    z = np.load(path, allow_pickle=False)
    idx = pd.to_datetime(z['dates'])
    return {int(m): pd.DataFrame(z['rain'][i], index=idx, columns=z['points']) for i, m in enumerate(z['members'])}


def opendata_members(init, points):
    """Open Data members of the 12 UTC run `init` (cached); the portal first, then ECMWF's AWS mirror."""
    path = CACHE / f'{pd.Timestamp(init):%Y%m%d%H}.npz'
    if path.exists():
        return _load_members(path)
    stats, last = {}, None
    for base in (OD.PORTAL, OD.MIRROR):
        try:
            members, _ = OD.member_rain(points, init, base=base, stats=stats)
            break
        except Exception as error:  # e.g. the portal no longer keeps the run
            last = error
    else:
        raise last
    _save_members(path, members)
    path.with_suffix('.json').write_text(json.dumps(stats), encoding='utf-8')
    return members


def compare(od, om):
    """Rows of both sources for the same run (date, codarea, lead_days + rain_mean and the four P) -> pooled stats."""
    m = od.merge(om, on=['date', 'codarea', 'lead_days'], suffixes=('_od', '_om'))
    m = m[m.lead_days.isin(LEADS)]
    out = {'n': int(len(m))}
    a, b = m.rain_mean_od.to_numpy(float), m.rain_mean_om.to_numpy(float)
    ok = ~(np.isnan(a) | np.isnan(b))
    d = a[ok] - b[ok]
    out['rain'] = {
        'n': int(ok.sum()),
        'mean_om_mm': float(b[ok].mean()) if ok.any() else None,
        'relative_bias': float(d.sum() / b[ok].sum()) if ok.any() and b[ok].sum() else None,
        'mean_abs_diff_mm': float(np.abs(d).mean()) if ok.any() else None,
        'p95_abs_diff_mm': float(np.quantile(np.abs(d), 0.95)) if ok.any() else None,
        'correlation': float(np.corrcoef(a[ok], b[ok])[0, 1]) if ok.sum() > 1 else None,
    }
    for c in PCOLS:
        x, y = m[f'{c}_od'].to_numpy(float), m[f'{c}_om'].to_numpy(float)
        v = ~(np.isnan(x) | np.isnan(y))
        diff = np.abs(x[v] - y[v])
        out[c] = {
            'n': int(v.sum()),
            'share_within_tol': float((diff <= P_TOL + 1e-9).mean()) if v.any() else None,
            'mean_abs_diff': float(diff.mean()) if v.any() else None,
            'max_abs_diff': float(diff.max()) if v.any() else None,
            'display_level_agreement': float(((x[v] >= 0.5) == (y[v] >= 0.5)).mean()) if v.any() else None,
        }
    return out


def passes(stats, p_stats=None):
    """The five conditions of the criterion and the verdict: rain from `stats`, the four P from `p_stats` (default
    `stats`)."""
    p_stats = stats if p_stats is None else p_stats
    cond = {'rain_bias': stats['rain']['relative_bias'] is not None and abs(stats['rain']['relative_bias']) <= BIAS_MAX}
    for c in PCOLS:
        s = p_stats[c]['share_within_tol'] if p_stats['n'] else None
        cond[c] = s is not None and s >= AGREE_MIN
    return cond, all(cond.values())


def _context():
    """Observed series (MERGE refreshed), the ensemble forecast points and weights (0.5 degree), the frozen rules."""
    from . import ensemble, forecast, rules, upstream

    forecast.refresh_merge(14)
    observed, _ = forecast.observed_rain()
    points, weights = upstream.forecast_grid(step=ensemble.STEP)
    return observed, points, weights, rules.load_rules()


def _rows(p):
    p = p.assign(date=pd.to_datetime(p.date).dt.strftime('%Y-%m-%d'), codarea=p.codarea.astype(str))
    return p[['date', 'codarea', 'lead_days', 'rain_mean', *PCOLS]]


def run_archived(archive_path):
    """Open Data vs the archived Open-Meteo probabilities for every archived ECMWF ENS 12 UTC run still on Open Data."""
    from .ensemble import probabilities

    con = sqlite3.connect(archive_path)
    om = pd.read_sql_query(
        'SELECT e.run_id, e.init_utc, e.date, e.codarea, e.lead_days, e.rain_mean, e.p_watch, e.p_warning, '
        'e.p_watch_api, e.p_warning_api, r.observed_cutoff FROM ensemble e JOIN runs r ON r.run_id = e.run_id '
        "WHERE e.model = 'ECMWF ENS'",
        con,
    )
    con.close()
    om['init'] = pd.to_datetime(om.init_utc, utc=True)
    om = om[om.init.dt.hour == 12]
    observed, points, weights, rule = _context()
    RESULTS.mkdir(parents=True, exist_ok=True)
    for (run_id, init), g in om.groupby(['run_id', 'init']):
        cutoff = pd.Timestamp(g.observed_cutoff.iloc[0])
        if (RESULTS / f'{init:%Y%m%d%H}.json').exists():
            print(f'archived {init:%Y-%m-%dT%HZ}: already compared', flush=True)
            continue
        try:
            members = opendata_members(init, points)
        except Exception as error:  # the run is no longer on Open Data, or the server keeps failing: next run
            print(f'archived {init:%Y-%m-%dT%HZ}: not compared ({type(error).__name__}: {error})', flush=True)
            continue
        od = probabilities(observed.loc[:cutoff], members, weights, rule)
        od = od.assign(members=len(members))
        _rows(od).to_csv(RESULTS / f'{init:%Y%m%d%H}_opendata.csv', index=False)
        _rows(g).to_csv(RESULTS / f'{init:%Y%m%d%H}_openmeteo.csv', index=False)
        (RESULTS / f'{init:%Y%m%d%H}.json').write_text(
            json.dumps({'kind': 'archived', 'run_id': run_id, 'init': init.isoformat(), 'cutoff': str(cutoff.date())}),
            encoding='utf-8',
        )
        print(f'archived {init:%Y-%m-%dT%HZ} (run {run_id}, cutoff {cutoff.date()}): done', flush=True)


def run_live(day):
    """One live run: both sources for the 12 UTC run of `day`, processed with the same observed series."""
    from . import ensemble

    init = pd.Timestamp(day).tz_localize('UTC') + pd.Timedelta(hours=12)
    served = ensemble.init_time(ensemble.ENSEMBLES['ECMWF ENS'][1])
    if served != init:
        raise RuntimeError(
            f'Open-Meteo serves the {served:%Y-%m-%dT%HZ} ECMWF ENS run, not {init:%Y-%m-%dT%HZ}; retry later'
        )
    observed, points, weights, rule = _context()
    cutoff = min(observed.index.max(), init.tz_convert(None).normalize())
    days = ensemble.FORECAST_DAYS
    ensemble.FORECAST_DAYS = OD.HORIZON_DAYS + 1  # UTC days from today: on the day of the 12 UTC run, D+7 needs 8
    try:
        om_members, om_init = ensemble.member_rain(points, 'ECMWF ENS', f'ens_check_{init:%Y%m%d%H}')
    finally:
        ensemble.FORECAST_DAYS = days
    if om_init != init:
        raise RuntimeError(f'Open-Meteo switched to the {om_init:%Y-%m-%dT%HZ} run during the download')
    _save_members(CACHE / f'{init:%Y%m%d%H}_openmeteo.npz', om_members)
    od_members = opendata_members(init, points)
    RESULTS.mkdir(parents=True, exist_ok=True)
    for name, members in (('opendata', od_members), ('openmeteo', om_members)):
        p = ensemble.probabilities(observed.loc[:cutoff], members, weights, rule)
        _rows(p).to_csv(RESULTS / f'{init:%Y%m%d%H}_{name}.csv', index=False)
    (RESULTS / f'{init:%Y%m%d%H}.json').write_text(
        json.dumps(
            {'kind': 'live', 'init': init.isoformat(), 'cutoff': str(cutoff.date()), 'om_members': len(om_members)}
        ),
        encoding='utf-8',
    )
    print(f'live {init:%Y-%m-%dT%HZ} (cutoff {cutoff.date()}): done', flush=True)


def evaluate():
    """Pool the comparison runs, apply the criterion (rain: every run; P: the live runs), write
    data/processed/study/ens_source_check.json."""
    runs, od_all, om_all = [], [], []
    for meta_path in sorted(RESULTS.glob('*.json')):
        meta = json.loads(meta_path.read_text(encoding='utf-8'))
        key = meta_path.stem
        od = pd.read_csv(RESULTS / f'{key}_opendata.csv', dtype={'codarea': str})
        om = pd.read_csv(RESULTS / f'{key}_openmeteo.csv', dtype={'codarea': str})
        stats = CACHE / f'{key}.json'
        download = json.loads(stats.read_text(encoding='utf-8')) if stats.exists() else None
        runs.append({**meta, 'download': download, 'stats': compare(od, om)})
        od_all.append(od.assign(run=key, kind=meta['kind']))
        om_all.append(om.assign(run=key, kind=meta['kind']))
    od, om = pd.concat(od_all), pd.concat(om_all)
    od['date'], om['date'] = od.run + od.date, om.run + om.date  # keep runs apart when pooling
    pooled = compare(od, om)
    live = sorted(r['init'] for r in runs if r['kind'] == 'live')
    live_keys = sorted({k for k in od.run[od.kind == 'live']})
    pooled_live = compare(od[od.kind == 'live'], om[om.kind == 'live'])
    cond, verdict = passes(pooled, pooled_live)
    missing = [k for k in LIVE_RUNS if k not in live_keys]
    verdict = verdict and not missing
    by_lead = {
        str(k): compare(od[od.lead_days == k], om[om.lead_days == k]) for k in LEADS if (od.lead_days == k).any()
    }
    out = {
        'criterion': {
            'abs_relative_bias_max': BIAS_MAX,
            'p_tolerance': P_TOL,
            'share_min': AGREE_MIN,
            'rain_over': 'every run',
            'p_over': 'live runs',
            'live_runs_planned': list(LIVE_RUNS),
        },
        'runs': runs,
        'pooled': pooled,
        'pooled_live': pooled_live,
        'by_lead': by_lead,
        'conditions': cond,
        'live_runs': live,
        'live_runs_missing': missing,
        'switch_source': verdict,
    }
    (STUDY / 'ens_source_check.json').write_text(json.dumps(out, indent=1), encoding='utf-8')
    print('criterion', cond, 'missing live runs', missing, '->', 'switch' if verdict else 'do NOT switch')
    return out


if __name__ == '__main__':  # compute_rain spawns worker processes (Windows re-imports the main module)
    cmd = sys.argv[1]
    if cmd == 'archived':
        run_archived(sys.argv[2])
    elif cmd == 'live':
        run_live(sys.argv[2])
    else:
        evaluate()
