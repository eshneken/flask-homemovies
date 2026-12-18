"""DNF pre-transaction guard used by OSMH; no updater, scheduler or reboot logic."""
import fcntl
import json
import logging
from pathlib import Path
import shutil
import subprocess
import urllib.request

import dnf

IMAGE_FILE = Path('/etc/home-movies/image.env')
CONFIG = Path('/etc/home-movies/deploy.json')
LOCK = Path('/run/home-movies-deploy.lock')


class HomeMoviesSecurity(dnf.Plugin):
    name = 'home_movies_security'

    def __init__(self, base, cli):
        super().__init__(base, cli)
        self.lock = None

    def pre_transaction(self):
        if not IMAGE_FILE.exists():
            return  # No deployed app during initial cloud-init package installation.
        phase = 'deployment lock'
        try:
            if self.lock is None:
                self.lock = LOCK.open('a')
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            for path, minimum in (('/', 2 * 1024**3), ('/var', 1024**3), ('/boot', 300 * 1024**2)):
                phase = 'free space: ' + path
                if shutil.disk_usage(path).free < minimum:
                    raise RuntimeError('Insufficient transaction space')
            for service in ('home-movies', 'caddy'):
                phase = 'service: ' + service
                subprocess.run(['/usr/bin/systemctl', 'is-active', '--quiet', service], check=True)
            hostname = json.loads(CONFIG.read_text())['hostname']
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            for port in (5000, 8080):
                phase = 'loopback HTTP: ' + str(port)
                request = urllib.request.Request('http://127.0.0.1:' + str(port) + '/health', headers={'Host': hostname})
                with opener.open(request, timeout=5) as response:
                    if response.status != 200:
                        raise RuntimeError('Application preflight unhealthy')
            logging.getLogger('dnf.plugin.home_movies_security').info('Disk, services and HTTP preflight passed; deployment lock retained until DNF exits')
            # Retain the descriptor through package and post-transaction hooks.
            # DNF process exit, including failed transactions, releases the lock.
        except Exception:
            logging.getLogger('dnf.plugin.home_movies_security').error('Package transaction blocked during %s', phase)
            if self.lock is not None:
                self.lock.close()
                self.lock = None
            raise dnf.exceptions.Error('Home Movies package preflight failed; inspect disk space, services, deployment activity and the private host journal') from None
