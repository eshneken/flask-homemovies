"""Regression tests for auth resource bounds and automated-remediation trust gates."""
import datetime as dt
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'python_app'))
from cache import TokenStore
import oci_os_maintenance as osmh
import security_maintenance as security
import security_pr
from service import create_app


class AuthBudgetTests(unittest.TestCase):
    def test_budget_persists_across_connections_and_expires_without_new_tokens(self):
        with tempfile.TemporaryDirectory() as directory:
            now = [1000]
            database = Path(directory) / 'tokens.sqlite'
            first = TokenStore(database, clock=lambda: now[0])
            second = TokenStore(database, clock=lambda: now[0])
            self.assertTrue(first.allow_attempt('password-check', 2))
            self.assertTrue(second.allow_attempt('password-check', 2))
            self.assertFalse(first.allow_attempt('password-check', 2))
            self.assertTrue(second.allow_attempt('login-page', 1))
            self.assertFalse(first.allow_attempt('login-page', 1))
            with self.assertRaises(ValueError):
                first.allow_attempt('unbounded-attacker-controlled-key', 2)
            now[0] += 60
            self.assertTrue(first.allow_attempt('password-check', 2))

    def test_password_hash_work_is_throttled_and_resets(self):
        with tempfile.TemporaryDirectory() as directory:
            now = [1000]
            store = TokenStore(Path(directory) / 'tokens.sqlite', clock=lambda: now[0])
            app = create_app(dict(SECRET_KEY='<synthetic>' * 6, PUBLIC_ORIGIN='http://127.0.0.1',
                USERNAME='<synthetic-user>', PASSWORD_HASH='<synthetic-hash>', TOKEN_DB=store.path,
                START_CLEANUP=False, TESTING=True), Mock(), store, lambda: now[0])
            app.config['SERVER_NAME'] = '127.0.0.1'
            client = app.test_client()
            with client.session_transaction() as session:
                session['csrf'] = '<synthetic-csrf>'
            with patch('service.check_password_hash', return_value=False) as verify:
                for _ in range(20):
                    result = client.post('/login', data={'username': '<synthetic-user>', 'password': '<synthetic-password>', 'csrf_token': '<synthetic-csrf>'})
                    self.assertEqual(result.status_code, 401)
                denied = client.post('/login', data={'username': '<synthetic-user>', 'csrf_token': '<synthetic-csrf>'})
                self.assertEqual(denied.status_code, 429)
                self.assertEqual(denied.headers['Retry-After'], '60')
                self.assertEqual(denied.headers['X-Frame-Options'], 'DENY')
                self.assertIn("frame-ancestors 'none'", denied.headers['Content-Security-Policy'])
                self.assertEqual(verify.call_count, 20)
                now[0] += 60
                self.assertEqual(client.post('/login', data={'username': '<synthetic-user>', 'csrf_token': '<synthetic-csrf>'}).status_code, 401)
                self.assertEqual(verify.call_count, 21)

    def test_public_qr_issuance_is_bounded_across_new_browser_sessions(self):
        with tempfile.TemporaryDirectory() as directory:
            store = TokenStore(Path(directory) / 'tokens.sqlite', clock=lambda: 1000)
            app = create_app(dict(SECRET_KEY='<synthetic>' * 6, PUBLIC_ORIGIN='http://127.0.0.1',
                USERNAME='<synthetic-user>', PASSWORD_HASH='<synthetic-hash>', TOKEN_DB=store.path,
                START_CLEANUP=False, TESTING=True), Mock(), store)
            app.config['SERVER_NAME'] = '127.0.0.1'
            for _ in range(30):
                self.assertEqual(app.test_client().get('/login').status_code, 200)
            self.assertEqual(app.test_client().get('/login').status_code, 429)
            secure = create_app(dict(SECRET_KEY='<synthetic>' * 6, PUBLIC_ORIGIN='https://127.0.0.1',
                USERNAME='<synthetic-user>', PASSWORD_HASH='<synthetic-hash>', TOKEN_DB=store.path,
                START_CLEANUP=False, TESTING=True), Mock(), store)
            result = secure.test_client().get('/health')
            self.assertEqual(result.headers['Strict-Transport-Security'], 'max-age=31536000')


class EasternScheduleTests(unittest.TestCase):
    def test_next_patch_changes_utc_hour_and_handles_missing_spring_hour(self):
        for current, expected in [
            ('2026-12-18T09:23:00+00:00', '2026-12-19T07:15:00+00:00'),
            ('2027-07-01T08:23:00+00:00', '2027-07-02T06:15:00+00:00'),
            ('2027-03-13T09:23:00+00:00', '2027-03-14T07:15:00+00:00'),
            ('2027-03-14T08:23:00+00:00', '2027-03-15T06:15:00+00:00'),
            ('2027-11-06T08:23:00+00:00', '2027-11-07T07:15:00+00:00'),
            ('2027-07-01T05:00:00+00:00', '2027-07-01T06:15:00+00:00'),
        ]:
            self.assertEqual(osmh.next_patch_at(dt.datetime.fromisoformat(current)).isoformat(), expected)

    def test_alignment_updates_only_the_one_reviewed_job_and_defers_active_runs(self):
        now = dt.datetime(2026, 12, 18, 9, 23, tzinfo=dt.timezone.utc)
        outputs = dict(instance_ocid='test-vm', compartment_ocid='test-compartment', osmh_update_job_ocid='test-job')
        jobs, work = Mock(), Mock()
        job = NS(compartment_id='test-compartment', managed_instance_ids=['test-vm'], managed_instance_group_ids=[],
                 managed_compartment_ids=[], operations=[NS(operation_type='UPDATE_ALL')],
                 time_next_execution=now + dt.timedelta(days=1), recurring_rule='FREQ=DAILY;BYHOUR=8')
        jobs.get_scheduled_job.return_value.data = job
        work.list_work_requests.return_value.data.items = []
        self.assertIn('aligned to', osmh.align_schedule(outputs, jobs, work, now))
        args = jobs.update_scheduled_job.call_args.args
        self.assertEqual(args[0], 'test-job')
        self.assertEqual(args[1].time_next_execution.hour, 7)
        self.assertIn('BYMINUTE=15', args[1].recurring_rule)
        jobs.update_scheduled_job.reset_mock()
        job.time_next_execution = osmh.next_patch_at(now)
        job.recurring_rule = args[1].recurring_rule
        self.assertIn('already aligned', osmh.align_schedule(outputs, jobs, work, now))
        work.list_work_requests.return_value.data.items = [NS(id='test-active')]
        self.assertIn('active', osmh.align_schedule(outputs, jobs, work, now))
        job.time_next_execution = now + dt.timedelta(minutes=20)
        self.assertIn('imminent', osmh.align_schedule(outputs, jobs, work, now))
        self.assertIn('outside window', osmh.align_schedule(outputs, jobs, work, now.replace(hour=17)))
        job.managed_instance_ids = ['test-other-vm']
        with self.assertRaises(ValueError):
            osmh.align_schedule(outputs, jobs, work, now)
        jobs.update_scheduled_job.assert_not_called()


class RemediationGatesTests(unittest.TestCase):
    def test_secret_reports_remove_matched_content_before_upload(self):
        result = security.redact({'Results': [{'Secrets': [{'Match': '<synthetic-sensitive-value>', 'Code': {'Lines': []}, 'Layer': {'DiffID': 'test'}, 'StartLine': 12}]}]})
        self.assertNotIn('<synthetic-sensitive-value>', json.dumps(result))
        self.assertEqual(result['Results'][0]['Secrets'][0]['StartLine'], 12)

    def test_live_caddy_inventory_cannot_omit_the_compiler_or_inject_package_urls(self):
        with self.assertRaises(ValueError):
            security.caddy_bom({'caddy_modules': []})
        with self.assertRaises(ValueError):
            security.caddy_bom({'caddy_modules': [{'name': 'stdlib?injected=true', 'version': 'v1.26.12'}]})
        bom = security.caddy_bom({'caddy_modules': [{'name': 'stdlib', 'version': 'v1.26.12'}]})
        self.assertEqual(bom['components'][1]['purl'], 'pkg:golang/stdlib@v1.26.12')

    def test_untrusted_pr_events_cannot_publish_a_patch(self):
        with patch.dict('os.environ', {'GITHUB_REF': 'refs/pull/1/merge', 'GITHUB_EVENT_NAME': 'pull_request'}, clear=True), \
             patch.object(security_pr.subprocess, 'run') as run:
            with self.assertRaises(RuntimeError):
                security_pr.publish(Path('unused'), Path('unused'))
            run.assert_not_called()

    def test_new_critical_or_high_identity_blocks_verified_patch(self):
        with tempfile.TemporaryDirectory() as directory:
            before, after = Path(directory) / 'before', Path(directory) / 'after'
            before.mkdir(); after.mkdir()
            old = {'Results': [{'Target': 'test', 'Vulnerabilities': [{'VulnerabilityID': 'CVE-test-old', 'PkgName': 'test-package', 'Severity': 'HIGH'}]}]}
            new = {'Results': [{'Target': 'test', 'Vulnerabilities': [{'VulnerabilityID': 'CVE-test-new', 'PkgName': 'test-package', 'Severity': 'CRITICAL'}]}]}
            security.write(before / 'image-0.json', old)
            security.write(after / 'built-runtime.json', new)
            security.write(after / 'summary.json', {'status': 'findings'})
            with self.assertRaises(RuntimeError):
                security.verify(NS(output=str(before), after=str(after)))
            self.assertFalse((after / 'verified.patch').exists())
            security.write(after / 'summary.json', {'status': 'incomplete'})
            with self.assertRaises(RuntimeError):
                security.verify(NS(output=str(before), after=str(after)))


class PublicSummaryTests(unittest.TestCase):
    def test_public_summary_contains_only_fixed_labels_and_integer_counts(self):
        text = security.summary_text({'status': 'incomplete', 'counts': {'HIGH': 4, 'SECRET': 2,
            '<synthetic-raw-match>': 9}, 'errors': ['<synthetic-private-diagnostic>']})
        self.assertIn('High: 4', text)
        self.assertIn('Credential detections: 2', text)
        self.assertIn('Incomplete checks: 1', text)
        self.assertNotIn('<synthetic-', text)
        with self.assertRaises(ValueError):
            security.summary_text({'status': 'findings', 'counts': {'HIGH': '<synthetic-match>'}, 'errors': []})


class NoFixAcceptanceTests(unittest.TestCase):
    def test_no_fix_acceptance_expires_when_upstream_or_sibling_fix_is_available(self):
        import unfixed_advisories as policy
        rule = {'ghsa': 'GHSA-mgcc-cww5-fp2q', 'package': 'github.com/go-jose/go-jose/v3',
                'version': 'v3.0.5', 'require_patched': {'github.com/go-jose/go-jose/v4': 'v4.1.6'}}
        manifest = ' github.com/go-jose/go-jose/v3 v3.0.5\n github.com/go-jose/go-jose/v4 v4.1.6\n'
        def advisory(fixed=None):
            return {'withdrawn_at': None, 'vulnerabilities': [{'package': {'name': rule['package']}, 'first_patched_version': fixed}]}
        with patch('builtins.print'):
            self.assertEqual(policy.allowances([rule], manifest, Mock(side_effect=[advisory(), {'Version': 'v3.0.5'}])), [rule['ghsa']])
            self.assertEqual(policy.allowances([rule], manifest, Mock(return_value=advisory('3.0.6'))), [])
            self.assertEqual(policy.allowances([rule], manifest, Mock(side_effect=[advisory(), {'Version': 'v3.0.6'}])), [])
            with self.assertRaises(RuntimeError):
                policy.allowances([rule], manifest.replace('v4.1.6', 'v4.1.5'), Mock())
            with self.assertRaises(RuntimeError):
                policy.allowances([rule], manifest, Mock(side_effect=RuntimeError('unavailable')))

    def test_complete_no_fix_scans_pass_but_available_fixes_and_missing_coverage_block(self):
        import security_policy as policy
        def document(fixed=False):
            item = {'VulnerabilityID': 'SYNTHETIC-CVE', 'PkgName': 'synthetic-package', 'Severity': 'HIGH', 'InstalledVersion': '1.0.0'}
            if fixed: item['FixedVersion'] = '1.0.1'
            return {'Results': [{'Target': 'synthetic', 'Vulnerabilities': [item]}]}
        with tempfile.TemporaryDirectory() as temporary, patch('builtins.print'):
            directory = Path(temporary)
            for name in ['image-0', 'built-runtime', 'built-player', 'built-base', 'built-caddy-builder', 'built-caddy']:
                security.write(directory / (name + '.json'), document())
            security.write(directory / 'repository.json', {'Results': []})
            for stem in security.LOCKS:
                security.write(directory / (stem.replace('/', '-') + '.json'), {'dependencies': [{'name': 'synthetic', 'vulns': []}]})
            summary = {'status': 'findings', 'counts': {'HIGH': 6, 'UNKNOWN': 1}}
            security.write(directory / 'summary.json', summary)
            policy.evaluate(directory, daily=True)  # Not clean, but explicitly accepted no-fix findings.
            security.write(directory / 'image-0.json', document(True))
            with self.assertRaises(RuntimeError): policy.evaluate(directory, daily=True)
            security.write(directory / 'image-0.json', document())
            security.write(directory / 'built-runtime.json', document(True))
            with self.assertRaises(RuntimeError): policy.evaluate(directory)
            summary['status'] = 'incomplete'; security.write(directory / 'summary.json', summary)
            with self.assertRaises(RuntimeError): policy.evaluate(directory)


class ObservedImageTests(unittest.TestCase):
    def test_live_artifact_never_falls_back_to_reviewed_snapshot(self):
        snapshot = 'ghcr.io/example/app@sha256:' + 'a' * 64
        live = {'image': 'ghcr.io/example/app@sha256:' + 'b' * 64}
        self.assertEqual(security.observed_image(live, '', snapshot), live['image'])
        self.assertEqual(security.observed_image(None, '', snapshot), snapshot)
        for observed, explicit in (({}, ''), (live, snapshot), ({'image': 'other/image:latest'}, '')):
            with self.assertRaises(ValueError):
                security.observed_image(observed, explicit, snapshot)
