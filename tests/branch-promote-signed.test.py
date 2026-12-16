"""Exercise the reusable's actual shell with disposable SSH keys and local Git remotes."""
import base64
import datetime
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

workflow = yaml.safe_load(Path(".github/workflows/reusable-branch-promote.yml").read_text())
steps = workflow["jobs"]["promote"]["steps"]
by_id = {s.get("id", s.get("name")): s for s in steps}


class Promotion(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.env = dict(PATH=os.environ["PATH"], HOME=tmp.name, RUNNER_TEMP=tmp.name,
                        GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file",
                        GITHUB_OUTPUT=str(self.root / "output"))
        self.key = str(self.root / "key")
        self.cmd("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", self.key)
        self.signers = 'release namespaces="git" ' + Path(self.key + ".pub").read_text()
        self.git("init", "-q", "-b", "main")
        for k, v in [("user.name", "Fixture"), ("user.email", "test@example.invalid"),
                     ("gpg.format", "ssh"), ("user.signingkey", self.key)]:
            self.git("config", k, v)
        self.git("commit", "-q", "-S", "--allow-empty", "-m", "before")
        self.old = self.git("rev-parse", "HEAD")
        self.git("branch", "production", self.old)
        self.git("branch", "west", self.old)
        self.git("commit", "-q", "-S", "--allow-empty", "-m", "target")
        self.sha = self.git("rev-parse", "HEAD")
        self.git("branch", "east", self.sha)
        self.git("clone", "-q", "--bare", ".", "remote.git")
        self.git("remote", "add", "origin", str(self.root / "remote.git"))
        self.git("fetch", "-q", "origin")
        self.tag = "v" + datetime.datetime.now(datetime.timezone.utc).strftime("%Y.%m.%d") + ".1"
        self.raw = self.signed(self.tag, self.sha)
        self.regions("")

    def cmd(self, *argv, fail=False, **env):
        proc = subprocess.run(argv, cwd=self.root, env={**self.env, **env}, capture_output=True)
        self.assertEqual(proc.returncode != 0, fail, (argv, proc.stdout, proc.stderr))
        return proc.stdout

    def git(self, *args):
        return self.cmd("git", *args).decode().strip()

    def signed(self, tag, target):
        self.git("tag", "-s", tag, target, "-m", "Production release")
        raw = self.cmd("git", "cat-file", "tag", tag)
        self.git("tag", "-d", tag)
        return raw

    def step(self, name, fail=False, **env):
        output = self.root / "output"
        output.write_text("")
        self.cmd("bash", "-e", "-c", by_id[name]["run"], fail=fail, **env)
        return dict(line.split("=", 1) for line in output.read_text().splitlines())

    def regions(self, regions):
        self.step("Resolve regions", REGIONS=regions, REQUIRED="true")
        self.state = self.step("check", SHA=self.sha)
        self.expected = "" if self.state["skip"] == "true" else self.step("tag")["tag"]

    def verify(self, fail=False, **opts):
        env = dict(REQUIRED="true", SIGNED_TAG_BASE64=base64.b64encode(self.raw).decode(),
                   ALLOWED_SIGNERS=self.signers, SHA=self.sha, TAG=self.expected,
                   SKIP=self.state["skip"], BRANCHES=self.state["promote_branches"])
        return self.step("signed_tag", fail=fail, **{**env, **opts}).get("oid", "")

    def promote(self, oid, fail=False):
        self.step("promote", fail=fail, SHA=self.sha, TAG=self.expected, TAG_OID=oid,
                  REQUIRED="true" if oid else "false", BRANCHES=self.state["promote_branches"])

    def remote(self, ref):
        return self.git("--git-dir=remote.git", "rev-parse", ref)

    def test_signed_requires_full_commit_on_main(self):
        self.git("tag", "-s", "annotated", self.sha, "-m", "fixture")
        tree = self.git("rev-parse", "HEAD^{tree}")
        orphan = self.git("commit-tree", "-S", tree, "-m", "unrelated")
        for ref in ("", "main", "origin/main", "HEAD", "HEAD~1", "annotated",
                    self.sha[:12], "a" * 39, "a" * 41, "z" * 40, "0" * 40,
                    self.git("rev-parse", "annotated"), tree, orphan):
            with self.subTest(ref=ref):
                self.step("main", fail=True, REQUIRED="true", REF_INPUT=ref)
        for ref in (self.sha, self.sha.upper(), self.old):
            self.assertEqual(self.step("main", REQUIRED="true", REF_INPUT=ref)["sha"], ref.lower())

    def test_legacy_ref_resolution(self):
        for ref in ("", "HEAD", "main", self.sha[:12]):
            self.assertEqual(self.step("main", REQUIRED="false", REF_INPUT=ref)["sha"], self.sha)
        self.assertEqual(self.step("main", REQUIRED="false", REF_INPUT="HEAD~1")["sha"], self.old)

    def test_signed_retry_after_main_advances(self):
        oid = self.verify()
        self.promote(oid)
        self.git("commit", "-q", "-S", "--allow-empty", "-m", "new tip")
        tip = self.git("rev-parse", "HEAD")
        self.assertNotEqual(tip, self.sha)
        resolved = self.step("main", REQUIRED="true", REF_INPUT=self.sha)["sha"]
        self.assertEqual(resolved, self.sha)
        self.regions("")
        self.assertEqual(self.state["skip"], "true")
        self.assertEqual(self.verify(SHA=resolved), oid)
        self.step("main", fail=True, REQUIRED="true", REF_INPUT="main")
        self.verify(fail=True, SHA=tip)
        self.assertEqual(self.remote("production"), self.sha)

    def test_mixed_regions_and_retry(self):
        regions = '[{"branch":"west"},{"branch":"east"}]'
        self.regions(regions)
        self.assertEqual(self.state["promote_branches"], "west")
        oid = self.verify()
        self.assertEqual(self.remote("west"), self.old)  # verification alone is a dry run
        self.assertFalse(self.git("ls-remote", "--tags", "origin"))
        self.promote(oid)
        for ref in ("west", "east"):
            self.assertEqual(self.remote(ref), self.sha)
        self.assertEqual(self.remote(self.tag), oid)
        self.assertEqual(self.cmd("git", "--git-dir=remote.git", "cat-file", "tag", oid), self.raw)
        self.regions(regions)
        self.assertEqual(self.state["skip"], "true")
        self.assertEqual(self.verify(), oid)

    def test_missing_malformed_or_wrong_identity(self):
        for opts in [dict(SIGNED_TAG_BASE64=""), dict(SIGNED_TAG_BASE64="!!"),
                     dict(ALLOWED_SIGNERS=""), dict(REQUIRED="false"),
                     dict(ALLOWED_SIGNERS=self.signers.replace('"git"', '"file"')),
                     dict(TAG=self.tag + "2"), dict(SHA=self.old)]:
            with self.subTest(opts=list(opts)):
                self.verify(fail=True, **opts)
        self.cmd("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", "other")
        self.verify(fail=True, ALLOWED_SIGNERS="release " + (self.root / "other.pub").read_text())
        for raw in (self.raw.replace(b"Production", b"Other"), self.raw + b"junk",
                    self.raw.split(b"-----BEGIN")[0], self.signed(self.tag, self.old)):
            self.verify(fail=True, SIGNED_TAG_BASE64=base64.b64encode(raw).decode())
        self.git("tag", "-s", "inner", self.sha, "-m", "inner")
        self.verify(fail=True, SIGNED_TAG_BASE64=base64.b64encode(self.signed(self.tag, "inner")).decode())
        self.assertEqual(self.remote("production"), self.old)

    def test_retry_after_midnight_requires_exact_annotated_object(self):
        self.git("--git-dir=remote.git", "update-ref", "refs/heads/production", self.sha)
        self.git("fetch", "-q", "origin")
        self.regions("")
        name = "v2020.03.01.3"
        self.raw = self.signed(name, self.sha)
        self.verify(fail=True)  # missing
        self.git("--git-dir=remote.git", "update-ref", "refs/tags/" + name, self.sha)
        self.verify(fail=True)  # lightweight, same SHA
        self.git("--git-dir=remote.git", "update-ref", "-d", "refs/tags/" + name)
        (self.root / "signed.raw").write_bytes(self.raw)
        oid = self.git("hash-object", "-t", "tag", "signed.raw")
        self.git("push", "origin", oid + ":refs/tags/" + name)
        self.assertEqual(self.verify(), oid)
        self.git("tag", "-s", name, self.sha, "-m", "different annotation")
        other = self.cmd("git", "cat-file", "tag", name)
        self.verify(fail=True, SIGNED_TAG_BASE64=base64.b64encode(other).decode())

    def test_atomic_rejection_and_collision(self):
        oid = self.verify()
        hook = self.root / "remote.git/hooks/update"
        hook.write_text('#!/bin/sh\ncase "$1" in refs/tags/*) exit 1;; esac\n')
        hook.chmod(0o700)
        self.promote(oid, fail=True)
        self.assertEqual(self.remote("production"), self.old)
        self.assertFalse(self.git("ls-remote", "--tags", "origin"))
        self.git("--git-dir=remote.git", "update-ref", "refs/tags/" + self.tag, self.old)
        self.verify(fail=True)
        self.promote(oid, fail=True)
        self.assertEqual(self.remote("production"), self.old)

    def test_invalid_regions(self):
        for regions in ('[{"branch":"west"},{"branch":"west"}]',
                        '[{"branch":"west east"}]', '[{"branch":"east:west"}]',
                        '[{"branch":"west..test"}]'):
            self.step("Resolve regions", REGIONS=regions, REQUIRED="true", fail=True)

    def test_multi_region_all_or_none(self):
        self.regions('[{"branch":"west"},{"branch":"production"}]')
        oid = self.verify()
        hook = self.root / "remote.git/hooks/update"
        hook.write_text('#!/bin/sh\ncase "$1" in refs/heads/west) exit 1;; esac\n')
        hook.chmod(0o700)
        self.promote(oid, fail=True)
        for branch in ("west", "production"):
            self.assertEqual(self.remote(branch), self.old)
        self.assertFalse(self.git("ls-remote", "--tags", "origin"))
        hook.unlink()
        self.promote(oid)
        for branch in ("west", "production"):
            self.assertEqual(self.remote(branch), self.sha)
        self.assertEqual(self.remote(self.tag), oid)

    def test_non_atomic_remote_rejected_before_push(self):
        self.git("--git-dir=remote.git", "config", "receive.advertiseAtomic", "false")
        self.verify(fail=True)
        self.assertEqual(self.remote("production"), self.old)

    def test_legacy_and_gates(self):
        self.assertFalse(self.verify(REQUIRED="false", SIGNED_TAG_BASE64="", ALLOWED_SIGNERS=""))
        self.promote("")
        self.assertEqual(self.remote("production"), self.sha)
        self.step("Create release tag", TAG=self.tag, SHA=self.sha)
        self.assertEqual(self.remote(self.tag + "^{}"), self.sha)
        names = [s.get("id", s["name"]) for s in steps]
        self.assertLess(names.index("Verify CI passed on main"), names.index("signed_tag"))
        self.assertLess(names.index("signed_tag"), names.index("slack_root"))
        self.assertNotIn("if", by_id["signed_tag"])
        self.assertIn("inputs.dry_run != true", by_id["promote"]["if"])
        self.assertIn("!inputs.require_signed_tag", by_id["Create release tag"]["if"])
        self.assertIn("--verify-tag", by_id["Create GitHub Release"]["run"])
        self.assertLess(names.index("signed_tag"), names.index("do_deploy"))
        self.assertLess(names.index("signed_tag"), names.index("region_health"))


if __name__ == "__main__":
    unittest.main()
