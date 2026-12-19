# Security maintenance and rollout

This project runs one private Oracle Linux 9 ARM64 VM, host Caddy, and one
non-root Podman Python application. Media resides in private B2; SQLite stores
expiring authentication/share tokens. There is no OKE, database server, Node
runtime, migration container, backup container, or load-balancer ingress controller.
OCI manages the network load balancer. Do not replace this architecture to patch it.

**Implementation is separate from deployment.** Security PRs never merge or deploy
automatically. Infrastructure applies, host binary/service changes, and application
deployments require operator approval. Existing OSMH owns all host package updates;
this project deliberately does not install or configure dnf-automatic. See the
[dated audit](security-audit-2026-12-18.md) for live evidence and limitations.

## Automated checks

| Control | Schedule / behavior |
| --- | --- |
| Dependabot | Daily 11:00 America/New_York, including weekends; pip, npm player, Docker, Go, Actions, all three Terraform modules |
| `security-maintenance.yml` | Daily 11:35 UTC and manual dispatch; live host observation, complete dependency/config/secret scans, ARM64 fresh builds, SBOMs, tests, verified supplemental draft PR |
| `security-checks.yml` | PR/manual/reusable build gate; all application and Caddy build stages and final artifacts scanned |
| `codeql.yml` | PR, main push, daily 11:35 UTC, manual; Python, JavaScript, Go, Actions; dependency review on PR/manual branch |
| `oci-os-maintenance.yml` | Hourly at minute 23; aligns OSMH's next run to 02:15 Eastern and conditionally requests a guarded reboot |
| OSMH | Daily OS/Ksplice updates; Eastern alignment controlled by the hourly workflow; source refresh can lag 24 hours |

GitHub scheduling is approximate. Reports distinguish incomplete scans, findings
and clean results. **Verified no-upstream-fix findings are non-blocking**, as
requested by the owner; successful CI with warnings is not a clean scan. Available
compatible serious fixes, new serious regressions, exposed credentials, unsafe
configuration and incomplete coverage still block. Pending available Oracle
security advisories keep daily maintenance actionable until the OSMH cycle applies
them. Unknown severity and vendor-binary library findings remain visible for review.

`security/unfixed-advisories.json` records the precise go-jose v3 allowance.
`scripts/unfixed_advisories.py` freshly checks the authoritative GitHub advisory
and the latest compatible Go release on each PR and daily CodeQL run. The allowance
ends if a patch or new compatible version appears, and cannot excuse an outdated
v4 sibling. API failure fails closed. Dependency review receives only this verified
allowance; Trivy reports and audit counts retain the finding. No blanket severity
filter, alert dismissal or scanner ignore file is used.

The protected observation job uses WIF and a fixed, read-only host helper. A
short-lived write-only PAR transfers a bounded report to one random object in the
existing private state bucket; it is revoked and the object/version deleted in
`finally`. No extra service or broad VM Object Storage permission is added. The
host inventory includes actual Podman image, Caddy embedded modules, RPMs, kernel,
services, local/public HTTP, SQLite integrity, disk space, and OSMH freshness.
A failed observation scans the reviewed image snapshot but marks coverage incomplete.

The audit worker has read-only GitHub permissions. It updates compatible Python
security floors and hashed locks, Docker digest pins, compatible Go fixes, pip's
bootstrap wheel and compatible patch releases of pinned tools. It builds using
fresh base pulls and package upgrades, runs the full unit suite and a final-image
smoke test, and rescans. Publication requires a measured reduction in serious
vulnerability identities with no new serious identities. The separate publisher
only applies allowlisted manifests/pins/locks, refreshes one stable draft branch,
and explicitly dispatches normal CI. It never executes code from a downloaded
patch. Overlapping Dependabot PRs defer supplemental publication.

A changed `security-rebuild.json` records the complete package-set fingerprint
and Caddy source fingerprint, allowing OS rebuild-only fixes to propose a real
PR even under unchanged tags. If that exact change already exists in main, the
workflow reports deployment pending rather than producing a duplicate PR. Major
upgrades and incompatible constraints require manual review. No-fix findings remain
visible without blocking otherwise verified remediation.

## Initial rollout: approved changes only

1. Review the PR and the audit's unresolved findings. Check every normal CI run,
   including dependency review and the fresh upstream proof for any accepted
   no-fix finding. The existing Caddy v3 advisory stays in full reports; future
   compatible fixes and vulnerable v4 versions are not waived.
2. Review the free GitHub settings plan locally:

   ```bash
   python3 scripts/configure_github_security.py
   ```

   Alerts, security updates, secret scanning and push protection were enabled
   during the audit. Remaining proposed changes enable Actions draft-PR creation,
   constrain all three environments to main and require the repository owner to
   review production deployments. After explicit authorization, run with `--apply`.
   Existing reviewers/wait timers are preserved. GitHub's PR-creation setting also
   permits reviews, but an author cannot approve its own PR and no workflow reviews
   or merges. No paid private-repository security feature is enabled.
3. Approve the merge separately. Main pushes run checks/builds; **they do not apply
   infrastructure or deploy the app**. Do not dispatch deployment yet.
4. Before host changes, establish verified [Bastion SSH](vm-maintenance.md), keep a
   recovery session available, check the currently deployed digest in
   `/etc/home-movies/image.env` privately, public `/health`, `systemctl is-active
   home-movies caddy`, `df -h / /var /boot`, `uname -r`, and `sudo dnf needs-restarting
   -r`. Record installed kernels and Ksplice effective version. Check B2 independent
   backups/retention with the storage owner. **There is no verified boot-volume
   backup; do not assume a rollback snapshot exists.** A boot-volume backup may
   incur charges and must be separately approved.
5. From a clean checkout of the approved merged commit, render the installer:

   ```bash
   python3 scripts/render_security_bundle.py --repository eshneken/flask-homemovies
   ```

   Copy only `.local/security-install/` through verified Bastion SSH to a private
   temporary directory on the VM. Use the console-generated SCP/ProxyCommand with
   host-key checking; never upload this bundle/state/secrets as public CI artifacts.
   Verify `sha256sum -c SHA256SUMS` against the trusted local manifest. Then, **after
   explicit approval for the Caddy restart**, as root:

   ```bash
   sudo install -d -m 0700 /usr/local/lib/home-movies-security
   sudo install -m 0600 caddy-source.json /usr/local/lib/home-movies-security/caddy-source.json
   sudo bash ./install_security_tools.sh
   ```

   The builder checks FIPS is disabled and at least 6 GiB container storage is free,
   downloads the commit-bound Go checksums,
   builds a pinned Go/Caddy artifact with Podman, validates the existing Caddyfile,
   preserves ownership/capabilities/SELinux, backs up the binary, and restarts Caddy.
   It rolls back a failed restart. It preserves TLS state, Caddy service/user,
   persistent storage and all host networking. Builds disable intermediate layer
   caching and remove build containers; no broad image prune deletes rollback images.
   It versionlocks the bootstrap Caddy
   RPM; future Caddy fixes require this reviewed installation again. The installer
   also installs the narrow status/reboot helpers and the DNF preflight plugin.
6. Validate `sudo /usr/local/sbin/home-movies-security-status` privately, service
   health, public HTTPS and Caddy version. Retain the existing Podman-network
   post-transaction hook. Run `sudo dnf --assumeno upgrade` to check plugin loading
   and dependency resolution; this does not exercise pre-transaction hooks. Test
   the preflight only during an approved real OSMH transaction. Do not start a
   competing manual package update during OSMH maintenance.
7. Dispatch **Home Movies application infrastructure → plan** on main. The plan
   must have no VM/storage/public-IP replacement or deletion, IMDSv1 must remain
   disabled, and the live reviewed platform image must match. The new gzip cloud-init
   is for replacement instances; existing VM metadata is intentionally ignored.
   Review and approve an apply only if needed. The existing VM receives scripts
   through step 5 without recreation.
8. After approval, dispatch **Home Movies conditional overnight reboot** with
   `operation=align-schedule`. This changes only the next future OSMH schedule,
   never installs packages or reboots. Confirm **next execution** is 02:15 Eastern
   (03:15 on the spring-forward day). Obsolete `OCI_OSMH_REBOOT_HOUR_UTC`,
   `OCI_OSMH_REBOOT_WINDOW_HOURS`, `OCI_OSMH_UPDATE_HOUR_UTC`,
   `OCI_OSMH_UPDATE_MINUTE_UTC`, and initial-start variables are not timing controls
   for this controller. Keep `OCI_OSMH_UPDATE_RECURRING_RULE=FREQ=DAILY;INTERVAL=1`.
9. Dispatch **Daily security maintenance**, initially `remediate=false`. Confirm the
   live observation, every scanner, each SBOM and reports complete. No-fix findings
   produce visible warnings. Incomplete scans and available fixes not yet installed
   remain red and actionable. Then enable draft preparation.
   If PR creation is disallowed, fix the reviewed repository setting rather than
   adding a broad PAT. Bot PRs explicitly dispatch tests, artifact scan and CodeQL.
10. Review the fresh application image's published digest scan, SBOM and provenance.
    After separate deployment approval dispatch **Build and deploy Home Movies ARM64
    application** with `deploy=true`. The production environment reviewer approves
    the job. Verify local/public health, login, media playback, share/QR expiration,
    token ownership, and the actual Podman digest. Re-run the daily scan after rollout.
11. Observe the next natural overnight OSMH patch cycle and an approved required
    reboot. Confirm successful root/child OSMH jobs, preflight log, new boot timestamp,
    services/Podman networking/TLS recovery and cleared reboot state. Do not force a
    reboot merely to test, perform daytime maintenance, or claim this was already tested.

## Overnight execution and diagnostics

OSMH remains the sole package installer; the custom DNF hook uses the existing
shared deployment lock, checks free disk (/ 2 GiB, /var 1 GiB, /boot 300 MiB),
critical services and loopback health immediately before a transaction. It holds
the lock through post-transaction hooks. There is no new OS update timer or cron.
The existing post-transaction network hook restores Podman's ports after RPM updates.

The hourly controller validates exact VM/source/job targeting, no active work,
recent successful overall patch job (26 hours), reboot-required flag and HTTPS.
It queues only a fixed native host guard. The native transient systemd unit uses
`dnf needs-restarting -r`, checks services and the deployment lock, and checks the
actual Eastern clock **again immediately before reboot**. Reboots are permitted
only 02:00 inclusive to 05:00 exclusive America/New_York; delayed jobs, daytime
startup/manual execution and missed GitHub schedules cannot bypass this. Reboot
requirements are reconsidered even if the next patch installs nothing. On spring
DST day OSMH targets 03:15; fall's repeated 01:00 hour is outside the reboot window.
A deferred reboot remains visible for the next window. Single-node reboots cause
brief downtime; both services are enabled to recover automatically. No worker
draining or multi-node strategy applies.

Useful read-only commands through Bastion:

```bash
sudo dnf history list
sudo dnf history info last
sudo dnf updateinfo list --security --available
uname -r
rpm -q kernel-uek kernel-core
sudo ksplice kernel show
sudo dnf needs-restarting -r   # 0=no reboot, 1=reboot needed; other codes are errors
systemctl is-enabled home-movies caddy
systemctl is-active home-movies caddy
systemctl list-timers --all
sudo cat /var/lib/home-movies-security/reboot.json
sudo journalctl -u home-movies-approved-reboot.service --since yesterday
sudo journalctl -u oracle-cloud-agent --since yesterday
sudo tail -n 100 /var/log/dnf.log
sudo cloud-init status --long
sudo journalctl -u cloud-final.service -b
```

After a kernel reboot, Ksplice can report a missing package list. The host
status helper refreshes it once with Oracle's list-only `uptrack-upgrade -n`
command, then checks the effective kernel again. If inventory still fails, the
workflow reports incomplete live coverage. OSMH continues to own patching.

The authoritative next update execution is in **OS Management Hub → Scheduled
jobs → home-movies-os-updates** (convert displayed zone to America/New_York).
There is deliberately no dnf-automatic timer to inspect. GitHub's next minute-23
check is best-effort; check its run history rather than assuming delivery. Disk
preflight errors, stale/failed OSMH jobs, pending reboots and unhealthy workloads
fail maintenance/observation jobs. Enable GitHub Actions failure notifications;
no paid OCI notification/monitoring service or email subscription is created.

For cloud-init failures inspect `/var/log/cloud-init-output.log` **privately**;
never upload logs that may contain configuration. Verify userdata gzip/size tests,
private package/network egress, pinned source availability and the existing Oracle
agent initialization. Do not enable IMDSv1 or replace a VM as a troubleshooting step.

## Rollback and recovery

For a failed app deployment, use the existing restricted deployment helper with
the previously recorded immutable image digest after approval; do not substitute
an unreviewed mutable tag. Preserve `/var/lib/home-movies/tokens` ownership (10001)
and the Caddy TLS directory. SQLite contains revocable credentials: prefer stopping
the service and moving aside a corrupt token DB, then restarting to invalidate all
sessions/share/QR links. Do not restore old revoked tokens from a stale backup.
The database is not a media backup. Validate B2 media retention and restore a
non-sensitive sample through the storage owner's approved recovery process.

For an incompatible Caddy release, the prior executable is
`/var/lib/home-movies-security/caddy.previous`. Record current file owner/mode and
`getcap /usr/bin/caddy`, restore the reviewed binary preserving these attributes,
run `restorecon`, validate the Caddyfile, then restart only after approval. Preserve
Caddy certificates/keys and service config. Inspect `caddy-build.json` before
re-running the installer; the binary hash prevents a stale build record skipping
restoration. Keep the RPM versionlock until a reviewed replacement contains all
embedded-library fixes. RPM version output alone is not the running Caddy version.

For an incompatible OS transaction, inspect `dnf history info ID` and Oracle
errata first. Do not blindly run `dnf history undo` across kernels, crypto or data
formats; older RPMs may be unavailable and reintroduce CVEs. Use a retained known-good
kernel at the next approved reboot if appropriate, or restore an **existing verified**
boot-volume backup under a recovery plan. Never destroy/replace storage or the VM
without explicit approval. Pause reboots via `OCI_OSMH_REBOOT_ENABLED=false`; moving
an OSMH next-run time temporarily pauses package maintenance without deleting its
Terraform resources. Reconcile any temporary schedule change with the controller.

## Extending coverage

Add every new manifest directory to `.github/dependabot.yml`, retaining daily
checks and supported major versions. Add its audit to `security_maintenance.py`,
ensure missing reports fail closed, and test a synthetic serious regression. Add
all production/support image references to scanning (the helper accepts repeated
`--image`), use the real production architecture, and review build-stage scans too.
Update `security/platform.json` when deliberately changing the reviewed OCI platform
image and protected `OCI_IMAGE_OCID` together; a mismatched live image name blocks
plans. OCI platform refreshes remain reviewed operator work, not automatic replacement.

The prebuilt Video.js bundle is SHA512-verified against the npm lock and served
locally. A transitive-only npm lock edit does **not** rebuild an upstream prebuilt
bundle: CI rejects that misleading change. Upgrade the supported Video.js release
or record the upstream blocker. The app runtime has no npm, pip, compiler or source
Go modules. The scan also executes a network-isolated, read-only application
container to inventory stdlib SSL and cryptography's separate embedded OpenSSL.
Review those artifacts against vendor advisories; a patched system libssl does
not replace an older SDK-constrained wheel bundle. Full package SBOMs and fresh advisory databases remain required.

For administrative CIDR changes use the dedicated infrastructure plan/apply
workflow and `OCI_BASTION_CLIENT_CIDRS` in `homemovies-infrastructure`; no rebuild or
VM recreation is needed. Keep HTTPS public, HTTP only for redirect/ACME, health
ports private, and verify access before removing an old CIDR. The obsolete singular
`OCI_BASTION_CLIENT_CIDR` variable is not consumed and can be deleted.


Provider 9.16.0 was selected after all module tests and a read-only plan against a
private copy of actual state showed zero changes. It fixes embedded-library
findings from v8; provider 10 offered no further serious reduction. Do not downgrade
providers after a future state-schema upgrade without reviewing the protected
state bucket's retained versions and a rollback plan. No remote state was changed
by the compatibility check.
