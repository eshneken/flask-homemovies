"""Non-blocking, explicit no-fix findings; revalidate upstream before each allowance."""
import json
import os
from pathlib import Path
import re
import urllib.request

ROOT = Path(__file__).resolve().parents[1]


def fetch(url):
    headers = {'User-Agent': 'home-movies-unfixed-review'}
    if url.startswith('https://api.github.com/') and os.environ.get('GH_TOKEN'):
        headers['Authorization'] = 'Bearer ' + os.environ['GH_TOKEN']
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as response:
        return json.load(response)


def version(value):
    if not re.fullmatch(r'v?[0-9]+\.[0-9]+\.[0-9]+', value):
        raise ValueError('Require a reviewed stable release')
    return tuple(map(int, value.lstrip('v').split('.')))


def allowances(specifications, manifest, request=fetch):
    allowed = []
    modules = dict(re.findall(r'^\s*(\S+)\s+(v[0-9][^\s]*)', manifest, re.M))
    for item in specifications:
        identifier, package = item['ghsa'], item['package']
        if not re.fullmatch(r'GHSA-[a-z0-9]{4}-[a-z0-9]{4}-[a-z0-9]{4}', identifier):
            raise ValueError('Invalid advisory identifier')
        if package != 'github.com/go-jose/go-jose/v3':
            raise ValueError('A new no-fix package requires a reviewed availability check')
        if modules.get(package) != item['version']:
            continue  # Never carry an exception to an unreviewed package version.
        for name, floor in item.get('require_patched', {}).items():
            if name in modules and version(modules[name]) < version(floor):
                raise RuntimeError('A patched sibling module exists; no exception may hide it')
        advisory = request('https://api.github.com/advisories/' + identifier)
        affected = [entry for entry in advisory['vulnerabilities'] if entry['package']['name'] == package]
        if not affected:
            raise RuntimeError('Upstream advisory changed; no-fix proof needs review')
        if advisory.get('withdrawn_at') or any(entry.get('first_patched_version') for entry in affected):
            continue
        latest = request('https://proxy.golang.org/' + package + '/@latest')['Version']
        if version(latest) != version(item['version']):
            continue  # New compatible release requires review before any allowance.
        allowed.append(identifier)
        print('::warning::' + identifier + ': no upstream v3 patch; retained in complete reports, accepted as non-blocking.')
    return allowed


def main():
    result = allowances(json.loads((ROOT / 'security/unfixed-advisories.json').read_text()),
                        (ROOT / 'tools/caddy/go.mod').read_text())
    if os.environ.get('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'], 'a') as stream:
            stream.write('ghsas=' + ','.join(result) + '\n')


if __name__ == '__main__':
    main()
