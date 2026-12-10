"""ECMWF ENS source in the daily archive (floodwatch.ensemble): ECMWF Open Data for the issue day's 12 UTC run, Open-Meteo
as fallback without the control member, the source and member count stored in the archive and in latest.json, leads
1-7 only. Downloads are faked."""

import json
import sqlite3

import pandas as pd
import pytest

from floodwatch import ens_opendata, ensemble, forecast, forecast_db

INIT = pd.Timestamp('2026-11-30T12:00', tz='UTC')
FC = {1: pd.DataFrame({'p1': [1.0]}, index=[pd.Timestamp('2026-12-01')])}


@pytest.fixture
def sources(monkeypatch):
    calls = []
    monkeypatch.setattr(ens_opendata, 'available', lambda init, **kw: calls.append(('available', init)) or True)

    def opendata(points, init, stats=None, **kw):
        calls.append(('opendata', init))
        stats.update(fields=350, grib_bytes=170e6, index_bytes=15e6, seconds=270)
        return FC, init

    monkeypatch.setattr(ens_opendata, 'member_rain', opendata)

    def open_meteo(points, model, stamp):
        calls.append(('open-meteo', model))
        return {0: FC[1], **FC}, INIT  # Open-Meteo serves the control forecast (member 0) too

    monkeypatch.setattr(ensemble, 'member_rain', open_meteo)
    return calls


def test_ecmwf_ens_comes_from_open_data_for_the_issue_day(sources, capsys):
    members, init, source = ensemble.ensemble_members(None, 'ECMWF ENS', 'stamp', INIT)
    assert (init, source) == (INIT, 'ecmwf-opendata') and members is FC
    assert sources == [('available', INIT), ('opendata', INIT)]
    assert '350 fields, 185 MB, 270 s' in capsys.readouterr().out


def test_open_meteo_when_open_data_has_not_published_the_run(sources, monkeypatch, capsys):
    monkeypatch.setattr(ens_opendata, 'available', lambda init, **kw: False)
    members, _, source = ensemble.ensemble_members(None, 'ECMWF ENS', 'stamp', INIT)
    assert source == 'open-meteo' and sources == [('open-meteo', 'ECMWF ENS')]
    assert set(members) == {1}  # control dropped: 50 members from either source
    assert 'not published on ECMWF Open Data yet' in capsys.readouterr().out


def test_open_meteo_when_the_open_data_download_fails(sources, monkeypatch, capsys):
    def fail(*a, **kw):
        raise ValueError('ECMWF Open Data index: 49 tp members at step 72, expected 50 perturbed')

    monkeypatch.setattr(ens_opendata, 'member_rain', fail)
    members, _, source = ensemble.ensemble_members(None, 'ECMWF ENS', 'stamp', INIT)
    assert source == 'open-meteo' and set(members) == {1}
    assert 'falling back to Open-Meteo' in capsys.readouterr().out


def test_gefs_from_open_meteo_keeps_its_control_member(sources, monkeypatch):
    from floodwatch import gefs_aws

    monkeypatch.setattr(gefs_aws, 'available', lambda init, **kw: False)  # no run on NOAA AWS (see test_gefs_cycle)
    members, _, source = ensemble.ensemble_members(None, 'GEFS', 'stamp', INIT)
    assert source == 'open-meteo' and sources == [('open-meteo', 'GEFS')]
    assert set(members) == {0, 1}  # GEFS keeps its control member


def test_issue_init_is_12utc_of_the_issue_day():
    assert ensemble.issue_init({'issue_date': '2026-11-30', 'runs': {}}) == INIT
    assert ensemble.issue_init({'runs': {'ECMWF': '2026-11-30T06:00:00+00:00'}}) == INIT  # older runs: ECMWF's day


def test_archive_stores_the_source_and_keeps_leads_1_to_7(monkeypatch, tmp_path):
    db = tmp_path / 'forecasts.sqlite'
    real = forecast_db.connect
    monkeypatch.setattr(forecast_db, 'connect', lambda p=db: real(p))
    run_dir = tmp_path / 'runs' / '20261130T203700Z'
    run_dir.mkdir(parents=True)
    meta = {'observed_cutoff': '2026-11-30', 'issue_date': '2026-11-30', 'runs': {'ECMWF': INIT.isoformat()}}
    (run_dir / 'metadata.json').write_text(json.dumps(meta), encoding='utf-8')
    src = {'ECMWF ENS': 'ecmwf-opendata', 'GEFS': 'open-meteo'}
    monkeypatch.setattr(ensemble, 'ensemble_members', lambda points, model, stamp, init: (FC, init, src[model]))
    days = pd.date_range('2026-12-01', periods=8)  # leads 1..8: the 8th comes from the extra Open-Meteo day

    def probabilities(observed, members, weights, rule):
        return pd.DataFrame(
            {
                'date': days,
                'codarea': '4300001',
                'members': 50,
                'p_watch': 0.5,
                'p_warning': 0.1,
                'p_watch_api': 0.6,
                'p_warning_api': 0.2,
                'rain_mean': 3.0,
                'rain_p90': 9.0,
                'lead_days': range(1, 9),
            }
        )

    monkeypatch.setattr(ensemble, 'probabilities', probabilities)
    observed = pd.DataFrame({'4300001': [1.0]}, index=[pd.Timestamp('2026-11-30')])
    used = ensemble.archive(run_dir=run_dir, observed=observed)
    assert used == {m: {'init': INIT.isoformat(), 'source': s, 'members': 50} for m, s in src.items()}
    con = sqlite3.connect(db)
    rows = con.execute('SELECT model, source, MAX(lead_days), COUNT(*) FROM ensemble GROUP BY model').fetchall()
    con.close()
    assert sorted(rows) == [('ECMWF ENS', 'ecmwf-opendata', 7, 7), ('GEFS', 'open-meteo', 7, 7)]
    published = pd.read_csv(run_dir / 'ensemble_levels.csv')
    assert set(published.source) == {'ecmwf-opendata', 'open-meteo'} and published.lead_days.max() == 7


def test_older_archives_gain_the_source_column(tmp_path):
    db = tmp_path / 'old.sqlite'
    con = sqlite3.connect(db)
    con.execute(
        'CREATE TABLE ensemble (run_id TEXT, model TEXT, init_utc TEXT, members INTEGER, date TEXT, codarea TEXT)'
    )
    con.execute("INSERT INTO ensemble VALUES ('r', 'ECMWF ENS', 'i', 51, '2026-11-26', '4300001')")
    con.commit()
    con.close()
    con = forecast_db.connect(db)
    cols = {r[1] for r in con.execute('PRAGMA table_info(ensemble)')}
    assert 'source' in cols and con.execute('SELECT source FROM ensemble').fetchone() == (None,)
    con.close()


def test_latest_json_records_the_source_of_every_model(monkeypatch, tmp_path):
    monkeypatch.setattr(forecast, 'OUT', tmp_path)
    monkeypatch.setattr(forecast, 'ROOT', tmp_path)
    run_dir = tmp_path / 'runs' / 'r'
    run_dir.mkdir(parents=True)
    runs = {'ECMWF': INIT.isoformat(), 'GFS': INIT.isoformat()}
    (run_dir / 'metadata.json').write_text(json.dumps({'runs': runs}), encoding='utf-8')
    used = {
        'ECMWF ENS': {'init': INIT.isoformat(), 'source': 'ecmwf-opendata', 'members': 50},
        'GEFS': {'init': INIT.isoformat(), 'source': 'open-meteo', 'members': 31},
    }
    forecast.publish_inits(run_dir, used)
    latest = json.loads((tmp_path / 'latest.json').read_text(encoding='utf-8'))
    sources = {'ECMWF': 'open-meteo', 'GFS': 'open-meteo', 'ECMWF ENS': 'ecmwf-opendata', 'GEFS': 'open-meteo'}
    assert latest['sources'] == sources and latest['members'] == {'ECMWF ENS': 50, 'GEFS': 31}
    assert latest['mixed_init'] is False and set(latest['inits']) == {'ECMWF', 'GFS', 'ECMWF ENS', 'GEFS'}
