#!/bin/sh
# Set up the off-platform backup Droplet (#67, ADR 0089). Run it as root
# on a fresh Debian 13 Droplet in the backup team, from a checkout of
# this repository:
#
#   apt-get update && apt-get install -y git
#   git clone https://github.com/openpickleball/backend.git /opt/open-backend
#   sh /opt/open-backend/backup/droplet/setup.sh
#
# It installs docker and AppArmor, daily updates from Debian's security
# archive and stable point releases with an automatic reboot away from
# the backup's 03:17 UTC run, a host firewall, key-only SSH, and a journal
# kept 30 days at most. It installs the wrapper and the systemd units,
# builds the backup image from the checkout as open-backup:current, and
# turns on the timer. It writes no setting and no secret: put backup.env
# and ca.pem in /etc/open-backup by hand afterwards
# (docs/runbooks/offsite-backup-setup.md).
#
# It is safe to run again. After a git pull, run it again to rebuild the
# image (unattended upgrades update the Droplet, never the image).

set -eu

if [ "$(id -u)" != "0" ]; then
    echo "setup.sh: run as root" >&2
    exit 1
fi

here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../.." && pwd)"

export DEBIAN_FRONTEND=noninteractive
apt-get update
# docker.io only recommends docker-cli (the docker command) and apparmor,
# so both are named: without the command nothing below runs, and without
# apparmor docker cannot start a container on a kernel with AppArmor on.
apt-get install -y --no-install-recommends apparmor ca-certificates docker-cli docker.io ufw unattended-upgrades

# The timer names UTC itself; the reboot time below is in the system's
# time zone, so keep that UTC too.
timedatectl set-timezone UTC

# Updates every day from Debian's default origins for
# unattended-upgrades: the security archive and the stable point
# releases. A reboot, when one needs it, happens at 06:00 UTC: never
# during the 03:17 run.
cat > /etc/apt/apt.conf.d/20auto-upgrades <<'CONF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
CONF
cat > /etc/apt/apt.conf.d/52open-backup-reboot <<'CONF'
Unattended-Upgrade::Automatic-Reboot "true";
Unattended-Upgrade::Automatic-Reboot-Time "06:00";
CONF

# The host firewall: nothing comes in but SSH. The cloud firewall in front
# of the Droplet has no inbound rule at all, and opens SSH from one
# maintainer's address only for the time a task needs it. Docker publishes
# no port here, so its own iptables rules open nothing.
ufw default deny incoming
ufw default allow outgoing
ufw allow 22/tcp
ufw --force enable

# SSH by key only. sshd keeps the first value it reads, and this file is
# read before cloud-init's 50-cloud-init.conf.
cat > /etc/ssh/sshd_config.d/10-open-backup.conf <<'CONF'
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin prohibit-password
PubkeyAuthentication yes
CONF
sshd -t
systemctl reload ssh

systemctl enable --now docker

# Logs are kept 30 days at most (ADR 0009). journald keeps them by size
# unless told otherwise. MaxRetentionSec removes only archived files, at
# rotation, and with the job's few lines a day journald would rotate
# monthly, so a second drop-in rotates daily.
install -d -m 755 /etc/systemd/journald.conf.d
cat > /etc/systemd/journald.conf.d/open-backup.conf <<'CONF'
[Journal]
MaxRetentionSec=30day
CONF
cat > /etc/systemd/journald.conf.d/open-backup-rotation.conf <<'CONF'
[Journal]
MaxFileSec=1day
CONF
systemctl restart systemd-journald

# The settings directory: root only. backup.env and ca.pem go here.
install -d -m 700 -o root -g root /etc/open-backup

install -m 700 -o root -g root "$here/run-backup.sh" /usr/local/sbin/open-backup-run
install -m 644 -o root -g root "$here/open-backup.service" /etc/systemd/system/
install -m 644 -o root -g root "$here/open-backup.timer" /etc/systemd/system/

# --no-cache: a rerun installs the image's packages (python3,
# ca-certificates) again, at their current versions. age is not one of
# them: backup/Dockerfile pins its version. docker here has no buildx, so
# this is the legacy builder.
docker build --no-cache -f "$repo/backup/Dockerfile" -t open-backup:current "$repo"
# Remove the image this build replaced, and the build cache, so rebuilds
# do not fill the 10 GiB disk. The cache prune never stops the script.
docker image prune -f
docker builder prune -f || true

systemctl daemon-reload
systemctl enable --now open-backup.timer

echo "setup.sh: done. Put backup.env and ca.pem in /etc/open-backup (mode 600), then run: open-backup-run --check, then: systemctl start open-backup.service"
