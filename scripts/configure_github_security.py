#!/usr/bin/env python3
"""Plan approved free GitHub controls; --apply changes deployment access settings."""
import argparse
import json
from pathlib import Path
import subprocess


def api(path, method='GET', payload=None):
    command = ['gh', 'api', path, '--method', method]
    if payload is not None:
        command += ['--input', '-']
    result = subprocess.run(command, input=json.dumps(payload) if payload is not None else None,
                            text=True, check=True, capture_output=True)
    return json.loads(result.stdout) if result.stdout.strip() else None


def configure(apply=False):
    repository = json.loads(subprocess.check_output(['gh', 'repo', 'view', '--json', 'nameWithOwner'], text=True))['nameWithOwner']
    prefix = 'repos/' + repository
    settings = json.loads(Path('security/github-settings.json').read_text())
    current = api(prefix)
    if current['visibility'] != 'public':
        raise RuntimeError('Do not enable potentially paid private-repository security features without separate approval')
    if current['owner']['type'] != 'User':
        raise RuntimeError('Choose an authorized human deployment reviewer for an organization repository')
    owner = api('users/' + current['owner']['login'])
    plan = {'repository': repository, 'cost': 'public-repository free features only',
            'actions_create_draft_prs': {'before': api(prefix + '/actions/permissions/workflow')['can_approve_pull_request_reviews'], 'after': True},
            'main_only_environments': settings['main_only_environments'], 'production_required_reviewer': 'repository owner',
            'note': 'PR-creation permission shares a GitHub setting with reviews; GitHub forbids PR authors from approving their own PR. No workflow approves or merges.'}
    print(json.dumps(plan, indent=2))
    if not apply:
        print('Plan only. Deployment-environment access changes require user approval before --apply.')
        return
    api(prefix + '/vulnerability-alerts', 'PUT')
    api(prefix + '/automated-security-fixes', 'PUT')
    api(prefix, 'PATCH', {'security_and_analysis': {'secret_scanning': {'status': 'enabled'}, 'secret_scanning_push_protection': {'status': 'enabled'}}})
    api(prefix + '/actions/permissions/workflow', 'PUT', {'default_workflow_permissions': 'read', 'can_approve_pull_request_reviews': True})
    for environment in settings['main_only_environments']:
        path = prefix + '/environments/' + environment
        existing = api(path)
        body = {'deployment_branch_policy': {'protected_branches': False, 'custom_branch_policies': True}}
        # PUT replaces protection rules: retain existing reviewers and delays.
        for rule in existing.get('protection_rules', []):
            if rule['type'] == 'wait_timer':
                body['wait_timer'] = rule['wait_timer']
            elif rule['type'] == 'required_reviewers':
                body['reviewers'] = [{'type': item['type'], 'id': item['reviewer']['id']}
                                     for item in rule.get('reviewers', [])]
                body['prevent_self_review'] = rule.get('prevent_self_review', False)
        if 'can_admins_bypass' in existing:
            body['can_admins_bypass'] = existing['can_admins_bypass']
        if environment == 'homemovies-production':
            reviewers = body.setdefault('reviewers', [])
            if not any(item['type'] == 'User' and item['id'] == owner['id'] for item in reviewers):
                if len(reviewers) >= 6:
                    raise RuntimeError('Preserving all existing reviewers exceeds GitHub reviewer limit')
                reviewers.append({'type': 'User', 'id': owner['id']})
        api(path, 'PUT', body)
        rules = api(path + '/deployment-branch-policies')['branch_policies']
        if not any(rule['name'] == 'main' and rule.get('type', 'branch') == 'branch' for rule in rules):
            api(path + '/deployment-branch-policies', 'POST', {'name': 'main', 'type': 'branch'})
        for rule in rules:
            if rule['name'] != 'main' or rule.get('type', 'branch') != 'branch':
                api(path + '/deployment-branch-policies/' + str(rule['id']), 'DELETE')
    print('Approved free security and deployment-environment controls applied.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    configure(parser.parse_args().apply)
