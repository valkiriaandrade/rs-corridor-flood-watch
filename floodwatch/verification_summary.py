"""Continuous verification of every forecast model, the same way for all of them (dashboard: "How the models are
verifying now").

Six models: ECMWF and GFS (deterministic, 0.25-degree grid), Consensus (the lower level of the two; rain = their mean),
the multi-model consensus (the four systems below, equal weight; decision log 2026-12-06) and the ensembles ECMWF ENS
and GEFS (0.5-degree grid, protocol §9.7). Every model is verified exactly as the
deterministic forecasts always were (`verification` view, sql/schema.sql):

- the same observed truth: the frozen rule applied to MERGE rainfall (`observed` view);
- the same lead_days (date - observed_cutoff of the run) and the same issuances (last refresh of each issuance);
- each day scored with the latest forecast issued before it, per lead;
- an event is a municipality-day at Watch or above with observed rain.

The ensemble forecast level is the highest level reached with probability >= ENSEMBLE_P (share of members), a display
and verification rule fixed before any result (docs/protocol.md §9.7), never tuned. Ensemble rain = member mean.

    multimodel(det, ens, keys) -> the multi-model consensus from the four systems (pure; also used by the dashboard)
    verification_frame(con)   -> one row per forecast municipality-day, all six models (verification columns)
    daily_table(v, prov)      -> per day x model x lead x index: contingency, rain sums, Brier sums
                                 (written to data/processed/forecast/verification_daily.csv by forecast_db)
    accuracy(daily, ix, ...)  -> scores per model and lead in a window (pure; used by the dashboard)
    off_cycle_issues(con)     -> issue days whose ensemble run was not the issue day's 12 UTC run (verification.json)
    off_cycle_note(e, today)  -> whether a card still needs the "other cycle" note, until when (pure; dashboard)
"""

import json

import pandas as pd

ENSEMBLE_P = 0.5  # ensemble level = highest level reached by >= 50 % of the members (protocol §9.7; never tuned)
MULTI = 'Multi-model'
# display order everywhere: Consensus first (and default); the multi-model consensus last, a separate option until the
# pre-registered comparison (decision log 2026-12-06) is reviewed
MODELS = ['Consensus', 'ECMWF', 'GFS', 'ECMWF ENS', 'GEFS', MULTI]
ENSEMBLES = ['ECMWF ENS', 'GEFS']
PROBABILISTIC = [
    MULTI,
    *ENSEMBLES,
]  # models with P(Watch or above) and P(Warning): level = highest with P >= ENSEMBLE_P
DETERMINISTIC = ['ECMWF', 'GFS']
MIN_SYSTEMS = 3  # multi-model consensus: at least 3 of the 4 systems for a municipality-day (decision log 2026-12-06)
LEADS = (1, 2, 3)
WINDOW_DAYS = 30
MIN_DAYS = 10  # below this, a model shows "accumulating since <date>" instead of a percentage
SMALL_DAYS = 30  # below this, a "small sample" note
# Card note while the 30-day window may still hold issue days whose ensemble came from another run than the issue
# day's 12 UTC run (decision log 2026-12-10): the multi-model consensus carries the GEFS note
OFF_CYCLE_NOTE = {'ECMWF ENS': 'ECMWF ENS', 'GEFS': 'GEFS', MULTI: 'GEFS'}
INDEX_COLS = {
    'EDI': ('fc_level', 'obs_level', 'p_watch', 'p_warning'),
    'API': ('fc_level_api', 'obs_level_api', 'p_watch_api', 'p_warning_api'),
}
VCOLS = [
    'run_id',
    'date',
    'lead_days',
    'model',
    'codarea',
    'nome',
    'corridors',
    'fc_rain',
    'obs_rain',
    'fc_level',
    'obs_level',
    'fc_level_api',
    'obs_level_api',
    'p_watch',
    'p_warning',
    'p_watch_api',
    'p_warning_api',
    'n_systems',  # multi-model consensus: systems used (EDI, API); empty for the other models
    'n_systems_api',
]
DAILY_COLS = [
    'date',
    'model',
    'lead',
    'index',
    'n',
    'hits',
    'false_alarms',
    'misses',
    'correct_negatives',
    'fc_rain_sum',
    'obs_rain_sum',
    'abs_err_sum',
    'n_rain',
    'brier_watch_sum',
    'brier_warning_sum',
    'n_prob',
    'provisional',
]


def ensemble_level(p_watch, p_warning):
    """Highest level reached with probability >= ENSEMBLE_P (NaN where the probability is missing)."""
    level = pd.Series(0.0, index=p_watch.index)
    level[p_watch >= ENSEMBLE_P] = 1
    level[p_warning >= ENSEMBLE_P] = 2
    return level.where(p_watch.notna() & p_warning.notna())


def multimodel(det, ens, keys):
    """Multi-model consensus (decision log 2026-12-06; fixed, never tuned), per municipality-day and index.

    det: ECMWF and GFS rows (keys, model, fc_level, fc_level_api, fc_rain); ens: ECMWF ENS and GEFS rows (keys, model,
    p_watch, p_warning, p_watch_api, p_warning_api, fc_rain = member mean). Four systems, equal weight: for L = Watch
    and Warning, a deterministic model votes 1 if its level is >= L (0 otherwise), an ensemble votes its P(>= L);
    multi-model P(>= L) = mean of the votes of the systems available there; level = highest L with P >= ENSEMBLE_P.
    A system without a value (no row, missing P, level "no data") is left out; with fewer than MIN_SYSTEMS the
    consensus has no value. Rain = mean of the available forecasts, same minimum. Returns keys, model, fc_rain, the four
    P, fc_level, fc_level_api and n_systems / n_systems_api (systems used per index)."""
    det = det[det.model.isin(DETERMINISTIC)]
    ens = ens[ens.model.isin(ENSEMBLES)]
    out = None
    for ix, (lvl, _, pw, pa) in INDEX_COLS.items():
        d = det[[*keys, 'model', lvl]].copy()
        known = d[lvl] >= 0  # NaN and -1 ("no data") leave the system out
        d[pw] = (d[lvl] >= 1).astype(float).where(known)
        d[pa] = (d[lvl] >= 2).astype(float).where(known)
        votes = pd.concat([d[[*keys, 'model', pw, pa]], ens[[*keys, 'model', pw, pa]]], ignore_index=True)
        votes = votes[votes[pw].notna() & votes[pa].notna()]
        g = votes.groupby(keys)
        part = g[[pw, pa]].mean()
        n = 'n_systems' if ix == 'EDI' else 'n_systems_api'
        part[n] = g.model.nunique()
        part.loc[part[n] < MIN_SYSTEMS, [pw, pa]] = float('nan')
        part[lvl] = ensemble_level(part[pw], part[pa])
        out = part if out is None else out.join(part, how='outer')
    rain = pd.concat([det[[*keys, 'model', 'fc_rain']], ens[[*keys, 'model', 'fc_rain']]], ignore_index=True)
    rain = rain[rain.fc_rain.notna()].groupby(keys).agg(fc_rain=('fc_rain', 'mean'), n=('model', 'nunique'))
    rain = rain.fc_rain.where(rain.n >= MIN_SYSTEMS)
    out = out.join(rain, how='outer') if out is not None else rain.to_frame()
    cols = ['fc_rain', 'p_watch', 'p_warning', 'p_watch_api', 'p_warning_api', 'fc_level', 'fc_level_api']
    out = out.reset_index().assign(model=MULTI)
    for c in ('n_systems', 'n_systems_api'):
        out[c] = out[c].fillna(0).astype(int)
    out = out[[*keys, 'model', *cols, 'n_systems', 'n_systems_api']]
    return out[out[cols].notna().any(axis=1)].reset_index(drop=True)


def _consensus(det):
    """Consensus = the lower level of ECMWF and GFS (as on the map); rain = mean of the two forecasts."""
    keys = ['run_id', 'date', 'lead_days', 'codarea']
    e, g = det[det.model == 'ECMWF'], det[det.model == 'GFS']
    m = e.merge(g[keys + ['fc_rain', 'fc_level', 'fc_level_api']], on=keys, suffixes=('', '_g'))
    m['fc_rain'] = (m.fc_rain + m.fc_rain_g) / 2
    for c in ('fc_level', 'fc_level_api'):
        m[c] = m[[c, c + '_g']].min(axis=1, skipna=False)
    return m.drop(columns=['fc_rain_g', 'fc_level_g', 'fc_level_api_g']).assign(model='Consensus')


def verification_frame(con):
    """Forecast municipality-days of all six models paired with the observed level, in the `verification` columns."""
    det = pd.read_sql_query('SELECT * FROM verification', con)
    nan = float('nan')
    det = det.assign(p_watch=nan, p_warning=nan, p_watch_api=nan, p_warning_api=nan, n_systems=nan, n_systems_api=nan)
    frames = [det[VCOLS], _consensus(det)[VCOLS]]
    have = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'ensemble'")}
    if have:
        ens = pd.read_sql_query(
            """SELECT e.run_id, e.date, e.lead_days, e.model, e.codarea, o.nome, o.corridors,
                      e.rain_mean AS fc_rain, o.rain_mm AS obs_rain, o.level AS obs_level, o.level_api AS obs_level_api,
                      e.p_watch, e.p_warning, e.p_watch_api, e.p_warning_api
               FROM ensemble e JOIN observed o ON o.date = e.date AND o.codarea = e.codarea
               WHERE e.lead_days >= 1
                 AND e.run_id IN (SELECT MAX(run_id) FROM runs GROUP BY ecmwf_run, gfs_run, observed_cutoff)""",
            con,
        )
        ens['fc_level'] = ensemble_level(ens.p_watch, ens.p_warning)
        ens['fc_level_api'] = ensemble_level(ens.p_watch_api, ens.p_warning_api)
        ens = ens.assign(n_systems=nan, n_systems_api=nan)
        frames.append(ens[VCOLS])
        # multi-model consensus of each run, from the same rows (observed columns from the systems' rows)
        keys = ['run_id', 'date', 'lead_days', 'codarea']
        mm = multimodel(det, ens, keys)
        obs = ['nome', 'corridors', 'obs_rain', 'obs_level', 'obs_level_api']
        info = pd.concat([det[keys + obs], ens[keys + obs]], ignore_index=True).drop_duplicates(keys)
        frames.append(mm.merge(info, on=keys)[VCOLS])
    return pd.concat([f for f in frames if len(f)], ignore_index=True) if any(len(f) for f in frames) else det[VCOLS]


def provisional_days(con):
    """Observed days still on the preliminary MERGE product ('early') in the most recent run: refined later."""
    row = con.execute('SELECT observed_cutoff, antecedent_json FROM runs ORDER BY run_id DESC LIMIT 1').fetchone()
    if not row or not row[0]:
        return []
    early = json.loads(row[1] or '{}').get('early', 0)
    cutoff = pd.Timestamp(row[0])
    return [(cutoff - pd.Timedelta(days=k)).strftime('%Y-%m-%d') for k in range(early)]


def daily_table(v, provisional=()):
    """Per verified day, model, lead and index: Watch-or-above contingency (latest forecast issued before the day for
    that lead), rain sums and, for the ensembles, Brier-score sums for P(Watch) and P(Warning)."""
    if v.empty:
        return pd.DataFrame(columns=DAILY_COLS)
    v = v[v.run_id == v.groupby(['model', 'date', 'lead_days']).run_id.transform('max')]
    rows = []
    for (date, model, lead), g in v.groupby(['date', 'model', 'lead_days']):
        r = g.dropna(subset=['fc_rain', 'obs_rain'])
        rain = {
            'fc_rain_sum': float(r.fc_rain.sum()),
            'obs_rain_sum': float(r.obs_rain.sum()),
            'abs_err_sum': float((r.fc_rain - r.obs_rain).abs().sum()),
            'n_rain': int(len(r)),
        }
        for ix, (fc, ob, pw, pa) in INDEX_COLS.items():
            ok = (g[fc] >= 0) & (g[ob] >= 0)
            if not ok.any():
                continue
            f, o = g.loc[ok, fc] >= 1, g.loc[ok, ob] >= 1
            row = {
                'date': date,
                'model': model,
                'lead': int(lead),
                'index': ix,
                'n': int(ok.sum()),
                'hits': int((f & o).sum()),
                'false_alarms': int((f & ~o).sum()),
                'misses': int((~f & o).sum()),
                'correct_negatives': int((~f & ~o).sum()),
                **rain,
                'brier_watch_sum': None,
                'brier_warning_sum': None,
                'n_prob': 0,
                'provisional': date in set(provisional),
            }
            p = g[ok & g[pw].notna() & g[pa].notna()]
            if len(p):
                row.update(
                    brier_watch_sum=float(((p[pw] - (p[ob] >= 1)) ** 2).sum()),
                    brier_warning_sum=float(((p[pa] - (p[ob] == 2)) ** 2).sum()),
                    n_prob=int(len(p)),
                )
            rows.append(row)
    return pd.DataFrame(rows, columns=DAILY_COLS)


def _scores(g):
    h, fa, m = int(g.hits.sum()), int(g.false_alarms.sum()), int(g.misses.sum())
    obs, n_rain, n_prob = float(g.obs_rain_sum.sum()), int(g.n_rain.sum()), int(g.n_prob.sum())
    return {
        'days': int(g.date.nunique()),
        'events': h + m,  # municipality-days at observed Watch or above
        'n': int(g.n.sum()),
        'hits': h,
        'false_alarms': fa,
        'misses': m,
        'CSI': h / (h + fa + m) if h + fa + m else None,
        'POD': h / (h + m) if h + m else None,
        'FAR': fa / (h + fa) if h + fa else None,
        'bias': float(g.fc_rain_sum.sum()) / obs if obs > 0 else None,
        'MAE': float(g.abs_err_sum.sum()) / n_rain if n_rain else None,
        'brier_watch': float(g.brier_watch_sum.sum()) / n_prob if n_prob else None,
        'brier_warning': float(g.brier_warning_sum.sum()) / n_prob if n_prob else None,
        'provisional_days': int(g.loc[g.provisional.astype(bool), 'date'].nunique()),
    }


def _status(days):
    return 'accumulating' if days < MIN_DAYS else ('small' if days < SMALL_DAYS else 'ok')


def periods(daily):
    """First and last verified day of each model, the latest day overall and the common period of all models."""
    if daily.empty:
        return {'models': {}, 'end': None, 'common_start': None}
    first = daily.groupby('model').date.min().to_dict()
    end = daily.date.max()
    return {
        'models': {m: {'first': first[m], 'last': daily[daily.model == m].date.max()} for m in first},
        'end': end,
        'common_start': max(first.values()),
    }


def window_start(daily, window):
    """'30d': last WINDOW_DAYS days; 'common': the common period of all models; 'all': each model's whole archive."""
    p = periods(daily)
    if p['end'] is None or window == 'all':
        return None
    if window == 'common':
        return p['common_start']
    return (pd.Timestamp(p['end']) - pd.Timedelta(days=WINDOW_DAYS - 1)).strftime('%Y-%m-%d')


def accuracy(daily, ix, window='30d', leads=LEADS):
    """Scores per model for each lead and pooled over `leads`, for index ix, in the window. Each entry carries the
    number of verified days and events and a status: 'accumulating' (< MIN_DAYS days), 'small' (< SMALL_DAYS), 'ok'."""
    start = window_start(daily, window)
    p = periods(daily)
    d = daily[(daily['index'] == ix) & daily.lead.isin(leads)]
    if start is not None:
        d = d[d.date >= start]
    out = {
        'index': ix,
        'window': window,
        'start': start,
        'end': p['end'],
        'common_start': p['common_start'],
        'models': {},
    }
    for model in MODELS:
        g = d[d.model == model]
        if model not in p['models']:
            continue
        pooled = _scores(g)
        out['models'][model] = {
            'first': p['models'][model]['first'],
            'pooled': {**pooled, 'status': _status(pooled['days'])},
            'leads': {n: {**(s := _scores(g[g.lead == n])), 'status': _status(s['days'])} for n in leads},
        }
    return out


def best_model(acc):
    """Model with the highest pooled CSI among those with at least MIN_DAYS verified days (None if none qualifies)."""
    ok = {
        m: x['pooled']['CSI']
        for m, x in acc['models'].items()
        if x['pooled']['status'] != 'accumulating' and x['pooled']['CSI'] is not None
    }
    return max(ok, key=ok.get) if ok else None


def trend(daily, ix, window='30d', leads=LEADS):
    """Daily CSI per model, pooled over `leads` (NaN on days without any forecast or observed Watch)."""
    start = window_start(daily, window)
    d = daily[(daily['index'] == ix) & daily.lead.isin(leads)]
    if start is not None:
        d = d[d.date >= start]
    g = d.groupby(['date', 'model'])[['hits', 'false_alarms', 'misses']].sum().reset_index()
    tot = g.hits + g.false_alarms + g.misses
    g['CSI'] = (g.hits / tot).where(tot > 0)
    return g[['date', 'model', 'CSI']]


def _utc(value):
    t = pd.Timestamp(value)
    return t.tz_convert('UTC') if t.tzinfo else t.tz_localize('UTC')


def off_cycle_issues(con):
    """Issue days whose ensemble run was not the issue day's 12 UTC run, per ensemble, from the archive: `init_utc` of
    the `ensemble` rows of the issuances the verification uses (the last refresh of each issue day). The issue day is
    the newest ECMWF/GFS initialisation day (as forecast.init_check). -> {model: [{'issue_day', 'init', 'later'}]},
    oldest first; later = the run used was initialised after the issue day's 12 UTC run."""
    have = con.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'ensemble'").fetchone()
    if not have:
        return {}
    rows = pd.read_sql_query(
        """SELECT DISTINCT e.model, e.init_utc, r.ecmwf_run, r.gfs_run
           FROM ensemble e JOIN runs r ON r.run_id = e.run_id
           WHERE e.init_utc IS NOT NULL
             AND e.run_id IN (SELECT MAX(run_id) FROM runs GROUP BY ecmwf_run, gfs_run, observed_cutoff)""",
        con,
    )
    out = {}
    for r in rows.itertuples(index=False):
        days = [_utc(x).normalize() for x in (r.ecmwf_run, r.gfs_run) if x]
        cycle = max(days) + pd.Timedelta(hours=12)
        init = _utc(r.init_utc)
        if init != cycle:
            out.setdefault(r.model, []).append(
                {'issue_day': f'{cycle:%Y-%m-%d}', 'init': init.isoformat(), 'later': bool(init > cycle)}
            )
    return {m: sorted(v, key=lambda e: e['issue_day']) for m, v in sorted(out.items())}


def off_cycle_note(entries, today, days=WINDOW_DAYS):
    """Whether a card still needs the note: None once `today` is after the last off-cycle issue day + `days` (the
    last day that issue day can still be in the window), otherwise {'until': that date (ISO), 'later': every off-cycle
    run that can still be in the window was initialised after the issue day's 12 UTC run}."""
    if not entries:
        return None
    today = pd.Timestamp(today).normalize()
    live = [e for e in entries if pd.Timestamp(e['issue_day']) + pd.Timedelta(days=days) >= today]
    if not live:
        return None
    until = max(pd.Timestamp(e['issue_day']) for e in live) + pd.Timedelta(days=days)
    return {'until': f'{until:%Y-%m-%d}', 'later': all(e['later'] for e in live)}
