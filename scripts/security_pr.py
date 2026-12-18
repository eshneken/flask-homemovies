#!/usr/bin/env python3
"""Publish only a verified, allowlisted patch; no approval, merge or deploy capability in code."""
import argparse
import base64
import json
import os
from pathlib import Path
import subprocess
from security_maintenance import ALLOWED

BRANCH = 'codex/automated-security'


def gh(*args):
    return subprocess.check_output(['gh', *args], text=True).strip()


def overlaps():
    pulls = json.loads(gh('pr', 'list', '--state', 'open', '--search', 'author:app/dependabot', '--json', 'files'))
    return any(file['path'] in ALLOWED for pr in pulls for file in pr['files'])


def publish(patch, body):
    if os.environ.get('GITHUB_REF') != 'refs/heads/main' or os.environ.get('GITHUB_EVENT_NAME') not in ('schedule', 'workflow_dispatch'):
        raise RuntimeError('Only trusted main maintenance may publish draft updates')
    if overlaps():
        raise RuntimeError('Dependabot owns an overlapping update; review it before supplemental remediation')
    subprocess.run(['git', 'fetch', 'origin', 'main', BRANCH], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    actual = subprocess.check_output(['git', 'rev-parse', 'origin/main'], text=True).strip()
    if actual != os.environ['GITHUB_SHA']:
        raise RuntimeError('Main advanced during remediation; rerun against its new commit')
    # Inspect paths before applying anything. No patch file may alter CI, source
    # scripts, symlinks or credentials in the privileged publishing job.
    entries = subprocess.check_output(['git', 'apply', '--numstat', '-z', str(patch)]).decode().split('\0')
    paths = {entry.split('\t', 2)[2] for entry in entries if entry}
    if not paths or not paths <= ALLOWED:
        raise RuntimeError('Verified patch exceeds the manifest allowlist')
    subprocess.run(['git', 'switch', '-C', BRANCH, 'origin/main'], check=True)
    subprocess.run(['git', 'apply', '--check', str(patch)], check=True)
    subprocess.run(['git', 'apply', str(patch)], check=True)
    subprocess.run(['git', 'diff', '--check'], check=True)
    for path in paths:
        if Path(path).is_symlink():
            raise RuntimeError('Symlink in remediation patch')
    subprocess.run(['git', 'config', 'user.name', 'github-actions[bot]'], check=True)
    subprocess.run(['git', 'config', 'user.email', '41898282+github-actions[bot]@users.noreply.github.com'], check=True)
    subprocess.run(['git', 'add', '--', *sorted(paths)], check=True)
    subprocess.run(['git', 'commit', '-m', 'security: verified compatible dependency and image remediation'], check=True)
    token = os.environ['GH_TOKEN']
    authorization = base64.b64encode(('x-access-token:' + token).encode()).decode()
    env = dict(os.environ, GIT_CONFIG_COUNT='1', GIT_CONFIG_KEY_0='http.https://github.com/.extraheader', GIT_CONFIG_VALUE_0='AUTHORIZATION: basic ' + authorization)
    subprocess.run(['git', 'push', '--force-with-lease', 'origin', BRANCH], check=True, env=env)
    # One stable branch/PR, refreshed as a draft. GitHub prevents authors from
    # approving their own PR. This script never requests approval or merging.
    existing = json.loads(gh('pr', 'list', '--head', BRANCH, '--state', 'open', '--json', 'number,isDraft'))
    run = os.environ['GITHUB_SERVER_URL'] + '/' + os.environ['GITHUB_REPOSITORY'] + '/actions/runs/' + os.environ['GITHUB_RUN_ID']
    body.write_text(body.read_text() + '\nVerified workflow reports: ' + run + '\n')
    if existing:
        gh('pr', 'edit', str(existing[0]['number']), '--body-file', str(body))
        if not existing[0]['isDraft']:
            gh('pr', 'ready', str(existing[0]['number']), '--undo')
    else:
        gh('pr', 'create', '--draft', '--base', 'main', '--head', BRANCH,
           '--title', 'Security: verified compatible maintenance', '--body-file', str(body))
    # workflow_dispatch is an explicit GITHUB_TOKEN event exception. Run every
    # ordinary PR validation even when bot-created PR events await approval.
    for workflow in ('public-files.yml', 'security-checks.yml', 'codeql.yml'):
        gh('workflow', 'run', workflow, '--ref', BRANCH)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('overlap', 'publish'))
    parser.add_argument('--patch', type=Path)
    parser.add_argument('--body', type=Path)
    args = parser.parse_args()
    if args.operation == 'overlap':
        result = overlaps()
        print('Overlapping Dependabot update: ' + str(result))
        if os.environ.get('GITHUB_OUTPUT'):
            with open(os.environ['GITHUB_OUTPUT'], 'a') as stream:
                stream.write('overlap=' + str(result).lower() + '\n')
    else:
        publish(args.patch.resolve(), args.body.resolve())
