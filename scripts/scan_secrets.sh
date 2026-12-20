#!/usr/bin/env bash
# Scan the git history for committed secrets with gitleaks (#103, #709).
#
# Usage, from the repository root:
#   bash scripts/scan_secrets.sh <gitleaks-binary> [revision]
#
# The revision defaults to HEAD. The Secrets workflow runs this script, and
# scripts/check_scan_secrets.sh checks it on throwaway repositories first.
#
# Exit status: 0 no leak, 1 a leak, 3 the history was not fully scanned (or
# bad usage), and any other nonzero status gitleaks returns.
#
# How it scans:
# - -v prints each finding (file, commit, rule, fingerprint), and --redact
#   keeps the secret itself out of the log.
# - --ignore-gitleaks-allow ignores inline gitleaks:allow comments, and the
#   explicit --config (only the default rules) wins over GITLEAKS_CONFIG and
#   over a repository .gitleaks.toml. Besides .gitleaksignore entries,
#   gitleaks skips its default allowlisted paths and files git treats as
#   binary, so reviewers check .gitleaksignore, .gitattributes, and
#   secret-looking content there.
# - --log-opts: the revision (HEAD) scans the checked-out commit's whole
#   history, not every fetched branch, so a finding elsewhere fails only that
#   branch. --remerge-diff adds what a merge commit changed by hand, such as
#   a resolved conflict, which git log leaves out otherwise. A finding in a
#   file that had a conflict prints its path with a b/ prefix.
# - --remerge-diff shows nothing for a merge of three or more commits, so the
#   script refuses one. A shallow clone holds only part of the history, so
#   the script refuses that too.
# - gitleaks exits 0 when its own git log fails, so the script also fails on
#   an error in the log and when no commit was scanned. The log has colour
#   codes, which sed removes first.
set -euo pipefail

if [ "$#" -lt 1 ] || [ "$#" -gt 2 ] || [ -z "$1" ]; then
  echo "Usage: bash scripts/scan_secrets.sh <gitleaks-binary> [revision]" >&2
  exit 3
fi
gitleaks="$1"
revision="${2:-HEAD}"
if [ ! -f "$gitleaks" ] || [ ! -x "$gitleaks" ]; then
  echo "gitleaks binary not found or not executable: $gitleaks" >&2
  exit 3
fi

unset GITLEAKS_CONFIG GITLEAKS_CONFIG_TOML
# Scan the repository in the current directory, never one a GIT_DIR or
# similar variable from the caller points at.
# shellcheck disable=SC2046
unset $(git rev-parse --local-env-vars)

if ! shallow="$(git rev-parse --is-shallow-repository)"; then
  echo "git could not read the repository, so the history was not fully scanned." >&2
  exit 3
fi
if [ "$shallow" = "true" ]; then
  echo "This is a shallow clone, so the history was not fully scanned." >&2
  echo "Fetch the whole history (fetch-depth: 0, or git fetch --unshallow) and run the scan again." >&2
  exit 3
fi

if ! octopus="$(git rev-list --min-parents=3 "$revision")"; then
  echo "git could not list the merge commits, so the history was not fully scanned." >&2
  exit 3
fi
if [ -n "$octopus" ]; then
  echo "These commits merge more than one branch at once, so they cannot be scanned:" >&2
  echo "$octopus" >&2
  echo "Merge one branch at a time instead, then push again." >&2
  exit 3
fi

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

printf '[extend]\nuseDefault = true\n' > "$tmp/gitleaks-default.toml"
log="$tmp/gitleaks.log"
status=0
"$gitleaks" git -v --redact --no-banner --exit-code 1 \
  --ignore-gitleaks-allow \
  --config "$tmp/gitleaks-default.toml" \
  --log-opts="--remerge-diff $revision" . 2>&1 | tee "$log" || status=$?
if [ "$status" -ne 0 ]; then
  exit "$status"
fi

plain="$tmp/gitleaks-plain.log"
sed $'s/\x1b\\[[0-9;]*m//g' "$log" > "$plain"
if grep -Eq '^[^ ]+ (ERR|FTL|PNC) |stderr is not empty' "$plain"; then
  echo "gitleaks reported an error, so the history was not fully scanned." >&2
  exit 3
fi
if ! grep -Eq '(^| )[1-9][0-9]* commits scanned\.' "$plain"; then
  echo "gitleaks scanned no commits, so the history was not fully scanned." >&2
  exit 3
fi
