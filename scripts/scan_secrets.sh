#!/usr/bin/env bash
# Scan the file changes in the git history for secrets with gitleaks (#103,
# #709, #800, #923).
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
#   over a repository .gitleaks.toml. gitleaks still skips its default
#   allowlisted paths, such as images and lock files like poetry.lock, so
#   review secret-looking content there.
# - gitleaks matches the text of the changes and the paths of the changed
#   files. It finds no key in a commit message, an author name, or a tag, and
#   none in a file that git stores as UTF-16, whose NUL bytes split the text.
# - gitleaks also skips the findings listed in a .gitleaksignore in the
#   repository root, the reviewed list of false positives. The script prints
#   its entries before the scan, so the log shows what was skipped.
# - --log-opts: the revision (HEAD) scans the changes in the checked-out
#   commit's whole history, not every fetched branch, so a finding elsewhere
#   fails only that branch. --remerge-diff adds what a merge commit changed by
#   hand, such as a resolved conflict, which git log leaves out otherwise. A
#   finding in a file that had a conflict prints its path with a b/ prefix.
# - The other --log-opts keep git from leaving content out of the log. --root
#   shows the first commit, --text shows files git treats as binary or that a
#   .gitattributes marks as such, and --no-renames shows a file renamed in an
#   ordinary commit in full, since its old path may be one gitleaks skips. A
#   merge that moves a file from such a path to another shows nothing, so a
#   key added under the old path is not found. --no-textconv,
#   --no-ext-diff, --no-relative, and --no-color stop a setting from changing
#   the output. The script also ignores the user's and the system's git
#   configuration, and replacement objects (git replace).
# - --remerge-diff shows nothing for a merge of three or more commits, so the
#   script refuses one. A shallow clone holds only part of the history, so
#   the script refuses that too.
# - gitleaks exits 0 when its own git log fails, so the script also fails on
#   an error in the log and when no commit was scanned. The log has colour
#   codes, which sed removes first. A git log that is killed prints no error,
#   so gitleaks runs git through a small wrapper that records the exit status
#   of git log, and the script fails unless it ran once and exited 0. The
#   wrapper is copied from openpickleball/.github v1.1.0 (Apache-2.0).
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
# After the unset, which would clear GIT_NO_REPLACE_OBJECTS.
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 GIT_NO_REPLACE_OBJECTS=1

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

if [ -f .gitleaksignore ]; then
  echo "Findings with these fingerprints in .gitleaksignore are skipped:"
  # awk ends every line with a newline, even a last one that has none.
  awk '!/^[[:space:]]*(#|$)/ { print "  - " $0 }' .gitleaksignore
fi

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

printf '[extend]\nuseDefault = true\n' > "$tmp/gitleaks-default.toml"

# The git that gitleaks runs. It passes every command on to the real git and
# records the exit status of git log.
mkdir "$tmp/bin"
{
  echo '#!/usr/bin/env bash'
  printf 'real=%q\n' "$(type -P git)"
  printf 'record=%q\n' "$tmp/git-log-status"
  cat <<'WRAPPER'
# The subcommand is the first argument that is not a global option.
subcommand=""
skip=0
for arg in "$@"; do
  if [ "$skip" -eq 1 ]; then
    skip=0
    continue
  fi
  case "$arg" in
    -C | -c) skip=1 ;;
    -*) ;;
    *)
      subcommand="$arg"
      break
      ;;
  esac
done
status=0
"$real" "$@" || status=$?
if [ "$subcommand" = log ]; then
  echo "$status" >> "$record"
fi
exit "$status"
WRAPPER
} > "$tmp/bin/git"
chmod +x "$tmp/bin/git"

log="$tmp/gitleaks.log"
status=0
PATH="$tmp/bin:$PATH" "$gitleaks" git -v --redact --no-banner --exit-code 1 \
  --ignore-gitleaks-allow \
  --config "$tmp/gitleaks-default.toml" \
  --log-opts="--remerge-diff --root --text --no-textconv --no-ext-diff --no-relative --no-renames --no-color $revision" . 2>&1 | tee "$log" || status=$?
if [ "$status" -ne 0 ]; then
  exit "$status"
fi

plain="$tmp/gitleaks-plain.log"
sed $'s/\x1b\\[[0-9;]*m//g' "$log" > "$plain"
if grep -Eq '^[^ ]+ (ERR|FTL|PNC) |stderr is not empty' "$plain"; then
  echo "gitleaks reported an error, so the history was not fully scanned." >&2
  exit 3
fi
# Exactly one git log, which exited 0.
if [ ! -f "$tmp/git-log-status" ] || [ "$(cat "$tmp/git-log-status")" != 0 ]; then
  echo "git log did not finish, so the history was not fully scanned." >&2
  exit 3
fi
if ! grep -Eq '(^| )[1-9][0-9]* commits scanned\.' "$plain"; then
  echo "gitleaks scanned no commits, so the history was not fully scanned." >&2
  exit 3
fi
