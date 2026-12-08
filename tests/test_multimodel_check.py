"""Pre-registered comparison, multi-model consensus vs the current Consensus (decision log 2026-12-06), on a small
synthetic archive (N_DAYS lowered to 3 so a window fits in a few rows)."""

import json
import sqlite3

import pandas as pd
import pytest

from floodwatch import multimodel_check as MC

MERGED = pd.Timestamp('2027-01-01T15:00', tz='UTC')


def archive(days, levels, records=(), last_observed=None, early=0):
    """One synthetic archive. days: {issue day: (archived run_id, models present)}. levels: {codarea: (ECMWF, GFS,
    ECMWF ENS P(Watch), GEFS P(Watch), observed level)} on every date. records: (date, codarea) official records."""
    con = sqlite3.connect(':memory:')
    con.executescript(
        """CREATE TABLE runs (run_id, ecmwf_run, gfs_run, observed_cutoff, antecedent_json);
           CREATE TABLE municipal (run_id, model, source, lead_days);
           CREATE TABLE verification (run_id, date, lead_days, model, codarea, nome, corridors, fc_rain, obs_rain,
               fc_level, obs_level, fc_level_api, obs_level_api, official_record);
           CREATE TABLE ensemble (run_id, model, date, codarea, lead_days, rain_mean, p_watch, p_warning, p_watch_api,
               p_warning_api);
           CREATE TABLE observed (date, codarea, nome, corridors, rain_mm, level, level_api);"""
    )
    dates = set()
    for day, (run_id, models) in days.items():
        init = f'{day}T12:00:00+00:00'
        con.execute('INSERT INTO runs VALUES (?,?,?,?,?)', (run_id, init, init, day, json.dumps({'early': early})))
        for lead in (1, 2, 3):
            date = (pd.Timestamp(day) + pd.Timedelta(days=lead)).strftime('%Y-%m-%d')
            dates.add(date)
            for code, (e, g, pe, pg, obs) in levels.items():
                rec = int((date, code) in records)
                for m, lvl in (('ECMWF', e), ('GFS', g)):
                    if m in models:
                        con.execute('INSERT INTO municipal VALUES (?,?,?,?)', (run_id, m, 'previsão', lead))
                        con.execute(
                            'INSERT INTO verification VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                            (run_id, date, lead, m, code, code, '116', 10.0, 10.0, lvl, obs, lvl, obs, rec),
                        )
                for m, p in (('ECMWF ENS', pe), ('GEFS', pg)):
                    if m in models:
                        con.execute(
                            'INSERT INTO ensemble VALUES (?,?,?,?,?,?,?,?,?,?)',
                            (run_id, m, date, code, lead, 10.0, p, 0.0, p, 0.0),
                        )
    for date in sorted(dates):
        if last_observed is None or date <= last_observed:
            for code, (*_, obs) in levels.items():
                con.execute('INSERT INTO observed VALUES (?,?,?,?,?,?,?)', (date, code, code, '116', 10.0, obs, obs))
    return con


ALL = ('ECMWF', 'GFS', 'ECMWF ENS', 'GEFS')


def window(n=3, start='2027-01-02', models=ALL, skip=None):
    """n issue days from `start`, each archived at 01:00 UTC the next day (after the merge)."""
    out = {}
    for k in range(n):
        d = pd.Timestamp(start) + pd.Timedelta(days=k)
        run = (d + pd.Timedelta(days=1)).strftime('%Y%m%dT010000Z')
        out[d.strftime('%Y-%m-%d')] = (
            run,
            tuple(m for m in models if not (d.strftime('%Y-%m-%d') == skip and m == 'GEFS')),
        )
    return out


@pytest.fixture(autouse=True)
def three_days(monkeypatch):
    monkeypatch.setattr(MC, 'N_DAYS', 3)


# A: observed Watch; ECMWF Watch, GFS Normal -> Consensus misses, multi (1, 0, .6, .6 -> 0.55) hits.
# B: observed Normal; ECMWF and GFS Watch -> both false alarms.
BETTER = {'A': (1, 0, 0.6, 0.6, 1), 'B': (1, 1, 0.6, 0.6, 0)}
# A: both hit; B: observed Normal, ECMWF Watch, GFS Normal, ensembles .6 -> multi false alarm, Consensus none.
WORSE = {'A': (1, 1, 0.9, 0.9, 1), 'B': (1, 0, 0.6, 0.6, 0)}


def test_progress_until_the_window_is_full():
    con = archive(window(2), BETTER)
    r = MC.evaluate(con, MERGED)
    assert not r['complete'] and r['status'] == '2 of 3 issue days with all four systems'
    assert MC.write_result is not None and 'current' not in r


def test_only_live_issue_days_with_all_four_systems_count():
    days = window(4, skip='2027-01-03')
    days['2026-12-31'] = ('20270101T010000Z', ALL)  # archived before the merge: not live
    days['2027-01-01'] = ('20270102T000000Z', ALL)  # archived after the merge (counts) ...
    con = archive(days, BETTER)
    con.execute(
        "UPDATE runs SET gfs_run = '2027-01-01T06:00:00+00:00' WHERE observed_cutoff = '2027-01-01'"
    )  # ... but mixed
    r = MC.evaluate(con, MERGED)
    assert r['issue_days'] == ['2027-01-02', '2027-01-04', '2027-01-05']
    assert r['skipped_issue_days'] == ['2027-01-03']  # GEFS missing


def test_last_refresh_of_an_issue_day_is_its_issuance():
    days = window(3)
    con = archive(days, BETTER)
    con.execute(
        "INSERT INTO runs VALUES ('20270103T020000Z', '2027-01-02T12:00:00+00:00', '2027-01-02T12:00:00+00:00', "
        "'2027-01-02', '{}')"
    )  # a later refresh of 2 Jan without forecast rows: it is the issuance, so 2 Jan lacks the systems
    r = MC.evaluate(con, MERGED)
    assert '2027-01-02' not in r['issue_days'] and r['skipped_issue_days'] == ['2027-01-02']


def test_waits_for_final_merge_on_the_last_target_day():
    con = archive(window(3), BETTER, last_observed='2027-01-06')
    r = MC.evaluate(con, MERGED)
    assert not r['complete'] and r['needed_final_day'] == '2027-01-07' and r['last_final_day'] == '2027-01-06'
    con = archive(window(3), BETTER, early=1)
    # a later run whose observed cutoff (7 Jan, the last target day) is still on the preliminary MERGE product
    late = '2027-01-07T12:00:00+00:00'
    con.execute('INSERT INTO runs VALUES (?,?,?,?,?)', ('20270108T010000Z', late, late, '2027-01-07', '{"early": 1}'))
    r = MC.evaluate(con, MERGED)
    assert not r['complete'] and r['last_final_day'] == '2027-01-06'


def test_criterion_met_when_csi_not_lower_and_far_within_3_points():
    r = MC.evaluate(archive(window(3), BETTER), MERGED)
    assert r['complete'] and r['current']['n'] == r['multi']['n'] == 2 * 3 * 3  # 2 municipalities, 3 days, 3 leads
    assert r['current']['CSI'] == 0 and r['current']['FAR'] == 1
    assert r['multi']['CSI'] == pytest.approx(0.5) and r['multi']['FAR'] == pytest.approx(0.5)
    assert r['criterion_met']


def test_criterion_not_met_when_csi_drops():
    r = MC.evaluate(archive(window(3), WORSE), MERGED)
    assert r['current']['CSI'] == 1 and r['multi']['CSI'] == pytest.approx(0.5) and not r['criterion_met']


def test_far_margin_is_three_percentage_points():
    cur = {'CSI': 0.5, 'FAR': 0.20}
    assert MC.decide(cur, {'CSI': 0.5, 'FAR': 0.23})  # exactly +3 pp
    assert not MC.decide(cur, {'CSI': 0.5, 'FAR': 0.2301})
    assert not MC.decide(cur, {'CSI': 0.4999, 'FAR': 0.1})
    assert not MC.decide({'CSI': None, 'FAR': None}, {'CSI': 0.5, 'FAR': 0.1})


def test_official_records_are_descriptive_only():
    records = {('2027-01-03', 'B')}  # a record where the rule saw no event: does not change the decision
    r = MC.evaluate(archive(window(3), BETTER, records=records), MERGED)
    assert r['criterion_met'] and r['official_records']['multi']['hits'] == 1  # B on 3 Jan: lead 1 of the 2 Jan issue


def test_result_row_written_once_inside_the_decision_log(tmp_path):
    proto = tmp_path / 'protocol.md'
    proto.write_text(
        '## 11. Decision log\n\n| Date | Decision | Taken |\n|---|---|---|\n| 2026-12-06 | registered | before results |\n'
        '\n## 12. Known limitations\n',
        encoding='utf-8',
    )
    r = MC.evaluate(archive(window(3), BETTER), MERGED)
    assert MC.write_result(r, proto, today='2027-02-20')
    text = proto.read_text(encoding='utf-8')
    rows = [line for line in text.splitlines() if line.startswith('| 2027-02-20 |')]
    assert len(rows) == 1 and text.index(rows[0]) < text.index('## 12.')
    assert 'CSI** multi 0.500 vs current 0.000' in rows[0] and 'criterion met' in rows[0]
    assert not MC.write_result(r, proto, today='2027-02-21')  # recorded once
    assert text == proto.read_text(encoding='utf-8')


def test_main_does_not_start_before_the_merge(monkeypatch, capsys):
    monkeypatch.setattr(MC, 'merged_at', lambda ref='origin/main': None)
    assert MC.main(['--dry-run']) == 1 and 'not merged' in capsys.readouterr().out
