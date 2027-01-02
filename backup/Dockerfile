# syntax=docker/dockerfile:1

# The off-platform backup image (issue #67, ADR 0089). It runs
# scripts/offsite_backup.py once and exits: pg_dump piped into age, then
# an upload to the backup team's bucket. The backup Droplet builds it
# from a checkout of this repository (backup/droplet/setup.sh).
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

FROM postgres:18-trixie@sha256:6ffe8a1f493d046f17c6ba72238347d9b9c63bf90d1dd385ecee394942eaf8bc

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates python3 \
    && rm -rf /var/lib/apt/lists/*

# age comes from its own release, not from Debian: the backup's key is a
# post-quantum one, which needs age 1.3.0 or later, and Debian 13 has an
# older age. The checksum of each architecture's file is pinned, so a
# changed download stops the build.
#
# Dependabot does not watch this version. To raise it, change AGE_VERSION
# and both checksums by hand: download the two files from the release page
# (https://github.com/FiloSottile/age/releases) and run sha256sum on them.
# Change step 3a of docs/runbooks/offsite-backup-setup.md too. Once merged,
# rebuild the image on the Droplet ("Rebuilding the image" there).
#
# Keep this file plain. The Droplet's docker has no buildx, so it builds
# with the legacy builder, which knows no ADD --checksum, no RUN --mount,
# and no heredoc.
ARG AGE_VERSION=1.4.0
RUN set -eu; \
    arch="$(dpkg --print-architecture)"; \
    case "$arch" in \
        amd64) sha256=63d2f666efd5456eff86c956449ecb322f2b6eb6c5a5af4714ebb318650867cd ;; \
        arm64) sha256=2d6f8a8c3eb30f365103993601a71fce71e57eeccf6a4c43c42192f899eab436 ;; \
        *) echo "no pinned age checksum for $arch" >&2; exit 1 ;; \
    esac; \
    python3 -c 'import shutil, sys, urllib.request as r; shutil.copyfileobj(r.urlopen(sys.argv[1], timeout=60), open(sys.argv[2], "wb"))' \
        "https://github.com/FiloSottile/age/releases/download/v${AGE_VERSION}/age-v${AGE_VERSION}-linux-${arch}.tar.gz" \
        /tmp/age.tar.gz; \
    echo "$sha256  /tmp/age.tar.gz" | sha256sum -c -; \
    tar -xzf /tmp/age.tar.gz -C /usr/local/bin --no-same-owner --strip-components=1 age/age age/age-keygen; \
    rm /tmp/age.tar.gz; \
    age --version

COPY scripts/offsite_backup.py /opt/offsite-backup/

# The image's own non-root user. The job needs no write access outside
# its temporary directory.
USER postgres
ENTRYPOINT ["python3", "/opt/offsite-backup/offsite_backup.py"]
