"""Multi-model consensus (decision log 2026-12-06): four systems, equal weight; ECMWF and GFS vote 1/0 for "at or above
level L", ECMWF ENS and GEFS vote their P(>= L) for the same index; P = mean of the available votes, at least 3
systems; level = highest L with P >= 0.5; rain = mean of the available forecasts."""

import math
import sqlite3

import pandas as pd
import pytest

from floodwatch import verification_summary as VS

KEYS = ['date', 'codarea']


def det_rows(*rows):
    """(codarea, model, EDI level, API level, rain)."""
    return pd.DataFrame(
        [
            {'date': '2026-12-01', 'codarea': c, 'model': m, 'fc_level': e, 'fc_level_api': a, 'fc_rain': r}
            for c, m, e, a, r in rows
        ]
    )


def ens_rows(*rows):
    """(codarea, model, P(Watch) EDI, P(Warning) EDI, P(Watch) API, P(Warning) API, member-mean rain)."""
    cols = ['p_watch', 'p_warning', 'p_watch_api', 'p_warning_api']
    return pd.DataFrame(
        [{'date': '2026-12-01', 'codarea': c, 'model': m, **dict(zip(cols, ps)), 'fc_rain': r} for c, m, *ps, r in rows]
    )


def one(out, code):
    r = out[out.codarea == code]
    assert len(r) == 1
    return r.iloc[0]


def test_votes_mean_and_threshold():
    det = det_rows(('A', 'ECMWF', 1, 2, 10.0), ('A', 'GFS', 0, 2, 20.0))
    ens = ens_rows(('A', 'ECMWF ENS', 0.6, 0.1, 0.9, 0.3, 30.0), ('A', 'GEFS', 0.2, 0.0, 0.7, 0.2, 40.0))
    r = one(VS.multimodel(det, ens, KEYS), 'A')
    # EDI: Watch votes 1, 0, 0.6, 0.2 -> 0.45 (< 0.5: Normal); Warning votes 0, 0, 0.1, 0 -> 0.025
    assert r.p_watch == pytest.approx(0.45) and r.p_warning == pytest.approx(0.025) and r.fc_level == 0
    # API: Watch 1, 1, 0.9, 0.7 -> 0.9; Warning 1, 1, 0.3, 0.2 -> 0.625 (>= 0.5: Warning)
    assert r.p_watch_api == pytest.approx(0.9) and r.p_warning_api == pytest.approx(0.625) and r.fc_level_api == 2
    assert r.fc_rain == pytest.approx(25.0) and r.n_systems == 4 and r.n_systems_api == 4 and r.model == VS.MULTI


def test_exactly_half_reaches_the_level():
    det = det_rows(('A', 'ECMWF', 1, 1, 0.0), ('A', 'GFS', 1, 1, 0.0))
    ens = ens_rows(('A', 'ECMWF ENS', 0.0, 0.0, 0.0, 0.0, 0.0), ('A', 'GEFS', 0.0, 0.0, 0.0, 0.0, 0.0))
    r = one(VS.multimodel(det, ens, KEYS), 'A')
    assert r.p_watch == 0.5 and r.fc_level == 1  # P >= 0.5, so 2 of 4 systems at Watch is enough


def test_watch_level_from_mixed_votes():
    det = det_rows(('A', 'ECMWF', 2, 2, 0.0), ('A', 'GFS', 1, 1, 0.0))
    ens = ens_rows(('A', 'ECMWF ENS', 0.5, 0.2, 0.5, 0.2, 0.0), ('A', 'GEFS', 0.1, 0.0, 0.1, 0.0, 0.0))
    r = one(VS.multimodel(det, ens, KEYS), 'A')
    # Watch: 1, 1, 0.5, 0.1 -> 0.65; Warning: 1, 0, 0.2, 0 -> 0.3 -> Watch
    assert r.p_watch == pytest.approx(0.65) and r.p_warning == pytest.approx(0.3) and r.fc_level == 1


def test_missing_system_uses_the_mean_of_the_other_three():
    det = det_rows(('A', 'ECMWF', 1, 1, 12.0), ('A', 'GFS', 0, 0, 6.0))  # A: GEFS missing
    ens = ens_rows(('A', 'ECMWF ENS', 0.8, 0.1, 0.8, 0.1, 9.0))
    r = one(VS.multimodel(det, ens, KEYS), 'A')
    assert r.n_systems == 3 and r.p_watch == pytest.approx((1 + 0 + 0.8) / 3) and r.fc_level == 1
    assert r.fc_rain == pytest.approx(9.0)


def test_no_data_level_and_missing_probability_leave_the_system_out():
    det = det_rows(('A', 'ECMWF', -1, 1, 5.0), ('A', 'GFS', 1, 1, 5.0))  # ECMWF EDI "no data"
    ens = ens_rows(
        ('A', 'ECMWF ENS', 0.9, 0.0, float('nan'), float('nan'), 5.0),  # API probabilities missing
        ('A', 'GEFS', 0.7, 0.0, 0.7, 0.0, 5.0),
    )
    r = one(VS.multimodel(det, ens, KEYS), 'A')
    assert r.n_systems == 3 and r.p_watch == pytest.approx((1 + 0.9 + 0.7) / 3)
    assert r.n_systems_api == 3 and r.p_watch_api == pytest.approx((1 + 1 + 0.7) / 3)


def test_fewer_than_three_systems_give_no_value():
    det = det_rows(('A', 'ECMWF', 2, 2, 50.0), ('A', 'GFS', 2, 2, 50.0), ('B', 'ECMWF', 1, 1, 8.0))
    ens = ens_rows(('B', 'GEFS', 0.9, 0.9, 0.9, 0.9, 8.0), ('B', 'ECMWF ENS', 0.9, 0.9, 0.9, 0.9, 8.0))
    out = VS.multimodel(det, ens, KEYS)
    assert 'A' not in set(out.codarea)  # only the two deterministic models (e.g. beyond the ensembles' D+7)
    assert one(out, 'B').n_systems == 3


def test_each_index_counts_its_own_systems():
    det = det_rows(('A', 'ECMWF', 1, -1, 4.0), ('A', 'GFS', 1, -1, 4.0))
    ens = ens_rows(('A', 'GEFS', 0.6, 0.0, float('nan'), float('nan'), 4.0))
    r = one(VS.multimodel(det, ens, KEYS), 'A')
    assert r.n_systems == 3 and r.fc_level == 1
    assert r.n_systems_api == 0 and math.isnan(r.p_watch_api) and math.isnan(r.fc_level_api)


def test_other_models_are_not_voters():
    det = det_rows(('A', 'ECMWF', 2, 2, 0.0), ('A', 'GFS', 2, 2, 0.0), ('A', 'Consensus', 2, 2, 0.0))
    ens = ens_rows(('A', 'GEFS', 0.0, 0.0, 0.0, 0.0, 0.0))
    r = one(VS.multimodel(det, ens, KEYS), 'A')
    assert r.n_systems == 3 and r.p_watch == pytest.approx(2 / 3)


def test_verification_frame_adds_the_multimodel_rows():
    """From the archive tables: the multi-model rows sit next to the five others, with the observed level of the day."""
    con = sqlite3.connect(':memory:')
    con.executescript(
        """CREATE TABLE verification (run_id, date, lead_days, model, codarea, nome, corridors, fc_rain, obs_rain,
               fc_level, obs_level, fc_level_api, obs_level_api);
           CREATE TABLE ensemble (run_id, model, date, codarea, lead_days, rain_mean, p_watch, p_warning, p_watch_api,
               p_warning_api);
           CREATE TABLE observed (date, codarea, nome, corridors, rain_mm, level, level_api);
           CREATE TABLE runs (run_id, ecmwf_run, gfs_run, observed_cutoff);"""
    )
    con.executemany(
        'INSERT INTO verification VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
        [
            ('r1', '2026-12-02', 1, 'ECMWF', 'A', 'Alfa', '116', 30.0, 25.0, 1, 1, 1, 1),
            ('r1', '2026-12-02', 1, 'GFS', 'A', 'Alfa', '116', 10.0, 25.0, 0, 1, 1, 1),
        ],
    )
    con.executemany(
        'INSERT INTO ensemble VALUES (?,?,?,?,?,?,?,?,?,?)',
        [
            ('r1', 'ECMWF ENS', '2026-12-02', 'A', 1, 20.0, 0.7, 0.1, 0.8, 0.2),
            ('r1', 'GEFS', '2026-12-02', 'A', 1, 40.0, 0.3, 0.0, 0.6, 0.0),
        ],
    )
    con.execute("INSERT INTO observed VALUES ('2026-12-02', 'A', 'Alfa', '116', 25.0, 1, 1)")
    con.execute("INSERT INTO runs VALUES ('r1', 'e', 'g', '2026-12-01')")
    v = VS.verification_frame(con)
    assert set(v.model) == {'ECMWF', 'GFS', 'Consensus', VS.MULTI, 'ECMWF ENS', 'GEFS'}
    m = v[v.model == VS.MULTI].iloc[0]
    assert m.p_watch == pytest.approx(0.5) and m.fc_level == 1  # 1, 0, 0.7, 0.3
    assert m.p_watch_api == pytest.approx(0.85) and m.fc_level_api == 1  # 1, 1, 0.8, 0.6
    assert m.fc_rain == pytest.approx(25.0) and m.obs_level == 1 and m.n_systems == 4 and m.nome == 'Alfa'
    daily = VS.daily_table(v)
    row = daily[(daily.model == VS.MULTI) & (daily['index'] == 'EDI')].iloc[0]
    assert row.hits == 1 and row.n_prob == 1  # verified like the others, with a Brier score for its P
