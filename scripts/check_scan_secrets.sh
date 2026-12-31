#!/usr/bin/env bash
# Check that scripts/scan_secrets.sh catches what it must (#709).
#
# Usage: bash scripts/check_scan_secrets.sh <gitleaks-binary>
#
# Builds throwaway repositories in a temporary directory and scans each one:
# a key in a commit, a key added only by a merge commit (with a conflict or
# without one), keys that try to hide behind an inline allow comment or a
# repository config, a merge of three branches, a shallow clone, histories
# gitleaks cannot fully scan (including one where git log stops early without
# an error message, #923), keys that git leaves out of its log unless told
# otherwise (#800), and an accepted finding. Prints one line per case and exits
# nonzero if any case did not behave as expected. The Secrets workflow runs it
# before the real scan, so a gitleaks upgrade that changes its error output
# fails here first.
set -euo pipefail

if [ "$#" -ne 1 ] || [ -z "$1" ]; then
  echo "Usage: bash scripts/check_scan_secrets.sh <gitleaks-binary>" >&2
  exit 3
fi
if [ ! -f "$1" ] || [ ! -x "$1" ]; then
  echo "gitleaks binary not found or not executable: $1" >&2
  exit 3
fi
# An absolute path, since each scan runs inside a throwaway repository.
gitleaks="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"
scan="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/scan_secrets.sh"

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

# A made-up key that gitleaks' generic-api-key rule flags. It is put
# together from two halves at run time, so no whole key is in this file.
key="$(printf '%s%s' 'q7Lp2Vn9Rt4Wm8' 'Kc3Hd6Jf1Bz5Gx')"
key_line() {
  printf 'api_token = "%s"%s\n' "$key" "${1:-}"
}

# git sets GIT_DIR and similar variables for hooks and for rebase -x in a
# linked worktree. Clear them, so every git command here uses a throwaway
# repository and never the caller's.
# shellcheck disable=SC2046
unset $(git rev-parse --local-env-vars)

# Git settings for the throwaway repositories only, whatever the caller's
# own git configuration says.
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
export GIT_AUTHOR_NAME="Scan Check" GIT_AUTHOR_EMAIL="scan-check@example.com"
export GIT_COMMITTER_NAME="Scan Check" GIT_COMMITTER_EMAIL="scan-check@example.com"

new_repo() {
  local dir="$work/$1"
  git init -q -b main "$dir"
  git -C "$dir" config commit.gpgsign false
  echo "$dir"
}

commit_file() {
  # commit_file <repo> <file> <message>, with the content on stdin.
  cat > "$1/$2"
  git -C "$1" add -- "$2"
  git -C "$1" commit -q -m "$3"
}

failures=0
# expect <case> <repo> <status> <text> [revision]: scan the repository and
# check the exit status and a piece of the output.
expect() {
  local name="$1" repo="$2" want="$3" text="$4" revision="${5:-HEAD}"
  local output status=0
  output="$(cd "$repo" && bash "$scan" "$gitleaks" "$revision" 2>&1)" || status=$?
  if [ "$status" -ne "$want" ]; then
    echo "FAIL: $name: exit $status, expected $want"
    printf '%s\n' "$output" | sed 's/^/    /'
    failures=$((failures + 1))
    return 1
  fi
  if [ -n "$text" ] && ! grep -qF -- "$text" <<< "$output"; then
    echo "FAIL: $name: the output does not say \"$text\""
    printf '%s\n' "$output" | sed 's/^/    /'
    failures=$((failures + 1))
    return 1
  fi
  if grep -qF -- "$key" <<< "$output"; then
    echo "FAIL: $name: the output shows the key, which should be redacted"
    failures=$((failures + 1))
    return 1
  fi
  echo "ok: $name (exit $status)"
}

fail_case() {
  echo "FAIL: $1"
  failures=$((failures + 1))
}

# a. A clean history passes.
repo="$(new_repo clean)"
echo "nothing secret here" | commit_file "$repo" notes.txt "Add notes"
expect "clean history" "$repo" 0 "no leaks found" || true

# b. A key in an ordinary commit fails, and the log shows it redacted.
repo="$(new_repo plain)"
echo "nothing secret here" | commit_file "$repo" notes.txt "Add notes"
key_line | commit_file "$repo" settings.txt "Add settings"
expect "key in a commit" "$repo" 1 "REDACTED" || true

# c. A key added only while resolving a merge conflict fails. Both branches
# change the same line, and the resolution is a line neither parent has.
repo="$(new_repo conflict)"
echo "mode = base" | commit_file "$repo" settings.txt "Add settings"
git -C "$repo" checkout -q -b other
echo "mode = left" | commit_file "$repo" settings.txt "Use left"
git -C "$repo" checkout -q main
echo "mode = right" | commit_file "$repo" settings.txt "Use right"
if git -C "$repo" merge -q other > /dev/null 2>&1; then
  fail_case "key added while resolving a merge conflict: the merge did not conflict"
else
  key_line > "$repo/settings.txt"
  git -C "$repo" add settings.txt
  git -C "$repo" commit -q --no-edit
  if git -C "$repo" grep -qF -- "$key" HEAD^1 HEAD^2; then
    fail_case "key added while resolving a merge conflict: a parent holds the key"
  else
    expect "key added while resolving a merge conflict" "$repo" 1 "b/settings.txt" || true
  fi
fi

# d. An inline allow comment does not hide a key.
repo="$(new_repo allow)"
key_line " # gitleaks:allow" | commit_file "$repo" settings.txt "Add settings"
expect "inline allow comment" "$repo" 1 "leaks found" || true

# e. A repository .gitleaks.toml, or GITLEAKS_CONFIG, that allows every path
# does not hide a key.
repo="$(new_repo config)"
printf "[allowlist]\npaths = ['''.*''']\n" | commit_file "$repo" .gitleaks.toml "Allow everything"
key_line | commit_file "$repo" settings.txt "Add settings"
GITLEAKS_CONFIG="$repo/.gitleaks.toml" expect "repository config" "$repo" 1 "leaks found" || true

# f. A merge of three branches is refused, with what to do instead.
repo="$(new_repo octopus)"
echo "base" | commit_file "$repo" base.txt "Add base"
for branch in one two; do
  git -C "$repo" checkout -q -b "$branch" main
  echo "$branch" | commit_file "$repo" "$branch.txt" "Add $branch"
done
git -C "$repo" checkout -q main
git -C "$repo" merge -q --no-ff --no-edit one two > /dev/null
expect "octopus merge" "$repo" 3 "Merge one branch at a time" || true

# g. A revision that does not exist fails as an incomplete scan.
repo="$(new_repo nosuch)"
echo "nothing secret here" | commit_file "$repo" notes.txt "Add notes"
expect "revision that does not exist" "$repo" 3 "not fully scanned" NOSUCH || true

# h. A missing object makes gitleaks' own git log fail. gitleaks still exits
# 0, so this is the case that shows its error output is still recognized.
repo="$(new_repo missing)"
echo "first" | commit_file "$repo" notes.txt "Add notes"
echo "second" | commit_file "$repo" notes.txt "Change notes"
blob="$(git -C "$repo" rev-parse HEAD~1:notes.txt)"
rm -f "$repo/.git/objects/${blob:0:2}/${blob:2}"
expect "missing object" "$repo" 3 "gitleaks reported an error, so the history was not fully scanned." || true

# i. A revision range with no commits fails as an incomplete scan.
repo="$(new_repo empty)"
echo "nothing secret here" | commit_file "$repo" notes.txt "Add notes"
expect "no commits" "$repo" 3 "gitleaks scanned no commits, so the history was not fully scanned." HEAD..HEAD || true

# j. A shallow clone is refused, since it holds only part of the history.
# The clone uses a file:// URL, because a plain local path ignores --depth.
repo="$(new_repo full)"
echo "first" | commit_file "$repo" notes.txt "Add notes"
key_line | commit_file "$repo" settings.txt "Add settings"
git -C "$repo" rm -q settings.txt
git -C "$repo" commit -q -m "Remove settings"
git clone -q --depth 1 "file://$repo" "$work/shallow"
expect "shallow clone" "$work/shallow" 3 "This is a shallow clone, so the history was not fully scanned." || true

# k. A .gitattributes that turns off a file's diff does not hide a key.
repo="$(new_repo attributes)"
key_line | commit_file "$repo" file.txt "Add file"
echo "file.txt -diff" | commit_file "$repo" .gitattributes "Turn off the diff"
expect "diff turned off in .gitattributes" "$repo" 1 "leaks found" || true

# l. A NUL byte, which makes git treat a file as binary, does not hide a key.
repo="$(new_repo binary)"
echo "nothing secret here" | commit_file "$repo" notes.txt "Add notes"
{ key_line; printf 'end\0\n'; } | commit_file "$repo" file.txt "Add file"
expect "file with a NUL byte" "$repo" 1 "leaks found" || true

# m. gitleaks skips .png paths. A key committed as one is found once the file
# is renamed, although the rename changes no content.
repo="$(new_repo rename)"
key_line | commit_file "$repo" x.png "Add image"
git -C "$repo" mv x.png file.txt
git -C "$repo" commit -q -m "Rename image"
expect "rename from a skipped path" "$repo" 1 "leaks found" || true

# n. The caller's git configuration cannot leave out the root commit.
repo="$(new_repo root)"
key_line | commit_file "$repo" settings.txt "Add settings"
echo "nothing secret here" | commit_file "$repo" notes.txt "Add notes"
printf '[log]\n\tshowRoot = false\n' > "$work/no-root.gitconfig"
GIT_CONFIG_GLOBAL="$work/no-root.gitconfig" expect "root commit left out by git config" "$repo" 1 "leaks found" || true

# o. A replacement object does not hide the commit it replaces.
repo="$(new_repo replace)"
echo "nothing secret here" | commit_file "$repo" notes.txt "Add notes"
key_line | commit_file "$repo" settings.txt "Add settings"
git -C "$repo" replace HEAD HEAD~1
expect "replaced commit" "$repo" 1 "leaks found" || true

# p. A finding listed in .gitleaksignore passes, and the log names it.
repo="$(new_repo ignored)"
key_line | commit_file "$repo" settings.txt "Add settings"
fingerprint="$(git -C "$repo" rev-parse HEAD):settings.txt:generic-api-key:1"
printf '# A made-up key.\n\n%s\n' "$fingerprint" | commit_file "$repo" .gitleaksignore "Accept the finding"
expect "finding listed in .gitleaksignore" "$repo" 0 "$fingerprint" || true

# q. A key in a file that only the merge commit adds, in a merge with no
# conflict, fails.
repo="$(new_repo quietmerge)"
echo "nothing secret here" | commit_file "$repo" notes.txt "Add notes"
git -C "$repo" checkout -q -b other
echo "other" | commit_file "$repo" other.txt "Add other"
git -C "$repo" checkout -q main
echo "main" | commit_file "$repo" main.txt "Add main"
if ! git -C "$repo" merge -q --no-commit --no-ff other > /dev/null 2>&1; then
  fail_case "key added in a merge with no conflict: the merge conflicted"
else
  key_line > "$repo/settings.txt"
  git -C "$repo" add settings.txt
  git -C "$repo" commit -q --no-edit
  if git -C "$repo" grep -qF -- "$key" HEAD^1 HEAD^2; then
    fail_case "key added in a merge with no conflict: a parent holds the key"
  else
    expect "key added in a merge with no conflict" "$repo" 1 "settings.txt" || true
  fi
fi

# r. A git log that stops early and prints no error, as when it is killed,
# fails as an incomplete scan. The key is in the oldest commit, which this git
# leaves out of the log before it exits 137. Every other command runs as usual.
repo="$(new_repo killed)"
key_line | commit_file "$repo" settings.txt "Add settings"
for n in 1 2 3; do
  echo "$n" | commit_file "$repo" notes.txt "Change notes $n"
done
mkdir "$work/killed-git"
{
  echo '#!/usr/bin/env bash'
  printf 'real=%q\n' "$(type -P git)"
  # gitleaks runs git -C <repository> log.
  echo 'if [ "${3:-}" != log ]; then exec "$real" "$@"; fi'
  echo '"$real" "$@" --max-count=2'
  echo 'exit 137'
} > "$work/killed-git/git"
chmod +x "$work/killed-git/git"
PATH="$work/killed-git:$PATH" expect "git log that stops early" "$repo" 3 "git log did not finish, so the history was not fully scanned." || true

if [ "$failures" -ne 0 ]; then
  echo "$failures case(s) did not behave as expected." >&2
  exit 1
fi
echo "Every case behaved as expected."
