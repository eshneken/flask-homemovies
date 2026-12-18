#!/usr/bin/env python3
"""Fail incomplete/new/fixable serious findings; retain every unfixed finding."""
import argparse
import json
from pathlib import Path
from security_maintenance import LOCKS, serious, vulnerabilities


def evaluate(directory, daily=False):
    summary = json.loads((directory / 'summary.json').read_text())
    if summary['status'] == 'incomplete':
        raise RuntimeError('Security coverage incomplete; inspect summary.json')
    baseline = json.loads((directory / 'image-0.json').read_text())
    candidate = json.loads((directory / 'built-runtime.json').read_text())
    added = serious(candidate) - serious(baseline)
    remaining = serious(candidate)
    fixed_available = [v for v in vulnerabilities(candidate)
                       if v['Severity'] in ('HIGH', 'CRITICAL') and v.get('FixedVersion')]
    repository = json.loads((directory / 'repository.json').read_text())
    issues = [issue for result in repository.get('Results', [])
              for issue in result.get('Misconfigurations', [])
              if issue.get('Status') == 'FAIL' and issue['Severity'] in ('HIGH', 'CRITICAL')]
    secrets = [s for r in repository.get('Results', []) for s in r.get('Secrets', [])]
    builder = json.loads((directory / 'built-player.json').read_text())
    builder_fixable = [v for v in vulnerabilities(builder) if v['Severity'] in ('HIGH', 'CRITICAL') and v.get('FixedVersion')]
    caddy = json.loads((directory / 'built-caddy.json').read_text())
    caddy_fixable = [v for v in vulnerabilities(caddy) if v['Severity'] in ('HIGH', 'CRITICAL') and v.get('FixedVersion')]
    for name in ('built-base', 'built-caddy-builder'):
        document = json.loads((directory / (name + '.json')).read_text())
        builder_fixable += [v for v in vulnerabilities(document) if v['Severity'] in ('HIGH', 'CRITICAL') and v.get('FixedVersion')]
    caddy_added = set()
    if (directory / 'live-caddy.json').exists():
        caddy_added = serious(caddy) - serious(json.loads((directory / 'live-caddy.json').read_text()))
    if serious(caddy):
        print('::warning::Caddy still contains unfixed critical/high findings; see the complete binary scan report.')
    print(f'Remaining runtime critical/high identities: {len(remaining)}; new: {len(added)}; fix available: {len(fixed_available)}')
    if remaining:
        print('::warning::Unfixed serious findings remain visible and non-blocking. This gate checks regression, completeness and available compatible fixes.')
    baseline_fixable = [v for v in vulnerabilities(baseline) if v['Severity'] in ('HIGH', 'CRITICAL') and v.get('FixedVersion')]
    dependency_fixable = False
    for stem in LOCKS:
        report = json.loads((directory / (stem.replace('/', '-') + '.json')).read_text())
        dependency_fixable |= any(issue.get('fix_versions') for dependency in report.get('dependencies', []) for issue in dependency.get('vulns', []))
    if any(summary['counts'].get(key) for key in ('HIGH', 'CRITICAL', 'UNKNOWN', 'HOST_VENDOR_HIGH')):
        print('::warning::Review complete reports: accepted no-fix findings remain; the scan is not clean.')
    daily_unresolved = daily and (baseline_fixable or summary['counts'].get('HOST_OS_PENDING') or dependency_fixable)
    if added or fixed_available or issues or secrets or builder_fixable or caddy_fixable or caddy_added or daily_unresolved:
        raise RuntimeError('Security policy requires remediation or explicit operator action; no findings suppressed')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--daily', action='store_true')
    args = parser.parse_args()
    evaluate(args.directory, args.daily)
