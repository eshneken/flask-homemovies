"""Use a hash-verified pip in temporary storage; ship no installer in the runtime."""
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import urllib.request
import zipfile


def main():
    bootstrap, requirements = map(Path, sys.argv[1:])
    match = re.search(r'^pip @ (https://files\.pythonhosted\.org/[^\s#]+)#sha256=([a-f0-9]{64})$', bootstrap.read_text(), re.M)
    if not match:
        raise ValueError('Require one immutable upstream pip wheel and SHA256')
    with tempfile.TemporaryDirectory(prefix='verified-pip-') as temporary:
        root = Path(temporary)
        with urllib.request.urlopen(match[1], timeout=60) as response:
            data = response.read(32 * 1024**2)
        if hashlib.sha256(data).hexdigest() != match[2]:
            raise ValueError('Installer checksum mismatch')
        wheel = root / 'pip.whl'
        wheel.write_bytes(data)
        with zipfile.ZipFile(wheel) as archive:
            # The wheel is hash-verified before any extraction or execution.
            for name in archive.namelist():
                if name.startswith('/') or '..' in Path(name).parts:
                    raise ValueError('Invalid installer wheel path')
            archive.extractall(root / 'installer')
        environment = dict(os.environ, PYTHONPATH=str(root / 'installer'), PIP_DISABLE_PIP_VERSION_CHECK='1')
        subprocess.run([sys.executable, '-m', 'pip', 'install', '--require-hashes', '--no-cache-dir', '-r', str(requirements)],
                       check=True, env=environment)


if __name__ == '__main__':
    main()
