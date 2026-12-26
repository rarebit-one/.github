"""Run the reusable's Slack release-thread steps against a stub curl that records each call."""
import base64
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

workflow = yaml.safe_load(Path(".github/workflows/reusable-branch-promote.yml").read_text())
steps = workflow["jobs"]["promote"]["steps"]
by_id = {s.get("id", s.get("name")): s for s in steps}
ROOT = by_id["slack_root"]
OUTCOME = by_id["Post Slack release outcome"]

# Records the URL, auth header and JSON body of every call, honours -o, and answers
# with $STUB_<METHOD> (default {"ok":true,...}) or fails when $STUB_FAIL names the method.
STUB = r'''#!/usr/bin/env python3
import json, os, sys
args, out, url, auth = sys.argv[1:], None, None, None
for i, a in enumerate(args):
    if a == "-o": out = args[i + 1]
    elif a == "-H" and args[i + 1].startswith("Authorization:"): auth = args[i + 1]
    elif a.startswith("https://"): url = a
body = sys.stdin.read() if "@-" in args else ""
method = url.rsplit("/", 1)[-1]
with open(os.environ["STUB_LOG"], "a") as log:
    log.write(json.dumps({"method": method, "auth": auth, "body": json.loads(body)}) + "\n")
if os.environ.get("STUB_FAIL") == method:
    sys.exit(7)
key = "STUB_" + method.replace(".", "_").upper()
resp = os.environ.get(key, json.dumps({"ok": True, "ts": "1700000000.000100"}))
if out: open(out, "w").write(resp)
else: print(resp)
'''

CHANNEL, TOKEN, TS, TAG = "C0TEST", "test-token", "1700000000.000100", "v2026.01.02.1"


class SlackThread(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        stub = self.root / "bin/curl"
        stub.parent.mkdir()
        stub.write_text(STUB)
        stub.chmod(0o755)
        self.log = self.root / "calls.jsonl"
        self.env = dict(PATH=str(stub.parent) + os.pathsep + os.environ["PATH"], HOME=tmp.name,
                        GIT_CONFIG_NOSYSTEM="1", STUB_LOG=str(self.log),
                        GITHUB_OUTPUT=str(self.root / "output"))
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "test@example.invalid")
        self.git("commit", "-q", "--allow-empty", "-m", "before")
        self.base = self.git("rev-parse", "HEAD")
        for subject in ("Add widgets (#12)", "Fix the thing (#13)", "chore: no PR number"):
            self.git("commit", "-q", "--allow-empty", "-m", subject)
        self.sha = self.git("rev-parse", "HEAD")

    def git(self, *args):
        return subprocess.run(("git",) + args, cwd=self.root, env=self.env, check=True,
                              capture_output=True, text=True).stdout.strip()

    def run_step(self, step, **env):
        output = self.root / "output"
        output.write_text("")
        # Actions' default shell for `run:` on Linux.
        proc = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]],
                              cwd=self.root, env={**self.env, **env}, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, (proc.stdout, proc.stderr))
        outputs = dict(line.split("=", 1) for line in output.read_text().splitlines())
        return outputs, proc.stdout

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def post_root(self, **env):
        base = dict(SLACK_BOT_TOKEN=TOKEN, CHANNEL=CHANNEL, REPO="octo-org/app",
                    SERVER_URL="https://github.example", SHA=self.sha, TAG=TAG, COUNT="3",
                    BASE=self.base, BRANCHES="production")
        return self.run_step(ROOT, **{**base, **env})

    def outcome(self, outputs, **env):
        base = dict(SLACK_BOT_TOKEN=TOKEN, CHANNEL=CHANNEL, THREAD_TS=outputs.get("thread_ts", ""),
                    ROOT_TEXT_B64=outputs.get("root_text_b64", ""), TAG=TAG, PROMOTE="success",
                    DEPLOY="", PHASE="", HEALTH="", BRANCHES="production", REGIONS_OK="",
                    REGIONS_BAD="", SIGNED_FAILURE="false")
        return self.run_step(OUTCOME, **{**base, **env})

    def release(self, **env):
        """Root post plus outcome; returns (root, reply, update) request bodies."""
        outputs, _ = self.post_root()
        self.assertEqual(outputs["thread_ts"], TS)
        self.outcome(outputs, **env)
        calls = self.calls()
        self.assertTrue(all(c["auth"] == "Authorization: Bearer " + TOKEN for c in calls))
        self.assertEqual([c["method"] for c in calls],
                         ["chat.postMessage", "chat.postMessage", "chat.update"])
        root, reply, update = (c["body"] for c in calls)
        # Exactly one parent; the outcome is threaded under it and never broadcast.
        self.assertNotIn("thread_ts", root)
        self.assertEqual(root["channel"], CHANNEL)
        self.assertEqual(reply["thread_ts"], TS)
        self.assertNotIn("reply_broadcast", reply)
        self.assertEqual((update["channel"], update["ts"]), (CHANNEL, TS))
        self.assertNotIn("thread_ts", update)
        # The parent's first line mirrors the reply; the root's detail lines are unchanged.
        root_lines = root["text"].split("\n")
        self.assertTrue(root_lines[0].startswith("🚀 *Production release started*"))
        self.assertEqual(update["text"], "\n".join([reply["text"]] + root_lines[1:]))
        self.assertIn("*Tag:* <https://github.example/octo-org/app/releases/tag/%s|%s>" % (TAG, TAG),
                      update["text"])
        self.assertIn("|#13 Fix the thing>", update["text"])
        self.assertNotIn("started", update["text"])
        return root, reply, update

    def assertStatus(self, update, prefix):
        self.assertTrue(update["text"].startswith(prefix), update["text"])

    def test_root_output_round_trips(self):
        outputs, _ = self.post_root()
        text = self.calls()[0]["body"]["text"]
        self.assertEqual(base64.b64decode(outputs["root_text_b64"]).decode(), text)
        self.assertEqual(text.count("\n"), 6)  # status, tag, commit, branches, PRs:, #12, #13

    def test_live_on_production(self):
        _, _, update = self.release(DEPLOY="success", PHASE="ACTIVE", HEALTH="ok")
        self.assertStatus(update, "✅ *Live on production* (`%s`)" % TAG)

    def test_promoted_and_healthy_regions(self):
        _, _, update = self.release(REGIONS_OK="west east")
        self.assertStatus(update, "✅ *Promoted and healthy* (`%s`)" % TAG)

    def test_promote_failure(self):
        _, _, update = self.release(PROMOTE="failure")
        self.assertStatus(update, "❌ *Promotion did not complete* (promote step: `failure`)")

    def test_unhealthy_region(self):
        _, _, update = self.release(REGIONS_OK="east", REGIONS_BAD="west")
        self.assertStatus(update, "🚨 *Promoted* `%s`, but these regions are not healthy: west." % TAG)

    def test_deploy_or_health_failure_is_not_live(self):
        for env in (dict(DEPLOY="failure", PHASE="ERROR"),
                    dict(DEPLOY="failure", PHASE="ACTIVE", HEALTH="unreachable")):
            with self.subTest(env=env):
                self.log.unlink(missing_ok=True)
                _, _, update = self.release(**env)
                self.assertStatus(update, "⚠️ *Promoted but not confirmed live* (`%s`)" % TAG)
                self.assertNotIn("Live on production", update["text"])

    def test_rollout_not_watched(self):
        _, _, update = self.release(DEPLOY="skipped")
        self.assertStatus(update, "➡️ *Promoted* `%s` to `production`." % TAG)

    def test_signed_failure(self):
        _, _, update = self.release(SIGNED_FAILURE="true", PROMOTE="success")
        self.assertStatus(update, "Signed promotion failed.")

    def test_cancelled_or_missing_outcomes_are_soft(self):
        for env in (dict(PROMOTE="", DEPLOY="", BRANCHES=""),
                    dict(PROMOTE="cancelled"),
                    dict(PROMOTE="success", DEPLOY="cancelled", PHASE="", HEALTH="")):
            with self.subTest(env=env):
                self.log.unlink(missing_ok=True)
                _, _, update = self.release(**env)
                self.assertNotIn("Live on production", update["text"])
        self.assertStatus(update, "⚠️ *Promoted but not confirmed live*")

    def test_update_failure_is_a_warning(self):
        outputs, _ = self.post_root()
        _, out = self.outcome(outputs, STUB_CHAT_UPDATE='{"ok":false,"error":"cant_update_message"}')
        self.assertIn("::warning::Slack parent update failed: cant_update_message", out)
        self.log.unlink()
        _, out = self.outcome(outputs, STUB_FAIL="chat.update")
        self.assertIn("::warning::Slack parent update failed", out)

    def test_long_parent_is_capped_on_whole_lines(self):
        for n in range(20, 35):
            self.git("commit", "-q", "--allow-empty", "-m", "%s (#%d)" % ("x" * 300, n))
        self.sha = self.git("rev-parse", "HEAD")
        outputs, _ = self.post_root()
        root = self.calls()[0]["body"]["text"]
        self.assertGreater(len(root), 4000)
        self.outcome(outputs)
        reply, update = (c["body"] for c in self.calls()[1:])
        self.assertLessEqual(len(update["text"]), 4000)
        lines = update["text"].split("\n")
        self.assertEqual(lines[-1], "…")
        self.assertEqual(lines[:-1], [reply["text"]] + root.split("\n")[1:len(lines) - 1])

    def test_missing_root_text_or_ts_skips_update(self):
        outputs, _ = self.post_root()
        for env in (dict(ROOT_TEXT_B64=""), dict(ROOT_TEXT_B64="!!not base64"), dict(THREAD_TS="")):
            with self.subTest(env=list(env)):
                self.log.unlink(missing_ok=True)
                _, out = self.outcome(outputs, **env)
                self.assertNotIn("chat.update", [c["method"] for c in self.calls()])
                self.assertIn("::warning::Slack parent update failed", out)

    def test_unconfigured_posts_nothing(self):
        for env in (dict(SLACK_BOT_TOKEN=""), dict(CHANNEL="")):
            with self.subTest(env=list(env)):
                outputs, out = self.post_root(**env)
                self.assertEqual(outputs, {})
                self.assertIn("::warning::", out)
        self.assertEqual(self.calls(), [])

    def test_root_post_failure_leaves_no_thread(self):
        outputs, out = self.post_root(STUB_CHAT_POSTMESSAGE='{"ok":false,"error":"not_in_channel"}')
        self.assertEqual(outputs, {})
        self.assertIn("::warning::Slack post failed: not_in_channel", out)

    def test_gates(self):
        # Dry runs and no-op re-runs (production already at target) post no root, so
        # the outcome step, gated on the root's ts, neither replies nor updates, and
        # nothing else in the job can post a second parent.
        self.assertIn("steps.check.outputs.skip != 'true'", ROOT["if"])
        self.assertIn("inputs.dry_run != true", ROOT["if"])
        self.assertEqual(OUTCOME["if"], "always() && steps.slack_root.outputs.thread_ts != ''")
        self.assertTrue(ROOT["continue-on-error"] and OUTCOME["continue-on-error"])
        self.assertEqual(OUTCOME["env"]["ROOT_TEXT_B64"], "${{ steps.slack_root.outputs.root_text_b64 }}")
        posters = [s.get("id", s["name"]) for s in steps if "slack.com/api" in s.get("run", "")]
        self.assertEqual(posters, ["slack_root", "Post Slack release outcome"])


if __name__ == "__main__":
    unittest.main()
