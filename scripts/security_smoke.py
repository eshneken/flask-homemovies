#!/usr/bin/env python3
"""Exercise the final ARM64 runtime without cloud credentials or real media."""
import json
from pathlib import Path
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

APPLICATION = '''from service import create_app
from werkzeug.security import generate_password_hash
class Repository:
    def catalog(self): return ()
app = create_app(dict(SECRET_KEY='<synthetic-session-key>' * 4,
    PUBLIC_ORIGIN='http://127.0.0.1', TOKEN_DB='/tmp/smoke-tokens.sqlite',
    USERNAME='<synthetic-user>', PASSWORD_HASH=generate_password_hash('<synthetic-password>'),
    START_CLEANUP=False), Repository())
'''


def main(image='home-movies-security:candidate'):
    with tempfile.TemporaryDirectory(prefix='hm-smoke-') as temporary:
        app = Path(temporary) / 'smoke_app.py'
        app.write_text(APPLICATION)
        app.chmod(0o644)
        container = subprocess.check_output(['docker', 'run', '-d', '--read-only', '--cap-drop=ALL',
            '--security-opt=no-new-privileges', '--tmpfs', '/tmp:rw,size=64m',
            '--mount', f'type=bind,source={app},target=/app/security_smoke_app.py,readonly',
            '-p', '127.0.0.1::5000', '--entrypoint', 'gunicorn', image,
            '--bind', '0.0.0.0:5000', '--workers', '1', '--threads', '4', 'security_smoke_app:app'], text=True).strip()
        try:
            port = json.loads(subprocess.check_output(['docker', 'inspect', container], text=True))[0]['NetworkSettings']['Ports']['5000/tcp'][0]['HostPort']
            origin = 'http://127.0.0.1:' + port
            for _ in range(40):
                try:
                    with urllib.request.urlopen(origin + '/health', timeout=2) as response:
                        if response.status == 200:
                            break
                except (OSError, urllib.error.URLError):
                    time.sleep(1)
            else:
                raise RuntimeError('Final image did not become healthy')
            for path in ('/login', '/static/vendor/video.min.js', '/static/vendor/video-js.min.css'):
                with urllib.request.urlopen(origin + path, timeout=10) as response:
                    assert response.status == 200 and response.read(), path
            try:
                urllib.request.urlopen(urllib.request.Request(origin + '/share_url', data=b'{}', headers={'Content-Type': 'application/json'}), timeout=5)
                raise AssertionError('Unauthenticated share POST accepted')
            except urllib.error.HTTPError as error:
                assert error.code == 403
            print('Final image health, local player assets and fail-closed share authorization passed.')
        finally:
            subprocess.run(['docker', 'rm', '-f', container], check=True, stdout=subprocess.DEVNULL)


if __name__ == '__main__':
    import sys
    main(sys.argv[1] if len(sys.argv) == 2 else 'home-movies-security:candidate')
