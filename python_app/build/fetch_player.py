"""Fetch the supported prebuilt player using npm lock integrity, without Node/npm."""
import argparse
import base64
import hashlib
from io import BytesIO
import json
from pathlib import Path
import re
import subprocess
import tarfile
import urllib.request


def fetch(lock, output, archive_path=None):
    package = json.loads(lock.read_text())['packages']['node_modules/video.js']
    url = package['resolved']
    if not re.fullmatch(r'https://registry\.npmjs\.org/video\.js/-/video\.js-[0-9]+\.[0-9]+\.[0-9]+\.tgz', url):
        raise ValueError('Require an immutable official video.js release')
    algorithm, digest = package['integrity'].split('-', 1)
    if algorithm != 'sha512':
        raise ValueError('Require npm SHA512 integrity')
    if archive_path and archive_path.is_file():
        data = archive_path.read_bytes()
    else:
        with urllib.request.urlopen(url, timeout=60) as response:
            data = response.read(16 * 1024**2)
    if base64.b64encode(hashlib.sha512(data).digest()).decode() != digest:
        raise ValueError('Player package integrity mismatch')
    files = {'package/dist/video.min.js': 'video.min.js',
             'package/dist/video-js.min.css': 'video-js.min.css',
             'package/LICENSE': 'VIDEOJS-LICENSE'}
    output.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=BytesIO(data), mode='r:gz') as archive:
        for source, name in files.items():
            member = archive.getmember(source)
            if not member.isfile() or member.size > 8 * 1024**2:
                raise ValueError('Invalid player asset')
            with archive.extractfile(member) as stream:
                (output / name).write_bytes(stream.read())


def validate_change(lock, base):
    if not re.fullmatch(r'[a-f0-9]{40}', base):
        raise ValueError('Compare against a full base commit')
    result = subprocess.run(['git', 'show', base + ':python_app/frontend/package-lock.json'], capture_output=True)
    if result.returncode:
        subprocess.run(['git', 'cat-file', '-e', base + '^{commit}'], check=True)
        return  # First introduction of the locked supported upstream bundle.
    original = json.loads(result.stdout)
    current = json.loads(lock.read_text())
    old = original['packages']['node_modules/video.js']
    new = current['packages']['node_modules/video.js']
    if current != original and (old['version'], old['integrity']) == (new['version'], new['integrity']):
        raise ValueError('A transitive-only lock update cannot patch the prebuilt player. Update the supported video.js release or track an upstream blocker; do not claim this changes bundled code.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--lock', type=Path, required=True)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--base')
    parser.add_argument('--archive', type=Path)
    args = parser.parse_args()
    if args.base:
        validate_change(args.lock, args.base)
    else:
        fetch(args.lock, args.output, args.archive)
