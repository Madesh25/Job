"""DEPLOY-01 (14 Dec): three merges within 45 seconds, and the older commit was deployed over the
newest one because its CI ended later. The deploy takes the newest commit that passed CI."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

FLOW = yaml.safe_load((Path(__file__).parents[1] / ".github/workflows/deploy.yml")
                      .read_text(encoding="utf-8"))
JOB = FLOW["jobs"]["deploy"]
STEPS = [s["name"] for s in JOB["steps"]]
FIND, CHECKOUT = "Find the newest commit that passed CI", "Checkout the commit CI tested"
OWN, NEWER = "a" * 40, "b" * 40


def test_it_looks_for_the_newest_commit_before_the_checkout():
    assert STEPS.index(FIND) < STEPS.index(CHECKOUT) < STEPS.index("Build and push the image")
    checkout = JOB["steps"][STEPS.index(CHECKOUT)]
    assert checkout["with"]["ref"] == "${{ env.SHA }}"
    assert FLOW["permissions"] == {"contents": "read", "actions": "read", "id-token": "write"}
    script = JOB["steps"][STEPS.index(FIND)]["run"]
    assert "event=push" in script and "status=success" in script and "${BRANCH}" in script


@pytest.mark.skipif(sys.platform == "win32" or not shutil.which("bash"), reason="needs bash")
@pytest.mark.parametrize("answer, attempt, deployed", [
    (f"echo {NEWER}", "1", NEWER),  # CI of an older commit ended last
    (f"echo {OWN}", "1", None),  # the usual case: its own commit is the newest
    (f"echo {NEWER}", "2", None),  # "Re-run jobs" goes back to that run's commit
    ("exit 1", "1", None), ("echo", "1", None), ("echo not-a-commit", "1", None),
])
def test_the_commit_it_takes(tmp_path, answer, attempt, deployed):
    gh = tmp_path / "gh"
    gh.write_text(f"#!/bin/bash\n{answer}\n", encoding="utf-8")
    gh.chmod(0o755)
    out = tmp_path / "env"
    out.touch()
    subprocess.run(
        ["bash", "-eo", "pipefail", "-c", JOB["steps"][STEPS.index(FIND)]["run"]], check=True,
        env={**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "SHA": OWN,
             "BRANCH": "develop", "GITHUB_REPOSITORY": "x/y", "GITHUB_RUN_ATTEMPT": attempt,
             "GITHUB_ENV": str(out)})
    assert out.read_text(encoding="utf-8") == (f"SHA={deployed}\n" if deployed else "")
