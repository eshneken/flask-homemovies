# Security audit — 18 December 2026

## Decision and scope

**Review and deploy the prepared fixes; do not consider the environment vulnerability-free.**
The application image and host Caddy contain fixable serious package findings.
Updated ARM64 artifacts reduce them without changing the deployment topology.
Some Debian findings and upstream Go dependencies remain unpatched. Vendor tooling
and OCI monitoring's bundled Ruby require separate follow-up. No exploit was run
against production and package presence is not evidence of exploitability.

Repository: `eshneken/flask-homemovies`, implementation branch
`codex/security-maintenance`. The original deployed release digest is recorded in
`security/platform.json`. Findings below describe the observed deployment and
locally verified candidate, not a deployed remediation. The actual VM, IAM, NSGs,
security lists, Bastion, OSMH, disk, kernels, trust stores, services and TLS were
inspected read-only. Private raw state, identifiers, addresses, hostnames, credentials
and SSH output remain in ignored local storage. Public machine-readable results
are in [the audit inventory](../security/audit-2026-12-18.json) and
[package findings](../security/audit-2026-12-18.csv).

## Priorities

| Priority | Finding and applicability | Fix / disposition |
| --- | --- | --- |
| High, next OSMH cycle | Oracle RPM snapshot contains pending libxml2 fixes (five CVEs across libxml2/python3-libxml2). Kernel/tooling matches require running-versus-installed interpretation. | Existing OSMH job should install vendor errata overnight; verify the next job and rescan. No manual daytime update or reboot performed. |
| High | Deployed Python image: 72 high package occurrences, including 21 with fix metadata. Old crypto/pyOpenSSL/urllib3 and Debian security revisions are present; actual vulnerable API use varies. | Fresh base/package rebuild, supported Python, hashed dependency updates, remove unused installer from runtime. Candidate: 51 high occurrences, all without supported distro fixes. Deployment approval pending. |
| High | Host Caddy 2.11.7 embeds Go 1.26.7 and vulnerable x/net, go-jose and compression libraries; internet-facing reverse proxy warrants priority even though not every affected protocol/API is configured. | Reviewed Caddy 2.11.9 + Go 1.26.12 build, updated modules and fallback roots; 16 → 1 high occurrences. Native installer preserves service/TLS/ownership/SELinux and rolls back a failed restart. Not installed. |
| High, vendor review | OCI unified-monitoring-agent 2.9.37 embeds running Ruby 3.3.13. Ruby's November advisories affect this upstream version. RPM changelog provides no backport evidence; cached Oracle repositories offer no replacement for this command-line-installed vendor package. The application compartment has no OCI log groups; custom log forwarding is not configured by this repository. | Obtain an Oracle-supported monitoring-agent update/backport confirmation, or separately approve disabling an unused Custom Logs Monitoring plugin. Do not replace Ruby inside a vendor package. Reachability through actual log/filter configuration remains unproven. |
| High, tooling | Official Terraform/OCI provider executables contain flagged embedded Go modules. Provider 8.29.0 has 28 high embedded-library findings. | CLI updated to latest stable 1.17.3 with reviewed checksums; it too retains 7 high occurrences. Signed provider 9.16.0 reduces its high occurrences to seven; all module tests and a read-only live-state plan pass with zero changes. Provider 10.0.0 was also scanned and offered no further serious reduction. Trivy retains eight high embedded-Go occurrences; all three vendor tools await further signed releases. No unsigned local provider/checksum bypass. Daily executable scans retain unresolved findings as warnings when no compatible vendor fix exists. |
| High, operational control | Existing reboot schedule used a UTC window and could reboot after 05:00 Eastern; last observed boot was 05:04 Eastern. An asynchronous cloud reboot request cannot enforce a clock check at actual execution. | Fixed native root guard checks actual [02:00,05:00) Eastern immediately before reboot; DNF detection, lock and service checks. OSMH remains sole updater. Existing GitHub workflow change must not become active until helper rollout is approved and complete. |
| Medium | No boot-volume backup found; independent B2 media backup/retention and restore evidence unavailable. SQLite contains disposable credentials, not media. | Confirm independent media retention and restore a non-sensitive sample. Separately review backup costs before enabling OCI backups. Rebuild VM via IaC; prefer invalidating token DB over restoring revoked tokens. |
| Medium | Existing three GitHub environments lacked branch restrictions/reviewers; free security controls were disabled; push-triggered infra/app paths could apply/deploy. | Alerts, security updates, secret scanning/push protection enabled. Staged workflow main-only/manual deploy/apply gates; settings script proposes main-only environments + production reviewer, awaiting approval. |
| Medium | Public login could create unbounded QR rows and repeatedly compute password hashes across Gunicorn workers. | Persistent SQLite fixed-key budgets (30 login-page and 20 password checks/minute), Retry-After and concurrency/expiry tests. Shared-account budget can temporarily throttle legitimate users under attack; no spoofable client-IP trust. Candidate only. |
| Low | Third-party browser player loaded from a CDN; missing framing restrictions; unused installer/build components increase exposure. | Locally serve supported Video.js v8 with SHA512 lock integrity; DENY/frame-ancestors/base/object restrictions, production HSTS; no Node/pip/compiler final app runtime. |
| Low / hardening | Caddy service retains vendor capability settings, including NET_ADMIN. No verified compromise path demonstrated. | Preserve current service compatibility in this change; review removal/capability bounding after staging QUIC/socket behavior. Public HTTP retained for redirects/ACME. |

No critical package findings were present in the initial production application or
Caddy scans. Counts are **package/advisory occurrences**, not independent exploitable
issues. Caddy's initial 16 high occurrences represent 12 unique IDs; the app's 72
represent 29. Medium/low/unknown results remain in machine reports; no exception
scanner suppression hides them. The explicit, freshly verified no-fix allowance
affects gating rather than detection or reporting. Build stages and tools are counted
separately and must not be summed as unique production vulnerabilities.

## Image and artifact scan results

Trivy 0.77.0, production architecture linux/arm64, fresh vendor advisory DB.
All final images/stages have zero fixable high/critical occurrences. Unfixed
findings remain visible; these results are not clean scans.

| Artifact | Critical | High | Medium | Low | Unknown |
| --- | ---: | ---: | ---: | ---: | ---: |
| Actual deployed app before | 0 | 72 | 124 | 93 | 17 |
| Candidate app runtime | 0 | 51 | 66 | 68 | 17 |
| Shared Python base stage | 0 | 51 | 66 | 68 | 17 |
| Player fetch stage (Python, no Node) | 0 | 51 | 66 | 68 | 17 |
| Actual host Caddy before | 0 | 16 | 21 | 1 | 1 |
| Candidate Caddy scratch artifact | 0 | 1 | 5 | 0 | 0 |
| Caddy Go builder stage | 0 | 101 | 261 | 254 | 46 |
| Latest CLI + reviewed OCI provider v9 + scanner binaries | 0 | 22 | 0 | 0 | 2 |

The Go builder uses a supported Debian trixie image, current package upgrades,
and removes unnecessary C toolchains, kernel headers and SSH before compilation.
The final Caddy artifact contains only the binary; its builder is disposable and
has no production credentials. Remaining build-stage OS findings have no supported
package fix in current metadata. The tool binary row has library-level fixes,
but the latest official compatible signed releases do not incorporate all of them.
No custom unsigned provider or checksum override was introduced. Per-package
versions, all severities and report digests are retained in the JSON/CSV inventory.
No separate database/backup/ingress images are deployed.

## Actual Oracle Linux RPM inventory

A consistent SQLite RPM database backup was read through an expiring Bastion
session, scanned privately and its temporary VM files deleted automatically.
Trivy recognized Oracle Linux 9.9 and inventoried 817 package records (810 OS
packages assessed). Vendor-aware results: **0 critical, 484 high, 5 medium**
package occurrences, representing 84 distinct high IDs. Raw matches remain in
the CSV; they are not equivalent to 484 exploitable running-host vulnerabilities.

- **10 high occurrences / five CVEs** are libxml2 and python3-libxml2
  CVE-2026-137067/137068/137072/137073/137075. Installed
  `2.9.13-18.el9_9.1`, fixed `2.9.13-18.el9_9.2`; Oracle security updates are
  available for the next existing OSMH window. This audit does not claim those
  updates are already installed. Review the next OSMH transaction and rescan.
- **176 high occurrences** concern the retained prior UEK `.7` kernel/modules,
  fixed by the already-running `.7.1` or newer package. They matter if that older
  rollback kernel is booted. Do not remove the only fallback before validating a
  newer kernel and recovery plan; do not use an old kernel as a security rollback
  without assessing its exposure.
- **Eight high occurrences** are CVE-2026-145930 against the on-disk `.7.1`
  kernel/modules. The actual running kernel is already patched by Ksplice to
  effective `.7.2`, verified with the applied patch record. OSMH should still
  install the `.7.2` packages so subsequent boots have the fix.
- **290 high and five medium occurrences** are Oracle RHCK source-package
  matches on installed headers/kernel-tools/perf bindings. The VM runs UEK, not
  RHCK. Most describe kernel execution paths, so header/tool matches do not prove
  those RHCK kernel defects execute here; retain the findings and install the
  available Oracle tool/header updates through OSMH rather than hiding them.

The installed Oracle system Python/crypto packages did not produce additional
high matches in this vendor-aware OS scan. This does not cover every vendor agent's
embedded language packages: the separately observed Ruby issue remains open.

## Versions and CVEs

| Component | Observed deployment / operator tool | Reviewed candidate |
| --- | --- | --- |
| App Python | 3.12.16 | 3.12.16, fresh pinned Debian trixie base |
| Flask / Gunicorn / B2SDK | 3.1.3 / 26.2.0 / 2.13.1 | Same supported versions |
| OCI Python SDK | 2.168.2 | 2.195.0 |
| cryptography | 46.0.7 | 50.0.2; security-required major library upgrade, tested with SDK |
| pyOpenSSL | 25.3.0 | 26.5.1 |
| urllib3 | 2.7.0 | 2.8.1 |
| certifi | Incident-safe deployed store verified | 2026.11.20 locked |
| pip | Deployed installer vendoring present | 26.3.1 verified bootstrap; no installer retained in final image |
| glibc | 2.41-12+deb13u4 | 2.41-12+deb13u6 |
| OpenSSL image | 3.5.7-1~deb13u3 | 3.5.10-1~deb13u1 |
| Caddy / embedded Go | 2.11.7 / 1.26.7 | 2.11.9 / 1.26.12 |
| Caddy x/net / go-jose v4 | 0.59.0 / 4.1.5 | 0.64.0 / 4.1.6 |
| Caddy compress | 1.20.1 | 1.20.2 |
| Video.js browser | 8.10.0 CDN | Supported v8 8.24.2, locked and locally served |
| Terraform CLI / OCI provider | CLI 1.15.9 audited; provider 8.29.0 | CLI 1.17.3 / compatible provider 9.16.0 |
| Trivy / audit tooling | Previously absent | 0.77.0 / pip-audit 2.10.1 / uv 0.14.0 |

Prepared image fixes cover the system-package instances of CVE-2026-136270 (glibc), CVE-2026-107494 and
CVE-2026-124709 (OpenSSL), CVE-2026-124851 (zstd), CVE-2026-150246 (shadow),
CVE-2026-85091 (zlib), CVE-2026-69247 / CVE-2026-69249 /
GHSA-537c-gmf6-5ccf (cryptography), CVE-2026-27459 (pyOpenSSL),
and CVE-2026-97687 / CVE-2026-97689 (urllib3). Removed installer-only inventories
also eliminate msgpack CVE-2026-114613 / GHSA-6v7p-g79w-8964 and setuptools
CVE-2025-47273 detections; these were vendored installer metadata, not proof the
application invoked the vulnerable installer functions. Python requirements are
fully resolved with hashes, including production, test, WIF and audit environments.

Prepared Caddy fixes cover CVE-2026-116587 in go-jose v4, CVE-2026-116591 in
compress, CVE-2026-78661/78669/97044/97047 in x/net, and Go stdlib
CVE-2026-111943/78667/78669/97031/97044/97047/97048/97049/97053. The remaining
CVE-2026-116587 is in **go-jose v3.0.5**, for which upstream lists no v3 fix;
updating v4 does not fix that independent module path. Do not edit module metadata
to pretend it is patched. Reverse-proxy DoS advisories deserve attention, while
unused JOSE/JWK parsing paths need reachability confirmation.

Primary references: [Debian glibc](https://security-tracker.debian.org/tracker/CVE-2026-136270),
[Debian OpenSSL](https://security-tracker.debian.org/tracker/source-package/openssl),
[pyOpenSSL](https://github.com/advisories/GHSA-5pwr-322w-8jr4),
[urllib3](https://github.com/advisories/GHSA-8988-9cw3-xx77),
[Go reverse-proxy advisory](https://pkg.go.dev/vuln/GO-2026-7052),
[Go JOSE upstream](https://github.com/go-jose/go-jose/security/advisories/GHSA-mgcc-cww5-fp2q),
[Ruby upstream](https://www.ruby-lang.org/en/news/2026/11/18/multiple-vulnerabilities-in-regexp-and-string/),
[Oracle monitoring-agent updates](https://docs.oracle.com/en-us/iaas/Content/Monitoring/Tasks/install-agent.htm).

## Embedded OpenSSL: independent of the system package

The real final wheel reports **cryptography 50.0.2 / embedded OpenSSL 4.0.3**,
while Python's stdlib TLS uses the patched **system OpenSSL 3.5.10**. Updating the
system library does not replace the wheel's embedded copy. Daily scans now record
both versions for the actual deployed image and candidate.

OpenSSL's [4.0 advisory index](https://www.openssl-library.org/news/vulnerabilities-4.0/)
lists moderate/low issues fixed in 4.0.4, including ECH, oversized ASN.1 and QUIC
paths. Those features are not configured by this application: Caddy provides TLS
using Go, and application HTTP clients do not enable OpenSSL ECH or QUIC. No
untrusted large-DER upload path was found. This is contextual review, not proof
that every upstream low/moderate issue is unreachable.

The current OCI SDK 2.195.0 declares `cryptography<51`; latest cryptography 51.0.1
therefore cannot be substituted without violating its supported dependency range.
This SDK-bound residual is retained for follow-up, without claiming the wheel's
OpenSSL is fully current. Monitor SDK/cryptography updates and review the embedded
version artifacts; do not override the SDK constraint to make a scanner clean.
These manual upstream findings are additional to the Trivy package counts above.

## Remaining Debian findings: contextual review, no suppression

The candidate retains 14 unique high IDs across 51 package occurrences with no
fixed Debian 13 package in the current scanner database. Daily rebuilding will
pick up supported backports when available. Do not install packages from Debian
unstable into production just to alter a scanner result.

| IDs / source | Applicability in this deployment |
| --- | --- |
| CVE-2026-76642, 78408, 78409, 78410 / [util-linux](https://security-tracker.debian.org/tracker/source-package/util-linux) | Privileged mount/nsenter paths; app is UID10001 with all capabilities dropped, no-new-privileges and read-only rootfs. No application mount invocation found. Retain findings. |
| CVE-2026-91094 / [dpkg](https://security-tracker.debian.org/tracker/CVE-2026-91094) | Malicious quilt source-package unpacking; runtime does not install/unpack source packages. Build trust remains a separate boundary. |
| CVE-2026-54369 / [acl](https://security-tracker.debian.org/tracker/CVE-2026-54369) | Privileged pathname ACL operations; no app ACL-changing call found, privilege prerequisites restricted. |
| CVE-2026-146838 / [glibc](https://security-tracker.debian.org/tracker/CVE-2026-146838) | CP1255/yi_US conversion sizing; app uses normal UTF-8. No attacker-controlled locale selection demonstrated. |
| CVE-2025-69720 / [ncurses](https://security-tracker.debian.org/tracker/CVE-2025-69720) | infocmp CLI parsing; application does not run this tool. Source-package matching also flags associated libraries. |
| CVE-2026-119373,119374,119379,119586 / [SQLite](https://security-tracker.debian.org/tracker/source-package/sqlite3) | FTS5/corrupted index, session changesets and CLI .recover. App uses fixed parameterized SQL, no FTS/session-extension or CLI use, no uploaded database. SQLite is used in production, so preserve integrity checks and track supported fixes. |
| CVE-2026-16742 / [systemd](https://security-tracker.debian.org/tracker/CVE-2026-16742) | systemd-homed-managed user prerequisite; container does not run systemd/homed, only library packages detected. |
| CVE-2026-9538 / Perl Archive::Tar | App does not invoke Perl/tar parsing; Debian fix deferred. Library/package presence remains reported. |

These are bounded source/runtime observations, not penetration-test proofs of
unreachability. Low/medium/unknown findings and vendor-tool findings are detailed
in the CSV; scanner severity differs from vendor distribution priority.

## Live host, trust, IAM and exposure

Oracle Linux **9.9**, A1.Flex ARM64, one private VM. Source platform image is the
reviewed Oracle Linux 9.8 ARM64 September image; OSMH has advanced installed
packages. Running/on-disk newest UEK: **6.12.0-209.119.7.1.el9uek.aarch64**;
Ksplice effective kernel: **6.12.0-209.119.7.2.el9uek**. CVE-2026-98432 fix is in
the installed RPM changelog, consistent with the
[Oracle CVE record](https://linux.oracle.com/cve/CVE-2026-98432.html) and
[Oracle erratum](https://linux.oracle.com/errata/ELSA-2026-500397.html); Ksplice
has applied CVE-2026-145930. `uname` alone
would misclassify the livepatched host. OSMH reboot-required=false and
`dnf needs-restarting -r` returned 0. Oracle distro Python 3.9.25 and Perl 5.32.1
are vendor-supported package streams: upstream version age alone is insufficient
to declare them unpatched. Oracle Linux backport/errata metadata is authoritative.

Host OpenSSL **3.5.10-1.0.1.ksplice1.el9_9**, Oracle Cloud Agent **1.65.0-8**,
Podman **5.8.5-6.0.1.el9_9**, Ksplice **2.1.8**. Cached vendor advisories available
include UEK ELSA-2026-500751, libxml2 ELSA-2026-117416, and RHCK headers/tools
ELSA-2026-117765; not every CVE in a multi-architecture bundle applies to the
running ARM64 UEK. OSMH remains responsible for normal packages; Oracle's own
Cloud Agent plugin updater remains responsible for its vendor bundles.

OSMH status NORMAL, exact one custom filtered OS source plus two native Oracle
Ksplice sources, exact one-VM UPDATE_ALL job. Last observed next execution:
**19 December 2026 08:00 UTC / 03:00 EST**. The staged controller changes the future
schedule to **02:15 Eastern**, with 03:15 spring-transition fallback. This change
is **not applied**. No dnf-automatic package, service or timer is introduced.
Reboots will be guarded at native execution time, not merely GitHub submission.

Host and deployed container system, certifi and pip trust stores exclude the
AAA Certificate Services and emSign ECC Root CA-G3 roots implicated by the
[Python incident](https://discuss.python.org/t/109576). No deployed CA remediation
is needed for those roots today. Caddy's fallback root module is separately updated.
Local operator `.venv-security` was actually still vulnerable and has now been
updated to the reviewed locks. The separate B2 venv had a broken removed Python3.14
interpreter; it was backed up locally and recreated with the locked app dependencies.
Local project venv stdlib TLS originally inherited an outdated laptop system CA
bundle. Per-venv sitecustomize now selects that venv's updated certifi bundle for
SSL_CERT_FILE when unset; all direct venv tests pass without a TLS verification
bypass. The B2/audit interpreters are Python 3.12.16. The laptop's global trust
store remains outside this project's remediation and should be updated separately.

Verified network controls: IMDSv1 disabled, no public VM IP; public NLB TCP80/443
only, 8080 health private; database/token store not exposed. Subnet security lists
have no public ingress. Bastion has three configured approved source CIDRs matching
the protected Actions variable; SSH is allowed only from its private endpoint,
with one-hour operator sessions. Host firewall and container loopback bindings
retain the existing constraints. No extra administrative service is exposed.
No CIDR hardcoding or new network rules are needed in this PR.

Live IAM has scoped project automation, exact-VM runtime dynamic group, one-secret
condition and self-only OSMH access. Dedicated infrastructure/deployment users are
not in Administrators and have one project group each. No tenancy-wide manage-all
was found. Existing privileged CI authority is guarded by main/environment claims;
remaining environment settings require approval. No credentials were discovered
by the repository secret scan, and GitHub reports zero open secret alerts. This
is not a claim that all historical or out-of-repository secrets have been audited.

## Health, validation and deployment boundary

Live `/health` returned 200 over TLS1.3; certificate expires **7 March 2027
11:32 UTC**. Caddy/home-movies active, SELinux Enforcing, system crypto policy
DEFAULT, FIPS disabled. Root free ~13.6 GiB, /boot ~1.2 GiB. Existing service
restart and recovery configuration was inspected; no reboot, service restart or
production package update was performed for this audit.

Local validation: 140 unit tests at 96.01% coverage, 23 Terraform tests across all
three modules, a read-only live-state provider-compatibility plan with zero changes,
validation/fmt, actionlint, public-file checks, ARM64 application/Caddy fresh
builds, final-container health/local-assets/authorization smoke, dependency audits,
Trivy source/config/secret scans, every build stage, binary scans and SBOMs.
Final exact counts and CI links are recorded in the machine inventory and PR.
The local player build used an existing official upstream archive verified against
the lock's exact SHA512 because fresh registry downloads encountered strict TLS/
proxy errors; CI must validate the fresh upstream fetch. No insecure TLS flags.

**Implemented locally:** reviewed manifests/locks, source hardening, Dependabot,
CodeQL/dependency review, daily draft-PR automation, immutable digest scans,
SBOM/provenance, OSMH scheduling/reboot guards, IaC/bootstrap and runbooks.
**Enabled on GitHub:** free alerts/security updates/secret scanning/push protection.
**Not deployed:** app/Caddy fixes, native host scripts, new schedule, IaC changes,
production environment restrictions or reviewer settings. No paid service enabled.

Before approval, outstanding validation includes actual installation of the native
helpers, an approved real OSMH transaction exercising the DNF hook, actual next
Eastern execution after alignment, final published digest scan, production login/
media/share behavior after deployment, and overnight reboot/recovery. B2 independent
backup restore, full vendor agent dependency inventory, authenticated active
penetration testing and production execution using the new OCI provider remain untested. Worker
replacement/OKE tests are not applicable and no VM replacement was attempted.

Follow [the step-by-step rollout and recovery runbook](security-maintenance.md).

The Codex Security source-review report is a separate local workbench artifact.
Its native completion warns the directory changed while review/implementation
proceeded, so it is snapshot evidence and does not certify the final commit.
Current-commit CI and final artifact scans provide the implementation validation.
No independent reviewer or Daybreak supplemental scan was used. Usage totals were
still provisional at completion and account allowance was not observed.


## Owner-approved handling of no-fix findings

The owner explicitly directed that unavailable upstream fixes must not block
progress. These findings remain in the CSV, SBOMs, GitHub warnings and all counts;
CI does not label them clean. The go-jose v3 dependency-review allowance is exact,
version-scoped and freshly revalidated against upstream; it expires automatically
when a compatible release/fix appears, and does not permit an unpatched v4 module.
Incomplete scans, newly introduced serious regressions and available compatible
fixes remain blocking. No production change was authorized by this policy update.
