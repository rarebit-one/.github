"""Pin the reusable workflows' runner contracts. Run with python3 tests/runner-label.test.py."""
import json
from pathlib import Path
import re

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github/workflows"
ROUTED = {
    "claude-agent": ["claude"],
    "dependabot-auto-merge": ["auto-merge"],
    "estate-check": ["estate-check"],
    "land-checked": ["land"],
    "license-check": ["license-check"],
    "pin-check": ["pin-check"],
    "reusable-gem-ci": ["lint", "test-matrix"],
    "reusable-gitleaks": ["gitleaks"],
    "reusable-track-do-deployment": ["track"],
    "reusable-weekly-maintenance": ["preflight", "maintenance", "alert"],
    "sentry-release": ["sentry_release"],
}


def reject_constant(value):
    raise ValueError(f"Invalid JSON constant: {value}")


def resolve(expression, label):
    # Evaluate both predicates from the job's actual runs-on expression.
    predicate = r"(startsWith|endsWith|contains)\(inputs\.runner-label, '([^']*)'\)"
    match = re.fullmatch(
        r"\$\{\{ " + predicate + " && " + predicate +
        r" && fromJSON\(inputs\.runner-label\) \|\| inputs\.runner-label \}\}",
        expression,
    )
    assert match, expression
    value = label.casefold()
    functions = {
        "startsWith": value.startswith,
        "endsWith": value.endswith,
        "contains": value.__contains__,
    }
    if functions[match[1]](match[2].casefold()) and functions[match[3]](match[4].casefold()):
        return json.loads(label, parse_constant=reject_constant)
    return label


for name, jobs in ROUTED.items():
    source = (WORKFLOWS / f"{name}.yml").read_text()
    # Extract the input block and individual job bodies at their YAML indentation.
    block = re.search(r"^      runner-label:\n((?:        .*\n)+)", source, re.M)
    assert block, name
    fields = dict(re.findall(r"^        (\w+): (.+)$", block[1], re.M))
    assert fields["type"] == "string" and fields.get("required", "false") == "false", name
    default = fields["default"].strip("'\"")
    bodies = re.split(r"^  ([\w-]+): *$", source.split("\njobs:\n", 1)[1], flags=re.M)
    runners = {job: re.findall(r"^    runs-on: (.+)$", body, re.M)
               for job, body in zip(bodies[1::2], bodies[2::2])}
    if name == "reusable-gem-ci":
        for fixed in ("dependency-review", "test"):
            assert runners.pop(fixed) == ["ubuntu-latest"], fixed
    assert set(runners) == set(jobs), name
    for job in jobs:
        expression, = runners[job]
        assert resolve(expression, default) == "ubuntu-latest", (name, job, "omitted")
        for label in ("Custom-Linux", "", "   ", "gpu[1]", "[gpu]"):
            assert resolve(expression, label) == label, (name, job, label)
        for array in ('["a","b"]', '[ "a", "b" ]', '["a", "b"]',
                      ' ["a","b"] ', ' ["a","b"] \n', '[\n"a",\t"b"\n]'):
            assert resolve(expression, array) == ["a", "b"], (name, job, array)
    print(f"{name}: default, pass-through and array cases passed for {', '.join(jobs)}")
