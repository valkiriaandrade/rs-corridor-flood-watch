"""GEFS run of the issue day, pinned by cycle, from NOAA's GEFS files on AWS (decision log 2026-12-10).

Open-Meteo's ensemble API serves only its latest GEFS run: a request for a given run (`run=`) is refused ("The requested
model run is not available"; checked on 2026-12-10 for every cycle from 8 to 10 Dec). A daily run that starts late
therefore took the next day's 00 or 06 UTC run instead of the issue day's 12 UTC run. NOAA publishes every cycle in the
public bucket `noaa-gefs-pds` (NOAA Open Data Dissemination; no key) and keeps past cycles, so the cycle can be pinned:

    gefs.YYYYMMDD/HH/atmos/pgrb2sp25/{gec00,gep01..gep30}.tHHz.pgrb2s.0p25.fFFF  (+ `.idx`, one text line per field)

Control (gec00) plus 30 perturbed members = 31 members, on the 0.25-degree grid: the same as Open-Meteo's GEFS
(`gfs025`), so the archive continues the same product; the 0.5-degree forecast points are nodes of that grid. Total precipitation (APCP, kg m-2 = mm) is a 6-hour bucket at
every step that is a multiple of 6 h ("k-6 to k hour acc"), so the 12-12 UTC window ending on day D+k is the sum of the
four buckets ending at 18, 00, 06 and 12 UTC of that window. Only the APCP records are fetched, one HTTP byte range per
field, after reading the step file's `.idx` (fetched again on every run). Each field is decoded with eccodes and
cropped to the Rio Grande do Sul box at once (floodwatch.ens_opendata), and the result has the structure of
ensemble.member_rain, so the basin means, the frozen rules and the `ensemble` table are unchanged.

The issue day's 12 UTC run is complete on AWS at about 17:00 UTC (last member's f168, 7-9 Dec 2026). If it is not, the
06 UTC and then the 00 UTC run of the same day are used (as for the deterministic runs, never a later run); the run
actually used is returned and flagged by the caller.
    python -m floodwatch.gefs_aws 20261209      # fetch the 12 UTC run of that day and print size and time
"""

import sys
import time
from concurrent.futures import ThreadPoolExecutor

import pandas as pd
import requests

from . import ens_opendata as OD

SOURCE = 'noaa-aws'
BASE = 'https://noaa-gefs-pds.s3.amazonaws.com'
MEMBERS = ('gec00',) + tuple(f'gep{m:02d}' for m in range(1, 31))  # member 0 = control, as Open-Meteo numbers them
HORIZON_DAYS = OD.HORIZON_DAYS  # windows D+1 .. D+7 of the issue day D
BUCKET_HOURS = 6
FALLBACK_HOURS = (6, 12)  # 12 UTC run missing -> 06 UTC, then 00 UTC of the same day (never a later run)
WORKERS = 8  # parallel byte-range requests (S3 serves them independently)


def file_url(init, member, step, base=BASE):
    """URL of one member's 0.25-degree step file of the run `init`."""
    return f'{base}/gefs.{init:%Y%m%d}/{init:%H}/atmos/pgrb2sp25/{member}.t{init:%H}z.pgrb2s.0p25.f{step:03d}'


def windows(init, issue_day=None, days=HORIZON_DAYS):
    """{day: steps of the four 6-h buckets of its 12-12 UTC window} for the windows ending D+1 .. D+days of the issue
    day D (default: the run's own day). Windows that start before the run are left out (no bucket covers them)."""
    init = pd.Timestamp(init)
    day0 = (pd.Timestamp(issue_day) if issue_day is not None else init.tz_convert(None)).normalize()
    out = {}
    for k in range(1, days + 1):
        end = (day0 + pd.Timedelta(days=k, hours=12)).tz_localize('UTC')
        last = int((end - init).total_seconds() // 3600)
        steps = tuple(last - h for h in (18, 12, 6, 0))
        if steps[0] >= BUCKET_HOURS and all(s % BUCKET_HOURS == 0 for s in steps):
            out[day0 + pd.Timedelta(days=k)] = steps
    return out


def apcp_record(index_text, step, size=None):
    """(offset, length) of the APCP bucket ending at `step` (from `step - 6`) in a `.idx` text. The length runs to the
    next record, or to the end of the file (size) when APCP is the last one."""
    lines = [ln for ln in index_text.splitlines() if ln.strip()]
    want = f':APCP:surface:{step - BUCKET_HOURS}-{step} hour acc fcst:'
    hits = [i for i, ln in enumerate(lines) if want in ln]
    if len(hits) != 1:
        raise ValueError(f'GEFS index: {len(hits)} APCP records for {step - BUCKET_HOURS}-{step} h, expected 1')
    i = hits[0]
    offset = int(lines[i].split(':')[1])
    if i + 1 < len(lines):
        end = int(lines[i + 1].split(':')[1])
    elif size is not None:
        end = size
    else:
        raise ValueError('GEFS index: APCP is the last record and the file size is unknown')
    return offset, end - offset


def available(init, base=BASE, session=None, last_step=None):
    """Whether the run's last member has published the last step needed (its `.idx` answers 200)."""
    s = session or requests.Session()
    step = last_step or max(max(v) for v in windows(init).values())
    try:
        r = s.head(file_url(init, MEMBERS[-1], step, base) + '.idx', headers=OD.UA, timeout=30)
    except (requests.ConnectionError, requests.Timeout):
        return False
    return r.status_code == 200


def candidates(issue_init):
    """The issue day's 12 UTC run, then its 06 and 00 UTC runs (FALLBACK_HOURS)."""
    t = pd.Timestamp(issue_init)
    return [t] + [t - pd.Timedelta(hours=h) for h in FALLBACK_HOURS]


def member_rain(points, init, issue_day=None, base=BASE, session=None, stats=None, workers=WORKERS):
    """Daily 12-12 UTC rainfall per member of the run `init`, as ensemble.member_rain: ({member: DataFrame(date x
    point)}, init). Windows D+1 .. D+7 of the issue day (default: the run's day). stats (dict) receives fields, bytes,
    index bytes, seconds."""
    init = pd.Timestamp(init)
    init = init.tz_localize('UTC') if init.tzinfo is None else init.tz_convert('UTC')
    win = windows(init, issue_day)
    if len(win) != HORIZON_DAYS:
        raise ValueError(f'GEFS run {init:%Y-%m-%dT%HZ} does not cover the {HORIZON_DAYS} windows of the issue day')
    steps = sorted({s for v in win.values() for s in v})
    s = session or requests.Session()
    s.headers.update(OD.UA)
    t0 = time.time()

    def fetch(job):  # downloads only: eccodes is not thread-safe, so decoding stays in this thread
        member, step = job
        url = file_url(init, member, step, base)
        index = OD._get(s, url + '.idx')
        offset, length = apcp_record(index.text, step)
        return OD.fetch_range(s, url, offset, length), len(index.content)

    jobs = [(m, st) for m in MEMBERS for st in steps]
    buckets, done = {}, []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for (member, step), (msg, nindex) in zip(jobs, pool.map(fetch, jobs)):
            lat, lon, mm = OD.decode_crop(msg, step, scale=1.0, start_step=step - BUCKET_HOURS, label='GEFS')
            buckets[(member, step)] = OD.sample(lat, lon, mm, points)
            done.append((nindex, len(msg)))
            del msg  # the global field is not kept
    out = {}
    for n, member in enumerate(MEMBERS):
        rows = {day: sum(buckets[(member, st)] for st in st4) for day, st4 in win.items()}
        out[n] = pd.DataFrame(rows).T.clip(lower=0)
    if stats is not None:
        stats.update(
            fields=len(done),
            grib_bytes=sum(d[1] for d in done),
            index_bytes=sum(d[0] for d in done),
            seconds=round(time.time() - t0, 1),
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
