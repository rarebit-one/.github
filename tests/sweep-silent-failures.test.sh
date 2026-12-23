#!/usr/bin/env bash
# Pins the silent-failure fixes in pr-health-sweep.sh and dependabot-sweep.sh:
#
#   G7: when `gh search prs` fails (e.g. HTTP 403), both scripts must exit
#       non-zero and print ::error — not silently report all counts as 0.
#   G8: when `gh pr view` fails for a dependabot PR, the sweep skips that PR
#       with a ::warning and reports it in GITHUB_OUTPUT as unreadable_count=1,
#       rather than aborting the whole pass with no narration.
#
# The fake `gh` on PATH is controlled by the GH_STUB_MODE env var:
#   searchfail — `gh search prs` exits 1 (simulates a 403 / API error)
#   viewfail   — `gh search prs` succeeds with one fake PR; `gh pr view` exits 1
#   happy      — `gh search prs` returns zero rows (empty org, clean pass)
#
# NixOS note: the system bashrc can re-inject the real gh on PATH. We invoke
# the scripts with `bash --norc --noprofile` to prevent that, and assert the
# fake gh was actually called before trusting results.
#
# Run: bash tests/sweep-silent-failures.test.sh
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PR_HEALTH="$ROOT/.github/scripts/pr-health-sweep.sh"
DEP_SWEEP="$ROOT/.github/scripts/dependabot-sweep.sh"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

# ── fake gh ──────────────────────────────────────────────────────────────────
# Records the subcommand, then acts according to GH_STUB_MODE.
mkdir -p "$TMP/bin"
cat > "$TMP/bin/gh" <<'STUB'
#!/usr/bin/env bash
echo "$*" >> "$TMP/gh-calls"
subcmd="$1"; shift
case "$subcmd" in
  search)
    # `gh search prs …`
    case "${GH_STUB_MODE:-happy}" in
      searchfail)
        echo "HTTP 403: Resource not accessible by integration" >&2
        exit 1
        ;;
      viewfail|happy)
        # viewfail: return exactly one PR row so the loop runs and calls gh pr view
        # happy: return no rows (empty search result)
        if [ "${GH_STUB_MODE:-happy}" = "viewfail" ]; then
          printf 'rarebit-one/some-repo\t42\n'
        fi
        exit 0
        ;;
    esac
    ;;
  pr)
    action="$1"; shift
    case "$action" in
      view)
        case "${GH_STUB_MODE:-happy}" in
          viewfail)
            echo "HTTP 404: Not Found" >&2
            exit 1
            ;;
          *)
            # Should not be reached in searchfail or happy mode.
            echo "armed	CLEAN	MERGEABLE	chore: bump foo	2026-01-01T00:00:00Z"
            exit 0
            ;;
        esac
        ;;
      *)
        exit 0
        ;;
    esac
    ;;
  api)
    echo '0'
    exit 0
    ;;
  *)
    exit 0
    ;;
esac
STUB
chmod +x "$TMP/bin/gh"
# Inject $TMP into the stub so it can record calls.
sed -i "s|\"\$TMP/gh-calls\"|\"$TMP/gh-calls\"|" "$TMP/bin/gh"

pass=0; fail=0
ok()  { pass=$((pass+1)); echo "ok   - $1"; }
bad() { fail=$((fail+1)); echo "FAIL - $1"; [ -n "${2:-}" ] && printf '       %s\n' "$2"; }

assert_fake_gh_called() {
  # Verify the fake gh was invoked at all; if not, PATH isolation failed and
  # the results are untrustworthy.
  if [ ! -f "$TMP/gh-calls" ]; then
    fail=$((fail+1))
    echo "FATAL: fake gh was never called — PATH isolation failed"
    echo "  (a system bashrc may have restored the real gh on PATH)"
    exit 1
  fi
}

run_script() {
  local script="$1" mode="$2"
  rm -f "$TMP/gh-calls" "$TMP/narration.txt" "$TMP/github-output"
  : > "$TMP/github-output"
  GH_STUB_MODE="$mode" ORG=rarebit-one DRY_RUN=true \
    NARRATION_FILE="$TMP/narration.txt" \
    GITHUB_OUTPUT="$TMP/github-output" \
    PATH="$TMP/bin:$PATH" \
    bash --norc --noprofile "$script" 2>&1
}

# ─────────────────────────────────────────────────────────────────────────────
# MODE=searchfail: both scripts must exit non-zero and emit ::error
# ─────────────────────────────────────────────────────────────────────────────

echo "--- pr-health-sweep: searchfail ---"
out=$(run_script "$PR_HEALTH" searchfail) && rc=0 || rc=$?
assert_fake_gh_called
if [ "$rc" -ne 0 ]; then ok "pr-health-sweep exits non-zero on search failure"
else bad "pr-health-sweep exits non-zero on search failure" "rc=$rc"; fi
if printf '%s\n' "$out" | grep -q '::error::'; then ok "pr-health-sweep emits ::error on search failure"
else bad "pr-health-sweep emits ::error on search failure" "output: $out"; fi
if ! printf '%s\n' "$out" | grep -q 'open non-dependabot PRs: 0'; then ok "pr-health-sweep does not report fake all-clear count"
else bad "pr-health-sweep does not report fake all-clear count" "output: $out"; fi

echo "--- dependabot-sweep: searchfail ---"
rm -f "$TMP/gh-calls"
out=$(run_script "$DEP_SWEEP" searchfail) && rc=0 || rc=$?
assert_fake_gh_called
if [ "$rc" -ne 0 ]; then ok "dependabot-sweep exits non-zero on search failure"
else bad "dependabot-sweep exits non-zero on search failure" "rc=$rc"; fi
if printf '%s\n' "$out" | grep -q '::error::'; then ok "dependabot-sweep emits ::error on search failure"
else bad "dependabot-sweep emits ::error on search failure" "output: $out"; fi

# ─────────────────────────────────────────────────────────────────────────────
# MODE=viewfail: dependabot-sweep must exit 0 with ::warning and unreadable=1
# (pr-health-sweep is unaffected by G8; it already had a skip pattern)
# ─────────────────────────────────────────────────────────────────────────────

echo "--- dependabot-sweep: viewfail ---"
rm -f "$TMP/gh-calls"
out=$(run_script "$DEP_SWEEP" viewfail) && rc=0 || rc=$?
assert_fake_gh_called
if [ "$rc" -eq 0 ]; then ok "dependabot-sweep exits 0 when pr view fails"
else bad "dependabot-sweep exits 0 when pr view fails" "rc=$rc output: $out"; fi
if printf '%s\n' "$out" | grep -q '::warning::'; then ok "dependabot-sweep emits ::warning for unreadable PR"
else bad "dependabot-sweep emits ::warning for unreadable PR" "output: $out"; fi
unreadable_in_output=$(grep '^unreadable_count=' "$TMP/github-output" | cut -d= -f2 || echo "not-found")
if [ "$unreadable_in_output" = "1" ]; then ok "dependabot-sweep outputs unreadable_count=1"
else bad "dependabot-sweep outputs unreadable_count=1" "got: unreadable_count=$unreadable_in_output"; fi
# sweep complete line must include unreadable=1
if printf '%s\n' "$out" | grep -q 'unreadable=1'; then ok "dependabot-sweep sweep-complete line shows unreadable=1"
else bad "dependabot-sweep sweep-complete line shows unreadable=1" "output: $out"; fi

# ─────────────────────────────────────────────────────────────────────────────
# MODE=happy: both scripts exit 0 with zero counts (unchanged behaviour)
# ─────────────────────────────────────────────────────────────────────────────

echo "--- pr-health-sweep: happy path ---"
rm -f "$TMP/gh-calls"
out=$(run_script "$PR_HEALTH" happy) && rc=0 || rc=$?
assert_fake_gh_called
if [ "$rc" -eq 0 ]; then ok "pr-health-sweep exits 0 on empty org"
else bad "pr-health-sweep exits 0 on empty org" "rc=$rc output: $out"; fi
if printf '%s\n' "$out" | grep -q 'open non-dependabot PRs: 0'; then ok "pr-health-sweep reports 0 open PRs"
else bad "pr-health-sweep reports 0 open PRs" "output: $out"; fi

echo "--- dependabot-sweep: happy path ---"
rm -f "$TMP/gh-calls"
out=$(run_script "$DEP_SWEEP" happy) && rc=0 || rc=$?
assert_fake_gh_called
if [ "$rc" -eq 0 ]; then ok "dependabot-sweep exits 0 on empty org"
else bad "dependabot-sweep exits 0 on empty org" "rc=$rc output: $out"; fi
if printf '%s\n' "$out" | grep -q 'open dependabot PRs: 0'; then ok "dependabot-sweep reports 0 open PRs"
else bad "dependabot-sweep reports 0 open PRs" "output: $out"; fi

echo ""
echo "sweep-silent-failures: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
