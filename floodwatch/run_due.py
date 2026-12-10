"""Whether the daily forecast still has to run: the first job of .github/workflows/daily-forecast.yml.

The run can be started from outside at 20:10 UTC (`workflow_dispatch` or `repository_dispatch`, docs/runbook.md) and the
GitHub cron at the same time is kept as a backup. GitHub often starts the cron run hours late, so the backup must not
redo an issuance that an external trigger already published: it runs only when latest.json (as on `main` now) is not
yet today's issuance with every system on the issue day's 12 UTC run. Today's issue day is the newest 12 UTC run
published at Open-Meteo by ECMWF or GFS (floodwatch.forecast.intended_issue). Any doubt (no latest.json, Open-Meteo
unreachable) means the run goes ahead; `force` always runs.

Standard library only, so the job needs no installation.
    python -m floodwatch.run_due      # prints the decision; on GitHub Actions writes run=true|false, started=<UTC>
"""

import json
import os
import urllib.request
from datetime import UTC, datetime, timedelta

from .paths import FORECAST

META = {'ECMWF': 'ecmwf_ifs', 'GFS': 'ncep_gfs013'}  # Open-Meteo metadata ids, as forecast.MODELS
SYSTEMS = ('ECMWF', 'GFS', 'ECMWF ENS', 'GEFS')


def latest_12utc(meta_id, timeout=20):
    """Newest 12 UTC initialisation Open-Meteo has published for the model (UTC datetime)."""
    url = f'https://api.open-meteo.com/data/{meta_id}/static/meta.json'
    with urllib.request.urlopen(url, timeout=timeout) as r:
        last = datetime.fromtimestamp(json.load(r)['last_run_initialisation_time'], UTC)
    run = last.replace(hour=12, minute=0, second=0, microsecond=0)
    return run if run <= last else run - timedelta(days=1)


def intended_issue():
    """Today's issue day (ISO date): the newest 12 UTC run published by either deterministic model."""
    return max(latest_12utc(m) for m in META.values()).date().isoformat()


def _utc(value):
    t = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    return t.astimezone(UTC) if t.tzinfo else t.replace(tzinfo=UTC)


def decide(latest, issue, force=False):
    """(run?, reason) from latest.json (dict or None) and today's issue day (ISO date)."""
    if force:
        return True, 'forced'
    if not latest:
        return True, 'no latest.json'
    if latest.get('issue_date') != issue:
        return True, f'latest.json is the issuance of {latest.get("issue_date")}, today is {issue}'
    cycle = _utc(f'{issue}T12:00:00+00:00')
    inits = latest.get('inits') or {}
    off = [m for m in SYSTEMS if not inits.get(m) or _utc(inits[m]) != cycle]
    if off:
        return True, f'{issue} published, but not on its 12 UTC run: {", ".join(off)}'
    return False, f'{issue} already published with all four systems on its 12 UTC run'


def main():
    started = datetime.now(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')
    force = os.environ.get('FORCE', '').strip().lower() == 'true'
    try:
        path = FORECAST / 'latest.json'
        latest = json.loads(path.read_text(encoding='utf-8')) if path.exists() else None
        run, reason = decide(latest, None if force else intended_issue(), force)
    except Exception as error:  # never skip a run because the check itself failed
        run, reason = True, f'check failed ({type(error).__name__}: {error})'
    print(f'run: {str(run).lower()} ({reason})')
    if out := os.environ.get('GITHUB_OUTPUT'):
        with open(out, 'a', encoding='utf-8') as f:
            f.write(f'run={str(run).lower()}\nstarted={started}\n')
    return run


if __name__ == '__main__':
    main()
