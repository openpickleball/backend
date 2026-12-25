#!/bin/sh
# Run the off-platform backup once (#67, ADR 0089). setup.sh installs this
# as /usr/local/sbin/open-backup-run, and open-backup.service runs it.
#
# It reads two root-only files:
#
# - backup.env: every setting but the CA certificate, one NAME=value per
#   line (backup.env.example). docker reads it with --env-file.
# - ca.pem: production's cluster CA certificate. A PEM has several lines,
#   which --env-file cannot hold, so this script reads it and hands it to
#   docker by name only (-e BACKUP_DATABASE_CA_CERT).
#
# No value is ever on a command line, so none shows in ps. It refuses to
# run when either file is missing, not owned by the user running it, or
# readable by group or others. OPEN_BACKUP_CONFIG_DIR changes the
# directory for tests only.
#
# Its arguments go to the job, after the image name: open-backup-run
# --check checks the settings and the database connection without taking
# a backup (scripts/offsite_backup.py). The service passes none. The job
# refuses any other argument.
#
# --init puts tini at the container's PID 1, so a SIGTERM from systemd (a
# stop, or TimeoutStartSec) reaches the job and ends the container.
# python3 at PID 1 would ignore it, and the container would keep running
# with pg_dump's locks held.

set -eu

config_dir="${OPEN_BACKUP_CONFIG_DIR:-/etc/open-backup}"
env_file="$config_dir/backup.env"
ca_file="$config_dir/ca.pem"
image="open-backup:current"

for file in "$env_file" "$ca_file"; do
    if [ ! -f "$file" ]; then
        echo "open-backup: $file is missing" >&2
        exit 1
    fi
    if [ "$(stat -c '%u' "$file")" != "$(id -u)" ]; then
        echo "open-backup: $file must be owned by $(id -un)" >&2
        exit 1
    fi
    case "$(stat -c '%a' "$file")" in
        *00) ;;
        *)
            echo "open-backup: $file must be readable by its owner only (chmod 600)" >&2
            exit 1
            ;;
    esac
done

BACKUP_DATABASE_CA_CERT="$(cat "$ca_file")"
export BACKUP_DATABASE_CA_CERT

exec docker run --rm --pull never --init --name open-backup \
    --cap-drop ALL --security-opt no-new-privileges \
    --env-file "$env_file" -e BACKUP_DATABASE_CA_CERT \
    "$image" "$@"
