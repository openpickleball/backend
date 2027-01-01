#!/bin/sh
# Check the built backup image, open-backup:current, with a throwaway key
# and made-up bytes (#973, ADR 0089). CI runs it after it builds the image:
#
#   docker build -f backup/Dockerfile -t open-backup:current .
#   sh backup/check-image.sh
#
# It checks that:
#
# - the image's age knows post-quantum keys (1.3.0 or later);
# - a post-quantum public key passes the real wrapper
#   (backup/droplet/run-backup.sh --check), from backup.env through docker
#   to the job;
# - bytes encrypted with the job's own command to that key, read from the
#   job's own environment, decrypt with the private key to the same bytes;
# - the wrapper's check refuses an X25519 key.
#
# It reaches no database and no bucket. Its keys are made here, kept in a
# temporary directory only this user can read, never printed, and deleted
# at the end. The wrapper names its container open-backup, so do not run
# this while a backup runs.

set -eu
umask 077

image="open-backup:current"
minimum="1.3.0"
here="$(cd "$(dirname "$0")" && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
trap 'exit 1' HUP INT TERM

fail() {
    echo "check-image: failed: $1" >&2
    exit 1
}

# Write a backup.env with made-up settings and the public key in file $1.
# Port 1 answers nothing, so the wrapper's check stops when it connects.
write_settings() {
    cat > "$work/backup.env" <<SETTINGS
BACKUP_DATABASE_URL=postgresql://made_up:made-up@localhost:1/made_up
BACKUP_AGE_RECIPIENT=$(cat "$1")
BACKUP_S3_ENDPOINT=https://backups.example.org
BACKUP_S3_REGION=made-up
BACKUP_S3_BUCKET=made-up
BACKUP_S3_ACCESS_KEY_ID=made-up
BACKUP_S3_SECRET_ACCESS_KEY=made-up
SETTINGS
}

# The wrapper's own check, its output in $work/output. It always fails
# here: at the key, or later at the database.
run_wrapper_check() {
    if OPEN_BACKUP_CONFIG_DIR="$work" sh "$here/droplet/run-backup.sh" --check \
        > "$work/output" 2>&1; then
        fail "the wrapper's check passed with no database"
    fi
}

# Make a key pair with the image's age-keygen, given its option $1, in
# $work/$2.identity and $work/$2.recipient. No log driver: docker's log
# would hold the private key on the disk until the container is removed.
make_key() {
    docker run --rm --pull never --log-driver none --entrypoint age-keygen "$image" "$1" \
        > "$work/$2.identity" 2> /dev/null || fail "age-keygen $1"
    docker run --rm --pull never -i --entrypoint age-keygen "$image" -y \
        < "$work/$2.identity" > "$work/$2.recipient" 2> /dev/null \
        || fail "age-keygen -y"
}

version="$(docker run --rm --pull never --entrypoint age "$image" --version)"
version="${version#v}"
oldest="$(printf '%s\n%s\n' "$minimum" "$version" | sort -V | head -n 1)"
[ "$oldest" = "$minimum" ] || fail "age is $version, older than $minimum"
echo "check-image: ok: age $version is $minimum or later"

# A PEM's shape is all the job checks before it connects.
printf '%s%s CERTIFICATE%s\n' ----- BEGIN ----- > "$work/ca.pem"

make_key -pq post-quantum
write_settings "$work/post-quantum.recipient"
run_wrapper_check
grep -q "check ok: settings" "$work/output" \
    || fail "the wrapper's check refused a post-quantum key"
echo "check-image: ok: the wrapper's check accepts a post-quantum key"

docker run --rm --pull never -i --env-file "$work/backup.env" \
    --entrypoint python3 "$image" -c '
import os, subprocess, sys, tempfile
from pathlib import Path

sys.path.insert(0, "/opt/offsite-backup")
import offsite_backup as job

plain = os.urandom(1_000_000)
identity = sys.stdin.buffer.read()
with tempfile.TemporaryDirectory() as work:
    output = Path(work) / "made-up.age"
    command = job.encrypt_command(os.environ["BACKUP_AGE_RECIPIENT"], output)
    encrypted = subprocess.run(command, input=plain, stderr=subprocess.DEVNULL)
    if encrypted.returncode != 0:
        sys.exit("check-image: age did not encrypt to the key")
    if plain[:64] in output.read_bytes():
        sys.exit("check-image: the encrypted file holds the plain bytes")
    decrypted = subprocess.run(
        ["age", "--decrypt", "-i", "-", str(output)],
        input=identity,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
if decrypted.returncode != 0 or decrypted.stdout != plain:
    sys.exit("check-image: the file did not decrypt to the same bytes")
' < "$work/post-quantum.identity" || fail "the encrypt and decrypt round trip"
echo "check-image: ok: made-up bytes encrypt to the key and decrypt to the same bytes"

make_key -pq=false x25519
write_settings "$work/x25519.recipient"
run_wrapper_check
grep -q "BACKUP_AGE_RECIPIENT is an X25519 key" "$work/output" \
    || fail "the wrapper's check did not refuse an X25519 key as one"
if grep -q "check ok" "$work/output"; then
    fail "the wrapper's check passed a step with an X25519 key"
fi
echo "check-image: ok: the wrapper's check refuses an X25519 key"
