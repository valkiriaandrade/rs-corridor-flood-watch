"""Every system on the issue day's 12 UTC run (decision log 2026-12-10): GEFS pinned by cycle from NOAA's files on AWS
(floodwatch.gefs_aws, its fallbacks in floodwatch.ensemble), the `off_cycle` flag and the run start in latest.json
(floodwatch.forecast), the check that lets the cron backup skip a published issuance (floodwatch.run_due), the workflow
triggers, and the four cycle chips of the dashboard header in PT-BR and English. Downloads are faked: small GRIB2
messages written with eccodes, served by a fake HTTP session."""

import json
import pathlib

import eccodes
import numpy as np
import pandas as pd
import pytest

from floodwatch import ensemble, forecast, gefs_aws as G, run_due

ISSUE = pd.Timestamp('2026-12-09')
INIT = pd.Timestamp('2026-12-09T12:00', tz='UTC')
LAT = -28.5 - 0.25 * np.arange(7)  # north to south, as NOAA's grid
LON = 308.0 + 0.25 * np.arange(17)  # 0-360 longitudes, as NOAA's grid (-52.0 .. -48.0)
POINTS = pd.DataFrame({'point': ['p1', 'p2'], 'lat': [-29.0, -30.0], 'lon': [-51.0, -49.0]})


# ---------------------------------------------------------------- cycle and windows
def test_windows_are_the_four_6h_buckets_of_each_12_12_utc_window():
    w = G.windows(INIT)
    assert list(w) == [ISSUE + pd.Timedelta(days=k) for k in range(1, 8)]
    assert w[ISSUE + pd.Timedelta(days=1)] == (6, 12, 18, 24)
    assert w[ISSUE + pd.Timedelta(days=7)] == (150, 156, 162, 168)
    # fallbacks of the same issue day: the same windows, later steps
    assert G.windows(INIT - pd.Timedelta(hours=6))[ISSUE + pd.Timedelta(days=1)] == (12, 18, 24, 30)
    assert G.windows(INIT - pd.Timedelta(hours=12))[ISSUE + pd.Timedelta(days=1)] == (18, 24, 30, 36)
    # a run of the next day cannot cover the issue day's first window: left out
    nxt = G.windows(pd.Timestamp('2026-12-10T00:00', tz='UTC'), issue_day=ISSUE)
    assert ISSUE + pd.Timedelta(days=1) not in nxt


def test_candidates_are_12_then_06_then_00_utc_of_the_issue_day_never_later():
    assert G.candidates(INIT) == [INIT, INIT - pd.Timedelta(hours=6), INIT - pd.Timedelta(hours=12)]
    assert all(c <= INIT and c.normalize() == INIT.normalize() for c in G.candidates(INIT))


def test_file_url_names_the_cycle():
    url = G.file_url(INIT, 'gep05', 24)
    assert url == (
        'https://noaa-gefs-pds.s3.amazonaws.com/gefs.20261209/12/atmos/pgrb2sp25/gep05.t12z.pgrb2s.0p25.f024'
    )


# ---------------------------------------------------------------- index and download
def idx_lines(init, step, member_n, records):
    """`.idx` text: records = [(var, offset)], the APCP bucket described as NOAA writes it."""
    out = []
    for n, (var, off) in enumerate(records, 1):
        rng = f'{step - 6}-{step} hour acc fcst' if var == 'APCP' else f'{step} hour fcst'
        out.append(f'{n}:{off}:d={init:%Y%m%d%H}:{var}:surface:{rng}:ENS=+{member_n}')
    return '\n'.join(out) + '\n'


def test_apcp_record_takes_the_bucket_of_the_step_and_its_length():
    text = idx_lines(INIT, 24, 1, [('TMP', 0), ('APCP', 100), ('CSNOW', 350)])
    assert G.apcp_record(text, 24) == (100, 250)
    last = idx_lines(INIT, 24, 1, [('TMP', 0), ('APCP', 100)])
    assert G.apcp_record(last, 24, size=400) == (100, 300)  # last record: to the end of the file
    with pytest.raises(ValueError, match='file size is unknown'):
        G.apcp_record(last, 24)
    with pytest.raises(ValueError, match='0 APCP records for 12-18 h'):
        G.apcp_record(text, 18)  # the file of another step
    with pytest.raises(ValueError, match='2 APCP records'):
        G.apcp_record(text + text, 24)


def grib_apcp(mm, step):
    """One 6-h APCP bucket (kg m-2 = mm) ending at `step`, on the small grid."""
    g = eccodes.codes_grib_new_from_samples('GRIB2')
    eccodes.codes_set_key_vals(
        g,
        f'Ni={len(LON)},Nj={len(LAT)},latitudeOfFirstGridPointInDegrees={LAT[0]},'
        f'longitudeOfFirstGridPointInDegrees={LON[0]},latitudeOfLastGridPointInDegrees={LAT[-1]},'
        f'longitudeOfLastGridPointInDegrees={LON[-1]},iDirectionIncrementInDegrees=0.25,'
        'jDirectionIncrementInDegrees=0.25,jScansPositively=0',
    )
    eccodes.codes_set(g, 'productDefinitionTemplateNumber', 11)
    eccodes.codes_set(g, 'stepType', 'accum')
    eccodes.codes_set(g, 'shortName', 'tp')
    eccodes.codes_set(g, 'startStep', step - 6)
    eccodes.codes_set(g, 'endStep', step)
    eccodes.codes_set_values(g, np.full(len(LAT) * len(LON), float(mm)))
    msg = eccodes.codes_get_message(g)
    eccodes.codes_release(g)
    return msg


def bucket_mm(member, step):
    return member + step / 1000  # identifies the member and the step in the daily sums


def build_files(init, members=G.MEMBERS):
    files = {}
    for n, member in enumerate(members):
        for step in sorted({s for v in G.windows(init, ISSUE).values() for s in v}):
            other = grib_apcp(0, step)  # a field that is not APCP, before it in the file
            apcp = grib_apcp(bucket_mm(n, step), step)
            url = G.file_url(init, member, step)
            files[url] = other + apcp + other
            text = idx_lines(init, step, n, [('TMP', 0), ('APCP', len(other)), ('CSNOW', len(other) + len(apcp))])
            files[url + '.idx'] = text.encode()
    return files


class FakeResponse:
    def __init__(self, status, content=b''):
        self.status_code, self._content, self.headers = status, content, {}

    @property
    def content(self):
        return self._content

    @property
    def text(self):
        return self._content.decode()

    def close(self):
        pass


class FakeSession:
    def __init__(self, files):
        self.files, self.headers, self.calls = files, {}, []

    def get(self, url, headers=None, timeout=None, stream=False):
        self.calls.append(url)
        if url not in self.files:
            return FakeResponse(404)
        rng = (headers or {}).get('Range')
        if rng:
            a, b = (int(x) for x in rng.removeprefix('bytes=').split('-'))
            return FakeResponse(206, self.files[url][a : b + 1])
        return FakeResponse(200, self.files[url])

    def head(self, url, headers=None, timeout=None):
        return FakeResponse(200 if url in self.files else 404)


@pytest.fixture(scope='module')
def files_12z():
    return build_files(INIT, members=G.MEMBERS[:3])


def test_member_rain_sums_the_four_buckets_of_each_window(files_12z, monkeypatch):
    monkeypatch.setattr(G, 'MEMBERS', G.MEMBERS[:3])
    stats = {}
    fc, used = G.member_rain(POINTS, INIT, session=FakeSession(files_12z), stats=stats, workers=4)
    assert used == INIT and sorted(fc) == [0, 1, 2]  # control first, numbered as Open-Meteo
    day1 = ISSUE + pd.Timedelta(days=1)
    for n in fc:
        assert list(fc[n].index) == [ISSUE + pd.Timedelta(days=k) for k in range(1, 8)]
        assert list(fc[n].columns) == ['p1', 'p2']
        assert fc[n].loc[day1, 'p1'] == pytest.approx(sum(bucket_mm(n, s) for s in (6, 12, 18, 24)))
    assert stats['fields'] == 3 * 28  # 3 members x 28 buckets (steps 6-168), APCP only


def test_member_rain_of_a_fallback_run_keeps_the_issue_day_windows(monkeypatch):
    init06 = INIT - pd.Timedelta(hours=6)
    monkeypatch.setattr(G, 'MEMBERS', G.MEMBERS[:1])
    fc, used = G.member_rain(POINTS, init06, session=FakeSession(build_files(init06, G.MEMBERS[:1])), workers=2)
    assert used == init06
    day1 = ISSUE + pd.Timedelta(days=1)
    assert fc[0].loc[day1, 'p1'] == pytest.approx(sum(bucket_mm(0, s) for s in (12, 18, 24, 30)))


def test_a_run_of_the_next_day_is_refused():
    with pytest.raises(ValueError, match='does not cover the 7 windows'):
        G.member_rain(POINTS, pd.Timestamp('2026-12-10T00:00', tz='UTC'), issue_day=ISSUE, session=FakeSession({}))


def test_available_asks_for_the_last_member_at_the_last_step(files_12z, monkeypatch):
    monkeypatch.setattr(G, 'MEMBERS', G.MEMBERS[:3])
    s = FakeSession(files_12z)
    assert G.available(INIT, session=s)
    assert not G.available(INIT - pd.Timedelta(hours=6), session=s)


# ---------------------------------------------------------------- source and fallbacks (floodwatch.ensemble)
FC = {0: pd.DataFrame({'p1': [1.0]}, index=[ISSUE + pd.Timedelta(days=1)])}


@pytest.fixture
def gefs(monkeypatch):
    calls, have = [], {INIT}

    def available(init, **kw):
        calls.append(('available', init))
        return init in have

    def aws(points, init, issue_day=None, stats=None, **kw):
        calls.append(('aws', init, issue_day))
        stats.update(fields=868, grib_bytes=236e6, index_bytes=2e6, seconds=41)
        return FC, init

    def open_meteo(points, model, stamp):
        calls.append(('open-meteo', model))
        return FC, pd.Timestamp('2026-12-10T00:00', tz='UTC')

    monkeypatch.setattr(G, 'available', available)
    monkeypatch.setattr(G, 'member_rain', aws)
    monkeypatch.setattr(ensemble, 'member_rain', open_meteo)
    return calls, have


def test_gefs_is_the_issue_day_12utc_run_from_noaa(gefs, capsys):
    calls, _ = gefs
    members, init, source = ensemble.ensemble_members(None, 'GEFS', 'stamp', INIT)
    assert (init, source) == (INIT, 'noaa-aws') and members is FC
    assert calls == [('available', INIT), ('aws', INIT, ISSUE)]  # never Open-Meteo's latest run
    out = capsys.readouterr().out
    assert 'ensemble GEFS from NOAA AWS: 868 fields, 238 MB, 41 s' in out and 'flagged' not in out


def test_gefs_falls_back_to_06_utc_of_the_same_day_and_says_so(gefs, capsys):
    calls, have = gefs
    have.clear()
    have.add(INIT - pd.Timedelta(hours=6))
    _, init, source = ensemble.ensemble_members(None, 'GEFS', 'stamp', INIT)
    assert (init, source) == (INIT - pd.Timedelta(hours=6), 'noaa-aws')
    out = capsys.readouterr().out
    assert '2026-12-09T12Z not complete on NOAA AWS' in out and 'using 2026-12-09T06Z (flagged)' in out


def test_gefs_uses_open_meteo_only_when_noaa_fails(gefs, monkeypatch, capsys):
    calls, _ = gefs

    def fail(*a, **kw):
        raise ValueError('GEFS index: 0 APCP records for 18-24 h, expected 1')

    monkeypatch.setattr(G, 'member_rain', fail)
    _, init, source = ensemble.ensemble_members(None, 'GEFS', 'stamp', INIT)
    assert source == 'open-meteo' and calls[-1] == ('open-meteo', 'GEFS')
    assert 'NOAA AWS failed (ValueError' in capsys.readouterr().out


# ---------------------------------------------------------------- off_cycle, run start (floodwatch.forecast)
DET = {'ECMWF': INIT.isoformat(), 'GFS': INIT.isoformat()}


def test_off_cycle_lists_every_system_not_on_the_issue_day_12utc_run():
    c = forecast.init_check(DET, {'ECMWF ENS': INIT.isoformat(), 'GEFS': '2026-12-10T00:00:00+00:00'})
    assert c['issue_date'] == '2026-12-09' and c['off_day'] == ['GEFS'] and c['off_cycle'] == ['GEFS']
    c = forecast.init_check(DET, {'ECMWF ENS': INIT.isoformat(), 'GEFS': '2026-12-09T06:00:00+00:00'})
    assert c['mixed_init'] is False and c['off_day'] == [] and c['off_cycle'] == ['GEFS']
    assert forecast.cycle_warning(c) == (
        'WARNING not on the 12 UTC run of 2026-12-09 (GEFS 2026-12-09T06Z): that run was not available.'
    )
    c = forecast.init_check(DET, {'ECMWF ENS': INIT.isoformat(), 'GEFS': INIT.isoformat()})
    assert c['off_cycle'] == [] and forecast.cycle_warning(c) == ''


def test_latest_and_metadata_store_the_cycle_of_every_system_and_the_run_start(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(forecast, 'OUT', tmp_path)
    monkeypatch.setattr(forecast, 'ROOT', tmp_path)
    monkeypatch.setenv('FLOODWATCH_RUN_STARTED', '2026-12-10T20:10:42Z')
    monkeypatch.setenv('GITHUB_EVENT_NAME', 'repository_dispatch')
    run_dir = tmp_path / 'runs' / '20261210T203000Z'
    run_dir.mkdir(parents=True)
    (run_dir / 'metadata.json').write_text(json.dumps({'runs': DET}), encoding='utf-8')
    used = {
        'ECMWF ENS': {'init': INIT.isoformat(), 'source': 'ecmwf-opendata', 'members': 50},
        'GEFS': {'init': '2026-12-09T06:00:00+00:00', 'source': 'noaa-aws', 'members': 31},
    }
    forecast.publish_inits(run_dir, used)
    latest = json.loads((tmp_path / 'latest.json').read_text(encoding='utf-8'))
    assert latest['inits'] == {**DET, 'ECMWF ENS': INIT.isoformat(), 'GEFS': '2026-12-09T06:00:00+00:00'}
    assert latest['sources']['GEFS'] == 'noaa-aws' and latest['off_cycle'] == ['GEFS']
    assert latest['mixed_init'] is False
    assert (latest['run_started_utc'], latest['run_trigger']) == ('2026-12-10T20:10:42Z', 'repository_dispatch')
    meta = json.loads((run_dir / 'metadata.json').read_text(encoding='utf-8'))
    assert meta['ensemble_runs'] == {'ECMWF ENS': INIT.isoformat(), 'GEFS': '2026-12-09T06:00:00+00:00'}
    assert meta['off_cycle'] == ['GEFS'] and meta['runs'] == DET
    assert 'WARNING not on the 12 UTC run of 2026-12-09 (GEFS 2026-12-09T06Z)' in capsys.readouterr().out


def test_run_start_outside_github_is_the_process_start(monkeypatch):
    monkeypatch.delenv('FLOODWATCH_RUN_STARTED', raising=False)
    monkeypatch.delenv('GITHUB_EVENT_NAME', raising=False)
    info = forecast.run_info()
    assert info['run_trigger'] == 'local'
    assert info['run_started_utc'] == forecast.RUN_STARTED.strftime('%Y-%m-%dT%H:%M:%SZ')


# ---------------------------------------------------------------- cron backup (floodwatch.run_due)
def latest_json(issue='2026-12-09', **inits):
    cyc = f'{issue}T12:00:00+00:00'
    base = {m: cyc for m in run_due.SYSTEMS}
    return {'issue_date': issue, 'inits': {**base, **inits}}


def test_backup_skips_an_issuance_already_published_on_the_12utc_run():
    assert run_due.decide(latest_json(), '2026-12-09') == (
        False,
        '2026-12-09 already published with all four systems on its 12 UTC run',
    )


@pytest.mark.parametrize(
    'latest, why',
    [
        (latest_json('2026-12-08'), 'latest.json is the issuance of 2026-12-08, today is 2026-12-09'),
        (latest_json(GEFS='2026-12-10T00:00:00+00:00'), 'not on its 12 UTC run: GEFS'),
        (latest_json(GEFS='2026-12-09T06:00:00+00:00'), 'not on its 12 UTC run: GEFS'),
        ({'issue_date': '2026-12-09', 'inits': DET}, 'not on its 12 UTC run: ECMWF ENS, GEFS'),  # ensembles missing
        (None, 'no latest.json'),
    ],
)
def test_backup_runs_when_the_issuance_is_missing_or_off_cycle(latest, why):
    run, reason = run_due.decide(latest, '2026-12-09')
    assert run is True and why in reason


def test_force_always_runs():
    assert run_due.decide(latest_json(), '2026-12-09', force=True) == (True, 'forced')


def test_run_due_writes_the_outputs_and_runs_when_the_check_fails(monkeypatch, tmp_path, capsys):
    out = tmp_path / 'github_output'
    monkeypatch.setenv('GITHUB_OUTPUT', str(out))
    monkeypatch.delenv('FORCE', raising=False)
    monkeypatch.setattr(run_due, 'FORECAST', tmp_path)
    (tmp_path / 'latest.json').write_text(json.dumps(latest_json()), encoding='utf-8')
    monkeypatch.setattr(run_due, 'intended_issue', lambda: '2026-12-09')
    assert run_due.main() is False
    lines = out.read_text(encoding='utf-8').splitlines()
    assert lines[0] == 'run=false' and lines[1].startswith('started=20')

    def offline():
        raise OSError('Open-Meteo unreachable')

    monkeypatch.setattr(run_due, 'intended_issue', offline)
    assert run_due.main() is True  # a failed check never skips a run
    assert 'check failed (OSError: Open-Meteo unreachable)' in capsys.readouterr().out


def test_latest_12utc_from_open_meteo_metadata(monkeypatch):
    class Body:
        def __init__(self, t):
            self.t = t

        def __enter__(self):
            import io

            return io.BytesIO(json.dumps({'last_run_initialisation_time': self.t}).encode())

        def __exit__(self, *a):
            return False

    t = int(pd.Timestamp('2026-12-10T06:00', tz='UTC').timestamp())  # 06 UTC: newest 12 UTC run is the day before
    monkeypatch.setattr(run_due.urllib.request, 'urlopen', lambda url, timeout: Body(t))
    assert run_due.latest_12utc('ecmwf_ifs').isoformat() == '2026-12-09T12:00:00+00:00'
    assert run_due.intended_issue() == '2026-12-09'


def test_workflow_can_be_started_from_outside_with_the_cron_as_backup():
    wf = (pathlib.Path(__file__).parents[1] / '.github' / 'workflows' / 'daily-forecast.yml').read_text(
        encoding='utf-8'
    )
    assert '- cron: "10 20 * * *"' in wf  # backup kept
    assert 'workflow_dispatch:' in wf and 'repository_dispatch:\n    types: [daily-forecast]' in wf
    assert 'run: python3 -m floodwatch.run_due' in wf and "if: needs.due.outputs.run == 'true'" in wf
    assert 'FLOODWATCH_RUN_STARTED: ${{ needs.due.outputs.started }}' in wf


# ---------------------------------------------------------------- header chips (PT-BR and English)
CHIPS = {
    'same': {'runs': DET, 'latest_inits': {**DET, 'ECMWF ENS': INIT.isoformat(), 'GEFS': INIT.isoformat()}},
    'next_day': {
        'runs': DET,
        'latest_inits': {**DET, 'ECMWF ENS': INIT.isoformat(), 'GEFS': '2026-12-10T00:00:00+00:00'},
    },
    'fallback': {
        'runs': DET,
        'latest_inits': {**DET, 'ECMWF ENS': INIT.isoformat(), 'GEFS': '2026-12-09T06:00:00+00:00'},
    },
    'no_ens': {'runs': DET},
}


@pytest.fixture(scope='module', params=['pt', 'en'])
def header(request):
    from streamlit.testing.v1 import AppTest

    script = (
        'import streamlit as st\n'
        'from floodwatch import page_forecast as P\n'
        f'cases = {CHIPS!r}\n'
        'for name, meta in cases.items():\n'
        "    st.markdown(P.cycle_chips({**meta, 'latest_sources': {'GEFS': 'noaa-aws'}}), unsafe_allow_html=True)\n"
        "    st.markdown(P.mixed_notice(meta) or 'none', unsafe_allow_html=True)\n"
    )
    at = AppTest.from_string(script, default_timeout=120)
    at.session_state['lang'] = request.param
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    values = [m.value for m in at.markdown]
    return request.param, {name: (values[2 * i], values[2 * i + 1]) for i, name in enumerate(CHIPS)}


def chip(header_lang, system, when):
    fmt = {'pt': '%d/%m %H UTC', 'en': '%d %b %H UTC'}[header_lang]
    return f'{system} <b>{pd.Timestamp(when).strftime(fmt)}</b>'


def test_header_shows_one_chip_per_system_with_its_cycle(header):
    lang, h = header
    chips, warning = h['same']
    for system in ('ECMWF', 'GFS', 'ECMWF ENS', 'GEFS'):
        assert chip(lang, system, INIT) in chips
    assert ('ECMWF ENS <b>09/12 12 UTC</b>' if lang == 'pt' else 'ECMWF ENS <b>09 Dec 12 UTC</b>') in chips
    assert (
        chips.index('>ECMWF <b>') < chips.index('>GFS <b>') < chips.index('>ECMWF ENS <b>') < chips.index('>GEFS <b>')
    )
    assert 'border-color' not in chips and warning == 'none'  # all on the 12 UTC run: no warning
    assert ('NOAA (AWS)' in chips) and (
        ('Rodada 09/12/2026 12 UTC' if lang == 'pt' else 'Run 09 Dec 2026 12 UTC') in chips
    )


def test_header_warns_about_different_days_and_names_the_system(header):
    lang, h = header
    chips, warning = h['next_day']
    assert chip(lang, 'GEFS', '2026-12-10T00:00') in chips and chips.count('border-color') == 1
    assert ('rodadas de dias diferentes' if lang == 'pt' else 'runs from different days') in warning
    assert ('GEFS 10/12' if lang == 'pt' else 'GEFS 10 Dec') in warning
    assert 'ECMWF ENS' not in warning.split('</b>', 1)[1].split('title=')[0]  # only the system that differs


def test_header_flags_a_same_day_fallback_without_the_days_warning(header):
    lang, h = header
    chips, warning = h['fallback']
    assert chip(lang, 'GEFS', '2026-12-09T06:00') in chips and chips.count('border-color') == 1
    assert ('Não é a rodada 12 UTC de 09/12' if lang == 'pt' else 'Not the 12 UTC run of 09 Dec') in chips
    assert warning == 'none'  # same day: no "runs from different days"


def test_header_shows_a_dash_for_an_ensemble_missing_from_the_run(header):
    lang, h = header
    chips, warning = h['no_ens']
    assert 'ECMWF ENS <b>—</b>' in chips and 'GEFS <b>—</b>' in chips and warning == 'none'
    assert ('não arquivado' if lang == 'pt' else 'not archived') in chips
