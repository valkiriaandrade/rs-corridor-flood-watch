"""Tests for the operational paths of the daily job: Open-Meteo run selection, catch-up dates, the SQLite archive
and the dashboard pages. Open-Meteo is replaced by recorded-style fake responses; nothing is downloaded."""

import json
import re
import shutil
import socket
import sqlite3
import textwrap
from urllib.parse import parse_qs, urlparse

import pandas as pd
import pytest
import requests

from floodwatch import forecast, forecast_db

RUN_12Z = pd.Timestamp('2026-11-20T12:00', tz='UTC')
NOT_AVAILABLE = {'error': True, 'reason': 'The requested model run is not available'}


def _response(status, body, url='https://example.invalid'):
    r = requests.Response()
    r.status_code, r._content, r.url = status, json.dumps(body).encode(), url
    return r


def _hourly_body(start='2026-11-20T13:00', hours=72, mm=1.0):
    times = pd.date_range(start, periods=hours, freq='h').strftime('%Y-%m-%dT%H:%M').tolist()
    return {'hourly': {'time': times, 'precipitation': [mm] * hours}}


class FakeOpenMeteo:
    """single-runs API: answers 400 'not available' for the runs in `missing`, otherwise hourly rain of 1 mm."""

    def __init__(self, missing=(), status=400, body=NOT_AVAILABLE):
        self.missing, self.status, self.body, self.runs = set(missing), status, body, []

    def __call__(self, url, timeout=None):
        query = parse_qs(urlparse(url).query)
        run = query['run'][0]
        self.runs.append(run)
        if run in self.missing:
            return _response(self.status, self.body, url)
        n = len(query['latitude'][0].split(','))
        return _response(200, [_hourly_body()] * n if n > 1 else _hourly_body(), url)


@pytest.fixture
def points():
    return pd.DataFrame({'point': ['p1', 'p2'], 'lat': [-29.0, -29.25], 'lon': [-51.0, -51.25]})


@pytest.fixture
def offline(monkeypatch, tmp_path):
    """Raw responses go to a temporary folder and retries do not wait."""
    monkeypatch.setattr(forecast, 'RAWF', tmp_path / 'forecast_api')
    monkeypatch.setattr(forecast.time, 'sleep', lambda s: None)


def _install(monkeypatch, fake):
    monkeypatch.setattr(forecast.requests, 'get', fake)
    return fake


def test_tests_cannot_reach_the_network():
    with pytest.raises(RuntimeError, match='must not use the network'):
        socket.create_connection(('api.open-meteo.com', 443), timeout=1)


# ---------------------------------------------------------------- Open-Meteo run selection
def test_forecast_uses_the_12utc_run_when_available(monkeypatch, offline, points):
    fake = _install(monkeypatch, FakeOpenMeteo())
    df, run = forecast.forecast_daily(points, 'GFS', 'stamp', run=RUN_12Z, batch_size=1, pause=0)
    assert run == RUN_12Z and fake.runs == ['2026-11-20T12:00'] * 2
    assert list(df.index) == list(pd.date_range('2026-11-21', '2026-11-23'))  # windows of the nominal 12 UTC issuance
    assert (df == 24.0).all().all() and list(df.columns) == ['p1', 'p2']


def test_missing_12utc_run_falls_back_to_06utc_and_every_batch_uses_it(monkeypatch, offline, points):
    fake = _install(monkeypatch, FakeOpenMeteo(missing={'2026-11-20T12:00'}))
    df, run = forecast.forecast_daily(points, 'GFS', 'stamp', run=RUN_12Z, batch_size=1, pause=0)
    assert run == RUN_12Z - pd.Timedelta(hours=6)
    assert fake.runs == ['2026-11-20T12:00', '2026-11-20T06:00', '2026-11-20T06:00']
    assert df.index.min() == pd.Timestamp('2026-11-21')  # still the windows of the 12 UTC issuance
    assert (forecast.RAWF / 'stamp' / 'GFS_0.json').exists() and (forecast.RAWF / 'stamp' / 'GFS_1.json').exists()


def test_no_run_of_the_day_available_raises(monkeypatch, offline, points):
    fake = _install(monkeypatch, FakeOpenMeteo(missing={'2026-11-20T12:00', '2026-11-20T06:00', '2026-11-20T00:00'}))
    with pytest.raises(RuntimeError, match='no run available'):
        forecast.forecast_daily(points, 'GFS', 'stamp', run=RUN_12Z, pause=0)
    assert fake.runs == ['2026-11-20T12:00', '2026-11-20T06:00', '2026-11-20T00:00']  # never a later run


def test_other_http_errors_are_not_treated_as_a_missing_run(monkeypatch, offline, points):
    fake = _install(
        monkeypatch, FakeOpenMeteo(missing={'2026-11-20T12:00'}, body={'error': True, 'reason': 'Bad latitude'})
    )
    with pytest.raises(requests.HTTPError):
        forecast.forecast_daily(points, 'GFS', 'stamp', run=RUN_12Z, pause=0)
    assert fake.runs == ['2026-11-20T12:00']


def test_run_missing_only_for_400_not_available():
    assert forecast._run_missing(_response(400, NOT_AVAILABLE))
    assert not forecast._run_missing(_response(400, {'reason': 'Parameter hourly is invalid'}))
    assert not forecast._run_missing(_response(404, NOT_AVAILABLE))
    r = _response(400, {})
    r._content = b'<html>not json</html>'
    assert not forecast._run_missing(r)


def test_latest_run_retries_a_transient_404_and_picks_the_last_12utc_run(monkeypatch, offline):
    answers = [
        _response(404, {}),
        _response(200, {'last_run_initialisation_time': pd.Timestamp('2026-11-20T18:00Z').timestamp()}),
    ]
    monkeypatch.setattr(forecast.requests, 'get', lambda url, timeout=None: answers.pop(0))
    assert forecast.latest_run('ncep_gfs013') == RUN_12Z and not answers
    early = pd.Timestamp('2026-11-20T06:00Z').timestamp()
    monkeypatch.setattr(
        forecast.requests, 'get', lambda url, timeout=None: _response(200, {'last_run_initialisation_time': early})
    )
    assert forecast.latest_run('ncep_gfs013') == RUN_12Z - pd.Timedelta(days=1)


def test_get_gives_up_after_the_last_try(monkeypatch, offline):
    calls = []
    monkeypatch.setattr(forecast.requests, 'get', lambda url, timeout=None: calls.append(url) or _response(503, {}))
    with pytest.raises(requests.HTTPError):
        forecast._get('https://example.invalid', tries=3)
    assert len(calls) == 3


# ---------------------------------------------------------------- catch-up dates
@pytest.fixture
def archive(monkeypatch, tmp_path):
    """A fresh archive in a temporary folder, used by every forecast_db.connect() call."""
    path = tmp_path / 'forecasts.sqlite'
    real = forecast_db.connect
    monkeypatch.setattr(forecast_db, 'connect', lambda p=path: real(p))
    return path


def _add_runs(path, ecmwf_runs, gfs_runs=None):
    """Archived runs; gfs_runs=None leaves GFS empty (counts as the ECMWF day, like older rows)."""
    gfs_runs = gfs_runs or [None] * len(ecmwf_runs)
    con = forecast_db.connect(path)
    con.executemany(
        'INSERT INTO runs (run_id, ecmwf_run, gfs_run) VALUES (?, ?, ?)',
        [(f'r{i}', e, g) for i, (e, g) in enumerate(zip(ecmwf_runs, gfs_runs))],
    )
    con.commit()
    con.close()


def test_missing_issues_fresh_archive_starts_today(archive):
    assert forecast.missing_issues(pd.Timestamp('2026-11-23T12:00Z')) == []


def test_missing_issues_after_the_last_archived_run(archive):
    # 06 UTC fallback runs and naive timestamps count as the issuance of their day
    _add_runs(archive, ['2026-11-18T12:00:00+00:00', '2026-11-20T06:00:00+00:00', None])
    todo = forecast.missing_issues(pd.Timestamp('2026-11-23T12:00Z'))
    assert todo == list(pd.date_range('2026-11-21', '2026-11-22'))  # 19 Nov is older than the last run: not redone


def test_missing_issues_never_goes_back_more_than_backfill_days(archive):
    _add_runs(archive, ['2026-10-01T12:00:00'])
    todo = forecast.missing_issues(pd.Timestamp('2026-11-23T12:00Z'))
    assert (
        len(todo) == forecast.BACKFILL_DAYS
        and todo[0] == pd.Timestamp('2026-11-09')
        and todo[-1] == pd.Timestamp('2026-11-22')
    )


# ---------------------------------------------------------------- issue date and mixed initialisations
def test_init_check_flags_runs_initialised_on_different_days():
    same = forecast.init_check({'ECMWF': '2026-11-20T12:00:00+00:00', 'GFS': '2026-11-20T06:00:00+00:00'})
    assert same == {
        'issue_date': '2026-11-20',
        'mixed_init': False,  # a 06 UTC fallback of the same day is the same issuance
        'off_day': [],
        'off_cycle': ['GFS'],  # ... but it is not the issue day's 12 UTC run: flagged
        'inits': {'ECMWF': '2026-11-20T12:00:00+00:00', 'GFS': '2026-11-20T06:00:00+00:00'},
    }
    mixed = forecast.init_check({'ECMWF': '2026-11-19T12:00:00+00:00', 'GFS': '2026-11-20T12:00:00+00:00'})
    assert mixed['mixed_init'] is True and mixed['issue_date'] == '2026-11-20' and mixed['off_day'] == ['ECMWF']
    assert mixed['inits']['ECMWF'] == '2026-11-19T12:00:00+00:00'
    line = forecast.mixed_warning(mixed)
    assert line.startswith('WARNING mixed initialisation days')
    assert 'ECMWF 2026-11-19T12Z' in line and 'GFS 2026-11-20T12Z' in line and 'issuance of 2026-11-20' in line


def test_init_check_covers_the_ensembles():
    det = {'ECMWF': '2026-11-20T12:00:00+00:00', 'GFS': '2026-11-20T12:00:00+00:00'}
    ok = forecast.init_check(det, {'ECMWF ENS': '2026-11-20T12:00:00+00:00', 'GEFS': '2026-11-20T18:00:00+00:00'})
    assert ok['mixed_init'] is False and len(ok['inits']) == 4  # another hour of the same day: same day
    assert ok['off_cycle'] == ['GEFS']  # ... but not the issue day's 12 UTC run
    late = forecast.init_check(det, {'ECMWF ENS': '2026-11-19T18:00:00+00:00', 'GEFS': '2026-11-21T00:00:00+00:00'})
    assert (
        late['mixed_init'] is True and late['issue_date'] == '2026-11-20'
    )  # the issue day stays the deterministic one
    assert late['off_day'] == ['ECMWF ENS', 'GEFS'] and late['inits']['GEFS'] == '2026-11-21T00:00:00+00:00'
    assert late['off_cycle'] == ['ECMWF ENS', 'GEFS']
    line = forecast.mixed_warning(late)
    assert 'ECMWF ENS 2026-11-19T18Z' in line and 'GEFS 2026-11-21T00Z' in line
    assert 'cannot be reconstructed' in line and 'issuance of' not in line  # ensembles never trigger a reconstruction
    assert forecast.init_check(det, {'GEFS': None})['inits'] == det  # a failed ensemble is left out


def test_publish_inits_writes_all_four_models(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(forecast, 'OUT', tmp_path)
    monkeypatch.setattr(forecast, 'ROOT', tmp_path)
    run_dir = tmp_path / 'runs' / '20261120T232700Z'
    run_dir.mkdir(parents=True)
    runs = {'ECMWF': '2026-11-20T12:00:00+00:00', 'GFS': '2026-11-20T12:00:00+00:00'}
    (run_dir / 'metadata.json').write_text(json.dumps({'runs': runs}), encoding='utf-8')
    forecast.publish_inits(run_dir, {'ECMWF ENS': '2026-11-20T12:00:00+00:00', 'GEFS': '2026-11-21T00:00:00+00:00'})
    latest = json.loads((tmp_path / 'latest.json').read_text(encoding='utf-8'))
    assert latest['run'] == 'runs/20261120T232700Z' and latest['mixed_init'] is True and latest['off_day'] == ['GEFS']
    assert set(latest['inits']) == {'ECMWF', 'GFS', 'ECMWF ENS', 'GEFS'}
    assert 'WARNING mixed initialisation days' in capsys.readouterr().out
    forecast.publish_inits(run_dir, {'ECMWF ENS': '2026-11-20T12:00:00+00:00', 'GEFS': '2026-11-20T12:00:00+00:00'})
    assert json.loads((tmp_path / 'latest.json').read_text(encoding='utf-8'))['mixed_init'] is False
    assert capsys.readouterr().out == ''  # all four of the same day: no warning


def test_issue_day_of_archived_runs():
    day = pd.Timestamp('2026-11-20')
    assert forecast.issue_day('2026-11-20T12:00:00+00:00', '2026-11-20T06:00:00+00:00') == day
    assert forecast.issue_day('2026-11-20T12:00:00', None) == day  # naive time, no GFS (older rows)
    assert forecast.issue_day('2026-11-19T12:00:00+00:00', '2026-11-20T12:00:00+00:00') is None  # mixed
    assert forecast.issue_day(None, '2026-11-20T12:00:00+00:00') is None


def test_intended_issue_is_the_newest_12utc_run_of_either_model(monkeypatch):
    latest = {'ecmwf_ifs': RUN_12Z - pd.Timedelta(days=1), 'ncep_gfs013': RUN_12Z}  # ECMWF not published yet
    monkeypatch.setattr(forecast, 'latest_run', latest.get)
    assert forecast.intended_issue() == RUN_12Z


def test_write_latest_carries_the_mixed_flag(monkeypatch, tmp_path):
    monkeypatch.setattr(forecast, 'OUT', tmp_path)
    monkeypatch.setattr(forecast, 'ROOT', tmp_path)
    check = forecast.init_check({'ECMWF': '2026-11-19T12:00:00+00:00', 'GFS': '2026-11-20T12:00:00+00:00'})
    forecast.write_latest(tmp_path / 'runs' / '20261120T203700Z', check)
    latest = json.loads((tmp_path / 'latest.json').read_text(encoding='utf-8'))
    assert latest['run'] == 'runs/20261120T203700Z'
    assert latest['mixed_init'] is True and latest['issue_date'] == '2026-11-20'
    assert latest['inits'] == {'ECMWF': '2026-11-19T12:00:00+00:00', 'GFS': '2026-11-20T12:00:00+00:00'}


def test_a_mixed_run_is_reconstructed_by_the_next_run(archive):
    # 19 Nov complete; the 20 Nov run started before ECMWF's 12 UTC run was published (ECMWF 19 Nov, GFS 20 Nov)
    _add_runs(archive, ['2026-11-19T12:00:00+00:00'] * 2, ['2026-11-19T12:00:00+00:00', '2026-11-20T12:00:00+00:00'])
    assert forecast.missing_issues(pd.Timestamp('2026-11-20T12:00Z')) == []  # same day: nothing before it is missing
    assert forecast.missing_issues(pd.Timestamp('2026-11-21T12:00Z')) == [pd.Timestamp('2026-11-20')]


def test_a_mixed_run_does_not_hide_a_day_without_run(archive):
    # 19 Nov never ran (computer off); the 20 Nov run took ECMWF 19 Nov. Keyed on ECMWF, 19 Nov looked archived.
    _add_runs(
        archive,
        ['2026-11-18T12:00:00+00:00', '2026-11-19T12:00:00+00:00'],
        ['2026-11-18T12:00:00+00:00', '2026-11-20T12:00:00+00:00'],
    )
    todo = forecast.missing_issues(pd.Timestamp('2026-11-21T12:00Z'))
    assert todo == [pd.Timestamp('2026-11-19'), pd.Timestamp('2026-11-20')]


def test_a_failed_reconstruction_is_retried_after_a_complete_day(archive):
    # 20 Nov mixed; its reconstruction failed on 21 Nov, whose own run was complete: 20 Nov is still to be redone
    _add_runs(
        archive,
        ['2026-11-19T12:00:00+00:00', '2026-11-19T12:00:00+00:00', '2026-11-21T12:00:00+00:00'],
        ['2026-11-19T12:00:00+00:00', '2026-11-20T12:00:00+00:00', '2026-11-21T12:00:00+00:00'],
    )
    assert forecast.missing_issues(pd.Timestamp('2026-11-22T12:00Z')) == [pd.Timestamp('2026-11-20')]
    # outside the catch-up window it is given up
    assert forecast.missing_issues(pd.Timestamp('2026-12-10T12:00Z'))[0] > pd.Timestamp('2026-11-20')


def test_catchup_waits_until_both_models_published_the_12utc_run(archive):
    # ECMWF stalled after 19 Nov 12Z, GFS reached 21 Nov: 20 Nov is not rebuilt yet (it would fall back to 06Z)
    _add_runs(archive, ['2026-11-18T12:00:00+00:00'], ['2026-11-18T12:00:00+00:00'])
    latest = {'ECMWF': RUN_12Z - pd.Timedelta(days=1), 'GFS': RUN_12Z + pd.Timedelta(days=1)}
    assert forecast.missing_issues(pd.Timestamp('2026-11-21T12:00Z')) == [
        pd.Timestamp('2026-11-19'),
        pd.Timestamp('2026-11-20'),
    ]
    assert forecast.catchup_days(latest) == [pd.Timestamp('2026-11-19')]


def test_daily_keys_the_catchup_on_the_intended_issue(monkeypatch):
    # ECMWF's 12 UTC run of 20 Nov not published yet, GFS's is: catch-up runs up to 20 Nov, not to the ECMWF run
    import floodwatch.ensemble
    import floodwatch.official_records

    latest = {'ecmwf_ifs': RUN_12Z - pd.Timedelta(days=1), 'ncep_gfs013': RUN_12Z}
    monkeypatch.setattr(forecast, 'latest_run', latest.get)
    seen, runs, published = [], [], []
    ens = {'ECMWF ENS': '2026-11-20T12:00:00+00:00', 'GEFS': '2026-11-20T12:00:00+00:00'}
    monkeypatch.setattr(forecast, 'missing_issues', lambda t: seen.append(t) or [])
    monkeypatch.setattr(forecast, 'refresh_merge', lambda days: None)
    monkeypatch.setattr(forecast, 'observed_rain', lambda: (None, None))
    monkeypatch.setattr(forecast, 'run', lambda **kw: runs.append(kw) or 'run_dir')
    monkeypatch.setattr(forecast, 'publish_inits', lambda run_dir, e: published.append((run_dir, e)))
    monkeypatch.setattr(floodwatch.ensemble, 'archive', lambda **kw: ens)
    monkeypatch.setattr(floodwatch.official_records, 'update', lambda: None)
    monkeypatch.setattr(floodwatch.official_records, 'update_s2id', lambda: None)
    monkeypatch.setattr(forecast_db, 'write_summary', lambda: None)
    forecast.daily()
    assert seen == [RUN_12Z] and len(runs) == 1 and 'issue' not in runs[0]
    assert published == [('run_dir', ens)]  # latest.json gets the ensembles' initialisations too


def test_run_flags_mixed_initialisations(monkeypatch, tmp_path, capsys):
    """run() itself: the warning in the log (and as a GitHub annotation), the flag in metadata.json and latest.json."""
    inits = {'ECMWF': RUN_12Z - pd.Timedelta(days=1), 'GFS': RUN_12Z}
    code = '4300001'
    monkeypatch.setattr(forecast, 'OUT', tmp_path)
    monkeypatch.setattr(forecast, 'ROOT', tmp_path)
    monkeypatch.setattr(
        forecast.gpd,
        'read_file',
        lambda path: pd.DataFrame({'codarea': [code], 'nome': ['Alfa'], 'corridors': ['116']}),
    )
    monkeypatch.setattr(
        forecast.upstream,
        'forecast_grid',
        lambda: (
            pd.DataFrame({'point': ['p1'], 'lat': [-29.0], 'lon': [-51.0]}),
            pd.DataFrame({'codarea': [code], 'point': ['p1'], 'area': [1.0]}),
        ),
    )
    days = pd.date_range('2026-11-21', periods=3)
    monkeypatch.setattr(
        forecast,
        'forecast_daily',
        lambda points, model, stamp, run=None: (pd.DataFrame({'p1': 1.0}, index=days), inits[model]),
    )

    def index_table(series):
        t = series.stack(future_stack=True).reset_index()
        t.columns = ['date', 'codarea', 'P1']
        return t.assign(P3=0.0, EDI=0.0, API=0.0)

    monkeypatch.setattr(forecast, 'index_table', index_table)
    monkeypatch.setattr(forecast_db, 'ingest', lambda run_dir: None)
    monkeypatch.setenv('GITHUB_ACTIONS', 'true')
    observed = pd.DataFrame({code: [2.0, 3.0]}, index=pd.date_range('2026-11-19', periods=2))
    run_dir = forecast.run(observed=observed, states={'2026-11-19': 'late', '2026-11-20': 'early'})
    out = capsys.readouterr().out
    assert 'WARNING mixed initialisation days (ECMWF 2026-11-19T12Z, GFS 2026-11-20T12Z)' in out
    assert '::warning title=Mixed initialisation days::' in out
    latest = json.loads((tmp_path / 'latest.json').read_text(encoding='utf-8'))
    meta = json.loads((run_dir / 'metadata.json').read_text(encoding='utf-8'))
    assert latest['mixed_init'] is True and latest['issue_date'] == '2026-11-20'
    assert latest['run'] == run_dir.relative_to(tmp_path).as_posix()
    assert meta['mixed_init'] is True and meta['issue_date'] == '2026-11-20' and 'inits' not in meta


def test_runs_that_start_too_early_every_day_never_shift_the_archive(archive):
    # Each day's run took the previous day's ECMWF: keyed on the ECMWF run (as before) every day looked complete
    _add_runs(
        archive,
        ['2026-11-17T12:00:00+00:00', '2026-11-17T12:00:00+00:00', '2026-11-18T12:00:00+00:00'],
        ['2026-11-17T12:00:00+00:00', '2026-11-18T12:00:00+00:00', '2026-11-19T12:00:00+00:00'],
    )
    todo = forecast.missing_issues(pd.Timestamp('2026-11-20T12:00Z'))
    assert todo == [pd.Timestamp('2026-11-18'), pd.Timestamp('2026-11-19')]


def test_an_archive_of_mixed_runs_only_is_not_a_fresh_archive(archive):
    _add_runs(archive, ['2026-11-19T12:00:00+00:00'], ['2026-11-20T12:00:00+00:00'])
    todo = forecast.missing_issues(pd.Timestamp('2026-11-21T12:00Z'))
    assert todo[-1] == pd.Timestamp('2026-11-20') and len(todo) == forecast.BACKFILL_DAYS


@pytest.mark.parametrize('lang', ['pt', 'en'])
def test_dashboard_header_shows_mixed_runs(lang):
    from streamlit.testing.v1 import AppTest

    script = (
        'import streamlit as st\n'
        'from floodwatch import page_forecast as P\n'
        "mixed = {'runs': {'ECMWF': '2026-11-19T12:00:00+00:00', 'GFS': '2026-11-20T12:00:00+00:00'}}\n"
        "same = {'runs': {'ECMWF': '2026-11-20T12:00:00+00:00', 'GFS': '2026-11-20T06:00:00+00:00'}}\n"
        "st.markdown(P.mixed_notice(mixed) or 'none', unsafe_allow_html=True)\n"
        "st.markdown(P.mixed_notice(same) or 'none', unsafe_allow_html=True)\n"
        "st.markdown(P.mixed_notice({**same, 'mixed_init': True}) or 'none', unsafe_allow_html=True)\n"
    )
    at = AppTest.from_string(script, default_timeout=120)
    at.session_state['lang'] = lang
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    mixed, same, flagged = (m.value for m in at.markdown)
    assert ('rodadas de dias diferentes' if lang == 'pt' else 'runs from different days') in mixed
    assert ('ECMWF 19/11' if lang == 'pt' else 'ECMWF 19 Nov') in mixed  # the late model and the run it used
    assert same == 'none'  # 06 UTC fallback of the same day: not mixed
    assert flagged == 'none'  # decided from the initialisations themselves


@pytest.mark.parametrize('lang', ['pt', 'en'])
def test_forecast_page_header_carries_the_cycle_chips_and_the_mixed_runs_chip(lang):
    """Four cycle chips and the mixed-days chip are in the rendered header (the published run is made mixed by wrapping
    the page's loader)."""
    from streamlit.testing.v1 import AppTest

    script = (
        'from floodwatch import page_forecast as P\n'
        'real = P.load\n'
        "runs = {'ECMWF': '2026-11-29T12:00:00+00:00', 'GFS': '2026-11-29T12:00:00+00:00'}\n"
        "inits = {**runs, 'ECMWF ENS': '2026-11-28T18:00:00+00:00', 'GEFS': '2026-11-29T12:00:00+00:00'}\n"
        "P.load = lambda key: ({**real(key)[0], 'runs': runs, 'latest_inits': inits}, *real(key)[1:])\n"
        'P.render()\n'
    )
    at = AppTest.from_string(script, default_timeout=300)
    at.session_state['lang'] = lang
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    header = next(m.value for m in at.markdown if 'class="topbar"' in m.value)
    if lang == 'pt':
        chips_pt = ['ECMWF <b>29/11 12 UTC</b>', 'GFS <b>29/11 12 UTC</b>', 'ECMWF ENS <b>28/11 18 UTC</b>']
        assert all(c in header for c in chips_pt + ['GEFS <b>29/11 12 UTC</b>'])
        assert 'rodadas de dias diferentes' in header and 'ECMWF ENS 28/11' in header  # the ensemble from another day
    else:
        chips_en = ['ECMWF <b>29 Nov 12 UTC</b>', 'GFS <b>29 Nov 12 UTC</b>', 'ECMWF ENS <b>28 Nov 18 UTC</b>']
        assert all(c in header for c in chips_en + ['GEFS <b>29 Nov 12 UTC</b>'])
        assert 'runs from different days' in header and 'ECMWF ENS 28 Nov' in header


def test_briefing_marks_mixed_runs():
    from floodwatch import briefing

    assert briefing.mixed_runs({'runs': {'ECMWF': '2026-11-19T12:00:00+00:00', 'GFS': '2026-11-20T12:00:00+00:00'}})
    assert not briefing.mixed_runs({'runs': {'ECMWF': '2026-11-20T12:00:00+00:00', 'GFS': '2026-11-20T06:00:00'}})
    assert not briefing.mixed_runs({})
    same = {'ECMWF': '2026-11-20T12:00:00+00:00', 'GFS': '2026-11-20T12:00:00+00:00'}
    assert briefing.mixed_runs({'runs': same, 'latest_inits': {**same, 'GEFS': '2026-11-21T00:00:00+00:00'}})


# ---------------------------------------------------------------- SQLite archive
RULES = {
    'EDI': {'index': 'EDI', 'attention': 1.25, 'alert': 3.37, 'trigger_p3_mm': 60.0},
    'API': {'index': 'API', 'attention': 72.0, 'alert': 128.0, 'trigger_p3_mm': 60.0},
}


def _run_folder(root, name, cutoff, fc_level=1, obs_level=0):
    """A run folder as forecast.run() writes it: two municipalities, both models, one observed and one forecast day."""
    run_dir = root / name
    run_dir.mkdir(parents=True)
    meta = {
        'created_utc': name,
        'runs': {'ECMWF': f'{cutoff}T12:00:00+00:00', 'GFS': f'{cutoff}T12:00:00+00:00'},
        'observed_cutoff': cutoff,
        'rules': RULES,
        'antecedent_product_last_30d': {'early': 30},
    }
    (run_dir / 'metadata.json').write_text(json.dumps(meta), encoding='utf-8')
    rows = []
    for date, source, level in [
        (cutoff, 'observado', obs_level),
        (str((pd.Timestamp(cutoff) + pd.Timedelta(days=1)).date()), 'previsão', fc_level),
    ]:
        for model in ('ECMWF', 'GFS'):
            for code, nome, corridors in [('4300001', 'A', '116'), ('4300002', 'B', '116/386')]:
                rows.append(
                    {
                        'date': date,
                        'codarea': code,
                        'nome': nome,
                        'corridors': corridors,
                        'model': model,
                        'source': source,
                        'P1': 5.0,
                        'P3': 20.0,
                        'P7': 30.0,
                        'P30': 90.0,
                        'PE': 40.0,
                        'EDI': 0.5,
                        'level': level,
                        'API': 50.0,
                        'level_api': level,
                        'rain_mm': 5.0,
                    }
                )
    pd.DataFrame(rows).to_csv(run_dir / 'municipal_levels.csv', index=False)
    return run_dir


def _counts(path):
    con = sqlite3.connect(path)
    counts = forecast_db.table_counts(con)
    con.close()
    return counts


def test_ingest_writes_run_municipal_and_corridor_rows_and_is_idempotent(archive, tmp_path):
    run_dir = _run_folder(tmp_path / 'runs', '20261120T200000Z', '2026-11-20')
    assert forecast_db.ingest(run_dir) == ('20261120T200000Z', 8)
    counts = _counts(archive)
    assert counts['runs'] == 1 and counts['municipal'] == 8 and counts['corridor'] == 2 * 2 * len(forecast_db.CORRIDORS)
    con = sqlite3.connect(archive)
    leads = dict(con.execute('SELECT source, MAX(lead_days) FROM municipal GROUP BY source').fetchall())
    br386 = con.execute(
        "SELECT n, level FROM corridor WHERE br = 'BR-386' AND source = 'previsão' AND model = 'ECMWF'"
    ).fetchone()
    thr = con.execute('SELECT thr_attention, thr_api_alert, trigger_p3_edi FROM runs').fetchone()
    con.close()
    assert leads == {'observado': 0, 'previsão': 1}
    assert br386 == (1, 1)  # only municipality B is on BR-386, at Watch
    assert thr == (1.25, 128.0, 60.0)
    forecast_db.ingest(run_dir)  # re-ingesting the same run replaces its rows
    assert _counts(archive) == counts


def test_verification_pairs_a_forecast_with_the_later_observed_day(archive, tmp_path):
    forecast_db.ingest(_run_folder(tmp_path / 'runs', '20261120T200000Z', '2026-11-20', fc_level=1))
    forecast_db.ingest(_run_folder(tmp_path / 'runs', '20261121T200000Z', '2026-11-21', obs_level=2))
    con = sqlite3.connect(archive)
    rows = con.execute(
        "SELECT DISTINCT run_id, date, lead_days, fc_level, obs_level FROM verification WHERE date = '2026-11-21'"
    ).fetchall()
    con.close()
    assert rows == [('20261120T200000Z', '2026-11-21', 1, 1, 2)]


def test_check_archive_accepts_growth_and_rejects_loss_or_damage(archive, tmp_path):
    forecast_db.ingest(_run_folder(tmp_path / 'runs', '20261120T200000Z', '2026-11-20'))
    before = tmp_path / 'before.sqlite'
    shutil.copy(archive, before)
    forecast_db.ingest(_run_folder(tmp_path / 'runs', '20261121T200000Z', '2026-11-21'))
    assert forecast_db.check_archive(before, archive) == []

    con = sqlite3.connect(archive)
    con.execute('DROP TABLE events')
    con.commit()
    con.close()
    assert forecast_db.check_archive(before, archive) == ['table events: 0 rows before, missing after']

    shutil.copy(before, tmp_path / 'emptied.sqlite')
    con = sqlite3.connect(tmp_path / 'emptied.sqlite')
    con.execute('DELETE FROM municipal')
    con.commit()
    con.close()
    assert forecast_db.check_archive(before, tmp_path / 'emptied.sqlite') == ['table municipal: 8 rows before, 0 after']

    truncated = tmp_path / 'truncated.sqlite'
    truncated.write_bytes(before.read_bytes()[:3000])
    assert 'not a readable SQLite database' in forecast_db.check_archive(before, truncated)[0]
    assert 'file not found' in forecast_db.check_archive(before, tmp_path / 'absent.sqlite')[0]


# ---------------------------------------------------------------- dashboard pages
@pytest.mark.parametrize('page', ['page_forecast', 'page_study'])
@pytest.mark.parametrize('lang', ['pt', 'en'])
def test_dashboard_page_renders_without_errors(page, lang):
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_string(f'from floodwatch import {page}\n{page}.render()\n', default_timeout=120)
    at.session_state['lang'] = lang
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert len(at.markdown) > 10  # the page drew its content, not just an early return


@pytest.mark.parametrize('lang', ['pt', 'en'])
def test_forecast_page_models_indices_and_windows(lang):
    """EDI is the default index, listed first, under its full label; every offered model and both indices render; the selector shows
    model names only; the accuracy cards (window stated once above them, overall hit rate, detected and false) and the
    detail section are drawn."""
    from streamlit.testing.v1 import AppTest

    from floodwatch import page_forecast as PF

    at = AppTest.from_string('from floodwatch import page_forecast\npage_forecast.render()\n', default_timeout=300)
    at.session_state['lang'] = lang
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    # EDI listed first and selected when the page opens
    assert at.radio(key='_ix').value == 'EDI' and list(at.radio(key='_ix').options) == ['EDI', 'API']
    assert at.radio(key='_ix').label == (
        'Índice de potencial de inundação' if lang == 'pt' else 'Flood-potential index'
    )
    views = at.radio(key='_view')
    multi = 'Consenso multimodelo' if lang == 'pt' else 'Multi-model consensus'
    names = ['Consenso' if lang == 'pt' else 'Consensus', 'ECMWF', 'GFS', 'ECMWF ENS', 'GEFS', multi]
    # Consensus first and selected when the page opens
    assert views.value == 'consensus' and views.label == ('Modelo de previsão' if lang == 'pt' else 'Forecast model')
    assert views.options == names[: len(views.options)]  # names only: the accuracy is on the cards
    text = ' '.join(m.value for m in at.markdown)
    # Consensus is the first accuracy card, with its '?' (the same definition as the '?' in the selector)
    help_ = PF.CONSENSUS_HELP[0 if lang == 'pt' else 1]
    card_names = re.findall(r'font-size:\.82rem">([^<]+?)(?: <span title="([^"]*)"[^>]*>\?</span>)?</div>', text)
    assert [n for n, _ in card_names][:3] == names[:3] and card_names[0][1] == help_
    # the multi-model consensus is a separate model, last, with its own '?'; the other models have none
    tips = {n: h for n, h in card_names}
    assert [n for n in tips if tips[n]] == ([names[0], multi] if multi in tips else [names[0]])
    if multi in tips:
        assert [n for n, _ in card_names][-1] == multi and tips[multi] == PF.MULTI_HELP[0 if lang == 'pt' else 1]
    window = (
        'Últimos 30 dias · previsões para 1 a 3 dias à frente'
        if lang == 'pt'
        else 'Last 30 days · forecasts 1 to 3 days ahead'
    )
    assert text.count(window) == 1  # stated once, above the cards
    retired_pt = 'acerto em eventos'  # the PT-BR name the cards no longer use
    assert 'D+1–D+3 · 30 d' not in text and retired_pt not in text and 'event hit rate' not in text
    assert ('Acerto dos modelos em detalhe' if lang == 'pt' else 'Model accuracy in detail') in text
    # cards: the overall hit rate named next to it (with its formula as tooltip), detected and false on one line
    csi = 'Acerto geral' if lang == 'pt' else 'Overall hit rate'
    formula = (
        'acertos ÷ (acertos + alarmes falsos + eventos perdidos)'
        if lang == 'pt'
        else 'hits ÷ (hits + false alarms + missed events)'
    )
    assert text.count(f'{csi} <span title="{formula}"') >= 2
    assert ('>Detectou <b>' if lang == 'pt' else '>Detected <b>') in text
    assert ('>Falsos <b>' if lang == 'pt' else '>False <b>') in text
    assert (
        'dos eventos observados, quantos foram previstos'
        if lang == 'pt'
        else 'of the observed events, how many were forecast'
    ) in text
    assert (
        'dos alertas emitidos, quantos não se confirmaram'
        if lang == 'pt'
        else 'of the alerts issued, how many were not confirmed'
    ) in text
    # official records: context line, registration lag, the rule with observed rain, the alarm caveat
    assert ('(início do arquivo de previsões)' if lang == 'pt' else '(start of the forecast archive)') in text
    assert ('dias depois do evento' if lang == 'pt' else 'days after the event') in text
    assert ('Com a chuva observada, a regra' if lang == 'pt' else 'With observed rainfall, the') in text
    assert ('Alarmes sem registro oficial' if lang == 'pt' else 'Alarms without an official record') in text
    assert [e.label for e in at.expander][-2:] == (
        ['Último dia verificado', 'Registros oficiais'] if lang == 'pt' else ['Last verified day', 'Official records']
    )
    assert ('Situação atual e histórico' if lang == 'pt' else 'Current status and historical record') in text
    # layout: model accuracy cards -> current status cards (compact row) -> map and corridors -> timeline
    md = [m.value for m in at.markdown]

    def first(s):
        return next(k for k, v in enumerate(md) if s in v)

    pt = lang == 'pt'
    order = [
        'Últimos 30 dias · previsões para 1 a 3 dias à frente' if pt else 'Last 30 days · forecasts 1 to 3 days ahead',
        'Situação atual e histórico' if pt else 'Current status and historical record',
        '<div class="kpis compact">',
        'Situação por corredor' if pt else 'Status by corridor',
        'Linha do tempo' if pt else 'Timeline',
    ]
    assert [first(s) for s in order] == sorted(first(s) for s in order)
    # the record sentence is no longer under the cards: it opens with the historical hit-rate card
    record = 'Histórico com chuva <b>observada</b>' if pt else 'Record with <b>observed</b> rainfall'
    assert [v for v in md if record in v] == [md[first('<div class="kpis compact">')]]
    label = {'ECMWF': 'ECMWF', 'GFS': 'GFS', 'ECMWF ENS': 'ECMWF ENS', 'GEFS': 'GEFS', 'Multi-model': multi}
    offered = [v for v, n in label.items() if n in views.options]
    assert offered[:2] == ['ECMWF', 'GFS']  # the ensembles are offered when the run published their probabilities
    assert ('Multi-model' in offered) == ('ECMWF ENS' in offered)  # the multi-model consensus comes with them, last
    for v in offered:
        at.radio(key='_view').set_value(v).run()
        assert not at.exception, (v, [e.value for e in at.exception])
        if v == 'Multi-model':  # its levels carry P and the number of systems (map tooltip, alert feed)
            text = ' '.join(m.value for m in at.markdown)
            assert ('Consenso multimodelo' if lang == 'pt' else 'Multi-model consensus') in text
    at.radio(key='_ix').set_value('API').run()
    assert not at.exception, [e.value for e in at.exception]
    for w in ('common', 'all'):
        at.radio(key='_accwin').set_value(w).run()
        assert not at.exception, (w, [e.value for e in at.exception])


@pytest.mark.parametrize('lang', ['pt', 'en'])
def test_consensus_question_mark_in_the_selector_and_query_default(lang):
    """The selector draws a '?' after Consensus (its first option) and after the multi-model consensus (its last), with
    the cards' definitions on hover; the definitions do not say "merge" (MERGE is the observed-rainfall dataset); ?cen=
    still opens another model."""
    from streamlit.testing.v1 import AppTest

    from floodwatch import page_forecast as PF

    assert list(PF.VIEWS)[0] == 'consensus' and PF.DEFAULT_VIEW == 'consensus'
    assert list(PF.VIEWS)[-1] == PF.VS.MULTI and set(PF.MODEL_HELP) == {'Consensus', PF.VS.MULTI}
    for h in PF.MODEL_HELP.values():
        help_ = h[0 if lang == 'pt' else 1]
        assert 'merge' not in help_.lower() and '"' not in help_  # the text sits inside a CSS string
    css = PF.option_mark_css(6, PF.MULTI_HELP)
    assert css.count('.st-key-_view [role="radiogroup"] > div:nth-child(6) ') == 3 and 'content:"?"' in css
    at = AppTest.from_string('from floodwatch import page_forecast\npage_forecast.render()\n', default_timeout=300)
    at.session_state['lang'] = lang
    at.query_params['cen'] = 'GFS'
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.radio(key='_view').value == 'GFS'
    assert at.radio(key='_view').options[0] == ('Consenso' if lang == 'pt' else 'Consensus')


@pytest.mark.parametrize('lang', ['pt', 'en'])
def test_briefing_and_how_we_calculate_use_the_card_wording(monkeypatch, lang):
    """The PDF briefing block and 'How we calculate' name the scores as the cards do (overall hit rate, detected, false)
    and state the window (last 30 days, forecasts 1 to 3 days ahead); the old names are gone."""
    from floodwatch import page_forecast as PF, verification_summary as VS

    monkeypatch.setattr(PF.T, 'tr', lambda pt, en: pt if lang == 'pt' else en)
    daily = pd.read_csv(PF.FC / 'verification_daily.csv')
    acc = VS.accuracy(daily, 'API', '30d')
    brief = PF.briefing_accuracy(daily, 'API', acc)
    notes = PF.accuracy_notes(acc, daily)
    pt = lang == 'pt'
    assert brief['title'].startswith(
        'Como os modelos estão acertando agora · últimos 30 dias · previsões para 1 a 3 dias à frente'
        if pt
        else 'How the models are verifying now · last 30 days · forecasts 1 to 3 days ahead'
    )
    assert brief['title'].endswith(' · índice API' if pt else ' · API index')  # the index next to the numbers
    assert brief['line'].startswith('Acerto geral (API):' if pt else 'Overall hit rate (API):')
    assert '%' in brief['line'] and '⏳' not in brief['line']
    formula = (
        'acertos ÷ (acertos + alarmes falsos + eventos perdidos)'
        if pt
        else 'hits ÷ (hits + false alarms + missed events)'
    )
    for words in (
        ['Maior acerto geral:', 'detectou ', '% dos eventos, falsos ', '% dos alertas']
        if pt
        else ['Best overall hit rate:', 'detected ', '% of events, false ', '% of alerts']
    ):
        assert words in brief['note']
    assert formula in brief['note'] and formula in notes
    assert (
        len(textwrap.wrap(brief['note'], 132)) <= 2
    )  # the PDF has room for two lines under the scores (briefing.para)
    assert ('<b>Detectou</b> = dos eventos observados' if pt else '<b>Detected</b> = of the observed events') in notes
    assert ('<b>Falsos</b> = dos alertas emitidos' if pt else '<b>False</b> = of the alerts issued') in notes
    assert ('previsões para 1 a 3 dias à frente' if pt else 'forecasts 1 to 3 days ahead') in notes
    retired_pt = ('acerto em eventos', 'detecção')  # PT-BR names no longer used
    for old in (*retired_pt, 'event hit rate', 'alarm ratio', 'D+1–D+3 · 30 d'):
        assert old not in (brief['title'] + brief['line'] + brief['note'] + notes).lower()


@pytest.mark.parametrize('lang', ['pt', 'en'])
def test_multimodel_card_is_last_with_its_own_question_mark(lang):
    """With a multi-model entry in the accuracy (placeholder numbers copied from GEFS, not a result), its card is the
    last one and carries the multi-model rule as its '?'; Consensus stays the first card, with its own definition."""
    from streamlit.testing.v1 import AppTest

    from floodwatch import page_forecast as PF

    script = """
import copy
import streamlit as st
from floodwatch import page_forecast, verification_summary as VS
_real = VS.accuracy
def _acc(d, ix, w):
    r = copy.deepcopy(_real(d, ix, w))
    if 'GEFS' in r['models'] and VS.MULTI not in r['models']:
        r['models'][VS.MULTI] = copy.deepcopy(r['models']['GEFS'])
    return r
st.cache_data.clear()
VS.accuracy = _acc
try:
    page_forecast.render()
finally:
    VS.accuracy = _real
    st.cache_data.clear()
"""
    at = AppTest.from_string(script, default_timeout=300)
    at.session_state['lang'] = lang
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    text = ' '.join(m.value for m in at.markdown)
    cards = re.findall(r'font-size:\.82rem">([^<]+?)(?: <span title="([^"]*)"[^>]*>\?</span>)?</div>', text)
    k = 0 if lang == 'pt' else 1
    assert cards[0] == ('Consenso' if lang == 'pt' else 'Consensus', PF.CONSENSUS_HELP[k])
    assert cards[-1] == ('Consenso multimodelo' if lang == 'pt' else 'Multi-model consensus', PF.MULTI_HELP[k])


def _forecast_page(lang, ix=None, query=None):
    """The forecast page rendered in `lang`, with `ix` selected (None: as it opens) or opened with `query`."""
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_string('from floodwatch import page_forecast\npage_forecast.render()\n', default_timeout=300)
    at.session_state['lang'] = lang
    for k, v in (query or {}).items():
        at.query_params[k] = v
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    if ix is not None and at.radio(key='_ix').value != ix:
        at.radio(key='_ix').set_value(ix).run()
        assert not at.exception, [e.value for e in at.exception]
    return at


@pytest.mark.parametrize('ix', ['EDI', 'API'])
@pytest.mark.parametrize('lang', ['pt', 'en'])
def test_index_named_in_the_cards_line_the_historical_card_and_index_dependent_sections(lang, ix):
    """The selected index is named in the line above the accuracy cards, in the historical hit-rate card title and in
    every title or details section whose values depend on it; the other index is not named there."""
    at = _forecast_page(lang, ix)
    text = ' '.join(m.value for m in at.markdown)
    other = 'API' if ix == 'EDI' else 'EDI'
    pt = lang == 'pt'
    tag = f'índice {ix}' if pt else f'{ix} index'
    other_tag = f'índice {other}' if pt else f'{other} index'
    window = (
        'Últimos 30 dias · previsões para 1 a 3 dias à frente' if pt else 'Last 30 days · forecasts 1 to 3 days ahead'
    )
    assert text.count(f'{window} · {tag}</div>') == 1  # the line above the cards
    historical = (
        f'Acerto histórico · {ix} (chuva observada)' if pt else f'Historical hit rate · {ix} (observed rainfall)'
    )
    assert f'<div class="k" title="{historical}">{historical}</div>' in text
    sections = (
        [
            f'Situação atual e histórico · {tag}',
            f'Situação por corredor · {tag} · ',
            f'Linha do tempo · corredor × dia · {tag} · ',
            f'Feed de alertas · municípios · {tag} · ',
            f'Como ler · {tag}',
            f'Acerto dos modelos em detalhe · {tag}',
        ]
        if pt
        else [
            f'Current status and historical record · {tag}',
            f'Status by corridor · {tag} · ',
            f'Timeline · corridor × day · {tag} · ',
            f'Alert feed · municipalities · {tag} · ',
            f'How to read · {tag}',
            f'Model accuracy in detail · {tag}',
        ]
    )
    for s in sections:
        assert s in text, s
    # "view details" of the status cards: the corridor cards name the scenario and the index
    assert (f'Cenário: Consenso · índice {ix}.' if pt else f'Scenario: Consensus · {ix} index.') in text
    assert other_tag not in text  # nothing on the page is labelled with the index that is not selected


@pytest.mark.parametrize('ix', ['EDI', 'API'])
@pytest.mark.parametrize('lang', ['pt', 'en'])
def test_pdf_briefing_follows_the_page_index(lang, ix, monkeypatch):
    """The PDF briefing is built for the index selected on the page (EDI when the page opens), names it next to the
    rule and the accuracy numbers, and its file name says which index it is."""
    from floodwatch import briefing, page_forecast as PF

    got = {}

    def spy(*a, **k):
        got['args'], got['kwargs'] = a, k
        return b'%PDF-1.4'

    monkeypatch.setattr(briefing, 'briefing_pdf', spy)
    _forecast_page(lang, ix if ix == 'API' else None)  # EDI: as the page opens, with nothing selected
    meta, levels, ctab, results, scenario = got['args']
    k = got['kwargs']
    pt = lang == 'pt'
    assert meta['thresholds']['predictor'] == ix
    assert scenario.endswith(f' · {ix}')
    acc = k['accuracy']
    assert acc['title'].endswith(f' · índice {ix}' if pt else f' · {ix} index')
    assert acc['line'].startswith(f'Acerto geral ({ix}):' if pt else f'Overall hit rate ({ix}):')
    fig = briefing.build_figure(meta, levels, ctab, results, scenario, None, None, lang, None, acc)
    texts = [x.get_text() for x in fig.axes[0].texts]
    import matplotlib.pyplot as plt

    plt.close(fig)
    rel = f'QUAL A CONFIABILIDADE?  ·  REGRA {ix}' if pt else f'HOW RELIABLE IS THIS?  ·  {ix} RULE'
    rule = f'Atenção = {ix} ≥' if pt else f'Watch = {ix} ≥'
    where = (
        f'MAIOR NÍVEL NO HORIZONTE (ÍNDICE {ix})  ·  MUNICÍPIOS A ACOMPANHAR'
        if pt
        else f'HIGHEST LEVEL IN THE HORIZON ({ix} INDEX)  ·  MUNICIPALITIES TO WATCH'
    )
    assert rel in texts and where in texts and acc['title'].upper() in texts and acc['line'] in texts
    assert any(t.startswith(rule) for t in texts)  # first line of the reliability paragraph
    # the file name follows the language and the index
    monkeypatch.setattr(PF.T, 'lang', lambda: lang)
    name = PF.briefing_file_name(ix)
    assert name.endswith(f'-{ix.lower()}.pdf') and name.startswith('briefing-' if pt else 'rs-corridor')


def test_pdf_briefing_uses_the_edi_when_no_index_is_given():
    """build_figure on thresholds without a predictor (no page selection) reads as the EDI."""
    from floodwatch import briefing
    from floodwatch.paths import FORECAST, ROOT, STUDY
    from floodwatch.rules import run_rules

    run = json.loads((FORECAST / 'latest.json').read_text(encoding='utf-8'))['run']
    meta = json.loads((ROOT / run / 'metadata.json').read_text(encoding='utf-8'))
    thr = {k: v for k, v in run_rules(meta)['EDI'].items() if k != 'index'}
    results = json.loads((STUDY / 'results.json').read_text(encoding='utf-8'))
    empty = pd.DataFrame(columns=['date', 'codarea', 'nome', 'corridors', 'level', 'VAL'])
    ctab = pd.DataFrame(columns=['BR', 'date', 'level', 'n_att', 'n'])
    fig = briefing.build_figure({**meta, 'thresholds': thr}, empty, ctab, results, 'Consensus', lang='en')
    texts = [x.get_text() for x in fig.axes[0].texts]
    import matplotlib.pyplot as plt

    plt.close(fig)
    assert 'HOW RELIABLE IS THIS?  ·  EDI RULE' in texts


@pytest.mark.parametrize('page', ['page_forecast', 'page_study'])
@pytest.mark.parametrize('lang', ['pt', 'en'])
def test_both_pages_open_on_the_edi_with_the_same_selector_and_ix_api_opens_the_api(page, lang):
    """Forecast and threshold-study pages: the same index selector (EDI, API), label and help text, EDI selected when
    the page opens, ?ix=API opens the API."""
    from streamlit.testing.v1 import AppTest

    from floodwatch import ui_theme as T

    key = '_ix' if page == 'page_forecast' else '_ix_study'
    for query, expected in (({}, 'EDI'), ({'ix': 'API'}, 'API'), ({'ix': 'api'}, 'API'), ({'ix': 'XYZ'}, 'EDI')):
        at = AppTest.from_string(f'from floodwatch import {page}\n{page}.render()\n', default_timeout=300)
        at.session_state['lang'] = lang
        for k, v in query.items():
            at.query_params[k] = v
        at.run()
        assert not at.exception, [e.value for e in at.exception]
        r = at.radio(key=key)
        assert list(r.options) == ['EDI', 'API'] and r.value == expected, (query, r.value)
        assert r.label == ('Índice de potencial de inundação' if lang == 'pt' else 'Flood-potential index')
        assert r.help == T.INDEX_HELP[0 if lang == 'pt' else 1]


def test_asked_index():
    from floodwatch import ui_theme as T

    assert T.INDICES == ['EDI', 'API'] and T.DEFAULT_INDEX == 'EDI'
    assert T.asked_index(True, '') == 'EDI' and T.asked_index(True, 'API') == 'API'
    assert T.asked_index(False, 'API') == 'EDI'  # a run without the API level opens on the EDI
