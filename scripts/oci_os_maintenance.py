"""Reboot only this VM, overnight, after successful OS patching requires it."""
import hashlib
import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo


def in_window(env, now):
    """Enforce [02:00,05:00) Eastern, including DST, regardless of legacy UTC vars."""
    if now.tzinfo is None:
        raise ValueError('An aware maintenance timestamp is required.')
    local = now.astimezone(ZoneInfo('America/New_York'))
    return 2 <= local.hour < 5


def window_output(env, now):
    """Skip authentication outside the maintenance window."""
    active = env.get('OCI_OSMH_UPDATES_ENABLED') == 'true' and in_window(env, now)
    with open(env['GITHUB_OUTPUT'], 'a') as stream:
        stream.write('run=' + str(active).lower() + '\n')
    return 0


def next_patch_at(now):
    """Next 02:15 Eastern, using 03:15 when spring DST removes 02:15."""
    zone = ZoneInfo('America/New_York')
    local = now.astimezone(zone)
    day = local.date()
    for _ in range(2):
        proposed = datetime.combine(day, datetime.min.time(), tzinfo=zone).replace(hour=2, minute=15)
        # Round-trip through UTC to detect a nonexistent wall-clock time.
        utc = proposed.astimezone(timezone.utc)
        if utc.astimezone(zone).hour != 2:
            proposed = proposed.replace(hour=3)
            utc = proposed.astimezone(timezone.utc)
        if utc > now:
            return utc
        day += timedelta(days=1)
    raise ValueError('Unable to compute next patch window')


def align_schedule(outputs, jobs, work, now, approved=False):
    """Keep the one OSMH job on Eastern local time; no second package updater.

    Terraform owns the job/target/content; this bounded controller owns its UTC
    recurrence/hour and next execution. It runs only during approved maintenance.
    """
    if not approved and not in_window({}, now):
        return 'schedule alignment deferred outside window'
    identifier = outputs['osmh_update_job_ocid']
    job = jobs.get_scheduled_job(identifier).data
    if (job.compartment_id != outputs['compartment_ocid'] or job.managed_instance_ids != [outputs['instance_ocid']]
            or job.managed_instance_group_ids or job.managed_compartment_ids
            or [operation.operation_type for operation in job.operations] != ['UPDATE_ALL']):
        raise ValueError('Refusing to reschedule an unexpected job')
    # Let an imminent existing run finish rather than skipping it at migration.
    if job.time_next_execution and now < job.time_next_execution < now + timedelta(hours=3):
        return 'existing update is imminent; align after it finishes'
    pending = work.list_work_requests(compartment_id=outputs['compartment_ocid'], resource_id=outputs['instance_ocid'],
        status=['ACCEPTED', 'IN_PROGRESS', 'CANCELING'], limit=1).data.items
    if pending:
        return 'host operation active; schedule alignment deferred'
    target = next_patch_at(now)
    rule = f'FREQ=DAILY;INTERVAL=1;BYHOUR={target.hour};BYMINUTE=15;BYSECOND=0'
    if job.recurring_rule == rule and job.time_next_execution == target:
        return 'Eastern patch schedule already aligned'
    import oci
    jobs.update_scheduled_job(identifier, oci.os_management_hub.models.UpdateScheduledJobDetails(
        recurring_rule=rule, time_next_execution=target))
    return 'OSMH daily patch schedule aligned to 02:15 Eastern (03:15 spring fallback)'


def healthy(hostname):
    """Verify public HTTPS without exposing a configured hostname in errors."""
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9.-]+[a-zA-Z0-9]', hostname):
        return False
    try:
        with urllib.request.urlopen('https://' + hostname + '/health', timeout=15) as response:
            return response.status == 200
    except Exception:
        return False


def maintain(env, outputs, compute, managed, jobs, work, request_reboot, now):
    """Fail closed on wrong targets, source drift, failed updates or concurrent jobs."""
    instance_id, compartment = outputs['instance_ocid'], outputs['compartment_ocid']
    target = compute.get_instance(instance_id).data
    if target.compartment_id != compartment or target.lifecycle_state != 'RUNNING':
        raise ValueError('The maintenance target is not the configured running VM.')
    if not in_window(env, now):
        return 'outside maintenance window'
    record = managed.get_managed_instance(instance_id)
    instance = record.data
    if instance.compartment_id != compartment or instance.status != 'NORMAL':
        raise ValueError('OS Management Hub instance is not active in the target compartment.')
    if not instance.is_reboot_required:
        return 'no reboot required'
    job_id = outputs['osmh_update_job_ocid']
    job = jobs.get_scheduled_job(job_id).data
    if (job.compartment_id != compartment or job.managed_instance_ids != [instance_id]
            or job.managed_instance_group_ids or job.managed_compartment_ids
            or [o.operation_type for o in job.operations] != ['UPDATE_ALL']):
        raise ValueError('The patch job must target only the configured VM and OS updates.')
    requests = work.list_work_requests(compartment_id=compartment, resource_id=instance_id,
        initiator_id=job_id, sort_by='timeCreated', sort_order='DESC', limit=1).data.items
    if not requests:
        return 'waiting for first update job'
    update = work.get_work_request(requests[0].id).data
    # OCI expands scheduled updates into nested work requests. Resolve
    # the overall execution so one successful child cannot authorize a reboot.
    seen = {requests[0].id}
    for _ in range(10):
        if update.compartment_id != compartment or update.initiator_id != job_id:
            raise ValueError('The OS update execution belongs to a different job or compartment.')
        if not update.parent_id:
            break
        if update.parent_id in seen:
            raise ValueError('The OS update execution has a cyclic parent chain.')
        seen.add(update.parent_id)
        update = work.get_work_request(update.parent_id).data
    else:
        raise ValueError('The OS update execution parent chain is too deep.')
    if update.operation_type != 'UPDATE_ALL_PACKAGES':
        raise ValueError('The overall execution must be an OS package update.')
    if update.status != 'SUCCEEDED' or not update.time_finished:
        raise ValueError('The latest OS update has not succeeded; reboot deferred.')
    age = now - update.time_finished
    max_age = timedelta(hours=26)  # This project requires daily updates; legacy variables cannot relax freshness.
    if age < timedelta(0) or age > max_age:
        raise ValueError('No recent successful OS update; reboot deferred.')
    if instance.time_last_boot and instance.time_last_boot >= update.time_finished:
        return 'already rebooted after latest update'
    pending = work.list_work_requests(compartment_id=compartment, resource_id=instance_id,
        status=['ACCEPTED', 'IN_PROGRESS', 'CANCELING'], limit=1).data.items
    if pending:
        raise ValueError('Another host operation is pending; reboot deferred.')
    if not healthy(env['APP_HOSTNAME']):
        raise ValueError('Pre-reboot HTTPS health check failed.')
    # Recheck the wall clock after API calls, and use the instance ETag to reject
    # a concurrent management change. A stable retry token prevents duplicates.
    if not in_window(env, datetime.now(timezone.utc)):
        return 'maintenance window ended'
    token = hashlib.sha256((instance_id + update.id).encode()).hexdigest()
    request_reboot(instance_id, if_match=record.headers['etag'], opc_retry_token=token)
    for _ in range(60):
        current = managed.get_managed_instance(instance_id).data
        if (current.time_last_boot and current.time_last_boot > now
                and not current.is_reboot_required and healthy(env['APP_HOSTNAME'])):
            return 'reboot completed; HTTPS healthy'
        time.sleep(20)
    raise ValueError('Reboot or post-reboot verification timed out; host guard may have deferred it.')


def queue_reboot(env, config, signer, instance_id, *, if_match, opc_retry_token):
    """Request the fixed, root-owned host guard, never an unguarded cloud reboot."""
    import oci
    managed = oci.os_management_hub.ManagedInstanceClient(config, signer=signer)
    if managed.get_managed_instance(instance_id).headers['etag'] != if_match:
        raise ValueError('Managed instance changed during reboot preflight')
    agent = oci.compute_instance_agent.ComputeInstanceAgentClient(config, signer=signer)
    models = oci.compute_instance_agent.models
    # Retry delivery within one workflow run; allow a later run to retry a
    # deferred check. The fixed transient unit and host lock prevent overlap.
    token = hashlib.sha256((opc_retry_token + env.get('GITHUB_RUN_ID', '') + env.get('GITHUB_RUN_ATTEMPT', '')).encode()).hexdigest()
    agent.create_instance_agent_command(models.CreateInstanceAgentCommandDetails(
        compartment_id=env['OCI_COMPARTMENT_OCID'], execution_time_out_in_seconds=120,
        display_name='home-movies-guarded-reboot', target=models.InstanceAgentCommandTarget(instance_id=instance_id),
        content=models.InstanceAgentCommandContent(
            source=models.InstanceAgentCommandSourceViaTextDetails(text='#!/bin/sh\nset -eu\nsudo -n /usr/local/sbin/home-movies-reboot queue\n'),
            output=models.InstanceAgentCommandOutputViaTextDetails())), opc_retry_token=token)


def main():
    """Run only from the opted-in protected main-branch maintenance workflow."""
    try:
        env = os.environ
        now = datetime.now(timezone.utc)
        if sys.argv[1:] == ['window']:
            return window_output(env, now)
        if sys.argv[1:] not in ([], ['check'], ['align-schedule']):
            raise ValueError('Choose check or align-schedule.')
        schedule_only = sys.argv[1:] == ['align-schedule']
        from oci_wif import hosted_runner, require
        from oci_application_infra import client, verify_osmh_enrollment
        import oci
        hosted_runner(env)
        if (env.get('GITHUB_REF') != 'refs/heads/main'
                or env.get('GITHUB_EVENT_NAME') not in ('schedule', 'workflow_dispatch')
                or env.get('HM_GITHUB_ENVIRONMENT') != 'homemovies-infrastructure'
                or env.get('OCI_OSMH_UPDATES_ENABLED') != 'true'):
            raise ValueError('Use the opted-in protected maintenance workflow on main.')
        if schedule_only and env.get('GITHUB_EVENT_NAME') != 'workflow_dispatch':
            raise ValueError('Schedule-only changes require an approved manual dispatch.')
        config, signer = client(env)
        storage = oci.object_storage.ObjectStorageClient(config, signer=signer)
        namespace = storage.get_namespace().data
        outputs = json.loads(storage.get_object(namespace, require(env, 'OCI_STATE_BUCKET_NAME'),
                                                 'application/outputs.json').data.content)
        if outputs['compartment_ocid'] != require(env, 'OCI_COMPARTMENT_OCID'):
            raise ValueError('Private outputs belong to a different compartment.')
        # Share the enrollment/content checks used before enabling update jobs.
        plan = {'planned_values': {'root_module': {'resources': [
            {'address': address, 'values': {'id': outputs[key]}} for address, key in [
                ('oci_core_instance.web', 'instance_ocid'),
                ('oci_os_management_hub_managed_instance_group.operating_system[0]', 'osmh_group_ocid'),
                ('oci_os_management_hub_software_source.operating_system[0]', 'osmh_source_ocid')]] + [
            {'address': f'oci_os_management_hub_software_source.vendor["{name}"]', 'values': {'id': identifier}}
            for name, identifier in outputs.get('osmh_ksplice_source_ocids', {}).items()]}}}
        verify_osmh_enrollment(plan, config, signer, {'osmh_updates_enabled': 'true'})
        jobs = oci.os_management_hub.ScheduledJobClient(config, signer=signer)
        work = oci.os_management_hub.WorkRequestClient(config, signer=signer)
        print(align_schedule(outputs, jobs, work, now, approved=schedule_only))
        if schedule_only or env.get('OCI_OSMH_REBOOT_ENABLED') != 'true':
            return 0  # Schedule alignment never initiates a reboot.
        result = maintain(env, outputs, oci.core.ComputeClient(config, signer=signer),
            oci.os_management_hub.ManagedInstanceClient(config, signer=signer), jobs, work,
            lambda *args, **kwargs: queue_reboot(env, config, signer, *args, **kwargs), now)
        print(result)
        return 0
    except Exception:
        print('OS maintenance failed; private details suppressed. Check the OCI job log.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
