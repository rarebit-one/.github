"""Exercise merge-token selection using only booleans."""
from itertools import product
import os
from pathlib import Path
import subprocess
import tempfile
import yaml

workflow = yaml.safe_load(Path(".github/workflows/dependabot-auto-merge.yml").read_text())
assert workflow[True]["workflow_call"]["inputs"]["require-release-app"]["default"] is False
steps = workflow["jobs"]["auto-merge"]["steps"]
step = steps[1]
assert steps[0]["id"] == "app_token"
assert step["id"] == "token" and step["env"]["REQUIRE_APP"] == "${{ inputs.require-release-app }}"
for require, app, pat in product(("false", "true"), repeat=3):
    with tempfile.NamedTemporaryFile() as output:
        proc = subprocess.run(["bash", "-c", step["run"]], capture_output=True, env={
            "PATH": os.environ["PATH"], "HAS_APP": app, "HAS_PAT": pat, "REQUIRE_APP": require,
            "GITHUB_OUTPUT": output.name, "GITHUB_STEP_SUMMARY": os.devnull,
        })
        if require == "true" and app == "false":
            assert proc.returncode == 1 and not output.read()
        else:
            mode = ("release-bot App" if app == "true" else
                    "AUTOLAND_PAT" if pat == "true" else "GITHUB_TOKEN (degraded)")
            assert proc.returncode == 0 and output.read().decode().strip() == "mode=" + mode
print("All eight release App combinations passed")
