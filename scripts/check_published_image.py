"""Gate the immutable published ARM64 artifact before a separately approved deployment."""
import argparse
import json
from pathlib import Path
import subprocess
from security_maintenance import serious, vulnerabilities


def main(image, tool, output):
    output.mkdir(parents=True, exist_ok=True)
    snapshot = json.loads(Path('security/platform.json').read_text())['deployed_image_snapshot']
    for name, reference in [('published', image), ('baseline', snapshot)]:
        subprocess.run([str(tool), 'image', '--platform', 'linux/arm64', '--scanners', 'vuln',
            '--format', 'json', '--output', str(output / (name + '.json')), reference], check=True)
    final = json.loads((output / 'published.json').read_text())
    previous = json.loads((output / 'baseline.json').read_text())
    if not final.get('Results') or not previous.get('Results'):
        raise RuntimeError('Published image scan incomplete')
    if serious(final) - serious(previous) or any(v['Severity'] in ('HIGH', 'CRITICAL') and v.get('FixedVersion') for v in vulnerabilities(final)):
        raise RuntimeError('Published image introduces serious findings or retains serious findings with fixes')
    subprocess.run([str(tool), 'image', '--platform', 'linux/arm64', '--format', 'cyclonedx', '--output', str(output / 'published.cdx.json'), image], check=True)
    (output / 'release.json').write_text(json.dumps({'image': image, 'platform': 'linux/arm64', 'scan': 'complete', 'remaining_serious': sorted(serious(final))}, indent=2))
    print(f'Published digest scanned: {len(serious(final))} unfixed serious identities remain visible; no new or fixable serious findings. Deployment still requires approval.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', required=True)
    parser.add_argument('--trivy', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    main(args.image, args.trivy, args.output)
