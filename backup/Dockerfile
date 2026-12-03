# syntax=docker/dockerfile:1

# The off-platform backup image (issue #67, ADR 0089). It runs
# scripts/offsite_backup.py once and exits: pg_dump piped into age, then
# an upload to the backup account's bucket. App Platform builds it from
# this public repository in the backup account (backup/app.yaml).
#
# The base image is pinned by tag and digest. Its pg_dump (18) dumps any
# older server. Keep its major at or above production's Postgres major,
# and restore with a pg_restore at least as new (docs/runbooks/restore.md).
# To refresh the pin, pull the tag (`docker pull postgres:18-trixie`), read
# its digest with `docker image inspect --format '{{index .RepoDigests 0}}'
# postgres:18-trixie`, and update the line below.
#
# Only the script is copied. The build context is the repository root, and
# the root .dockerignore lets scripts/offsite_backup.py through and nothing
# else from scripts/.

FROM postgres:18-trixie@sha256:64c8b0d31e4ab6ea665e8426ea406a94bf52de3c05b3a4a8bf713704eefa9328

RUN apt-get update \
    && apt-get install -y --no-install-recommends age ca-certificates python3 \
    && rm -rf /var/lib/apt/lists/*

COPY scripts/offsite_backup.py /opt/offsite-backup/

# The image's own non-root user. The job needs no write access outside
# its temporary directory.
USER postgres
ENTRYPOINT ["python3", "/opt/offsite-backup/offsite_backup.py"]
