#!/usr/bin/python3
"""Reproduce the reviewed Caddy binary in a disposable builder, preserving RPM service/TLS data."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import re
import urllib.request

SOURCE = Path('/usr/local/lib/home-movies-security/caddy-source.json')
RECORD = Path('/var/lib/home-movies-security/caddy-build.json')


def command(args):
    subprocess.run(args, check=True)


def main():
    if os.geteuid() != 0:
        raise RuntimeError('Root required')
    if Path('/proc/sys/crypto/fips_enabled').read_text().strip() != '0':
        raise RuntimeError('This upstream Caddy build must not replace a FIPS-enforced deployment')
    if shutil.disk_usage('/var/lib/containers').free < 6 * 1024**3:
        raise RuntimeError('Caddy security build requires at least 6 GiB of free container storage')
    files = json.loads(SOURCE.read_text())
    if set(files) != {'Dockerfile', 'go.mod', 'main.go', 'go.sum.sha256', 'go.sum.url'} or not all(isinstance(v, str) for v in files.values()):
        raise RuntimeError('Unexpected Caddy source bundle')
    source_hash = hashlib.sha256(json.dumps({key: value for key, value in files.items() if key != 'go.sum.url'}, sort_keys=True).encode()).hexdigest()
    binary = Path('/usr/bin/caddy')
    original = binary.stat()
    capabilities = subprocess.check_output(['/usr/sbin/getcap', str(binary)], text=True).strip().split(maxsplit=1)
    if RECORD.exists():
        previous = json.loads(RECORD.read_text())
        if previous.get('source_sha256') == source_hash and previous.get('binary_sha256') == hashlib.sha256(binary.read_bytes()).hexdigest():
            print('Reviewed Caddy binary already installed')
            return
    with open('/run/home-movies-deploy.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with tempfile.TemporaryDirectory(prefix='home-movies-caddy-') as temporary:
            root = Path(temporary)
            for name, content in files.items():
                if name in ('Dockerfile', 'go.mod', 'main.go'):
                    (root / name).write_text(content)
            if not re.fullmatch(r'https://raw\.githubusercontent\.com/[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+/[a-f0-9]{40}/tools/caddy/go\.sum', files['go.sum.url']):
                raise RuntimeError('Caddy checksums must come from an immutable repository commit')
            with urllib.request.urlopen(files['go.sum.url'], timeout=60) as response:
                sums = response.read(1024**2)
            if hashlib.sha256(sums).hexdigest() != files['go.sum.sha256']:
                raise RuntimeError('Caddy dependency checksum file mismatch')
            (root / 'go.sum').write_bytes(sums)
            command(['/usr/bin/podman', 'build', '--pull=always', '--no-cache', '--layers=false', '--force-rm', '-t', 'localhost/home-movies-caddy-security:reviewed', temporary])
            container = subprocess.check_output(['/usr/bin/podman', 'create', 'localhost/home-movies-caddy-security:reviewed'], text=True).strip()
            try:
                command(['/usr/bin/podman', 'cp', container + ':/caddy', str(root / 'caddy')])
            finally:
                command(['/usr/bin/podman', 'rm', container])
            (root / 'caddy').chmod(0o755)
            command([str(root / 'caddy'), 'validate', '--config', '/etc/caddy/Caddyfile'])
            backup = Path('/var/lib/home-movies-security/caddy.previous')
            shutil.copy2(binary, backup)
            backup.chmod(0o700)
            active = subprocess.run(['/usr/bin/systemctl', 'is-active', '--quiet', 'caddy']).returncode == 0
            staged = binary.with_name('.caddy.security-new')
            shutil.copyfile(root / 'caddy', staged)
            staged.chmod(0o755)
            os.chown(staged, original.st_uid, original.st_gid)
            staged.chmod(stat.S_IMODE(original.st_mode))
            if len(capabilities) == 2:
                command(['/usr/sbin/setcap', capabilities[1], str(staged)])
            os.replace(staged, binary)
            command(['/usr/sbin/restorecon', str(binary)])
            try:
                if active:
                    command(['/usr/bin/systemctl', 'restart', 'caddy'])
                    command(['/usr/bin/systemctl', 'is-active', '--quiet', 'caddy'])
            except Exception:
                shutil.copyfile(backup, binary)
                binary.chmod(0o755)
                os.chown(binary, original.st_uid, original.st_gid)
                binary.chmod(stat.S_IMODE(original.st_mode))
                if len(capabilities) == 2:
                    command(['/usr/sbin/setcap', capabilities[1], str(binary)])
                command(['/usr/sbin/restorecon', str(binary)])
                command(['/usr/bin/systemctl', 'restart', 'caddy'])
                raise
            RECORD.write_text(json.dumps({'source_sha256': source_hash, 'binary_sha256': hashlib.sha256(binary.read_bytes()).hexdigest()}))
            RECORD.chmod(0o600)
    # No TLS files, Caddy user, systemd ownership, or application storage change.


if __name__ == '__main__':
    main()
