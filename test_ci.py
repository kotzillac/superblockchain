# SPDX-License-Identifier: GPL-3.0-or-later

"""The CI workflow must gate every pull request on tests, Ruff and mypy."""

import pathlib
import tomllib
import unittest

import yaml

ROOT = pathlib.Path(__file__).parent
WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"
PY_VERSION = "3.13"


def job_commands(job: dict) -> str:
    return "\n".join(step.get("run", "") for step in job.get("steps", []))


class TestWorkflow(unittest.TestCase):
    def setUp(self):
        self.assertTrue(WORKFLOW.exists(), f"{WORKFLOW} is missing")
        self.text = WORKFLOW.read_text(encoding="utf-8")
        self.workflow = yaml.safe_load(self.text)
        # PyYAML follows YAML 1.1 and parses the bare `on:` key as boolean True.
        self.triggers = self.workflow.get("on", self.workflow.get(True))

    def test_runs_on_every_pull_request(self):
        self.assertIn("pull_request", self.triggers)

    def test_runs_on_pushes_to_main(self):
        self.assertIn("main", self.triggers["push"]["branches"])

    def test_has_the_three_gates(self):
        self.assertEqual({"tests", "lint", "typecheck"},
                         set(self.workflow["jobs"]))

    def test_gates_run_their_commands(self):
        jobs = self.workflow["jobs"]
        self.assertIn("python -m unittest", job_commands(jobs["tests"]))
        self.assertIn("python setup.py build_ext --inplace",
                      job_commands(jobs["tests"]))
        self.assertIn("ruff check", job_commands(jobs["lint"]))
        self.assertIn("mypy", job_commands(jobs["typecheck"]))

    def test_runs_on_the_planned_python_version(self):
        for job in self.workflow["jobs"].values():
            setup = [s for s in job["steps"]
                     if s.get("uses", "").startswith("actions/setup-python")]
            self.assertTrue(setup, "job does not set up Python")
            self.assertEqual(PY_VERSION, setup[0]["with"]["python-version"])

    def test_workflow_cannot_write_to_the_repository(self):
        self.assertEqual("read", self.workflow["permissions"]["contents"])


class TestToolConfig(unittest.TestCase):
    def setUp(self):
        self.config = tomllib.loads(
            (ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    def test_ruff_is_configured(self):
        ruff = self.config["tool"]["ruff"]
        self.assertEqual(100, ruff["line-length"])
        for code in ("E", "F", "I", "UP", "B", "S"):
            self.assertIn(code, ruff["lint"]["select"])

    def test_mypy_is_configured(self):
        mypy = self.config["tool"]["mypy"]
        self.assertTrue(mypy["ignore_missing_imports"])
        for module in ("chain.py", "p2p.py", "identity.py", "node.py"):
            self.assertIn(module, mypy["files"])

    def test_dev_dependencies_are_declared(self):
        dev = (ROOT / "requirements-dev.txt").read_text(encoding="utf-8")
        self.assertIn("ruff", dev)
        self.assertIn("mypy", dev)


if __name__ == "__main__":
    unittest.main()
