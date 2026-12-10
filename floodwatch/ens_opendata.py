"""ECMWF ENS 12 UTC run from ECMWF Open Data (protocol §9.7 note; decision log 2026-12-01).

Open-Meteo publishes the ECMWF ENS 12 UTC run only around 23:00 UTC; ECMWF Open Data has it at about 19:40 UTC. Open
Data carries the 50 perturbed members only (type `pf`; the control forecast is not published), so this path gives 50
members where Open-Meteo gives 51.

Only what the frozen rule needs is downloaded. Total precipitation `tp` is accumulated from the initialisation, so the
12-12 UTC window ending on day D+k is tp(24k) - tp(24k - 24) of the 12 UTC run of day D (tp(0) = 0): the steps 24, 48,
..., 168 h. For each step file the `.index` (one JSON record per field, with `_offset` and `_length`) is read again on
every run, and only the 50 `tp` records are fetched, one HTTP byte range per request (no multipart ranges). Each field
is decoded with eccodes and cropped to the Rio Grande do Sul box at once; the global field is dropped. Values are taken
at the 0.5-degree forecast points, which are nodes of the 0.25-degree grid, and returned in the structure of
ensemble.member_rain, so the basin means, the frozen rules and the `ensemble` table are the same as for Open-Meteo.
    python -m floodwatch.ens_opendata 20261201      # fetch the 12 UTC run of that day and print size and time
"""

import json
import sys
import time

import eccodes
import numpy as np
import pandas as pd
import requests

SOURCE = 'ecmwf-opendata'
PORTAL = 'https://data.ecmwf.int/forecasts'  # keeps about four days
MIRROR = 'https://ecmwf-forecasts.s3.eu-central-1.amazonaws.com'  # ECMWF's public AWS copy of the same files, longer
HORIZON_DAYS = 7  # as ensemble.FORECAST_DAYS: windows D+1 .. D+7
STEPS = tuple(range(24, 24 * HORIZON_DAYS + 1, 24))
MEMBERS = 50
BOX = (-35.0, -25.5, -58.0, -48.5)  # lat min, lat max, lon min, lon max: the 0.5-degree points plus half a cell
UA = {'User-Agent': 'rs-corridor-flood-watch (research; https://github.com/valkiriaandrade/rs-corridor-flood-watch)'}


def file_url(init, step, base=PORTAL):
    """URL (without extension) of the ENS step file of the run `init` (12 UTC)."""
    return f'{base}/{init:%Y%m%d}/{init:%H}z/ifs/0p25/enfo/{init:%Y%m%d%H}0000-{step}h-enfo-ef'


def tp_records(index_text, step):
    """(member, offset, length) of the `tp` fields of one step file, from its `.index`; one per member 1..50."""
    out = {}
    for line in index_text.splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        if r.get('param') != 'tp' or r.get('type') not in ('cf', 'pf') or str(r.get('step')) != str(step):
            continue
        member = 0 if r['type'] == 'cf' else int(r['number'])
        if member in out:
            raise ValueError(f'ECMWF Open Data index: tp member {member} listed twice at step {step}')
        out[member] = (member, int(r['_offset']), int(r['_length']))
    if sorted(m for m in out if m) != list(range(1, MEMBERS + 1)):
        raise ValueError(f'ECMWF Open Data index: {len(out)} tp members at step {step}, expected {MEMBERS} perturbed')
    return [out[m] for m in sorted(out)]


def _get(session, url, headers=None, tries=6, ok=(200,)):
    """GET with polite retries (429/5xx/dropped connections; exponential back-off, as S3 asks for its 503 SlowDown);
    any other answer raises. The body is read only when the status is accepted (a server ignoring a Range header would
    otherwise send the whole file)."""
    for attempt in range(tries):
        try:
            r = session.get(url, headers=headers, timeout=120, stream=True)
        except (requests.ConnectionError, requests.Timeout):
            if attempt == tries - 1:
                raise
            time.sleep(5 * 2**attempt)
            continue
        if r.status_code in ok:
            r.content  # noqa: B018 - read the accepted body
            return r
        r.close()
        if r.status_code in (429, 500, 502, 503, 504) and attempt < tries - 1:
            time.sleep(float(r.headers.get('Retry-After', 5 * 2**attempt)))
            continue
        raise requests.HTTPError(f'{r.status_code} for {url}', response=r)
    raise RuntimeError('unreachable')


def fetch_range(session, url, offset, length):
    """Exactly the bytes offset .. offset + length - 1 of `url` (one range per request); checked."""
    r = _get(session, url, headers={'Range': f'bytes={offset}-{offset + length - 1}'}, ok=(206,))
    if len(r.content) != length:
        raise ValueError(f'ECMWF Open Data: {len(r.content)} bytes received, {length} expected ({url})')
    return r.content


def decode_crop(message, step, box=BOX, scale=1000.0, start_step=None, label='ECMWF Open Data'):
    """One GRIB2 `tp` field -> (lat, lon, mm) cropped to `box` (regular lat-lon grid; checked). Values times `scale`
    (metres -> mm for ECMWF; 1 for NOAA's kg m-2). start_step: also check the start of the accumulation (6-h buckets)."""
    h = eccodes.codes_new_from_message(message)
    try:
        checks = {
            'shortName': eccodes.codes_get(h, 'shortName') == 'tp',
            'gridType': eccodes.codes_get(h, 'gridType') == 'regular_ll',
            'endStep': int(eccodes.codes_get(h, 'endStep')) == step,
            'iScansNegatively': eccodes.codes_get(h, 'iScansNegatively') == 0,
        }
        if start_step is not None:
            checks['startStep'] = int(eccodes.codes_get(h, 'startStep')) == start_step
        if not all(checks.values()):
            raise ValueError(f'{label} field rejected: ' + ', '.join(k for k, v in checks.items() if not v))
        ni, nj = eccodes.codes_get(h, 'Ni'), eccodes.codes_get(h, 'Nj')
        lat0 = eccodes.codes_get(h, 'latitudeOfFirstGridPointInDegrees')
        lon0 = eccodes.codes_get(h, 'longitudeOfFirstGridPointInDegrees')
        di = eccodes.codes_get(h, 'iDirectionIncrementInDegrees')
        dj = eccodes.codes_get(h, 'jDirectionIncrementInDegrees')
        sign = 1 if eccodes.codes_get(h, 'jScansPositively') else -1
        values = eccodes.codes_get_values(h).reshape(nj, ni)
    finally:
        eccodes.codes_release(h)
    lat = np.round(lat0 + sign * np.arange(nj) * dj, 6)
    lon = np.round((lon0 + np.arange(ni) * di + 180) % 360 - 180, 6)
    jj = (lat >= box[0]) & (lat <= box[1])
    ii = (lon >= box[2]) & (lon <= box[3])
    if not jj.any() or not ii.any():
        raise ValueError(f'{label} field does not cover the Rio Grande do Sul box')
    return lat[jj], lon[ii], values[np.ix_(jj, ii)] * scale


def sample(lat, lon, values, points):
    """Values at the forecast points (exact grid nodes): Series indexed by point id."""
    jl = {round(float(v), 4): j for j, v in enumerate(lat)}
    il = {round(float(v), 4): i for i, v in enumerate(lon)}
    try:
        idx = [(jl[round(float(a), 4)], il[round(float(b), 4)]) for a, b in zip(points.lat, points.lon)]
    except KeyError as missing:
        raise ValueError(f'forecast point {missing} is not a node of the ECMWF Open Data grid') from None
    j, i = (np.array(x) for x in zip(*idx))
    return pd.Series(values[j, i], index=points.point.to_numpy())


def available(init, base=PORTAL, session=None):
    """Whether the last step file of the run is published (its `.index` answers 200)."""
    s = session or requests.Session()
    try:
        r = s.head(file_url(init, STEPS[-1], base) + '.index', headers=UA, timeout=30)
    except (requests.ConnectionError, requests.Timeout):
        return False
    return r.status_code == 200


def member_rain(points, init, base=PORTAL, session=None, stats=None):
    """Daily 12-12 UTC rainfall per member from ECMWF Open Data, as ensemble.member_rain: ({member: DataFrame(date x
    point)}, init). `init` must be a 12 UTC run. stats (dict) receives fields, bytes, index bytes, seconds, negatives."""
    init = pd.Timestamp(init)
    init = init.tz_localize('UTC') if init.tzinfo is None else init.tz_convert('UTC')
    if init.hour != 12:
        raise ValueError('ECMWF Open Data path: 12 UTC runs only')
    s = session or requests.Session()
    s.headers.update(UA)
    t0, nbytes, nindex, nfields = time.time(), 0, 0, 0
    acc = {}  # (member, step) -> Series of accumulated mm at the points
    for step in STEPS:
        url = file_url(init, step, base)
        index = _get(s, url + '.index')
        nindex += len(index.content)
        for member, offset, length in tp_records(index.text, step):
            msg = fetch_range(s, url + '.grib2', offset, length)
            nbytes += length
            nfields += 1
            lat, lon, mm = decode_crop(msg, step)
            del msg  # the global field is not kept
            acc[(member, step)] = sample(lat, lon, mm, points)
    days = [(init + pd.Timedelta(hours=step)).tz_convert(None).normalize() for step in STEPS]
    out, negative = {}, 0
    for member in sorted({m for m, _ in acc}):
        cum = pd.DataFrame([acc[(member, step)] for step in STEPS], index=days)
        daily = cum.diff()
        daily.iloc[0] = cum.iloc[0]  # tp(0) = 0
        negative += int((daily < 0).sum().sum())
        out[member] = daily.clip(lower=0)
    if negative:
        print(f'ECMWF Open Data: {negative} negative daily values set to 0')
    if stats is not None:
        stats.update(
            fields=nfields,
            grib_bytes=nbytes,
            index_bytes=nindex,
            seconds=round(time.time() - t0, 1),
            negative=negative,
            base=base,
        )
    return out, init


if __name__ == '__main__':
    from . import upstream

    pts, _ = upstream.forecast_grid(step=0.5)
    info = {}
    fc, run = member_rain(pts, pd.Timestamp(sys.argv[1]) + pd.Timedelta(hours=12), stats=info)
    print(
        f'{run:%Y-%m-%dT%HZ}: {len(fc)} members, {info["fields"]} fields, {info["grib_bytes"] / 1e6:.1f} MB GRIB + '
        f'{info["index_bytes"] / 1e6:.1f} MB index, {info["seconds"]:.0f} s'
    )
