"""Protected read-only live observation using a narrow installed Run Command helper."""
import datetime as dt
import json
import os
from pathlib import Path
import re
import time
import uuid
from oci_os_maintenance import healthy

import oci
from oci_application_infra import client
from oci_wif import hosted_runner, mask, require


def collect(env, config, signer):
    compartment = require(env, 'OCI_COMPARTMENT_OCID')
    instance_id = require(env, 'OCI_INSTANCE_OCID')
    mask(compartment)
    mask(instance_id)
    compute = oci.core.ComputeClient(config, signer=signer)
    instance = compute.get_instance(instance_id).data
    if instance.compartment_id != compartment or instance.lifecycle_state != 'RUNNING' or not instance.instance_options.are_legacy_imds_endpoints_disabled:
        raise RuntimeError('VM identity, state or metadata security failed')
    platform_pin = json.loads(Path('security/platform.json').read_text())
    platform_image = compute.get_image(instance.source_details.image_id).data
    if (platform_image.display_name != platform_pin['oci_image_display_name']
            or platform_image.operating_system != platform_pin['oci_os']
            or platform_image.operating_system_version != platform_pin['oci_os_version']):
        raise RuntimeError('Actual platform image differs from the reviewed pin')
    storage = oci.object_storage.ObjectStorageClient(config, signer=signer)
    namespace = storage.get_namespace().data
    bucket = require(env, 'OCI_STATE_BUCKET_NAME')
    mask(namespace)
    mask(bucket)
    outputs = json.loads(storage.get_object(namespace, bucket, 'application/outputs.json').data.content)
    if outputs['instance_ocid'] != instance_id or outputs['compartment_ocid'] != compartment:
        raise RuntimeError('Private outputs do not match the observation target')
    # Text output is truncated at 1 KiB by OCI. A short-lived, write-only PAR
    # grants access to exactly one random observation object, never Terraform
    # state. Revoke it and hard-delete the report version in finally.
    object_name = 'security-observations/' + uuid.uuid4().hex + '.json'
    par = storage.create_preauthenticated_request(namespace, bucket,
        oci.object_storage.models.CreatePreauthenticatedRequestDetails(
            name='home-movies-security-observation', access_type='ObjectWrite',
            object_name=object_name, time_expires=dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=15))).data
    output_uri = storage.base_client.endpoint + par.access_uri
    mask(output_uri)
    try:
        status = execute_observation(config, signer, instance_id, compartment, output_uri, storage, namespace, bucket, object_name)
    finally:
        try:
            storage.delete_preauthenticated_request(namespace, bucket, par.id)
        finally:
            try:
                head = storage.head_object(namespace, bucket, object_name)
                storage.delete_object(namespace, bucket, object_name, version_id=head.headers.get('version-id'))
            except oci.exceptions.ServiceError as error:
                if error.status != 404:
                    raise
    repository = 'ghcr.io/' + require(env, 'GITHUB_REPOSITORY').lower()
    image = status['image']
    if not re.fullmatch(re.escape(repository) + r'@sha256:[a-f0-9]{64}', image):
        raise RuntimeError('Unrecognized deployed image')
    managed = oci.os_management_hub.ManagedInstanceClient(config, signer=signer).get_managed_instance(instance_id).data
    if managed.status != 'NORMAL':
        raise RuntimeError('OSMH enrollment is unhealthy')
    job = oci.os_management_hub.ScheduledJobClient(config, signer=signer).get_scheduled_job(outputs['osmh_update_job_ocid']).data
    if job.managed_instance_ids != [instance_id] or job.managed_instance_group_ids or job.managed_compartment_ids or [operation.operation_type for operation in job.operations] != ['UPDATE_ALL']:
        raise RuntimeError('Unexpected OSMH patch schedule target or operation')
    work = oci.os_management_hub.WorkRequestClient(config, signer=signer)
    requests = work.list_work_requests(compartment_id=compartment, resource_id=instance_id, initiator_id=job.id, sort_by='timeCreated', sort_order='DESC', limit=1).data.items
    if not requests:
        raise RuntimeError('No OSMH patch execution to validate')
    update = work.get_work_request(requests[0].id).data
    seen = set()
    while update.parent_id:
        if update.id in seen or len(seen) >= 10:
            raise RuntimeError('Invalid OSMH execution parent chain')
        seen.add(update.id)
        update = work.get_work_request(update.parent_id).data
    status['osmh'] = {'status': managed.status, 'reboot_pending': managed.is_reboot_required,
                      'last_update_status': update.status, 'last_update_finished': str(update.time_finished),
                      'next_execution': str(job.time_next_execution), 'recurring_rule': job.recurring_rule}
    status['platform_image'] = platform_image.display_name
    Path(env['RUNNER_TEMP'], 'live-security.json').write_text(json.dumps(status, indent=2))
    # Persist sanitized evidence before making health/freshness assertions.
    if update.compartment_id != compartment or update.initiator_id != job.id or update.operation_type != 'UPDATE_ALL_PACKAGES' or update.status != 'SUCCEEDED' or not update.time_finished:
        raise RuntimeError('Latest overall OSMH update has not succeeded')
    if not all(status['services'].values()):
        raise RuntimeError('Critical services unhealthy')
    if not status.get('database_integrity_ok') or not all(status.get('http_health', {}).values()) or not healthy(require(env, 'APP_HOSTNAME')):
        raise RuntimeError('Database, local HTTP or public HTTPS health failed')
    if any(status['free_bytes'][p] < minimum for p, minimum in (('/', 2*1024**3), ('/var', 1024**3), ('/boot', 300*1024**2))):
        raise RuntimeError('Insufficient space for safe OS maintenance')
    last = update.time_finished
    age = (dt.datetime.now(dt.timezone.utc) - last).total_seconds()
    if age < 0 or age > 36 * 3600:
        raise RuntimeError('Daily OSMH patching overdue')
    if status.get('reboot_pending') and age > 24 * 3600:
        raise RuntimeError('Pending reboot overdue')
    with open(env['GITHUB_OUTPUT'], 'a') as stream:
        stream.write('image=' + image + '\n')
    print('Live IMDSv2, VM services, OSMH update freshness and deployed image validated.')


def execute_observation(config, signer, instance_id, compartment, output_uri, storage, namespace, bucket, object_name):
    """Deliver a read-only command; the installed sudo endpoint rejects arguments."""
    agent = oci.compute_instance_agent.ComputeInstanceAgentClient(config, signer=signer)
    models = oci.compute_instance_agent.models
    command = agent.create_instance_agent_command(models.CreateInstanceAgentCommandDetails(
        compartment_id=compartment, execution_time_out_in_seconds=300,
        display_name='home-movies-security-observation',
        target=models.InstanceAgentCommandTarget(instance_id=instance_id),
        content=models.InstanceAgentCommandContent(
            source=models.InstanceAgentCommandSourceViaTextDetails(text='#!/bin/sh\nset -eu\nsudo -n /usr/local/sbin/home-movies-security-status\n'),
            output=models.InstanceAgentCommandOutputViaObjectStorageUriDetails(output_uri=output_uri)))).data
    mask(command.id)
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        try:
            execution = agent.get_instance_agent_command_execution(command.id, instance_id).data
        except oci.exceptions.ServiceError as error:
            if error.status != 404:
                raise
            time.sleep(10)
            continue
        if execution.lifecycle_state == 'SUCCEEDED':
            content = storage.get_object(namespace, bucket, object_name).data.content
            if len(content) > 2 * 1024**2:
                raise RuntimeError('Observation exceeds allowed size')
            return json.loads(content)
        if execution.lifecycle_state in ('FAILED', 'TIMED_OUT', 'CANCELED'):
            raise RuntimeError('Live observation failed; installer or sudo endpoint may be missing')
        time.sleep(10)
    else:
        raise RuntimeError('Live observation timed out')


def main():
    env = os.environ
    hosted_runner(env)
    if env.get('GITHUB_REF') != 'refs/heads/main' or env.get('GITHUB_EVENT_NAME') not in ('schedule', 'workflow_dispatch') or env.get('HM_GITHUB_ENVIRONMENT') != 'homemovies-infrastructure':
        raise RuntimeError('Only protected main security maintenance may observe the host')
    config, signer = client(env)
    collect(env, config, signer)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        raise SystemExit('Live security observation incomplete; inspect private OCI command state. Raw details suppressed.') from None
