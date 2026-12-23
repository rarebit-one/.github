#!/usr/bin/env python3
"""Pins pin-check's pin-integrity step in .github/workflows/pin-check.yml.

The checker is extracted verbatim from its heredoc in the workflow, so this
test cannot drift from what actually runs. Each case covers a shape from G15:

  - GitHub API returns 403 on the first lookup (rate-limit) -> "unverified",
    not "DOES NOT EXIST"; step exits non-zero
  - Both lookups return 403 (commits AND git/tags) -> same result
  - Network error (status 0) on both lookups -> "unverified" with status "0"
  - Both lookups return genuine 404 -> dead pin still reported as DOES NOT EXIST
  - First lookup returns 200 with matching SHA -> resolved (exits 0)

urlopen is patched so no real network calls are made.

Run: python3 tests/pin-integrity.test.py
"""
import importlib
import os
import sys
import tempfile
import textwrap
import types
import unittest
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WF = os.path.join(ROOT, ".github", "workflows", "pin-check.yml")

# ---------------------------------------------------------------------------
# Extract the embedded script from its heredoc in pin-check.yml
# ---------------------------------------------------------------------------

def _extract_pin_integrity():
    with open(WF, encoding="utf-8") as fh:
        lines = fh.readlines()
    inside = False
    out = []
    for line in lines:
        if not inside:
            if "<<'PIN_INTEGRITY_EOF'" in line:
                inside = True
            continue
        # End marker: "PIN_INTEGRITY_EOF" at the start of the (possibly
        # indented) line, with no leading content other than spaces.
        if line.strip() == "PIN_INTEGRITY_EOF":
            break
        # Strip the 10-space heredoc indent the workflow uses.
        out.append(line[10:] if line.startswith("          ") else line)
    return "".join(out)


_SOURCE = _extract_pin_integrity()
assert "def classify" in _SOURCE, f"Could not extract pin_integrity from {WF}"
assert "_api_with_retry" in _SOURCE, "New retry helper not found — workflow may not have been patched"


def _load_module(monkeypatch_urlopen=None):
    """Compile and exec the extracted source in a fresh module namespace.

    monkeypatch_urlopen: if given, replaces urllib.request.urlopen in the
    module's namespace before returning, so api() never makes real calls.
    """
    mod = types.ModuleType("pin_integrity")
    mod.__file__ = WF
    # Seed environment so OWNER/TOKEN defaults don't blow up
    os.environ.setdefault("REPO_OWNER", "some-owner")
    os.environ.setdefault("GITHUB_TOKEN", "")
    exec(compile(_SOURCE, WF, "exec"), mod.__dict__)  # noqa: S102
    if monkeypatch_urlopen is not None:
        mod.urllib.request.urlopen = monkeypatch_urlopen
    return mod


# ---------------------------------------------------------------------------
# urlopen stubs
# ---------------------------------------------------------------------------

def _stub_urlopen(responses):
    """Return a urlopen replacement that pops from *responses* on each call.

    Each entry is either:
      - an int status code  -> returns a fake response with that status
        (body is ``{}`` so callers see a dict but no useful fields)
      - a tuple (int, dict) -> returns a fake response with that status/body
      - "neterr"            -> raises a plain Exception (simulates network err)
      - an Exception        -> raises it
    """
    import io
    import json as _json

    calls = list(reversed(responses))  # pop() from the end = left-to-right

    class _FakeResponse:
        def __init__(self, status, body):
            self.status = status
            self._data = _json.dumps(body).encode()

        def read(self, *a):
            return self._data

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

    def _urlopen(req, timeout=None):
        if not calls:
            raise AssertionError("urlopen called more times than stubs provided")
        entry = calls.pop()
        if entry == "neterr" or isinstance(entry, Exception):
            raise (entry if isinstance(entry, Exception) else OSError("simulated network error"))
        if isinstance(entry, tuple):
            status, body = entry
        else:
            status, body = int(entry), {}
        if status >= 400:
            # HTTPError carries the code on .code
            err = urllib.error.HTTPError(
                url="https://api.github.com/fake",
                code=status,
                msg=f"HTTP {status}",
                hdrs={},
                fp=io.BytesIO(_json.dumps(body).encode()),
            )
            raise err
        resp = _FakeResponse(status, body)
        # patch json.load behaviour: the module calls json.load(r), not r.read()
        # We need to make json.load work on our fake response.
        import json as _json2
        original_load = _json2.load

        def _patched_load(fp, **kw):
            if fp is resp:
                return body
            return original_load(fp, **kw)

        import json
        json.load = _patched_load
        return resp

    return _urlopen


# ---------------------------------------------------------------------------
# A simpler stub that patches api() directly on the module
# ---------------------------------------------------------------------------

def _patch_api(mod, responses):
    """Replace mod.api with a stub that returns (status, body) from *responses*.

    Each entry:
      - int               -> (int, None)
      - tuple (int, body) -> (int, body)
      - "neterr"          -> (0, None)
    Also replaces mod._api_with_retry to call the same stub (with retry disabled
    via the same canned responses) so we can test exact call counts.
    """
    calls = list(reversed(responses))

    def _fake_api(path):
        if not calls:
            raise AssertionError(f"api() called more times than stubs: path={path}")
        entry = calls.pop()
        if entry == "neterr":
            return 0, None
        if isinstance(entry, tuple):
            return entry
        return int(entry), None

    mod.api = _fake_api

    # _api_with_retry wraps api(); because we replaced api, it already works
    # correctly -- but time.sleep would add real delay. Neutralise it.
    import time as _time
    real_sleep = _time.sleep
    mod.time.sleep = lambda *a: None  # no-op in tests
    return calls  # let callers inspect remaining entries


# ---------------------------------------------------------------------------
# Fixture: a minimal .github/workflows dir with one third-party SHA pin
# ---------------------------------------------------------------------------

SHA = "aabbccdd" * 5  # 40 hex chars
SHA_REAL = SHA  # for "resolved" test, api returns this sha

FIXTURE_WF = textwrap.dedent(f"""\
    on: push
    jobs:
      a:
        runs-on: ubuntu-latest
        steps:
          - uses: actions/checkout@{SHA} # pinned
            with:
              persist-credentials: false
""")


def _make_fixture(tmp):
    d = os.path.join(tmp, ".github", "workflows")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "wf.yml"), "w") as fh:
        fh.write(FIXTURE_WF)
    return tmp


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class PinIntegrityTest(unittest.TestCase):

    def _run_main(self, mod, path):
        """Call mod.main() with sys.argv set to [script, path]."""
        orig = sys.argv[:]
        try:
            sys.argv = ["pin_integrity.py", path]
            return mod.main()
        finally:
            sys.argv = orig

    def _capture(self, mod, path):
        """Run main(), capture stdout, return (rc, output)."""
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = self._run_main(mod, path)
        return rc, buf.getvalue()

    # --- 403 on first lookup (commits endpoint) → unverified, not DOES NOT EXIST

    def test_403_first_lookup_is_unverified_not_dead(self):
        """403 on /commits/{sha} (after retry) → 'could not verify … 403', exit 1."""
        with tempfile.TemporaryDirectory() as tmp:
            path = _make_fixture(tmp)
            mod = _load_module()
            os.environ["REPO_OWNER"] = "some-owner"
            # First lookup: 403 on first attempt, 403 on retry → unverified
            # (retry fires because 403 not in _NOT_FOUND; we supply two 403s)
            _patch_api(mod, [403, 403])
            rc, out = self._capture(mod, path)
        self.assertEqual(rc, 1, f"expected exit 1, got {rc}\n{out}")
        self.assertIn("could not verify", out, out)
        self.assertIn("403", out, out)
        self.assertNotIn("DOES NOT EXIST", out, out)

    # --- 403 on both lookups (commits AND git/tags) → still unverified

    def test_403_both_lookups_unverified(self):
        """403 on both /commits and /git/tags → unverified, exit 1."""
        with tempfile.TemporaryDirectory() as tmp:
            path = _make_fixture(tmp)
            mod = _load_module()
            os.environ["REPO_OWNER"] = "some-owner"
            # Two calls per lookup (initial + retry), two lookups = 4 stubs
            _patch_api(mod, [403, 403, 403, 403])
            rc, out = self._capture(mod, path)
        self.assertEqual(rc, 1, f"expected exit 1, got {rc}\n{out}")
        self.assertIn("could not verify", out, out)
        self.assertIn("403", out, out)
        self.assertNotIn("DOES NOT EXIST", out, out)

    # --- network error on both lookups → unverified with status "0"

    def test_neterr_both_lookups_unverified(self):
        """Network error on both lookups → 'could not verify … 0', exit 1."""
        with tempfile.TemporaryDirectory() as tmp:
            path = _make_fixture(tmp)
            mod = _load_module()
            os.environ["REPO_OWNER"] = "some-owner"
            # neterr → status 0; retry also fires (0 not in _NOT_FOUND)
            _patch_api(mod, ["neterr", "neterr", "neterr", "neterr"])
            rc, out = self._capture(mod, path)
        self.assertEqual(rc, 1, f"expected exit 1, got {rc}\n{out}")
        self.assertIn("could not verify", out, out)
        # status reported as "0" for network errors
        self.assertIn(": GitHub API returned 0", out, out)
        self.assertNotIn("DOES NOT EXIST", out, out)

    # --- genuine 404 on both lookups → dead pin (old behaviour preserved)

    def test_404_both_lookups_is_dead(self):
        """404 on both lookups → DOES NOT EXIST, exit 1."""
        with tempfile.TemporaryDirectory() as tmp:
            path = _make_fixture(tmp)
            mod = _load_module()
            os.environ["REPO_OWNER"] = "some-owner"
            # 404 is in _NOT_FOUND, so no retry: one call each
            _patch_api(mod, [404, 404])
            rc, out = self._capture(mod, path)
        self.assertEqual(rc, 1, f"expected exit 1, got {rc}\n{out}")
        self.assertIn("DOES NOT EXIST", out, out)
        self.assertNotIn("could not verify", out, out)

    # --- 200 with matching SHA → resolved, exits 0

    def test_200_resolved_exits_zero(self):
        """200 from /commits/{sha} with matching SHA → resolved, exit 0."""
        with tempfile.TemporaryDirectory() as tmp:
            path = _make_fixture(tmp)
            mod = _load_module()
            os.environ["REPO_OWNER"] = "some-owner"
            # First lookup: 200, body has sha matching SHA
            _patch_api(mod, [(200, {"sha": SHA})])
            rc, out = self._capture(mod, path)
        self.assertEqual(rc, 0, f"expected exit 0, got {rc}\n{out}")
        self.assertIn("1 pin(s) resolved", out, out)
        self.assertNotIn("DOES NOT EXIST", out, out)
        self.assertNotIn("could not verify", out, out)

    # --- summary line always includes unverified count

    def test_summary_includes_unverified_count(self):
        """Summary line names unverified pin count even when non-zero."""
        with tempfile.TemporaryDirectory() as tmp:
            path = _make_fixture(tmp)
            mod = _load_module()
            os.environ["REPO_OWNER"] = "some-owner"
            _patch_api(mod, [403, 403])
            rc, out = self._capture(mod, path)
        self.assertIn("1 unverified pin(s)", out, out)

    # --- no retry on 404 (retry would expand stub list; test exact call count)

    def test_no_retry_on_404(self):
        """404 is a definitive answer; _api_with_retry must not retry it."""
        with tempfile.TemporaryDirectory() as tmp:
            path = _make_fixture(tmp)
            mod = _load_module()
            os.environ["REPO_OWNER"] = "some-owner"
            remaining = _patch_api(mod, [404, 404])
            self._run_main(mod, path)
        # Both stubs consumed (one per lookup, no extra retries)
        self.assertEqual(len(remaining), 0, "stub list not fully consumed — unexpected retry on 404")


if __name__ == "__main__":
    unittest.main(verbosity=2)
