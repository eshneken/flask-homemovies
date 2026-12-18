#!/usr/bin/python3
"""Enforce the approved reboot window on the VM, after asynchronous OCI delivery."""
import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
from zoneinfo import ZoneInfo

LOCK = Path('/run/home-movies-deploy.lock')
STATE = Path('/var/lib/home-movies-security/reboot.json')


def allowed(now=None):
    local = (now or dt.datetime.now(dt.timezone.utc)).astimezone(ZoneInfo('America/New_York'))
    return 2 <= local.hour < 5


def record(decision):
    data = {'decision': decision, 'checked_at': dt.datetime.now(dt.timezone.utc).isoformat()}
    STATE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = STATE.with_suffix('.tmp')
    temporary.write_text(json.dumps(data) + '\n')
    temporary.chmod(0o600)
    temporary.replace(STATE)
    print(json.dumps(data), flush=True)


def execute():
    with LOCK.open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            record('deferred: deployment or package maintenance active')
            return
        if not allowed():
            record('deferred: outside 02:00-05:00 Eastern')
            return
        pending = subprocess.run(['/usr/bin/dnf', 'needs-restarting', '-r'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode
        if pending == 0:
            record('no reboot required by the host')
            return
        if pending != 1:
            raise RuntimeError('Host reboot detection failed')
        for service in ('home-movies', 'caddy'):
            subprocess.run(['/usr/bin/systemctl', 'is-active', '--quiet', service], check=True)
        record('reboot required; checking final Eastern window')
        # This check occurs on the target VM immediately before the reboot,
        # regardless of delayed GitHub/OCI delivery or manual unit execution.
        if not allowed():
            record('deferred: window ended during preflight')
            return
        subprocess.run(['/usr/bin/systemctl', '--no-block', 'reboot'], check=True)


def main():
    os.umask(0o077)
    if os.geteuid() != 0 or len(sys.argv) != 2 or sys.argv[1] not in ('queue', 'execute'):
        raise RuntimeError('Root only; select queue or execute')
    if sys.argv[1] == 'execute':
        execute()
    elif not allowed():
        record('deferred: request arrived outside Eastern window')
    else:
        # A transient unit lets the Run Command return before shutdown. No
        # persistent timer is created; the worker independently checks the clock.
        subprocess.run(['/usr/bin/systemd-run', '--collect', '--unit=home-movies-approved-reboot',
            '--on-active=10s', '/usr/local/sbin/home-movies-reboot', 'execute'], check=True)
        record('guarded reboot check queued')


if __name__ == '__main__':
    main()
