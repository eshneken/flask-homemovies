#!/usr/bin/env python3
"""Prepare the exact reviewed host installer for an approved Bastion rollout."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def render(repository, revision, output):
    if not re.fullmatch(r'[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+', repository) or not re.fullmatch(r'[a-f0-9]{40}', revision):
        raise ValueError('Supply a GitHub repository and immutable commit')
    output.mkdir(parents=True, exist_ok=True)
    output.chmod(0o700)
    files = {name: (ROOT / 'tools/caddy' / name).read_text() for name in ('Dockerfile', 'go.mod', 'main.go')}
    files['go.sum.sha256'] = hashlib.sha256((ROOT / 'tools/caddy/go.sum').read_bytes()).hexdigest()
    files['go.sum.url'] = f'https://raw.githubusercontent.com/{repository}/{revision}/tools/caddy/go.sum'
    bundle = output / 'caddy-source.json'
    bundle.write_text(json.dumps(files, sort_keys=True))
    bundle.chmod(0o600)
    for name in ('build_host_caddy.py', 'host_security_status.py', 'install_security_tools.sh', 'home_movies_security.py', 'host_reboot_guard.py'):
        shutil.copyfile(ROOT / 'scripts' / name, output / name)
        (output / name).chmod(0o700)
    sums = '\n'.join(hashlib.sha256(path.read_bytes()).hexdigest() + '  ' + path.name
                     for path in sorted(output.iterdir()) if path.is_file() and path.name != 'SHA256SUMS')
    (output / 'SHA256SUMS').write_text(sums + '\n')
    print('Reviewed host bundle prepared; copy through verified Bastion SSH and verify SHA256SUMS before approved installation.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repository', required=True)
    parser.add_argument('--output', type=Path, default=ROOT / '.local/security-install')
    args = parser.parse_args()
    if subprocess.check_output(['git', 'status', '--porcelain'], cwd=ROOT):
        raise SystemExit('Use a clean checkout of the reviewed commit')
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    render(args.repository, revision, args.output)
