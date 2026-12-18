#!/bin/bash
# Reviewed existing/new-host installer. OSMH remains the sole OS patch manager.
set -euo pipefail
test "$(id -u)" -eq 0
source_dir=$(cd -- "$(dirname -- "$0")" && pwd)
test -f "$source_dir/host_security_status.py"
test -f "$source_dir/build_host_caddy.py"
test -f "$source_dir/home_movies_security.py"
test -f "$source_dir/host_reboot_guard.py"
dnf install -y python3-dnf-plugin-versionlock
install -d -m 0700 /etc/home-movies /var/lib/home-movies-security
python3 "$source_dir/build_host_caddy.py"
# Preserve the source-built, patched embedded Go libraries across RPM operations.
dnf versionlock add caddy
install -m 0755 "$source_dir/host_security_status.py" /usr/local/sbin/home-movies-security-status
install -m 0755 "$source_dir/host_reboot_guard.py" /usr/local/sbin/home-movies-reboot
printf '%s\n' 'ocarun ALL=(root) NOPASSWD: /usr/local/sbin/home-movies-reboot queue' > /etc/sudoers.d/home-movies-reboot
chmod 0440 /etc/sudoers.d/home-movies-reboot
visudo -cf /etc/sudoers.d/home-movies-reboot
printf '%s\n' 'ocarun ALL=(root) NOPASSWD: /usr/local/sbin/home-movies-security-status' > /etc/sudoers.d/home-movies-security-status
chmod 0440 /etc/sudoers.d/home-movies-security-status
visudo -cf /etc/sudoers.d/home-movies-security-status
plugin_dir=$(python3 -c 'import dnf,pathlib; print(pathlib.Path(dnf.__file__).parent.parent / "dnf-plugins")')
install -m 0644 "$source_dir/home_movies_security.py" "$plugin_dir/home_movies_security.py"
printf '[main]\nenabled=True\n' > /etc/dnf/plugins/home_movies_security.conf
chmod 0644 /etc/dnf/plugins/home_movies_security.conf
