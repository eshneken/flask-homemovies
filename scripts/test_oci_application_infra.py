import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oci_application_infra as infrastructure
from oci_wif import WifError

ENV = dict(OCI_DEPLOYMENT_GROUP_OCID='test-deploy-group', OCI_TENANCY_OCID='test-tenancy', OCI_COMPARTMENT_OCID='test-compartment',
           OCI_COMPARTMENT_NAME='test-home', OCI_REGION='us-ashburn-1',
           OCI_AVAILABILITY_DOMAIN='test-ad', OCI_IMAGE_OCID='test-image',
           APP_HOSTNAME='movies.example.com', ACME_EMAIL='admin@example.com',
           OCI_BASTION_CLIENT_CIDRS='["192.0.2.1/32", "198.51.100.0/23", "203.0.112.0/20"]', OCI_STATE_BUCKET_NAME='test-state',
           GITHUB_REPOSITORY='example/home-movies', GITHUB_SHA='a' * 40)
METADATA = dict(vault_ocid='test-vault', vault_key_ocid='test-key', runtime_dynamic_group_ocid='test-group')


class ApplicationInfrastructureTests(unittest.TestCase):
    def test_osmh_requires_explicit_ordered_opt_in(self):
        settings = infrastructure.osmh_settings({})
        self.assertEqual(settings['osmh_enabled'], 'false')
        self.assertNotIn('osmh_update_start', settings)
        for env in ({'OCI_OSMH_ENABLED': 'yes'}, {'OCI_OSMH_REGISTER_INSTANCE': 'true'},
                    {'OCI_OSMH_UPDATES_ENABLED': 'true'}):
            with self.assertRaises(WifError):
                infrastructure.osmh_settings(env)
        settings = infrastructure.osmh_settings(dict(OCI_OSMH_ENABLED='true', OCI_OSMH_REGISTER_INSTANCE='true',
                                                     OCI_OSMH_UPDATES_ENABLED='true', OCI_OSMH_UPDATE_START='2030-01-01T08:00:00Z'))
        self.assertEqual(settings['osmh_update_start'], '2030-01-01T08:00:00Z')

    def test_osmh_schedule_requires_live_active_os_only_enrollment(self):
        addresses = {'oci_core_instance.web': 'vm',
                     'oci_os_management_hub_managed_instance_group.operating_system[0]': 'group',
                     'oci_os_management_hub_software_source.operating_system[0]': 'os-source'}
        ksplice = dict(zip(infrastructure.KSPLICE_SOURCES, ['ksplice-kernel', 'ksplice-userspace']))
        addresses.update({f'oci_os_management_hub_software_source.vendor["{name}"]': identifier
                          for name, identifier in ksplice.items()})
        plan = {'planned_values': {'root_module': {'resources': [
            {'address': a, 'values': {'id': v}} for a, v in addresses.items()]}}}
        settings = dict(osmh_updates_enabled='true')
        with self.assertRaises(WifError):
            infrastructure.verify_osmh_enrollment({}, {}, None, settings)
        expected = ['os-source', *ksplice.values()]
        for status, group, sources, passed in [
                ('NORMAL', 'group', expected, True), ('UNREACHABLE', 'group', expected, False),
                ('NORMAL', 'other', expected, False), ('NORMAL', None, expected, False),
                ('NORMAL', 'group', [*expected, 'caddy-source'], False),
                ('NORMAL', 'group', ['os-source'], False)]:
            api = Mock()
            api.get_managed_instance.return_value.data = NS(status=status,
                managed_instance_group=NS(id=group) if group else None,
                software_sources=[NS(id=s) for s in sources])
            custom = NS(software_source_type='CUSTOM', is_automatically_updated=True,
                is_auto_resolve_dependencies=False,
                custom_software_source_filter=NS(package_filters=[NS(filter_type='EXCLUDE', package_name_pattern='caddy*')]))
            vendors = {identifier: NS(software_source_type='VENDOR', display_name=name,
                vendor_name='ORACLE', os_family='ORACLE_LINUX_9', arch_type='AARCH64')
                for name, identifier in ksplice.items()}
            source_api = Mock()
            source_api.get_software_source.side_effect = lambda identifier: NS(data=custom if identifier=='os-source' else vendors[identifier])
            with patch.object(infrastructure.oci.os_management_hub, 'ManagedInstanceClient', return_value=api), \
                    patch.object(infrastructure.oci.os_management_hub, 'SoftwareSourceClient', return_value=source_api):
                if passed:
                    infrastructure.verify_osmh_enrollment(plan, {}, None, settings)
                    custom.is_auto_resolve_dependencies = True
                    with self.assertRaises(WifError):
                        infrastructure.verify_osmh_enrollment(plan, {}, None, settings)
                    custom.is_auto_resolve_dependencies = False
                    vendor = vendors['ksplice-userspace']
                    for field, value in [('display_name','caddy-copr'),('software_source_type','THIRD_PARTY'),
                                         ('vendor_name','OTHER'),('os_family','ORACLE_LINUX_8'),('arch_type','X86_64')]:
                        original = getattr(vendor, field)
                        setattr(vendor, field, value)
                        with self.assertRaises(WifError):
                            infrastructure.verify_osmh_enrollment(plan, {}, None, settings)
                        setattr(vendor, field, original)
                else:
                    with self.assertRaises(WifError):
                        infrastructure.verify_osmh_enrollment(plan, {}, None, settings)

    def test_client_reads_ephemeral_profile(self):
        """Verify client reads ephemeral profile."""
        with tempfile.TemporaryDirectory() as root:
            key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            key_file, token_file = Path(root) / 'key', Path(root) / 'token'
            key_file.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
            token_file.write_text('test-token')
            config = dict(key_file=str(key_file), security_token_file=str(token_file))
            with patch.object(infrastructure.oci.config, 'from_file', return_value=config), patch.object(infrastructure.oci.auth.signers, 'SecurityTokenSigner') as signer:
                self.assertEqual(infrastructure.client({'OCI_CONFIG_FILE': str(Path(root) / 'config')})[0], config)
                self.assertEqual(signer.call_args.args[0], 'test-token')

    # Value: protects=OSMH configuration reaches Terraform without changing plan/apply boundaries;
    # fails_when=enabled flags or schedule values are dropped from TF_VAR forwarding;
    # why_new=the previous run test used only disabled defaults; seam=none;
    # no_claim=Terraform provider acceptance and live registration remain rollout checks.
    def test_plan_is_read_only_and_apply_uses_saved_plan_and_private_outputs(self):
        """Verify plan is read only and apply uses saved plan and private outputs."""
        osmh_values = dict(OCI_OSMH_ENABLED='true', OCI_OSMH_REGISTER_INSTANCE='true',
                           OCI_OSMH_UPDATES_ENABLED='false', OCI_OSMH_UPDATE_START='2030-01-01T06:17:00Z',
                           OCI_OSMH_UPDATE_RECURRING_RULE='FREQ=WEEKLY;INTERVAL=1',
                           OCI_OSMH_UPDATE_HOUR_UTC='6', OCI_OSMH_UPDATE_MINUTE_UTC='17')
        for operation, enabled in (('plan', False), ('apply', False), ('plan', True)):
            selected = dict(osmh_values, OCI_OSMH_UPDATES_ENABLED=str(enabled).lower())
            with tempfile.TemporaryDirectory() as temporary:
                root, work = Path(temporary) / 'source', Path(temporary) / 'work'
                module = root / 'infra' / 'application'
                module.mkdir(parents=True); work.mkdir(); (root / 'scripts').mkdir()
                (module / 'main.tf').write_text('test')
                for name in ('vm_deploy.py', 'host_security_status.py', 'install_security_tools.sh', 'build_host_caddy.py', 'home_movies_security.py', 'host_reboot_guard.py'):
                    (root / 'scripts' / name).write_text('test')
                (root / 'tools' / 'caddy').mkdir(parents=True)
                (root / 'security').mkdir()
                (root / 'security' / 'platform.json').write_text('{}')
                identity, storage = Mock(), Mock()
                identity.get_compartment.return_value.data = NS(name='test-home', lifecycle_state='ACTIVE')
                storage.get_namespace.return_value.data = 'test-namespace'
                calls = []
                def terraform(module, args, env):
                    """Simulate Terraform outputs and state transitions without provisioning resources."""
                    calls.append((module, args, env))
                    if args[:2] == ['show', '-json']:
                        return json.dumps({'resource_changes': [{'mode': 'managed', 'change': {'actions': ['create']}}]}).encode()
                    if args == ['output', '-json']:
                        return json.dumps({'instance_ocid': {'value': 'test-instance'}, 'runtime_secret_ocid': {'value': 'test-secret'}}).encode()
                    return b''
                with patch.object(infrastructure, 'mask'), patch.object(infrastructure, 'client', return_value=({}, Mock())), \
                        patch.object(infrastructure.oci.identity, 'IdentityClient', return_value=identity), \
                        patch.object(infrastructure.oci.object_storage, 'ObjectStorageClient', return_value=storage), \
                        patch.object(infrastructure, 'bucket_exists', return_value=True), \
                        patch.object(infrastructure, 'read_metadata', return_value=METADATA), \
                        patch.object(infrastructure, 'terraform', side_effect=terraform), \
                        patch.object(infrastructure, 'verify_osmh_enrollment'):
                    self.assertEqual(infrastructure.run(dict(ENV, **selected), root, work, operation)['creates'], 1)
                self.assertTrue((work / 'scripts' / 'vm_deploy.py').exists())
                backend = json.loads((work / 'backend.json').read_text())
                self.assertEqual(backend['key'], 'application/terraform.tfstate')
                self.assertEqual(backend['auth'], 'SecurityToken')
                self.assertEqual((work / 'backend.json').stat().st_mode & 0o777, 0o600)
                self.assertEqual(calls[0][2]['TF_VAR_runtime_dynamic_group_ocid'], 'test-group')
                for environment_name, value in selected.items():
                    if enabled and environment_name in ('OCI_OSMH_UPDATE_START', 'OCI_OSMH_UPDATE_HOUR_UTC', 'OCI_OSMH_UPDATE_MINUTE_UTC', 'OCI_OSMH_UPDATE_RECURRING_RULE'):
                        continue
                    self.assertEqual(calls[0][2]['TF_VAR_' + environment_name.removeprefix('OCI_').lower()], value)
                self.assertEqual(json.loads(calls[0][2]['TF_VAR_bastion_client_cidrs']),
                                 ['192.0.2.1/32', '198.51.100.0/23', '203.0.112.0/20'])
                self.assertNotIn('TF_VAR_PASSWORD_HASH', calls[0][2])
                if enabled:
                    stamp = calls[0][2]['TF_VAR_osmh_update_start']
                    self.assertTrue(stamp.endswith('Z'))  # Terraform's RFC3339 UTC guard rejects +00:00.
                    self.assertEqual(calls[0][2]['TF_VAR_osmh_update_minute_utc'], '15')
                    self.assertEqual(calls[0][2]['TF_VAR_osmh_update_recurring_rule'], 'FREQ=DAILY;INTERVAL=1')
                if operation == 'plan':
                    storage.put_object.assert_not_called()
                    self.assertFalse(any(args[0] == 'apply' for _, args, _ in calls))
                else:
                    self.assertTrue(any(args == ['apply', '-input=false', '-no-color', 'review.tfplan'] for _, args, _ in calls))
                    saved = storage.put_object.call_args
                    self.assertEqual(saved.args[2], 'application/outputs.json')
                    self.assertEqual(json.loads(saved.args[3])['compartment_ocid'], 'test-compartment')

    def test_destination_and_foundation_mismatches_prevent_terraform(self):
        """Verify destination and foundation mismatches prevent terraform."""
        for failure in ('name', 'bucket', 'metadata'):
            identity, storage = Mock(), Mock()
            identity.get_compartment.return_value.data = NS(name='other' if failure == 'name' else 'test-home', lifecycle_state='ACTIVE')
            storage.get_namespace.return_value.data = 'test-namespace'
            with patch.object(infrastructure, 'mask'), patch.object(infrastructure, 'client', return_value=({}, Mock())), \
                    patch.object(infrastructure.oci.identity, 'IdentityClient', return_value=identity), \
                    patch.object(infrastructure.oci.object_storage, 'ObjectStorageClient', return_value=storage), \
                    patch.object(infrastructure, 'bucket_exists', return_value=failure != 'bucket'), \
                    patch.object(infrastructure, 'read_metadata', return_value={} if failure == 'metadata' else METADATA), \
                    patch.object(infrastructure, 'terraform') as terraform, self.assertRaises(WifError):
                infrastructure.run(ENV, Path('/test'), Path('/test'), 'plan')
            terraform.assert_not_called()

    def test_main_guards_cleanup_and_sanitized_failure(self):
        """Verify main guards cleanup and sanitized failure."""
        with tempfile.TemporaryDirectory() as root:
            env = dict(ENV, RUNNER_TEMP=root, GITHUB_ACTIONS='true', RUNNER_ENVIRONMENT='github-hosted',
                       HM_GITHUB_ENVIRONMENT='homemovies-infrastructure', ENABLE_HOME_MOVIES_APPLICATION_INFRA='true',
                       HOME_MOVIES_APPLICATION_OPERATION='plan', GITHUB_EVENT_NAME='push', GITHUB_REF='refs/heads/test')
            for change in ({'HM_GITHUB_ENVIRONMENT': 'wrong'}, {'GITHUB_EVENT_NAME': 'pull_request'}, {'HOME_MOVIES_APPLICATION_OPERATION': 'destroy'}):
                with patch.dict(os.environ, dict(env, **change), clear=True), patch('builtins.print'), patch.object(infrastructure, 'run') as run:
                    self.assertEqual(infrastructure.main(), 1); run.assert_not_called()
            for failed in (False, True):
                with patch.dict(os.environ, env, clear=True), patch.object(infrastructure, 'run') as run, patch('builtins.print') as log:
                    run.return_value = {'creates': 1}
                    if failed: run.side_effect = RuntimeError('<private-output>')
                    self.assertEqual(infrastructure.main(), 1 if failed else 0)
                    self.assertNotIn('<private-output>', log.call_args.args[0])
                self.assertEqual(list(Path(root).iterdir()), [])
