#!/usr/bin/env python3
"""Tests for the WoW delta guard in render_report and for load_prev.

Self-contained, no network. Loads audit.py directly.
Run: `python3 tests/audit-wow-delta.test.py` (exits non-zero on failure).
"""
import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, path))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


audit = _load("audit", "audit/audit.py")


def _snapshot(window_days=7, scope="auto", total_runs=200, total_minutes=500.0):
    """Return a minimal collect()-style data dict."""
    return {
        "generated_at": "2026-01-01T00:00:00+00:00",
        "window_days": window_days,
        "scope": scope,
        "org": "test-org",
        "since": "2025-12-25T00:00:00+00:00",
        "repos_audited": [],
        "total_runs": total_runs,
        "total_minutes": total_minutes,
        "workflows": [],
    }


def test_matching_prev_gives_delta():
    cur = _snapshot(window_days=7, scope="auto", total_runs=200, total_minutes=500.0)
    prev = _snapshot(window_days=7, scope="auto", total_runs=180, total_minutes=450.0)
    report = audit.render_report(cur, prev)
    assert "**WoW delta:**" in report, "Expected WoW delta line when window and scope match"
    assert "runs +20" in report, "Expected run delta of +20"
    assert "minutes +50" in report, "Expected minute delta of +50"
    print("matching prev gives delta OK")


def test_mismatched_window_skips_delta():
    cur = _snapshot(window_days=7, scope="auto")
    prev = _snapshot(window_days=30, scope="auto", total_runs=860, total_minutes=2000.0)
    report = audit.render_report(cur, prev)
    assert "**WoW delta:**" not in report, "Should not emit delta when window differs"
    assert "WoW delta skipped: previous snapshot used window 30 days" in report
    print("mismatched window skips delta OK")


def test_mismatched_scope_skips_delta():
    cur = _snapshot(window_days=7, scope="auto")
    prev = _snapshot(window_days=7, scope="all", total_runs=860, total_minutes=2000.0)
    report = audit.render_report(cur, prev)
    assert "**WoW delta:**" not in report, "Should not emit delta when scope differs"
    assert "scope all" in report, "Skip note should mention previous scope"
    print("mismatched scope skips delta OK")


def test_no_prev_gives_no_delta():
    report = audit.render_report(_snapshot(), None)
    assert "WoW delta" not in report, "Should not emit any delta line when prev is None"
    print("no prev gives no delta OK")


def test_load_prev():
    assert audit.load_prev("") is None, "Empty path should give None"
    with tempfile.TemporaryDirectory() as tmpdir:
        assert audit.load_prev(os.path.join(tmpdir, "missing.json")) is None

        good = os.path.join(tmpdir, "good.json")
        with open(good, "w") as f:
            json.dump(_snapshot(), f)
        assert audit.load_prev(good)["window_days"] == 7, "Dict JSON should load"

        as_list = os.path.join(tmpdir, "list.json")
        with open(as_list, "w") as f:
            json.dump([1, 2, 3], f)
        assert audit.load_prev(as_list) is None, "Non-dict JSON should give None"

        corrupt = os.path.join(tmpdir, "corrupt.json")
        with open(corrupt, "w") as f:
            f.write("{not json")
        assert audit.load_prev(corrupt) is None, "Corrupt JSON should give None"

        with patch.object(Path, "read_text", side_effect=OSError("disk error")):
            assert audit.load_prev(good) is None, "OSError should give None"
    print("load_prev OK")


if __name__ == "__main__":
    test_matching_prev_gives_delta()
    test_mismatched_window_skips_delta()
    test_mismatched_scope_skips_delta()
    test_no_prev_gives_no_delta()
    test_load_prev()
    print("ALL TESTS PASSED")
