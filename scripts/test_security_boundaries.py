"""Exercise host reboot enforcement and build-input integrity without cloud access."""
import base64
import datetime as dt
import hashlib
import importlib.util
from io import BytesIO
import json
from pathlib import Path
import sys
import subprocess
import tarfile
import tempfile
from types import SimpleNamespace as NS, ModuleType
import unittest
from unittest.mock import Mock, patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import host_reboot_guard as guard
import oci_os_maintenance as osmh
import oci_security_status as observation


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


player = load('build_player', 'python_app/build/fetch_player.py')
installer = load('dependency_installer', 'python_app/build/install_dependencies.py')


class LivePlatformTests(unittest.TestCase):
    def test_unreviewed_actual_image_stops_before_creating_any_observation_access(self):
        compute = Mock()
        compute.get_instance.return_value.data = NS(compartment_id='test-compartment', lifecycle_state='RUNNING',
            instance_options=NS(are_legacy_imds_endpoints_disabled=True), source_details=NS(image_id='test-image'))
        compute.get_image.return_value.data = NS(display_name='unreviewed-image', operating_system='Oracle Linux', operating_system_version='9')
        with patch.object(observation.oci.core, 'ComputeClient', return_value=compute), \
             patch.object(observation.oci.object_storage, 'ObjectStorageClient') as storage, \
             patch.object(observation, 'mask'):
            with self.assertRaisesRegex(RuntimeError, 'platform image'):
                observation.collect(dict(OCI_COMPARTMENT_OCID='test-compartment', OCI_INSTANCE_OCID='test-vm'), {}, Mock())
            storage.assert_not_called()


class HostRebootTests(unittest.TestCase):
    def test_native_window_rejects_daytime_and_both_repeated_fall_hours(self):
        for stamp, expected in [('2026-12-18T06:59:59+00:00', False), ('2026-12-18T07:00:00+00:00', True),
                                ('2026-12-18T10:00:00+00:00', False), ('2027-07-01T06:00:00+00:00', True),
                                ('2027-07-01T09:00:00+00:00', False), ('2027-03-14T07:00:00+00:00', True),
                                ('2027-11-07T05:30:00+00:00', False), ('2027-11-07T06:30:00+00:00', False)]:
            self.assertEqual(guard.allowed(dt.datetime.fromisoformat(stamp)), expected)

    def test_worker_rechecks_clock_after_slow_commands_and_never_reboots_outside_window(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(guard, 'LOCK', Path(directory) / 'lock'), \
             patch.object(guard, 'record') as record, patch.object(guard.subprocess, 'run') as run:
            with patch.object(guard, 'allowed', return_value=False):
                guard.execute(); run.assert_not_called()
            run.return_value.returncode = 1
            with patch.object(guard, 'allowed', side_effect=[True, False]):
                guard.execute()
                self.assertFalse(any('reboot' in c.args[0] for c in run.call_args_list))
            self.assertIn('window ended', record.call_args.args[0])
            run.reset_mock()
            with patch.object(guard, 'allowed', return_value=True):
                guard.execute()
            self.assertEqual(run.call_args.args[0], ['/usr/bin/systemctl', '--no-block', 'reboot'])
            run.reset_mock()
            def fail_caddy(command, **kwargs):
                if command[-1] == 'caddy':
                    raise subprocess.CalledProcessError(3, command)
                return NS(returncode=1)
            run.side_effect = fail_caddy
            with patch.object(guard, 'allowed', return_value=True), self.assertRaises(subprocess.CalledProcessError):
                guard.execute()
            self.assertFalse(any('reboot' in c.args[0] for c in run.call_args_list))

    def test_worker_does_not_reboot_without_pending_update_or_during_deployment(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(guard, 'LOCK', Path(directory) / 'lock'), \
             patch.object(guard, 'record'), patch.object(guard, 'allowed', return_value=True), \
             patch.object(guard.subprocess, 'run') as run:
            run.return_value.returncode = 0
            guard.execute()
            self.assertEqual(run.call_count, 1)
            import fcntl
            with guard.LOCK.open('a') as active:
                fcntl.flock(active, fcntl.LOCK_EX | fcntl.LOCK_NB)
                run.reset_mock(); guard.execute(); run.assert_not_called()
            run.return_value.returncode = 2
            with self.assertRaises(RuntimeError): guard.execute()

    def test_queue_cannot_turn_a_missed_or_manual_daytime_run_into_a_reboot(self):
        with patch.object(guard.os, 'geteuid', return_value=0), patch.object(guard, 'record') as record, \
             patch.object(guard.subprocess, 'run') as run, patch.object(sys, 'argv', ['guard', 'queue']):
            with patch.object(guard, 'allowed', return_value=False):
                guard.main(); run.assert_not_called()
                self.assertIn('outside', record.call_args.args[0])
            with patch.object(guard, 'allowed', return_value=True):
                guard.main()
                self.assertIn('--on-active=10s', run.call_args.args[0])
        with patch.object(guard.os, 'geteuid', return_value=10001), self.assertRaises(RuntimeError):
            guard.main()

    def test_oci_submits_only_the_fixed_host_guard_and_checks_the_latest_etag(self):
        import oci
        managed, agent = Mock(), Mock()
        managed.get_managed_instance.return_value.headers = {'etag': 'test-version'}
        env = dict(OCI_COMPARTMENT_OCID='test-compartment', GITHUB_RUN_ID='test-run', GITHUB_RUN_ATTEMPT='1')
        with patch.object(oci.os_management_hub, 'ManagedInstanceClient', return_value=managed), \
             patch.object(oci.compute_instance_agent, 'ComputeInstanceAgentClient', return_value=agent):
            osmh.queue_reboot(env, {}, Mock(), 'test-vm', if_match='test-version', opc_retry_token='test-token')
            args = agent.create_instance_agent_command.call_args
            self.assertEqual(args.args[0].target.instance_id, 'test-vm')
            self.assertIn('sudo -n /usr/local/sbin/home-movies-reboot queue', args.args[0].content.source.text)
            self.assertEqual(len(args.kwargs['opc_retry_token']), 64)
            agent.reset_mock()
            with self.assertRaises(ValueError):
                osmh.queue_reboot(env, {}, Mock(), 'test-vm', if_match='stale-version', opc_retry_token='test-token')
            agent.create_instance_agent_command.assert_not_called()


class BuildInputIntegrityTests(unittest.TestCase):
    def test_player_integrity_precedes_extraction_and_extracts_only_named_assets(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); data = BytesIO()
            with tarfile.open(fileobj=data, mode='w:gz') as archive:
                for name in ('dist/video.min.js', 'dist/video-js.min.css', 'LICENSE', '../outside'):
                    member = tarfile.TarInfo('package/' + name)
                    member.size = 4
                    archive.addfile(member, BytesIO(b'test'))
            blob = data.getvalue()
            package = {'resolved': 'https://registry.npmjs.org/video.js/-/video.js-8.24.2.tgz',
                       'integrity': 'sha512-' + base64.b64encode(hashlib.sha512(blob).digest()).decode()}
            lock = root / 'lock.json'; lock.write_text(json.dumps({'packages': {'node_modules/video.js': package}}))
            cached = root / 'player.tgz'; cached.write_bytes(blob)
            player.fetch(lock, root / 'assets', cached)
            self.assertEqual(sorted(p.name for p in (root / 'assets').iterdir()), ['VIDEOJS-LICENSE', 'video-js.min.css', 'video.min.js'])
            self.assertFalse((root / 'outside').exists())
            cached.write_bytes(blob + b'tampered')
            with self.assertRaisesRegex(ValueError, 'integrity'): player.fetch(lock, root / 'denied', cached)
            self.assertFalse((root / 'denied').exists())
            package['resolved'] = 'http://example.com/untrusted.tgz'
            lock.write_text(json.dumps({'packages': {'node_modules/video.js': package}}))
            with self.assertRaises(ValueError): player.fetch(lock, root / 'denied', cached)

    def test_pip_checksum_and_paths_are_checked_before_execution(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); bootstrap = root / 'bootstrap.txt'; requirements = root / 'requirements.txt'
            requirements.write_text('')
            for filename, valid in [('pip/__init__.py', True), ('../escape.py', False)]:
                buffer = BytesIO()
                with zipfile.ZipFile(buffer, 'w') as wheel: wheel.writestr(filename, '# synthetic installer fixture')
                blob = buffer.getvalue()
                bootstrap.write_text('pip @ https://files.pythonhosted.org/packages/pip.whl#sha256=' + hashlib.sha256(blob).hexdigest())
                with patch.object(sys, 'argv', ['install', str(bootstrap), str(requirements)]), \
                     patch.object(installer.urllib.request, 'urlopen', return_value=BytesIO(blob)), \
                     patch.object(installer.subprocess, 'run') as run:
                    if valid:
                        installer.main(); run.assert_called_once()
                        self.assertIn('--require-hashes', run.call_args.args[0])
                    else:
                        with self.assertRaises(ValueError): installer.main()
                        run.assert_not_called()
            bootstrap.write_text('pip @ https://files.pythonhosted.org/packages/pip.whl#sha256=' + '0' * 64)
            with patch.object(sys, 'argv', ['install', str(bootstrap), str(requirements)]), \
                 patch.object(installer.urllib.request, 'urlopen', return_value=BytesIO(blob)), \
                 patch.object(installer.subprocess, 'run') as run:
                with self.assertRaisesRegex(ValueError, 'checksum'): installer.main()
                run.assert_not_called()


class DnfPreflightTests(unittest.TestCase):
    def test_preflight_preserves_bootstrap_and_blocks_unhealthy_or_busy_host(self):
        fake = ModuleType('dnf')
        class Plugin:
            def __init__(self, base, cli): pass
        fake.Plugin = Plugin
        fake.exceptions = NS(Error=RuntimeError)
        with patch.dict(sys.modules, {'dnf': fake}):
            plugin = load('dnf_preflight', 'scripts/home_movies_security.py')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(plugin, 'IMAGE_FILE', root / 'image'), patch.object(plugin, 'CONFIG', root / 'config'), \
                 patch.object(plugin, 'LOCK', root / 'lock'), patch.object(plugin.shutil, 'disk_usage') as disk, \
                 patch.object(plugin.subprocess, 'run') as run, patch.object(plugin.urllib.request, 'build_opener') as opener:
                instance = plugin.HomeMoviesSecurity(None, None)
                instance.pre_transaction(); run.assert_not_called()
                plugin.IMAGE_FILE.touch(); plugin.CONFIG.write_text('{"hostname":"localhost"}')
                disk.return_value = NS(free=10 * 1024**3)
                opener.return_value.open.return_value.__enter__.return_value.status = 200
                instance.pre_transaction()
                self.assertEqual(run.call_count, 2)
                self.assertEqual([c.args[0][-1] for c in run.call_args_list], ['home-movies', 'caddy'])
                self.assertEqual(opener.return_value.open.call_count, 2)
                # A second package invocation cannot overlap the first transaction.
                with self.assertRaisesRegex(RuntimeError, 'preflight failed'):
                    plugin.HomeMoviesSecurity(None, None).pre_transaction()
                instance.lock.close(); instance.lock = None
                disk.return_value = NS(free=1)
                with self.assertRaisesRegex(RuntimeError, 'preflight failed'): instance.pre_transaction()
                self.assertIsNone(instance.lock)
                disk.return_value = NS(free=10 * 1024**3)
                opener.return_value.open.return_value.__enter__.return_value.status = 503
                with self.assertRaisesRegex(RuntimeError, 'preflight failed'): instance.pre_transaction()
                self.assertIsNone(instance.lock)

    def test_prebuilt_player_cannot_claim_transitive_only_fix(self):
        original = {'packages': {'node_modules/video.js': {'version': '8.24.2', 'integrity': 'sha512-test'},
                                 'node_modules/example': {'version': '1.0.0'}}}
        with tempfile.TemporaryDirectory() as directory:
            lock = Path(directory) / 'lock.json'; lock.write_text(json.dumps(original))
            with patch.object(player.subprocess, 'run', return_value=NS(returncode=0, stdout=json.dumps(original).encode())):
                player.validate_change(lock, 'a' * 40)
                current = json.loads(json.dumps(original)); current['packages']['node_modules/example']['version'] = '1.0.1'
                lock.write_text(json.dumps(current))
                with self.assertRaisesRegex(ValueError, 'transitive-only'): player.validate_change(lock, 'a' * 40)
                current['packages']['node_modules/video.js']['version'] = '8.24.3'; lock.write_text(json.dumps(current))
                player.validate_change(lock, 'a' * 40)
                with self.assertRaises(ValueError): player.validate_change(lock, 'main')


class CaddyRecoveryTests(unittest.TestCase):
    def test_install_and_rollback_keep_open_executable_inodes_unchanged(self):
        import build_host_caddy as builder
        with tempfile.TemporaryDirectory() as directory, patch.object(builder, 'command'), patch.object(builder.os, 'chown'):
            root = Path(directory); binary = root / 'caddy'; binary.write_bytes(b'old-executable'); binary.chmod(0o750)
            original = binary.stat(); candidate = root / 'candidate'; candidate.write_bytes(b'new-executable')
            backup = root / 'backup'; backup.write_bytes(b'old-executable')
            with binary.open('rb') as running_old:
                builder.install_binary(candidate, binary, original, [])
                self.assertEqual(running_old.read(), b'old-executable')
                self.assertEqual(binary.read_bytes(), b'new-executable')
            with binary.open('rb') as running_new:
                builder.install_binary(backup, binary, original, [])
                self.assertEqual(running_new.read(), b'new-executable')
                self.assertEqual(binary.read_bytes(), b'old-executable')
            self.assertEqual(binary.stat().st_mode & 0o777, 0o750)

    def test_observation_cannot_report_a_patched_disk_binary_while_old_process_runs(self):
        import host_security_status as status
        with tempfile.TemporaryDirectory() as directory:
            disk = Path(directory) / 'disk'; process = Path(directory) / 'process'
            disk.write_bytes(b'old'); process.write_bytes(b'old')
            self.assertEqual(len(status.verify_running_binary(disk, process)), 64)
            disk.write_bytes(b'patched')
            with self.assertRaisesRegex(RuntimeError, 'Running Caddy differs'):
                status.verify_running_binary(disk, process)


class KspliceInventoryTests(unittest.TestCase):
    def test_missing_package_list_is_refreshed_once_then_verified(self):
        import host_security_status as status
        missing = status.subprocess.CalledProcessError(
            1, ['ksplice'], output='Unable to read the package list.')
        with patch.object(status.subprocess, 'check_output',
                          side_effect=[missing, 'Effective kernel version is 6.12.0-1.el9uek\n']) as show, \
             patch.object(status.subprocess, 'run') as refresh:
            self.assertEqual(status.ksplice_effective_kernel(), '6.12.0-1.el9uek')
            self.assertEqual(show.call_count, 2)
            self.assertEqual(refresh.call_args.args[0], ['/usr/sbin/uptrack-upgrade', '-n'])
            self.assertTrue(refresh.call_args.kwargs['check'])

    def test_refresh_failure_remains_incomplete(self):
        import host_security_status as status
        missing = status.subprocess.CalledProcessError(
            1, ['ksplice'], output='Unable to read the package list.')
        with patch.object(status.subprocess, 'check_output', side_effect=missing) as show, \
             patch.object(status.subprocess, 'run', side_effect=status.subprocess.TimeoutExpired('uptrack-upgrade', 120)):
            with self.assertRaisesRegex(RuntimeError, 'after package list refresh'):
                status.ksplice_effective_kernel()
            show.assert_called_once()

    def test_other_ksplice_errors_do_not_trigger_refresh(self):
        import host_security_status as status
        failure = status.subprocess.CalledProcessError(1, ['ksplice'], output='Unexpected error')
        with patch.object(status.subprocess, 'check_output', side_effect=failure), \
             patch.object(status.subprocess, 'run') as refresh:
            with self.assertRaisesRegex(RuntimeError, 'kernel inventory failed'):
                status.ksplice_effective_kernel()
            refresh.assert_not_called()
