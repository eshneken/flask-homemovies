#!/usr/bin/env python3
"""Auditable scanner orchestration and bounded draft-PR preparation. No cloud writes."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SERIOUS = {'HIGH', 'CRITICAL'}
LOCKS = ('python_app/requirements', 'scripts/requirements-wif',
         'scripts/requirements-test', 'scripts/requirements-security')
ALLOWED = {p + ext for p in LOCKS for ext in ('.in', '.txt')} | {
    'python_app/Dockerfile', 'python_app/security-rebuild.json', 'python_app/requirements-bootstrap.txt',
    'tools/caddy/Dockerfile', 'tools/caddy/go.mod', 'tools/caddy/go.sum', 'security/tools.json'}


def call(args, **kwargs):
    return subprocess.run(list(map(str, args)), check=True, cwd=ROOT, **kwargs)


def read(path):
    return json.loads(Path(path).read_text())


def write(path, data):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(data, indent=2, sort_keys=True) + '\n')


def install_tool(directory):
    spec = read(ROOT / 'security/tools.json')['trivy']
    if not re.fullmatch(r'\d+\.\d+\.\d+', spec['version']):
        raise ValueError('Scanner version must be an immutable release')
    system = {'Darwin': 'macOS', 'Linux': 'Linux'}[platform.system()]
    arch = 'ARM64' if platform.machine().lower() in ('arm64', 'aarch64') else '64bit'
    flavor = system + '-' + arch
    digest = spec['sha256'][flavor]
    directory.mkdir(parents=True, exist_ok=True)
    binary = directory / 'trivy'
    # Verify every install from the pinned release checksum, including cache hits.
    archive = directory / 'trivy.tar.gz'
    url = f"https://github.com/aquasecurity/trivy/releases/download/v{spec['version']}/trivy_{spec['version']}_{flavor}.tar.gz"
    with urllib.request.urlopen(url, timeout=60) as response:
        archive.write_bytes(response.read())
    if hashlib.sha256(archive.read_bytes()).hexdigest() != digest:
        raise RuntimeError('Scanner checksum mismatch')
    with tarfile.open(archive) as package:
        member = package.getmember('trivy')
        if not member.isfile():
            raise RuntimeError('Unexpected scanner archive')
        with package.extractfile(member) as stream:
            binary.write_bytes(stream.read())
    binary.chmod(0o755)
    return binary


def install_terraform(directory):
    spec = read(ROOT / 'security/tools.json')['terraform']
    version = spec['version']
    if not re.fullmatch(r'1\.\d+\.\d+', version):
        raise ValueError('Terraform must use an immutable supported release')
    system = {'Darwin': 'darwin', 'Linux': 'linux'}[platform.system()]
    architecture = 'arm64' if platform.machine().lower() in ('aarch64', 'arm64') else 'amd64'
    flavor = system + '_' + architecture
    directory.mkdir(parents=True, exist_ok=True)
    archive = directory / 'terraform.zip'
    with urllib.request.urlopen(f'https://releases.hashicorp.com/terraform/{version}/terraform_{version}_{flavor}.zip', timeout=60) as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != spec['sha256'][flavor]:
        raise RuntimeError('Terraform checksum mismatch')
    archive.write_bytes(data)
    with zipfile.ZipFile(archive) as package:
        binary = directory / 'terraform'
        binary.write_bytes(package.read('terraform'))
    binary.chmod(0o755)
    return binary


def package_fingerprint(document):
    packages = sorted((r.get('Type', ''), p['Name'], p['Version']) for r in document.get('Results', []) for p in r.get('Packages', []))
    if not packages:
        packages = sorted((v['PkgName'], v['InstalledVersion']) for v in vulnerabilities(document))
    return hashlib.sha256(json.dumps(packages).encode()).hexdigest()


def caddy_source_fingerprint():
    return hashlib.sha256(b''.join((ROOT / 'tools/caddy' / name).read_bytes() for name in ('Dockerfile', 'go.mod', 'go.sum', 'main.go'))).hexdigest()


def refresh_tools():
    """Refresh compatible patch releases, using release-published checksums."""
    from packaging.version import Version
    path = ROOT / 'security/tools.json'
    tools = read(path)

    def fetch(url, structured=True):
        request = urllib.request.Request(url, headers={'User-Agent': 'home-movies-security'})
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.load(response) if structured else response.read().decode()

    versions = fetch('https://releases.hashicorp.com/terraform/index.json')['versions']
    old = Version(tools['terraform']['version'])
    compatible = [Version(v) for v in versions if re.fullmatch(r'\d+\.\d+\.\d+', v)
                  and Version(v).release[:2] == old.release[:2]]
    latest = max(compatible)
    if latest > old:
        hashes = dict(line.split()[::-1] for line in fetch(f'https://releases.hashicorp.com/terraform/{latest}/terraform_{latest}_SHA256SUMS', False).splitlines())
        tools['terraform'] = {'version': str(latest), 'sha256': {
            flavor: hashes[f'terraform_{latest}_{flavor}.zip'] for flavor in tools['terraform']['sha256']}}
    release = fetch('https://api.github.com/repos/aquasecurity/trivy/releases/latest')
    latest = Version(release['tag_name'].removeprefix('v'))
    old = Version(tools['trivy']['version'])
    if latest.release[:2] == old.release[:2] and latest > old:
        hashes = dict(line.split()[::-1] for line in fetch(f'https://github.com/aquasecurity/trivy/releases/download/v{latest}/trivy_{latest}_checksums.txt', False).splitlines())
        tools['trivy'] = {'version': str(latest), 'sha256': {
            flavor: hashes[f'trivy_{latest}_{flavor}.tar.gz'] for flavor in tools['trivy']['sha256']}}
    for spec in tools.values():
        if not all(re.fullmatch(r'[a-f0-9]{64}', digest) for digest in spec['sha256'].values()):
            raise RuntimeError('Invalid upstream tool checksum')
    write(path, tools)


def vulnerabilities(document):
    return [dict(v, Target=r['Target']) for r in document.get('Results', [])
            for v in r.get('Vulnerabilities', [])]


def embedded_versions(image):
    """Inspect the actual wheel's SSL, independently of the system libssl RPM/deb."""
    if not re.fullmatch(r'ghcr\.io/[a-z0-9_.-]+/[a-z0-9_.-]+@sha256:[a-f0-9]{64}|home-movies-security:candidate', image):
        raise ValueError('Require a reviewed application image')
    program = ('import json,ssl,sys,cryptography,certifi; '
        'from cryptography.hazmat.backends.openssl.backend import backend; '
        'print(json.dumps(dict(python=sys.version.split()[0], system_ssl=ssl.OPENSSL_VERSION, '
        'cryptography=cryptography.__version__, embedded_ssl=backend.openssl_version_text(), certifi=certifi.__version__)))')
    result = call(['docker', 'run', '--rm', '--network=none', '--read-only', '--cap-drop=ALL',
        '--pids-limit=64', '--memory=256m', '--entrypoint', 'python', image, '-c', program],
        capture_output=True, text=True, timeout=120)
    facts = json.loads(result.stdout)
    if set(facts) != {'python', 'system_ssl', 'cryptography', 'embedded_ssl', 'certifi'} or not all(isinstance(v, str) and len(v) < 100 for v in facts.values()):
        raise RuntimeError('Embedded-library inventory incomplete')
    return facts


def serious(document):
    return {(v['VulnerabilityID'], v['PkgName']) for v in vulnerabilities(document)
            if v['Severity'] in SERIOUS}


def redact(document):
    for result in document.get('Results', []):
        result['Secrets'] = [{key: secret[key] for key in ('RuleID', 'Category', 'Severity', 'Title', 'StartLine', 'EndLine') if key in secret}
                             for secret in result.get('Secrets', [])]
        for issue in result.get('Misconfigurations', []):
            issue.get('CauseMetadata', {}).pop('Code', None)
    return document


def summary_text(state):
    """Public summaries contain fixed labels and numeric counters, never matches."""
    labels = {'CRITICAL': 'Critical', 'HIGH': 'High', 'MEDIUM': 'Medium', 'LOW': 'Low',
              'UNKNOWN': 'Unknown', 'SECRET': 'Credential detections',
              'HOST_VENDOR_HIGH': 'Vendor runtime findings', 'HOST_OS_PENDING': 'Pending Oracle security advisories',
              'DEPENDENCY_ADVISORIES': 'Dependency advisories'}
    status = {'incomplete': 'incomplete', 'findings': 'findings', 'clean': 'clean'}[state['status']]
    lines = ['# Security audit', '', 'Status: **' + status + '**', '']
    # Construct each count from numeric digits only. Do not serialize arbitrary
    # scanner fields or inferred sensitive-data labels into Actions annotations.
    for key, label in labels.items():
        count = int(state['counts'].get(key, 0))
        if count:
            lines.append('- ' + label + ': ' + str(count))
    if state['errors']:
        lines += ['', 'Incomplete checks: ' + str(len(state['errors'])) + '; inspect the redacted summary.json.']
    lines += ['', 'Image 0 is the reviewed live snapshot. The protected live-monitor job reports current host observation. No cloud changes or deployment performed.', '']
    return '\n'.join(lines)


def caddy_bom(status):
    """Convert the actual binary's public Go build inventory into scanner input."""
    components = []
    dependencies = []
    for module in status['caddy_modules']:
        name, version = module['name'], module['version']
        if not re.fullmatch(r'[a-zA-Z0-9._~!/+\-]+', name) or not re.fullmatch(r'v[0-9][a-zA-Z0-9.+\-]*', version):
            raise ValueError('Invalid live Go module inventory')
        purl = 'pkg:golang/' + name + '@' + version
        components.append({'type': 'library', 'bom-ref': purl, 'name': name, 'version': version, 'purl': purl,
                           'properties': [{'name': 'aquasecurity:trivy:PkgType', 'value': 'gobinary'},
                                          {'name': 'aquasecurity:trivy:PkgID', 'value': name + '@' + version}]})
        dependencies.append(purl)
    if not components or not any(c['name'] == 'stdlib' for c in components):
        raise ValueError('Incomplete live Caddy inventory')
    components.insert(0, {'type': 'application', 'bom-ref': 'live-caddy', 'name': 'caddy',
                         'properties': [{'name': 'aquasecurity:trivy:Class', 'value': 'lang-pkgs'},
                                        {'name': 'aquasecurity:trivy:Type', 'value': 'gobinary'}]})
    return {'bomFormat': 'CycloneDX', 'specVersion': '1.6', 'version': 1, 'components': components,
            'metadata': {'component': {'type': 'application', 'name': 'host-caddy', 'bom-ref': 'host-caddy'}},
            'dependencies': [{'ref': 'host-caddy', 'dependsOn': ['live-caddy']}, {'ref': 'live-caddy', 'dependsOn': dependencies}]}


def observed_image(live, explicit, snapshot):
    if live is None:
        return explicit or snapshot
    image = live.get('image', '')
    repository = snapshot.split('@', 1)[0]
    if not re.fullmatch(re.escape(repository) + r'@sha256:[a-f0-9]{64}', image):
        raise ValueError('Live report lacks a valid image digest for the reviewed repository')
    if explicit and explicit != image:
        raise ValueError('Requested image does not match the verified live observation')
    return image


def scan(args):
    directory = Path(args.output).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault('TRIVY_CACHE_DIR', str(directory / 'cache'))
    tool = Path(args.trivy).resolve() if args.trivy else install_tool(directory / 'tools')
    state = {'status': 'incomplete', 'surfaces': [], 'errors': [], 'counts': {}}

    def execute(name, command, *, trivy=True):
        path = directory / (name + '.json')
        try:
            with (directory / (name + '.log')).open('w') as log:
                call(([tool] if trivy else []) + command + (['--format', 'json', '--output', path] if trivy else []),
                     stdout=log, stderr=subprocess.STDOUT)
            document = read(path)
            if trivy:
                if document.get('SchemaVersion') != 2 or 'Results' not in document:
                    raise RuntimeError('Scanner returned an incomplete report')
                write(path, redact(document))
            state['surfaces'].append({'name': name, 'status': 'complete'})
            return document
        except Exception as error:
            # Logs may include secrets; retain privately but never upload raw logs.
            state['surfaces'].append({'name': name, 'status': 'incomplete'})
            state['errors'].append(name + ': ' + type(error).__name__)
            return None

    # Copy only publishable tracked/non-ignored files. Never scan or upload local
    # operator credentials, state, venvs, or scanner caches in a workspace.
    with tempfile.TemporaryDirectory(prefix='hm-security-source-') as temporary:
        source = Path(temporary)
        names = subprocess.check_output(['git', 'ls-files', '--cached', '--others', '--exclude-standard', '-z'], cwd=ROOT).decode().split('\0')
        for name in set(filter(None, names)):
            path = ROOT / name
            if path.is_file() and not path.is_symlink():
                target = source / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, target)
        execute('repository', ['fs', '--scanners', 'vuln,misconfig,secret', '--include-dev-deps', source])
    configuration = read(ROOT / 'security/platform.json')
    live = read(args.live_status) if args.live_status else None
    if live is not None:
        write(directory / 'live-caddy.cdx.json', caddy_bom(live))
        execute('live-caddy', ['sbom', directory / 'live-caddy.cdx.json'])
        write(directory / 'live-host.json', live)
        if live.get('available_security_advisories'):
            state['counts']['HOST_OS_PENDING'] = len(live['available_security_advisories'])
        for runtime in live.get('vendor_runtimes', []):
            if runtime['name'] == 'ruby':
                from packaging.version import Version
                version = Version(runtime['version'])
                floors = {(3, 3): '3.3.14', (3, 4): '3.4.13', (4, 0): '4.0.10'}
                floor = floors.get(version.release[:2])
                if floor and version < Version(floor):
                    state['counts']['HOST_VENDOR_HIGH'] = state['counts'].get('HOST_VENDOR_HIGH', 0) + 1
                elif not floor:
                    state['counts']['UNKNOWN'] = state['counts'].get('UNKNOWN', 0) + 1
    references = list(dict.fromkeys([observed_image(live, args.deployed_image, configuration['deployed_image_snapshot']), *args.image]))
    for index, image in enumerate(references):
        execute('image-' + str(index), ['image', '--platform', configuration['architecture'], '--scanners', 'vuln', '--list-all-pkgs', image])
        if index == 0:
            try:
                write(directory / 'deployed-embedded-versions.json', embedded_versions(image))
            except Exception as error:
                state['errors'].append('deployed embedded libraries: ' + type(error).__name__)
    if args.build:
        try:
            # Audit the exact CLI/provider executables used by infrastructure CI.
            # Provider CVEs need a signed compatible vendor release, not edits to
            # its embedded module metadata or a checksum-verification override.
            operator = directory / 'operator-tools'
            operator.mkdir(exist_ok=True)
            terraform = install_terraform(operator)
            shutil.copyfile(tool, operator / 'trivy')
            (operator / 'trivy').chmod(0o755)
            with (directory / 'operator-tools-init.log').open('w') as log:
                for module in ('foundation', 'application', 'iam-bootstrap'):
                    call([terraform, '-chdir=infra/' + module, 'init', '-backend=false', '-input=false', '-lockfile=readonly'], stdout=log, stderr=subprocess.STDOUT)
                    for operation in ('validate', 'test'):
                        call([terraform, '-chdir=infra/' + module, operation], stdout=log, stderr=subprocess.STDOUT)
            providers = list((ROOT / 'infra/application/.terraform/providers').glob('**/terraform-provider-oci*'))
            if not providers:
                raise RuntimeError('OCI provider executable missing')
            for provider in providers:
                if provider.is_file():
                    shutil.copyfile(provider, operator / provider.name)
                    (operator / provider.name).chmod(0o755)
            tool_report = execute('operator-tools', ['rootfs', '--scanners', 'vuln', '--list-all-pkgs', operator])
            observed = {Path(result['Target']).name for result in (tool_report or {}).get('Results', []) if result.get('Packages')}
            expected = {'terraform', 'trivy'} | {provider.name for provider in providers if provider.is_file()}
            if not expected <= observed:
                raise RuntimeError('Executable inventory incomplete; never treat an unrecognized binary as clean')
            for target, tag in (('player', 'home-movies-security:player'), (None, 'home-movies-security:candidate')):
                command = ['docker', 'buildx', 'build', '--pull', '--no-cache', '--load', '--platform', configuration['architecture'], '-t', tag]
                if target:
                    command += ['--target', target]
                with (directory / ('build-' + (target or 'runtime') + '.log')).open('w') as log:
                    call(command + ['python_app'], stdout=log, stderr=subprocess.STDOUT)
                execute('built-' + (target or 'runtime'), ['image', '--platform', configuration['architecture'], '--scanners', 'vuln', '--list-all-pkgs', tag])
            write(directory / 'candidate-embedded-versions.json', embedded_versions('home-movies-security:candidate'))
            with (directory / 'sbom.log').open('w') as log:
                call([tool, 'image', '--format', 'cyclonedx', '--output', directory / 'application.cdx.json', 'home-movies-security:candidate'], stdout=log, stderr=subprocess.STDOUT)
            with (directory / 'build-caddy.log').open('w') as log:
                call(['docker', 'buildx', 'build', '--pull', '--no-cache', '--load', '--platform', configuration['architecture'], '-t', 'home-movies-security:caddy', 'tools/caddy'], stdout=log, stderr=subprocess.STDOUT)
            execute('built-caddy', ['image', '--scanners', 'vuln', '--list-all-pkgs', 'home-movies-security:caddy'])
            with (directory / 'caddy-smoke.log').open('w') as log:
                call(['docker', 'run', '--rm', 'home-movies-security:caddy', 'version'], stdout=log, stderr=subprocess.STDOUT)
            with (directory / 'caddy-sbom.log').open('w') as log:
                call([tool, 'image', '--format', 'cyclonedx', '--output', directory / 'caddy.cdx.json', 'home-movies-security:caddy'], stdout=log, stderr=subprocess.STDOUT)
            # Reuse the stages from these fresh builds; no second package build.
            for context, target, tag, report in [('python_app', 'base', 'home-movies-security:base', 'built-base'),
                                                  ('tools/caddy', 'builder', 'home-movies-security:caddy-builder', 'built-caddy-builder')]:
                with (directory / (report + '.log')).open('w') as log:
                    call(['docker', 'buildx', 'build', '--pull', '--load', '--platform', configuration['architecture'],
                          '--target', target, '-t', tag, context], stdout=log, stderr=subprocess.STDOUT)
                execute(report, ['image', '--scanners', 'vuln', '--list-all-pkgs', tag])
        except Exception as error:
            state['errors'].append('build/SBOM: ' + type(error).__name__)
    for stem in LOCKS:
        name = stem.replace('/', '-')
        path = directory / (name + '.json')
        try:
            with (directory / (name + '.log')).open('w') as log:
                result = subprocess.run(['pip-audit', '--disable-pip', '--no-deps', '-r', stem + '.txt', '-f', 'json', '-o', str(path)], cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
            if result.returncode not in (0, 1) or not read(path).get('dependencies'):
                raise RuntimeError('Incomplete dependency audit')
            state['surfaces'].append({'name': name, 'status': 'complete'})
        except Exception as error:
            state['errors'].append(name + ': ' + type(error).__name__)
    for entry in state['surfaces']:
        if entry['status'] != 'complete':
            continue
        doc = read(directory / (entry['name'] + '.json'))
        dependency_issues = {(dependency['name'], issue['id']) for dependency in doc.get('dependencies', [])
                             for issue in dependency.get('vulns', [])}
        if dependency_issues:
            state['counts']['DEPENDENCY_ADVISORIES'] = state['counts'].get('DEPENDENCY_ADVISORIES', 0) + len(dependency_issues)
        for vulnerability in vulnerabilities(doc):
            severity = vulnerability['Severity']
            state['counts'][severity] = state['counts'].get(severity, 0) + 1
        for result in doc.get('Results', []):
            if result.get('Secrets'):
                state['counts']['SECRET'] = state['counts'].get('SECRET', 0) + len(result['Secrets'])
            for issue in result.get('Misconfigurations', []):
                if issue.get('Status') == 'FAIL':
                    severity = issue['Severity']
                    state['counts'][severity] = state['counts'].get(severity, 0) + 1
    if not state['errors']:
        state['status'] = 'findings' if any(state['counts'].values()) else 'clean'
    write(directory / 'summary.json', state)
    summary = summary_text(state)
    (directory / 'summary.md').write_text(summary)
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as stream:
            stream.write(summary)
    return 0 if state['status'] == 'clean' else 1


def prepare(args):
    """Dependabot owns manifest ecosystems. Supplement only runtime/base pins,
    transitive security floors and rebuilt OS package contents under stable tags.
    """
    from packaging.requirements import Requirement
    from packaging.version import Version
    directory = Path(args.output).resolve()
    if read(directory / 'summary.json')['status'] == 'incomplete':
        raise RuntimeError('Incomplete baseline cannot authorize remediation')
    refresh_tools()
    def refresh(match):
        reference = match[1]
        manifest = json.loads(subprocess.check_output(['docker', 'buildx', 'imagetools', 'inspect', reference, '--format', '{{json .Manifest}}'], text=True))
        digest = manifest['digest']
        if not re.fullmatch(r'sha256:[a-f0-9]{64}', digest):
            raise RuntimeError('Invalid registry digest')
        return 'FROM ' + reference + '@' + digest
    for name in ('python_app/Dockerfile', 'tools/caddy/Dockerfile'):
        dockerfile = ROOT / name
        dockerfile.write_text(re.sub(r'FROM ([a-z0-9./:_-]+)@sha256:[a-f0-9]{64}', refresh, dockerfile.read_text()))
    # Only security fixes staying within the installed major are automatic.
    # Major-only fixes and conflicting SDK constraints remain visible for review.
    for stem in LOCKS:
        report = read(directory / (stem.replace('/', '-') + '.json'))
        source = ROOT / (stem + '.in')
        lines = source.read_text().splitlines()
        for dependency in report['dependencies']:
            old = Version(dependency['version'])
            fixes = [Version(v) for issue in dependency.get('vulns', []) for v in issue.get('fix_versions', [])
                     if Version(v).major == old.major and Version(v) > old]
            if not fixes:
                continue
            # Choose a version satisfying every reported vulnerability's floor.
            fix = max(min(Version(v) for v in issue['fix_versions'] if Version(v).major == old.major)
                      for issue in dependency['vulns'] if any(Version(v).major == old.major for v in issue.get('fix_versions', [])))
            name = dependency['name']
            updated = False
            for index, line in enumerate(lines):
                if line and not line.startswith(('#', '-')):
                    req = Requirement(line)
                    if req.name.lower().replace('_', '-') == name.lower().replace('_', '-'):
                        if not req.specifier.contains(str(fix)):
                            # Never remove an upper bound or upgrade a direct
                            # dependency outside its supported major.
                            equals = [s for s in req.specifier if s.operator == '==']
                            if len(equals) == 1 and Version(equals[0].version).major == fix.major:
                                lines[index] = name + '==' + str(fix)
                            else:
                                raise RuntimeError('Security fix conflicts with reviewed dependency constraints')
                        updated = True
            if not updated:
                lines.append(f'{name}>={fix},<{old.major + 1}')
        source.write_text('\n'.join(lines) + '\n')
        call(['uv', 'pip', 'compile', '--python-version', '3.12', '--generate-hashes', stem + '.in', '-o', stem + '.txt'])
    go_report = read(directory / 'built-caddy.json')
    for vulnerability in vulnerabilities(go_report):
        name = vulnerability['PkgName']
        if vulnerability['Severity'] not in SERIOUS or name == 'stdlib' or not vulnerability.get('FixedVersion'):
            continue
        old = Version(vulnerability['InstalledVersion'].lstrip('v'))
        fixes = [Version(v.strip().lstrip('v')) for v in vulnerability['FixedVersion'].split(',')]
        fixes = [v for v in fixes if v.major == old.major and v > old]
        if fixes:
            # Docker's exact supported Go toolchain and go.sum enforce the build
            # environment; compilation/smoke/rescan must still verify the change.
            image = re.search(r'^FROM (\S+)', (ROOT / 'tools/caddy/Dockerfile').read_text(), re.M)[1]
            call(['docker', 'run', '--rm', '--user', str(os.getuid()) + ':' + str(os.getgid()),
                  '--env', 'GOTOOLCHAIN=local', '--env', 'GOPATH=/tmp/go', '--env', 'GOCACHE=/tmp/cache',
                  '--mount', 'type=bind,source=' + str(ROOT / 'tools/caddy') + ',target=/src', '--workdir', '/src',
                  image, 'go', 'get', name + '@v' + str(min(fixes))])
    # pip's wheel is an independent vendored trust/dependency boundary.
    bootstrap = ROOT / 'python_app/requirements-bootstrap.txt'
    current = Version(re.search(r'pip-([0-9.]+)-py3', bootstrap.read_text())[1])
    with urllib.request.urlopen('https://pypi.org/pypi/pip/json', timeout=30) as response:
        metadata = json.load(response)
    latest = Version(metadata['info']['version'])
    if latest.major == current.major and latest > current:
        wheel = next(item for item in metadata['urls'] if item['filename'].endswith('.whl') and not item.get('yanked'))
        if not wheel['url'].startswith('https://files.pythonhosted.org/'):
            raise RuntimeError('Unexpected pip wheel origin')
        bootstrap.write_text('# Hash-verified upstream pip bootstrap; independent vendored CA store.\npip @ ' + wheel['url'] + '#sha256=' + wheel['digests']['sha256'] + '\n')
    return 0


def verify(args):
    directory = Path(args.output).resolve()
    before = read(directory / 'image-0.json')
    after = read(Path(args.after) / 'built-runtime.json')
    if read(Path(args.after) / 'summary.json')['status'] == 'incomplete':
        raise RuntimeError('Candidate scan is incomplete')
    previous = {('application', *item) for item in serious(before)}
    current = {('application', *item) for item in serious(after)}
    if (directory / 'live-caddy.json').exists():
        previous |= {('caddy', *item) for item in serious(read(directory / 'live-caddy.json'))}
        current |= {('caddy', *item) for item in serious(read(Path(args.after) / 'built-caddy.json'))}
    for base, identities in ((directory, previous), (Path(args.after), current)):
        tool_report = base / 'operator-tools.json'
        if tool_report.exists():
            identities.update(('operator/' + Path(v['Target']).name, v['VulnerabilityID'], v['PkgName'])
                              for v in vulnerabilities(read(tool_report)) if v['Severity'] in SERIOUS)
    repo_before = serious(read(directory / 'repository.json')) if (directory / 'repository.json').exists() else set()
    repo_after = serious(read(Path(args.after) / 'repository.json')) if (Path(args.after) / 'repository.json').exists() else set()
    if repo_after - repo_before:
        raise RuntimeError('Candidate introduces serious findings in declared runtime/development dependencies')
    for name in ('operator-tools', 'built-base', 'built-player', 'built-caddy-builder'):
        old_report, new_report = directory / (name + '.json'), Path(args.after) / (name + '.json')
        if old_report.exists() and new_report.exists() and serious(read(new_report)) - serious(read(old_report)):
            raise RuntimeError('Candidate introduces serious findings in build or operator tools')
    added = current - previous
    removed = previous - current
    comparison = {'before': len(previous), 'after': len(current), 'removed': sorted(removed), 'added': sorted(added), 'verified_reduction': bool(removed) and not added}
    write(Path(args.after) / 'comparison.json', comparison)
    if added:
        raise RuntimeError('Candidate introduces new critical/high findings')
    if not removed:
        print('No verified serious-vulnerability reduction; no supplemental PR. Dependabot owns ordinary version updates.')
        return 0
    write(ROOT / 'python_app/security-rebuild.json', {'schema': 1, 'reason': 'Verified security rebuild',
          'package_set_sha256': package_fingerprint(after), 'caddy_source_sha256': caddy_source_fingerprint()})
    body = 'Verified security remediation (draft; never auto-merged or deployed).\n\n'
    body += f'Critical/high component identities (ARM64 application, Caddy and operator binaries): {len(previous)} → {len(current)}.\n\nRemoved:\n'
    body += '\n'.join('- ' + component + ': ' + cve + ' — ' + package for component, cve, package in sorted(removed))
    body += '\n\nRemaining:\n' + ('\n'.join('- ' + component + ': ' + cve + ' — ' + package for component, cve, package in sorted(current)) or 'None')
    body += '\n\nRebuilt with fresh bases and OS updates; full offline CI, container smoke and vulnerability comparison must pass before this artifact is accepted. Detailed before/after reports are attached to the workflow run.\n'
    (Path(args.after) / 'pr-body.md').write_text(body)
    changed = subprocess.check_output(['git', 'diff', '--name-only'], cwd=ROOT, text=True).splitlines()
    if not set(changed) <= ALLOWED:
        raise RuntimeError('Remediation changed a file outside the allowlist')
    patch = subprocess.check_output(['git', 'diff', '--binary', '--', *sorted(ALLOWED)], cwd=ROOT)
    if not patch:
        print('Reviewed remediation is already in main; deployment remains pending. No duplicate PR.')
        return 0
    (Path(args.after) / 'verified.patch').write_bytes(patch)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('scan', 'prepare', 'verify', 'install-tool', 'install-terraform'))
    parser.add_argument('--output', default='.local/security-report')
    parser.add_argument('--after')
    parser.add_argument('--image', action='append', default=[])
    parser.add_argument('--deployed-image')
    parser.add_argument('--live-status')
    parser.add_argument('--trivy')
    parser.add_argument('--build', action='store_true')
    args = parser.parse_args()
    if args.operation == 'install-tool':
        print(install_tool(Path(args.output).resolve()))
        return 0
    if args.operation == 'install-terraform':
        print(install_terraform(Path(args.output).resolve()))
        return 0
    return {'scan': scan, 'prepare': prepare, 'verify': verify}[args.operation](args)


if __name__ == '__main__':
    raise SystemExit(main())
