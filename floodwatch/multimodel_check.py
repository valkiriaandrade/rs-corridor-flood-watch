"""Multi-model consensus vs the current Consensus: the comparison pre-registered in the decision log (2026-12-06).

Window: the first 30 live issue days with all four systems, counted from the merge into `main` of the PR that adds the
multi-model consensus. An issue day is the day of the ECMWF and GFS 12 UTC runs of an issuance; its issuance is the
last refresh of that day; live = archived after the merge commit; counts when the issuance has forecast rows for ECMWF,
GFS, ECMWF ENS and GEFS.
Scored: API, lead days 1-3 pooled, municipality-days where both models have a level and the observed level is known.
Truth that decides: the cards' truth (frozen API rule on observed MERGE rainfall), final MERGE days only.
Criterion: the multi-model consensus replaces the current Consensus as first and default only if
CSI(multi) >= CSI(current) and FAR(multi) <= FAR(current) + 3 percentage points.
Descriptive only: the same scores with official S2iD records as truth.

Until the 30 issue days are complete and verified it reports progress and writes nothing. Then it appends the result
as a row of the decision log (docs/protocol.md §11), once. It never switches anything: a switch is a separate PR.

    python -m floodwatch.multimodel_check [--db PATH] [--merged-at ISO] [--dry-run]
"""

import argparse
import json
import re
import sqlite3
import subprocess
from datetime import date

import pandas as pd

from . import verification_summary as VS
from .paths import ROOT

REGISTERED = '2026-12-06'
N_DAYS = 30
INDEX = 'API'
LEADS = (1, 2, 3)
FAR_MARGIN = 0.03  # 3 percentage points
CURRENT, MULTI = 'Consensus', VS.MULTI
SYSTEMS = ('ECMWF', 'GFS', 'ECMWF ENS', 'GEFS')
PR_BRANCH = 'multimodel-consensus'
PROTOCOL = ROOT / 'docs' / 'protocol.md'
DB = ROOT / 'data' / 'processed' / 'forecast' / 'forecasts.sqlite'
RESULT_MARK = f'result of the comparison pre-registered on {REGISTERED}'


def merged_at(ref='origin/main'):
    """UTC time of the merge into `ref` of the PR from PR_BRANCH (None while it is not merged)."""
    out = subprocess.run(
        ['git', 'log', ref, '--merges', '--format=%cI', f'--grep=from [^ ]*/{PR_BRANCH}$'],
        cwd=ROOT,
        capture_output=True,
        text=True,
    ).stdout.split()
    return utc(out[-1]) if out else None


def utc(x):
    """Timestamp in UTC (a naive one is taken as UTC)."""
    t = pd.Timestamp(x)
    return t.tz_localize('UTC') if t.tzinfo is None else t.tz_convert('UTC')


def run_time(run_id):
    """'20261206T012526Z' -> archive time (UTC)."""
    return utc(pd.to_datetime(run_id, format='%Y%m%dT%H%M%SZ'))


def issue_days(con, since):
    """Live issue days after `since`, oldest first: issue day, run_id of its issuance (last refresh), observed cutoff,
    and whether all four systems have forecast rows at lead 1-3."""
    runs = pd.read_sql_query('SELECT run_id, ecmwf_run, gfs_run, observed_cutoff FROM runs', con)
    if runs.empty:
        return runs.assign(issue_day=[], complete_systems=[])
    runs = runs[runs.run_id == runs.groupby(['ecmwf_run', 'gfs_run', 'observed_cutoff']).run_id.transform('max')]
    e, g = pd.to_datetime(runs.ecmwf_run, utc=True), pd.to_datetime(runs.gfs_run, utc=True)
    runs = runs[(e.dt.date == g.dt.date) & (e.dt.hour == 12) & (g.dt.hour == 12)].copy()
    runs['issue_day'] = pd.to_datetime(runs.ecmwf_run, utc=True).dt.strftime('%Y-%m-%d')
    runs = runs[runs.run_id.map(run_time) > since]
    runs = runs[runs.run_id == runs.groupby('issue_day').run_id.transform('max')]
    lo, hi = min(LEADS), max(LEADS)
    have = pd.read_sql_query(
        f"""SELECT DISTINCT run_id, model FROM municipal WHERE source = 'previsão' AND lead_days BETWEEN {lo} AND {hi}
            UNION SELECT DISTINCT run_id, model FROM ensemble WHERE lead_days BETWEEN {lo} AND {hi}""",
        con,
    )
    systems = have.groupby('run_id').model.agg(set)
    runs['complete_systems'] = runs.run_id.map(lambda r: set(SYSTEMS) <= systems.get(r, set()))
    return runs.sort_values('issue_day').reset_index(drop=True)


def last_final_day(con):
    """Last observed day on final MERGE (later days still on the preliminary product are not final)."""
    last = con.execute('SELECT MAX(date) FROM observed').fetchone()[0]
    if last is None:
        return None
    prov = set(VS.provisional_days(con))
    d = pd.Timestamp(last)
    while d.strftime('%Y-%m-%d') in prov:
        d -= pd.Timedelta(days=1)
    return d.strftime('%Y-%m-%d')


def scores(pairs, fc, obs):
    """Pooled CSI, POD and FAR of `fc` (level) against `obs` (bool event) at Watch or above."""
    f, o = pairs[fc] >= 1, pairs[obs]
    h, fa, m = int((f & o).sum()), int((f & ~o).sum()), int((~f & o).sum())
    return {
        'n': int(len(pairs)),
        'hits': h,
        'false_alarms': fa,
        'misses': m,
        'CSI': h / (h + fa + m) if h + fa + m else None,
        'POD': h / (h + m) if h + m else None,
        'FAR': fa / (h + fa) if h + fa else None,
    }


def decide(current, multi):
    """The registered criterion: CSI(multi) >= CSI(current) and FAR(multi) <= FAR(current) + 3 pp."""
    if None in (current['CSI'], multi['CSI'], current['FAR'], multi['FAR']):
        return False
    return multi['CSI'] >= current['CSI'] and multi['FAR'] <= current['FAR'] + FAR_MARGIN + 1e-12


def evaluate(con, since):
    """Progress or result of the pre-registered comparison, as a dict."""
    days = issue_days(con, since)
    ok = days[days.complete_systems].head(N_DAYS)
    skipped = days[~days.complete_systems]
    if len(ok) == N_DAYS:  # only the days skipped inside the window
        skipped = skipped[skipped.issue_day < ok.issue_day.iloc[-1]]
    out = {
        'registered': REGISTERED,
        'merged_at': since.isoformat(),
        'issue_days': ok.issue_day.tolist(),
        'skipped_issue_days': skipped.issue_day.tolist(),
        'complete': False,
    }
    if len(ok) < N_DAYS:
        out['status'] = f'{len(ok)} of {N_DAYS} issue days with all four systems'
        return out
    final = last_final_day(con)
    needed = (pd.Timestamp(ok.observed_cutoff.max()) + pd.Timedelta(days=max(LEADS))).strftime('%Y-%m-%d')
    out['needed_final_day'], out['last_final_day'] = needed, final
    if final is None or final < needed:
        out['status'] = f'{N_DAYS} issue days; waiting for final MERGE up to {needed} (now {final})'
        return out
    fc, ob, *_ = VS.INDEX_COLS[INDEX]
    keys = ['run_id', 'date', 'lead_days', 'codarea']
    v = VS.verification_frame(con)
    v = v[v.run_id.isin(ok.run_id) & v.lead_days.isin(LEADS) & v.model.isin([CURRENT, MULTI])]
    v = v[(v[fc] >= 0) & (v[ob] >= 0)]
    pairs = (
        v[v.model == CURRENT][[*keys, fc, ob]]
        .merge(v[v.model == MULTI][[*keys, fc]], on=keys, suffixes=('_current', '_multi'))
        .assign(event=lambda d: d[ob] >= 1)
    )
    rec = pd.read_sql_query('SELECT date, codarea, MAX(official_record) AS record FROM verification GROUP BY 1, 2', con)
    pairs = pairs.merge(rec, on=['date', 'codarea'], how='left').assign(record=lambda d: d.record.fillna(0) >= 1)
    current, multi = scores(pairs, f'{fc}_current', 'event'), scores(pairs, f'{fc}_multi', 'event')
    out.update(
        complete=True,
        status='complete',
        scored_from=pairs.date.min(),
        scored_to=pairs.date.max(),
        current=current,
        multi=multi,
        criterion_met=decide(current, multi),
        official_records={
            'current': scores(pairs, f'{fc}_current', 'record'),
            'multi': scores(pairs, f'{fc}_multi', 'record'),
        },
    )
    return out


def _p(x):
    return '–' if x is None else f'{x:.3f}'


def log_row(r, today=None):
    """The decision-log row of a complete result."""
    c, m, oc, om = r['current'], r['multi'], r['official_records']['current'], r['official_records']['multi']
    verdict = (
        'criterion met: the multi-model consensus may replace the current Consensus as the first and default model, '
        'in a separate PR after review'
        if r['criterion_met']
        else 'criterion not met: the current Consensus stays first and default; the multi-model consensus stays a '
        'separate option'
    )
    return (
        f'| {today or date.today().isoformat()} | Multi-model consensus vs the current Consensus, {RESULT_MARK} '
        f'(`floodwatch.multimodel_check`). Issue days {r["issue_days"][0]} → {r["issue_days"][-1]} ({len(r["issue_days"])}, '
        f'all four systems; skipped: {", ".join(r["skipped_issue_days"]) or "none"}), merge {r["merged_at"][:16]} UTC; '
        f'{INDEX}, D+1–D+3, {c["n"]} paired municipality-days ({r["scored_from"]} → {r["scored_to"]}), truth = the rule on '
        f'final observed MERGE rainfall. **CSI** multi {_p(m["CSI"])} vs current {_p(c["CSI"])}; **FAR** multi '
        f'{_p(m["FAR"])} vs current {_p(c["FAR"])} (limit {_p(None if c["FAR"] is None else c["FAR"] + FAR_MARGIN)}); '
        f'POD {_p(m["POD"])} vs {_p(c["POD"])}; events {c["hits"] + c["misses"]}. **{verdict}.** Descriptive, official '
        f'S2iD records as truth ({oc["hits"] + oc["misses"]} record municipality-days in the export available): CSI '
        f'{_p(om["CSI"])} vs {_p(oc["CSI"])}, FAR {_p(om["FAR"])} vs {_p(oc["FAR"])}. Nothing switched automatically. '
        f'| result |\n'
    )


def write_result(r, path=PROTOCOL, today=None):
    """Append the result row at the end of the decision log table (once). Returns True if written."""
    text = path.read_text(encoding='utf-8')
    if RESULT_MARK in text:
        return False
    start = text.find('## 11. Decision log')
    end = re.compile(r'\n\n(?=## )').search(text, start) if start >= 0 else None
    if end is None:
        raise ValueError('decision log table not found')
    k = end.start() + 1  # right after the last row of the table
    path.write_bytes((text[:k] + log_row(r, today) + text[k:]).encode('utf-8'))
    return True


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument(
        '--db', default=str(DB), help='forecast archive (the authoritative copy is on the branch `archive`)'
    )
    ap.add_argument('--merged-at', help='merge time of the PR (ISO, UTC); default: read from git (origin/main)')
    ap.add_argument('--dry-run', action='store_true', help='print the result without writing the decision log')
    a = ap.parse_args(argv)
    since = utc(a.merged_at) if a.merged_at else merged_at()
    if since is None:
        print(f'The {PR_BRANCH} PR is not merged into main yet: the window has not started.')
        return 1
    with sqlite3.connect(a.db) as con:
        r = evaluate(con, since)
    print(json.dumps(r, indent=2, ensure_ascii=False, default=str))
    if r['complete'] and not a.dry_run:
        print('decision log:', 'row written' if write_result(r) else 'result already recorded, unchanged')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
