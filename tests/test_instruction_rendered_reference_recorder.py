"""Exercise the strict recorder independently of the optional Markdown runtime."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from tests._pytest_compat import pytest
from tests.instruction_rendered_reference import Manifest

ROOT = Path(__file__).resolve().parents[1]
FLOW = """
import pytest
from tests._instruction_rendered_reference_recording import (
    observe_reference, observe_fixture, register_reference_finalizer,
)

observe_reference("module_collection")

@pytest.fixture(scope="module", params=["old", "new"])
def shared(request):
    with observe_fixture(request):
        observe_reference("shared_setup")
        register_reference_finalizer(request, lambda: observe_reference("shared_cleanup"))
    return request.param

@pytest.fixture
def per_test(request):
    with observe_fixture(request):
        observe_reference("per_test_setup")
        register_reference_finalizer(request, lambda: observe_reference("per_test_cleanup"))

def test_selected(shared, per_test):
    for package in ("cmarkgfm", "cmarkgfm.cmark", "cmarkgfm._cmark", "html5lib"):
        observe_reference("reference_lookup", package=package)
    observe_reference("reference_runtime")
    observe_reference("case_verified")

def test_ordinary(shared):
    observe_reference("ordinary_call")
"""
DRIVER = """
import json
import pytest
from pathlib import Path
from tests.instruction_rendered_reference import Manifest, ReferenceRecorder
from tests._instruction_rendered_reference_recording import observe_reference

class OtherPlugin:
    @pytest.hookimpl(tryfirst=True)
    def pytest_runtest_setup(self, item):
        observe_reference("early_setup_hook")

    @pytest.hookimpl(trylast=True)
    def pytest_runtest_teardown(self, item):
        observe_reference("late_teardown_hook")

definition = "tests/test_flow.py::test_selected"
manifest = Manifest({definition: ["old", "new"]}, frozenset({definition + "[old]", definition + "[new]"}))
recorder = ReferenceRecorder(manifest)
observe_reference("before_registration")
with recorder.context("session"):
    result = pytest.main(["-q", "-c", "pytest.ini", "tests/test_flow.py"], plugins=[OtherPlugin(), recorder])
observe_reference("after_registration")
Path("evidence.json").write_text(json.dumps({
    "status": int(result), "reports": recorder.reports, "collected": recorder.collected,
    "observations": recorder.observations, "violations": recorder.violations,
}), encoding="utf-8")
"""


def run_flow(tmp_path: Path, flow: str, *, driver: str = DRIVER) -> dict[str, Any]:
    """Run real pytest hooks in a fresh process with a standalone test module."""
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_flow.py").write_text(flow, encoding="utf-8")
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(ROOT), "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
    env.pop("PYTEST_ADDOPTS", None)
    result = subprocess.run(
        [sys.executable, "-c", driver],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    evidence: dict[str, Any] = json.loads((tmp_path / "evidence.json").read_text(encoding="utf-8"))
    return evidence


def test_reference_recorder_tracks_collection_hooks_and_fixture_causality(
    tmp_path: Path,
) -> None:
    """Check function and shared finalizers, including rollover during another setup."""
    result = run_flow(tmp_path, FLOW)
    assert result["status"] == 0 and not result["violations"]
    observations = result["observations"]
    by_event = {
        event: [row for row in observations if row["event"] == event]
        for event in {row["event"] for row in observations}
    }
    assert "before_registration" not in by_event and "after_registration" not in by_event
    assert len(by_event["module_collection"]) == 1
    assert by_event["module_collection"][0]["phase"] == "collection"
    assert by_event["module_collection"][0]["nodeid"] == "tests/test_flow.py"
    assert [row["phase"] for row in by_event["early_setup_hook"]] == ["setup"] * 4
    assert [row["phase"] for row in by_event["late_teardown_hook"]] == ["teardown"] * 4
    assert len(by_event["shared_setup"]) == 2
    rollover, final = by_event["shared_cleanup"]
    assert (rollover["phase"], rollover["nodeid"]) == (
        "setup",
        "tests/test_flow.py::test_selected[new]",
    )
    assert rollover["fixture"] == {
        "name": "shared",
        "scope": "module",
        "owner": "tests/test_flow.py",
        "parameter": "'old'",
        "setup_item": "tests/test_flow.py::test_selected[old]",
    }
    assert final["phase"] == "teardown" and not final["selected"]
    assert final["fixture"]["parameter"] == "'new'"
    for row in by_event["per_test_cleanup"]:
        assert row["phase"] == "teardown" and row["selected"]
        assert row["nodeid"] == row["fixture"]["owner"] == row["fixture"]["setup_item"]
    ordinary = [row for row in result["reports"] if not row["selected"] and row["phase"] == "call"]
    assert len(ordinary) == 2
    assert all(
        row["transported_observations"][0][0]["event"] == "ordinary_call" for row in ordinary
    )


@pytest.mark.parametrize(
    ("change", "expected_status", "reason"),
    [
        ("missing-evidence", 1, "lacks reached runtime or case evidence"),
        ("skip", 1, "call must pass once"),
        ("failed-selection", 1, "call must pass once"),
        ("no-tests", 5, "must be collected once"),
    ],
)
def test_reference_recorder_enforces_required_results_and_preserves_nonzero_exit(
    tmp_path: Path, change: str, expected_status: int, reason: str
) -> None:
    """Ensure ordinary pytest success cannot mask missing selected case outcome."""
    outcomes = {
        "missing-evidence": "pass",
        "skip": "pytest.skip('deliberate control')",
        "failed-selection": "assert False",
        "no-tests": "pass",
    }
    flow = FLOW[: FLOW.index("def test_selected")]
    name = "helper" if change == "no-tests" else "test_selected"
    flow += f"def {name}(shared):\n    {outcomes[change]}\n"
    result = run_flow(tmp_path, flow)
    assert result["status"] == expected_status
    assert any(reason in violation for violation in result["violations"])


def test_reference_manifest_requires_definitions_independently_of_collection(
    tmp_path: Path,
) -> None:
    """A manifest case cannot stand in for a missing or duplicate static definition."""
    source = tmp_path / "tests"
    source.mkdir()
    path = source / "test_flow.py"
    definition = "tests/test_flow.py::test_selected"
    manifest = Manifest({definition: ["old"]}, frozenset({definition + "[old]"}))
    for count in (0, 1, 2):
        path.write_text("def test_selected():\n    pass\n" * count, encoding="utf-8")
        violations = manifest.verify_definitions(tmp_path)
        assert len(violations) == (0 if count == 1 else 1)


@pytest.mark.parametrize(
    ("case", "phase"),
    [
        ("setup-skip", "setup"),
        ("teardown-error", "teardown"),
        ("setup-only", "call"),
        ("xfail", "call"),
        ("xpass", "call"),
        ("lost-transport", "call"),
    ],
)
def test_reference_recorder_requires_clean_and_transported_phases(
    tmp_path: Path,
    case: str,
    phase: str,
) -> None:
    """Reject partial runs, expected failures and lost test-report evidence."""
    flow = FLOW
    driver = DRIVER
    if case == "setup-skip":
        flow = flow.replace(
            "def per_test(request):",
            "def per_test(request):\n    pytest.skip('setup control')",
        )
    elif case == "teardown-error":
        flow = flow.replace(
            'lambda: observe_reference("per_test_cleanup")',
            "lambda: pytest.fail('teardown control')",
        )
    elif case == "setup-only":
        driver = driver.replace('pytest.main(["-q",', 'pytest.main(["-q", "--setup-only",')
    elif case in {"xfail", "xpass"}:
        flow = flow.replace(
            "def test_selected(shared, per_test):",
            "@pytest.mark.xfail(reason='expected-failure control')\n"
            "def test_selected(shared, per_test):",
        )
        if case == "xfail":
            flow = flow.replace(
                '    observe_reference("case_verified")',
                '    observe_reference("case_verified")\n    pytest.fail("xfail control")',
            )
    else:
        anchor = "    @pytest.hookimpl(trylast=True)"
        driver = driver.replace(
            anchor,
            """
    @pytest.hookimpl(tryfirst=True)
    def pytest_runtest_logreport(self, report):
        if report.when == "call":
            report.user_properties = [
                (key, value) for key, value in report.user_properties
                if key != "instruction_reference_evidence"
            ]

""" + anchor,
        )
    result = run_flow(tmp_path, flow, driver=driver)
    assert result["status"] == 1
    diagnostic = (
        "Required call lost or duplicated its evidence"
        if case == "lost-transport"
        else f"Required {phase} must pass once"
    )
    assert any(diagnostic in violation for violation in result["violations"])


def test_reference_recorder_keeps_repeated_sessions_independent(tmp_path: Path) -> None:
    """A second registration observes its own fixture calls without replaying imports."""
    driver = DRIVER + """
first_count = len(recorder.observations)
observe_reference("between_sessions")
second = ReferenceRecorder(manifest)
with second.context("session"):
    second_status = pytest.main(["-q", "-c", "pytest.ini", "tests/test_flow.py"], plugins=[OtherPlugin(), second])
data = json.loads(Path("evidence.json").read_text(encoding="utf-8"))
data["first_unchanged"] = len(recorder.observations) == first_count
data["second"] = {
    "status": int(second_status), "reports": second.reports,
    "observations": second.observations, "violations": second.violations,
}
Path("evidence.json").write_text(json.dumps(data), encoding="utf-8")
"""
    result = run_flow(tmp_path, FLOW, driver=driver)
    first = result["observations"]
    second = result["second"]
    assert result["first_unchanged"]
    assert result["status"] == second["status"] == 0 and not second["violations"]
    assert len(result["reports"]) == len(second["reports"]) == 12
    assert sum(row["event"] == "module_collection" for row in first) == 1
    for row in second["observations"]:
        assert row["event"] not in {"module_collection", "between_sessions"}
    assert sum(row["event"] == "reference_runtime" for row in second["observations"]) == 2
