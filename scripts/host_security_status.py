#!/usr/bin/python3
"""Narrow sudo read endpoint; emit sanitized security facts, never settings/secrets."""
import datetime as dt
import json
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import sqlite3
import urllib.request


def output(args):
    return subprocess.check_output(args, text=True, stderr=subprocess.DEVNULL).strip()


def ksplice_effective_kernel():
    show = ['/usr/bin/ksplice', 'kernel', 'show']
    try:
        result = subprocess.check_output(show, text=True, stderr=subprocess.STDOUT, timeout=30)
    except subprocess.CalledProcessError as error:
        if 'Unable to read the package list.' not in error.output:
            raise RuntimeError('Ksplice kernel inventory failed') from None
        try:
            # Oracle's list-only command initializes the package list for a new kernel.
            subprocess.run(['/usr/sbin/uptrack-upgrade', '-n'], check=True, timeout=120,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            result = subprocess.check_output(show, text=True, stderr=subprocess.STDOUT, timeout=30)
        except (OSError, subprocess.SubprocessError):
            raise RuntimeError('Ksplice kernel inventory failed after package list refresh') from None
    effective = re.search(r'^Effective kernel version is ([a-zA-Z0-9._-]+)$', result, re.M)
    if not effective:
        raise RuntimeError('Ksplice effective kernel version missing')
    return effective[1]


def verify_running_binary(binary, executable):
    digest = hashlib.sha256(binary.read_bytes()).hexdigest()
    if hashlib.sha256(executable.read_bytes()).hexdigest() != digest:
        raise RuntimeError('Running Caddy differs from the installed binary; restart/rollback incomplete')
    return digest


def main():
    if os.geteuid() != 0 or len(sys.argv) != 1:
        raise RuntimeError('Root only; arguments forbidden')
    state = {}
    image = Path('/etc/home-movies/image.env').read_text().strip().removeprefix('IMAGE=')
    if not re.fullmatch(r'ghcr.io/[a-z0-9_.-]+/[a-z0-9_.-]+@sha256:[a-f0-9]{64}', image):
        raise RuntimeError('Invalid deployed image record')
    observed = output(['/usr/bin/podman', 'inspect', '--format', '{{.ImageName}}', 'home-movies'])
    if observed != image:
        raise RuntimeError('Running container image differs from its deployment record')
    services = {s: subprocess.run(['/usr/bin/systemctl', 'is-active', '--quiet', s]).returncode == 0
                for s in ('home-movies', 'caddy', 'firewalld')}
    pid = output(['/usr/bin/systemctl', 'show', '--property=MainPID', '--value', 'caddy'])
    if not pid.isdecimal() or int(pid) <= 0:
        raise RuntimeError('Caddy has no running main process')
    state['caddy_binary_sha256'] = verify_running_binary(Path('/usr/bin/caddy'), Path('/proc') / pid / 'exe')
    state.update(image=image, kernel=os.uname().release, services=services,
                 installed_kernels=output(['/usr/bin/rpm', '-q', 'kernel-uek']).splitlines(),
                 caddy=output(['/usr/bin/caddy', 'version']).split()[0],
                 observed_at=dt.datetime.now(dt.timezone.utc).isoformat())
    pending = subprocess.run(['/usr/bin/dnf', 'needs-restarting', '-r'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode
    if pending not in (0, 1):
        raise RuntimeError('Reboot detection incomplete')
    state['reboot_pending'] = pending == 1
    state['ksplice_effective_kernel'] = ksplice_effective_kernel()
    advisory_text = output(['/usr/bin/dnf', '--cacheonly', 'updateinfo', 'list', '--security', '--available'])
    state['available_security_advisories'] = sorted(set(re.findall(r'ELSA-[0-9]+-[0-9]+', advisory_text)))
    state['packages'] = output(['/usr/bin/rpm', '-qa', '--queryformat', '%{NAME} %{EPOCHNUM}:%{VERSION}-%{RELEASE}.%{ARCH}\\n']).splitlines()
    state['vendor_runtimes'] = []
    for process in Path('/proc').iterdir():
        if not process.name.isdecimal():
            continue
        try:
            executable = (process / 'exe').resolve(strict=True)
            if executable.name != 'ruby':
                continue
            owner = output(['/usr/bin/rpm', '-qf', '--queryformat', '%{NAME}', str(executable)])
            if owner != 'unified-monitoring-agent':
                raise RuntimeError('Unexpected Ruby owner; runtime audit requires review')
            version = re.search(r'\bruby ([0-9]+\.[0-9]+\.[0-9]+)', output([str(executable), '--version']))[1]
            item = {'name': 'ruby', 'version': version, 'owner': owner}
            if item not in state['vendor_runtimes']:
                state['vendor_runtimes'].append(item)
        except (FileNotFoundError, ProcessLookupError):
            continue
    record = Path('/var/lib/home-movies-security/caddy-build.json')
    state['caddy_build'] = json.loads(record.read_text()) if record.exists() else None
    database = Path('/var/lib/home-movies/tokens/tokens.sqlite')
    with sqlite3.connect(database.as_uri() + '?mode=ro', uri=True, timeout=5) as connection:
        state['database_integrity_ok'] = connection.execute('PRAGMA quick_check').fetchone()[0] == 'ok'
    hostname = json.loads(Path('/etc/home-movies/deploy.json').read_text())['hostname']
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    state['http_health'] = {}
    for port in (5000, 8080):
        request = urllib.request.Request('http://127.0.0.1:' + str(port) + '/health', headers={'Host': hostname})
        with opener.open(request, timeout=5) as response:
            state['http_health'][str(port)] = response.status == 200
    reboot = Path('/var/lib/home-movies-security/reboot.json')
    state['last_reboot_decision'] = json.loads(reboot.read_text()) if reboot.exists() else None
    info = output(['/usr/bin/caddy', 'build-info'])
    state['caddy_modules'] = [{'name': fields[1], 'version': fields[2]} for line in info.splitlines()
                              if len(fields := line.split()) >= 3 and fields[0] == 'dep']
    match = re.search(r'\bgo(1\.[0-9]+\.[0-9]+)', info)
    if not match:
        raise RuntimeError('Caddy toolchain inventory incomplete')
    state['caddy_modules'].append({'name': 'stdlib', 'version': 'v' + match[1]})
    import shutil
    state['free_bytes'] = {path: shutil.disk_usage(path).free for path in ('/', '/var', '/boot')}
    print(json.dumps(state, sort_keys=True))


if __name__ == '__main__':
    main()
