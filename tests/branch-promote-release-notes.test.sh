#!/usr/bin/env bash
# Run with bash tests/branch-promote-release-notes.test.sh
set -euo pipefail

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
scratch=$(mktemp -d "$root/tests/.release-notes.XXXXXX")
trap 'rm -rf "$scratch"' EXIT
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null GIT_ALLOW_PROTOCOL=file

# Extract only the note selection, stopping before regional formatting or gh.
sed -n '/^      - name: Create GitHub Release$/,/^      - name: /{
  /^          COUNT=/,/^          \[ "\$REGIONS_SET"/{
    /^          \[ "\$REGIONS_SET"/d
    s/^          //p
  }
}' "$root/.github/workflows/reusable-branch-promote.yml" > "$scratch/select.sh"
grep -q '^NOTES=' "$scratch/select.sh"
# Keep selection pipe-free so no downstream reader can close early.
if grep -Fq '|' "$scratch/select.sh"; then
  echo "FAIL: release note selection must not use a pipeline" >&2
  exit 1
fi

# Pad only the omitted subjects, leaving the expected notes easy to inspect.
printf -v padding '%08192d' 0
for n in 7 50 250; do
  git init -q -b main "$scratch/$n"
  cd "$scratch/$n"
  # Commit 0 represents the previous production SHA and must be excluded.
  suffix=
  for ((i=0; i<=n; i++)); do
    if ((i > 50)); then suffix=" $padding"; fi
    printf 'commit refs/heads/main\ncommitter Fixture <test@example.org> %d +0000\ndata <<END\nchange %d%s\nEND\n\n' "$((1700000000+i))" "$i" "$suffix"
  done | git fast-import --quiet

  if ((n > 50)); then
    range="HEAD~$n..HEAD"
    bytes=$(git log "$range" --format="- %h %s (%an)" --reverse | wc -c)
    # Require SIGPIPE specifically, so unrelated Git or head errors can't pass.
    status=0
    git log "$range" --format="- %h %s (%an)" --reverse | head -50 > /dev/null || status=$?
    if ((status != 141)); then
      echo "FAIL: original pipeline exited $status, expected 141 ($bytes bytes)" >&2
      exit 1
    fi
    echo "PASS: $n commits, $bytes bytes, original pipeline exited 141 (SIGPIPE)"
  fi

  PREV_SHA="HEAD~$n" SHA=HEAD bash -euo pipefail -c '
    source "$1"
    printf "%s\n" "$NOTES"
  ' bash "$scratch/select.sh" > notes || {
    echo "FAIL: selection exited $? for $n commits" >&2
    exit 1
  }

  limit=$((n > 50 ? 50 : n))
  for ((i=1; i<=limit; i++)); do
    printf -- '- %s change %d (Fixture)\n' "$(git rev-parse --short "HEAD~$((n-i))")" "$i"
  done > expected
  if ((n > 50)); then
    printf '_(%d more commits not shown)_\n' "$((n-50))" >> expected
  fi
  diff -u expected notes
  echo "PASS: $n commits, exit 0, $limit notes in order from change 1 to change $limit"
done
