"""ECMWF ENS from ECMWF Open Data (floodwatch.ens_opendata) and the source check (floodwatch.ens_source_check): index
selection, one byte range per field, GRIB decoding and cropping, daily rain from the accumulated tp, the criterion.
Small GRIB2 messages are written with eccodes and served by a fake HTTP session; nothing is downloaded."""

import json

import eccodes
import numpy as np
import pandas as pd
import pytest
import requests

from floodwatch import ens_opendata as OD, ens_source_check as C

INIT = pd.Timestamp('2026-11-30T12:00', tz='UTC')
LAT = -28.5 - 0.25 * np.arange(7)  # north to south, as the Open Data grid
LON = -52.0 + 0.25 * np.arange(17)  # the last two columns (-48.25, -48.0) fall outside the RS box


def grib_tp(values_m, step, short='tp'):
    """One GRIB2 field on the small grid (values in metres, shape len(LAT) x len(LON))."""
    g = eccodes.codes_grib_new_from_samples('GRIB2')
    eccodes.codes_set_key_vals(
        g,
        f'Ni={len(LON)},Nj={len(LAT)},latitudeOfFirstGridPointInDegrees={LAT[0]},'
        f'longitudeOfFirstGridPointInDegrees={LON[0]},latitudeOfLastGridPointInDegrees={LAT[-1]},'
        f'longitudeOfLastGridPointInDegrees={LON[-1]},iDirectionIncrementInDegrees=0.25,'
        'jDirectionIncrementInDegrees=0.25,jScansPositively=0',
    )
    eccodes.codes_set(g, 'shortName', short)
    eccodes.codes_set(g, 'step', step)
    eccodes.codes_set_values(g, np.asarray(values_m, float).ravel())
    msg = eccodes.codes_get_message(g)
    eccodes.codes_release(g)
    return msg


def field(member, step):
    """Accumulated tp (m) of a member: 2 mm/day everywhere plus member/10 mm/day, with a dip at step 48 for member 2
    at the first point (a small negative de-accumulation)."""
    mm = (2.0 + member / 10) * step / 24 * np.ones((len(LAT), len(LON)))
    if member == 2 and step == 48:
        mm[2, 4] = mm[2, 4] - 4.5  # day 2 at (-29.0, -51.0) becomes -0.3 mm
    return mm / 1000.0


@pytest.fixture
def small(monkeypatch):
    monkeypatch.setattr(OD, 'STEPS', (24, 48))
    monkeypatch.setattr(OD, 'MEMBERS', 3)


def build_files(steps=(24, 48), members=(1, 2, 3)):
    """{url: bytes} of the fake step files (.grib2 and .index), with other fields mixed in."""
    files = {}
    for step in steps:
        blob, index = b'', []
        for member in members:
            for param, data in (('2t', np.zeros((len(LAT), len(LON)))), ('tp', field(member, step))):
                msg = grib_tp(data, step, short='2t' if param == '2t' else 'tp')
                rec = {'type': 'pf', 'stream': 'enfo', 'step': str(step), 'number': str(member), 'param': param}
                index.append(json.dumps({**rec, '_offset': len(blob), '_length': len(msg)}))
                blob += msg
        url = OD.file_url(INIT, step)
        files[url + '.grib2'] = blob
        files[url + '.index'] = ('\n'.join(index) + '\n').encode()
    return files


class FakeResponse:
    def __init__(self, status, content=b'', headers=None):
        self.status_code, self._content, self.headers, self.read = status, content, headers or {}, False

    @property
    def content(self):
        self.read = True
        return self._content

    @property
    def text(self):
        return self._content.decode()

    def close(self):
        pass


class FakeSession:
    """Serves `files`; honours one 'bytes=a-b' range per request (or ignores ranges, to test the check)."""

    def __init__(self, files, ignore_range=False, short=0):
        self.files, self.ignore_range, self.short, self.headers, self.calls = files, ignore_range, short, {}, []

    def get(self, url, headers=None, timeout=None, stream=False):
        self.calls.append((url, (headers or {}).get('Range')))
        if url not in self.files:
            return FakeResponse(404)
        data = self.files[url]
        rng = (headers or {}).get('Range')
        if rng and not self.ignore_range:
            a, b = (int(x) for x in rng.removeprefix('bytes=').split('-'))
            return FakeResponse(206, data[a : b + 1 - self.short])
        return FakeResponse(200, data)

    def head(self, url, headers=None, timeout=None):
        return FakeResponse(200 if url in self.files else 404)


POINTS = pd.DataFrame({'point': ['p1', 'p2'], 'lat': [-29.0, -30.0], 'lon': [-51.0, -49.0]})


def test_index_selection_takes_only_the_tp_members_of_the_step(small):
    files = build_files()
    text = files[OD.file_url(INIT, 24) + '.index'].decode()
    recs = OD.tp_records(text, 24)
    assert [m for m, _, _ in recs] == [1, 2, 3]  # 2t records and other steps left out
    with pytest.raises(ValueError, match='expected 3 perturbed'):
        OD.tp_records('\n'.join(text.splitlines()[:-1]), 24)  # member 3's tp missing
    with pytest.raises(ValueError, match='listed twice'):
        OD.tp_records(text + text.splitlines()[-1] + '\n', 24)


def test_one_checked_byte_range_per_field():
    files = {'u.grib2': bytes(range(100))}
    s = FakeSession(files)
    assert OD.fetch_range(s, 'u.grib2', 10, 5) == bytes(range(10, 15))
    assert s.calls == [('u.grib2', 'bytes=10-14')]
    ignoring = FakeSession(files, ignore_range=True)
    with pytest.raises(requests.HTTPError, match='200'):
        OD.fetch_range(ignoring, 'u.grib2', 10, 5)  # a whole-file answer is refused before its body is read
    with pytest.raises(ValueError, match='4 bytes received, 5 expected'):
        OD.fetch_range(FakeSession(files, short=1), 'u.grib2', 10, 5)


def test_decode_crops_to_the_box_and_converts_to_mm():
    lat, lon, mm = OD.decode_crop(grib_tp(field(1, 24), 24), 24)
    assert list(lat) == list(LAT) and lon.max() == pytest.approx(-48.5)  # -48.25 and -48.0 dropped
    assert mm.shape == (len(LAT), len(LON) - 2) and mm[0, 0] == pytest.approx(2.1, abs=1e-3)
    with pytest.raises(ValueError, match='endStep'):
        OD.decode_crop(grib_tp(field(1, 24), 24), 48)
    with pytest.raises(ValueError, match='shortName'):
        OD.decode_crop(grib_tp(field(1, 24), 24, short='2t'), 24)


def test_points_must_be_grid_nodes():
    lat, lon, mm = OD.decode_crop(grib_tp(field(1, 24), 24), 24)
    assert OD.sample(lat, lon, mm, POINTS).round(3).to_dict() == {'p1': 2.1, 'p2': 2.1}
    off = POINTS.assign(lat=[-29.1, -30.0])
    with pytest.raises(ValueError, match='not a node'):
        OD.sample(lat, lon, mm, off)


def test_member_rain_daily_windows_from_accumulated_tp(small, capsys):
    stats = {}
    members, init = OD.member_rain(POINTS, INIT, session=FakeSession(build_files()), stats=stats)
    assert init == INIT and sorted(members) == [1, 2, 3]
    m1 = members[1]
    assert list(m1.index) == [pd.Timestamp('2026-12-01'), pd.Timestamp('2026-12-02')]  # windows ending 12 UTC
    assert list(m1.columns) == ['p1', 'p2']
    assert m1.round(3).to_numpy().tolist() == [[2.1, 2.1], [2.1, 2.1]]  # tp(24) and tp(48) - tp(24)
    assert members[2].loc['2026-12-02', 'p1'] == 0  # -0.3 mm set to 0
    assert members[2].loc['2026-12-02', 'p2'] == pytest.approx(2.2, abs=1e-3)
    assert 'negative daily values set to 0' in capsys.readouterr().out
    assert stats['fields'] == 6 and stats['negative'] == 1 and stats['grib_bytes'] > 0 and stats['index_bytes'] > 0


def test_member_rain_takes_12utc_runs_only_and_reports_a_missing_run(small):
    with pytest.raises(ValueError, match='12 UTC'):
        OD.member_rain(POINTS, INIT - pd.Timedelta(hours=6), session=FakeSession(build_files()))
    with pytest.raises(requests.HTTPError, match='404'):
        OD.member_rain(POINTS, INIT + pd.Timedelta(days=1), session=FakeSession(build_files()))
    assert OD.available(INIT, session=FakeSession(build_files())) is True
    assert OD.available(INIT + pd.Timedelta(days=1), session=FakeSession(build_files())) is False


def _rows(rain, p):
    return pd.DataFrame(
        {
            'date': ['2026-12-01', '2026-12-02'],
            'codarea': ['1', '1'],
            'lead_days': [1, 2],
            'rain_mean': rain,
            **{c: p for c in C.PCOLS},
        }
    )


def test_source_check_statistics_and_criterion():
    om = _rows([10.0, 20.0], [0.50, 0.10])
    same = C.compare(_rows([10.2, 20.4], [0.54, 0.15]), om)  # +2 % rain; P within 0.05 (0.05 itself counts)
    assert same['rain']['relative_bias'] == pytest.approx(0.02) and same['p_watch']['share_within_tol'] == 1.0
    assert C.passes(same) == ({'rain_bias': True, **{c: True for c in C.PCOLS}}, True)
    off = C.compare(_rows([10.6, 21.2], [0.60, 0.10]), om)  # +6 % rain; one P off by 0.10
    cond, verdict = C.passes(off)
    assert verdict is False and cond['rain_bias'] is False and off['p_watch']['share_within_tol'] == 0.5
    assert off['p_watch']['display_level_agreement'] == 1.0  # both >= 0.5 on day 1, both < 0.5 on day 2


def test_cached_members_round_trip(tmp_path):
    members = {
        m: pd.DataFrame({'p1': [1.0, 2.0], 'p2': [3.0, m]}, index=pd.to_datetime(['2026-12-01', '2026-12-02']))
        for m in (1, 2)
    }
    C._save_members(tmp_path / 'x.npz', members)
    back = C._load_members(tmp_path / 'x.npz')
    assert sorted(back) == [1, 2] and back[2].equals(members[2])


def test_evaluate_takes_rain_from_every_run_and_p_from_the_live_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(C, 'RESULTS', tmp_path / 'comparisons')
    monkeypatch.setattr(C, 'CACHE', tmp_path)
    monkeypatch.setattr(C, 'STUDY', tmp_path)
    monkeypatch.setattr(C, 'LIVE_RUNS', ('2026120112', '2026120212'))
    C.RESULTS.mkdir()

    def run(key, kind, od, om):
        od.to_csv(C.RESULTS / f'{key}_opendata.csv', index=False)
        om.to_csv(C.RESULTS / f'{key}_openmeteo.csv', index=False)
        (C.RESULTS / f'{key}.json').write_text(json.dumps({'kind': kind, 'init': key}), encoding='utf-8')

    om = _rows([10.0, 20.0], [0.50, 0.10])
    run('2026112512', 'archived', _rows([10.0, 20.0], [0.90, 0.60]), om)  # P off: an observed-series revision
    run('2026120112', 'live', _rows([10.1, 20.2], [0.52, 0.12]), om)
    out = C.evaluate()
    assert out['live_runs_missing'] == ['2026120212'] and out['switch_source'] is False  # a planned live run missing
    assert all(out['conditions'].values())  # the archived P disagreement is descriptive only
    assert (
        out['pooled']['p_watch']['share_within_tol'] == 0.5 and out['pooled_live']['p_watch']['share_within_tol'] == 1
    )
    run('2026120212', 'live', _rows([10.1, 20.2], [0.52, 0.12]), om)
    assert C.evaluate()['switch_source'] is True
