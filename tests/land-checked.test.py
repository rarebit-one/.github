"""Run the privileged workflow scripts with a fake gh. No network."""
import json
import os
from pathlib import Path
import subprocess
import tempfile

import yaml

workflows = Path(".github/workflows")
steps = yaml.safe_load((workflows / "land-checked.yml").read_text())["jobs"]["land"]["steps"]
source = yaml.safe_load((workflows / "dependabot-auto-merge.yml").read_text())
assert source[True]["workflow_call"]["inputs"]["defer-merge"]["default"] is False
sha = "a" * 40
job = {"name": "auto-merge / auto-merge", "head_sha": sha, "conclusion": "success",
       "steps": [{"name": f"Eligible PR 12 at {sha}", "conclusion": "success"}]}
check = {"__typename": "CheckRun", "name": "tests", "status": "COMPLETED", "conclusion": "SUCCESS"}
status = {"__typename": "StatusContext", "context": "external", "state": "SUCCESS"}


def snapshot(*nodes, **fields):
    contexts = dict(nodes=nodes, totalCount=len(nodes), pageInfo=dict(hasNextPage=False))
    commit = dict(oid=sha, statusCheckRollup=dict(contexts=contexts))
    pr = dict(state="OPEN", headRefOid=sha, baseRefName="main", baseRefOid="base",
              isDraft=False, isInMergeQueue=False, mergeable="MERGEABLE",
              mergeStateStatus="CLEAN", commits=dict(nodes=[dict(commit=commit)]))
    return dict(data=dict(resource={**pr, **fields}))


def run(script, *responses, merge=False, error=False):
    with tempfile.TemporaryDirectory() as tmp:
        for i, obj in enumerate(responses):
            Path(tmp, str(i)).write_text(json.dumps(obj))
        # Override gh even when assertions fail. Never fall back to a real client.
        stub = """
        sleep() { :; }
        gh() {
          if [[ $1 == api && $2 == --method ]]; then
            echo "$GH_TOKEN $*" >> writes
            echo '{"merged":true}'
          elif [[ $1 == api && ($2 == graphql || $2 == repos/org/repo/actions/runs/8/attempts/2/jobs*) ]]; then
            i=$(wc -l < reads)
            echo read >> reads
            cat "$i"
          elif [[ $* == 'pr review --approve '* ]]; then
            [[ $GH_TOKEN == read ]]
          else
            echo "$*" >> writes
            return 1
          fi
        }
        touch reads writes output
        """
        proc = subprocess.run(["bash", "-c", stub + script], cwd=tmp, capture_output=True,
                              env=dict(PATH=os.environ["PATH"], HEAD_SHA=sha, BASE="main",
                                       GITHUB_SERVER_URL="https://example.org", GITHUB_REPOSITORY="org/repo",
                                       GH_TOKEN="read", MERGE_TOKEN="app", NUMBER="12", RUN="8", ATTEMPT="2",
                                       GITHUB_OUTPUT="output", GITHUB_STEP_SUMMARY="summary",
                                       PR_URL="url", DEFER="true"))
        assert bool(proc.returncode) == error, proc.stderr
        expected = f"app api --method PUT repos/org/repo/pulls/12/merge -f sha={sha} -f merge_method=squash\n"
        assert Path(tmp, "writes").read_text() == (expected if merge else "")
        return Path(tmp, "output").read_text()


paths = [step for step in source["jobs"]["auto-merge"]["steps"] if step.get("id", "").endswith("_enable")]
assert len(paths) == 3
for step in paths:
    assert step["env"]["DEFER"] == "${{ inputs.defer-merge }}"
    run(step["run"])

eligible, land = steps[0]["run"], steps[-1]["run"]
assert run(eligible, dict(jobs=[job])) == "number=12\n"
for change in [dict(head_sha="other"), dict(conclusion="failure"), dict(name="other"),
               dict(steps=[dict(job["steps"][0], conclusion="skipped")])]:
    assert not run(eligible, dict(jobs=[{**job, **change}]))
good = snapshot(check, status, dict(check, conclusion="SKIPPED"))
run(land, good, good, merge=True)
for bad in ["FAILURE", "CANCELLED", "TIMED_OUT", "NEUTRAL", None]:
    run(land, good, snapshot(status, dict(check, conclusion=bad)))
run(land, snapshot(check, dict(status, state="ERROR")))
for field in [dict(isDraft=True), dict(baseRefName="release"), dict(headRefOid="new"),
              dict(state="CLOSED"), dict(reviewDecision="CHANGES_REQUESTED"),
              dict(isInMergeQueue=True), dict(autoMergeRequest={"enabledAt": "now"})]:
    run(land, good, snapshot(check, **field))
stop = snapshot(check, state="CLOSED")
for pending in [snapshot(), snapshot(dict(check, name=job["name"])), snapshot(check, mergeStateStatus="UNSTABLE"),
                snapshot(status, dict(check, status="IN_PROGRESS", conclusion=None)),
                snapshot(check, dict(status, state="PENDING")), snapshot(check, reviewDecision="REVIEW_REQUIRED")]:
    run(land, pending, pending, stop)
    run(land, pending, good, good, merge=True)
run(land, good, dict(errors=["denied"]), error=True)
truncated = snapshot(check)
truncated["data"]["resource"]["commits"]["nodes"][0]["commit"]["statusCheckRollup"]["contexts"]["pageInfo"]["hasNextPage"] = True
run(land, truncated, truncated)
print("Checked landing tests passed")
