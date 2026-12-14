"""Run the exact enabled instruction-reference suite and record reached evidence."""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import platform
import subprocess
import sys
from collections import Counter
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tests._instruction_rendered_reference_recording import (
    ACTIVE_ITEM,
    OBSERVER,
    PACKAGES,
)
from tests._pytest_compat import pytest
from tests.instruction_rendered_reference_manifest import CHILD_DEFINITIONS, TESTS

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = "tests/instruction_rendered_reference_manifest.py"
PRODUCTION_FILES = (
    ".github/scripts/instruction_contract_core.py",
    ".github/scripts/instruction_contract_support.py",
    ".github/scripts/validate_instruction_profile.py",
    ".template-sync/scripts/validate_instruction_contracts.py",
    "schemas/instruction-profile.schema.json",
)
PHASES = ("setup", "call", "teardown")
REPORT_KEY = "instruction_reference_evidence"


@dataclass(frozen=True)
class Manifest:
    """Expanded node IDs from the checked-in test definition and case list."""

    definitions: dict[str, list[str]]
    cases: frozenset[str]
    child_definitions: frozenset[str] = frozenset()

    @classmethod
    def from_definitions(
        cls,
        document: dict[str, dict[str, list[str]]],
        child_definitions: frozenset[str] = frozenset(),
    ) -> Manifest:
        """Load the manifest and reject invalid or duplicate case declarations."""
        definitions: dict[str, list[str]] = {}
        cases: set[str] = set()
        for source, tests in document.items():
            if Path(source).parts[:1] != ("tests",) or ".." in Path(source).parts:
                raise ValueError(f"Invalid reference suite source {source!r}")
            for name, parameters in tests.items():
                base = f"{source}::{name}"
                if not name.isidentifier() or not isinstance(parameters, list) or not parameters:
                    raise ValueError(f"Invalid reference suite definition {base}")
                definitions[base] = parameters
                for parameter in parameters:
                    if not isinstance(parameter, str) or "[" in parameter or "]" in parameter:
                        raise ValueError(f"Invalid reference suite parameter in {base}")
                    nodeid = f"{base}[{parameter}]" if parameter else base
                    if nodeid in cases:
                        raise ValueError(f"Duplicate reference suite case {nodeid}")
                    cases.add(nodeid)
        if not cases:
            raise ValueError("The reference suite manifest is empty")
        if not child_definitions <= definitions.keys():
            raise ValueError("Unknown controlled-child reference suite definition")
        return cls(definitions, frozenset(cases), child_definitions)

    def verify_definitions(self, root: Path) -> list[str]:
        """Verify literal test definitions independently of pytest collection."""
        available: dict[str, Counter[str]] = {}
        violations: list[str] = []
        for definition in self.definitions:
            source, name = definition.split("::", 1)
            if source not in available:
                module = ast.parse((root / source).read_bytes(), filename=source)
                available[source] = Counter(
                    node.name for node in module.body if isinstance(node, ast.FunctionDef)
                )
            if available[source][name] != 1:
                violations.append(f"Expected exactly one static definition for {definition}")
        return violations


@dataclass(eq=False)
class ReferenceRecorder:
    """Collect only the contexts reached during one pytest session."""

    manifest: Manifest
    violations: list[str] = field(default_factory=list)
    collected: list[str] = field(default_factory=list)
    reports: list[dict[str, Any]] = field(default_factory=list)
    observations: list[dict[str, Any]] = field(default_factory=list)
    collection_reports: list[dict[str, str]] = field(default_factory=list)
    phase_observations: dict[tuple[str, str], list[dict[str, Any]]] = field(default_factory=dict)

    @contextmanager
    def context(self, phase: str, nodeid: str | None = None) -> Iterator[None]:
        """Make the innermost reached collection or test phase authoritative."""

        def record(event: str, details: dict[str, object]) -> None:
            observation = {
                "event": event,
                "nodeid": nodeid,
                "phase": phase,
                "selected": nodeid in self.manifest.cases,
                **details,
            }
            self.observations.append(observation)
            if nodeid is not None and phase in PHASES:
                self.phase_observations.setdefault((nodeid, phase), []).append(observation)

        token = OBSERVER.set(record)
        item_token = ACTIVE_ITEM.set(nodeid)
        try:
            yield
        finally:
            ACTIVE_ITEM.reset(item_token)
            OBSERVER.reset(token)

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_collection(self, session: Any) -> Iterator[None]:
        """Attribute session collection before and between individual collectors."""
        with self.context("collection"):
            yield

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_make_collect_report(self, collector: Any) -> Iterator[Any]:
        """Attribute a reached import to its actual collector."""
        with self.context("collection", collector.nodeid):
            return (yield)

    def pytest_collectreport(self, report: Any) -> None:
        """Retain failed and skipped collection outcomes for inspection."""
        self.collection_reports.append({"nodeid": report.nodeid, "outcome": report.outcome})

    @pytest.hookimpl(trylast=True)
    def pytest_collection_finish(self, session: Any) -> None:
        """Record the final runtime collection after item-selection hooks."""
        self.collected = [item.nodeid for item in session.items]

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_setup(self, item: Any) -> Iterator[None]:
        """Attribute even shared fixture setup to the test that reaches it."""
        with self.context("setup", item.nodeid):
            yield

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_call(self, item: Any) -> Iterator[None]:
        """Attribute in-process reference and child evidence to the actual call."""
        with self.context("call", item.nodeid):
            yield

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_teardown(self, item: Any) -> Iterator[None]:
        """Attribute finalizers to the test that triggers teardown."""
        with self.context("teardown", item.nodeid):
            yield

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_makereport(self, item: Any, call: Any) -> Generator[None, Any, Any]:
        """Attach reached phase observations to its portable pytest report."""
        report = yield
        events = self.phase_observations.get((item.nodeid, call.when), ())
        report.user_properties.append((REPORT_KEY, json.dumps(events)))
        return report

    def pytest_runtest_logreport(self, report: Any) -> None:
        """Keep actual transported test-report results for every phase."""
        transported = [
            json.loads(value) for key, value in report.user_properties if key == REPORT_KEY
        ]
        self.reports.append(
            {
                "nodeid": report.nodeid,
                "selected": report.nodeid in self.manifest.cases,
                "phase": report.when,
                "outcome": report.outcome,
                "expected_failure": bool(getattr(report, "wasxfail", None)),
                "transported_observations": transported,
            }
        )

    def verify_results(self) -> list[str]:
        """Require exact collection and one ordinary pass for each required phase."""
        violations: list[str] = []
        counts = Counter(self.collected)
        phase_reports = Counter(
            (row["nodeid"], row["phase"], row["outcome"], row["expected_failure"])
            for row in self.reports
        )
        actual_phases = Counter((row["nodeid"], row["phase"]) for row in self.reports)
        for nodeid in sorted(self.manifest.cases):
            if counts[nodeid] != 1:
                violations.append(f"Required case must be collected once: {nodeid}")
            for phase in PHASES:
                if (
                    phase_reports[nodeid, phase, "passed", False] != 1
                    or actual_phases[nodeid, phase] != 1
                ):
                    violations.append(f"Required {phase} must pass once: {nodeid}")
        for row in self.reports:
            nodeid, phase = row["nodeid"], row["phase"]
            if nodeid not in self.manifest.cases:
                continue
            expected = self.phase_observations.get((nodeid, phase), [])
            if row["transported_observations"] != [expected]:
                violations.append(f"Required {phase} lost or duplicated its evidence: {nodeid}")
            if phase == "call" and row["outcome"] == "passed":
                events = [observation["event"] for observation in expected]
                if nodeid.split("[", 1)[0] in self.manifest.child_definitions:
                    if events != ["child_invocation", "child_result", "child_verified"]:
                        violations.append(f"Required call lacks verified child evidence: {nodeid}")
                    continue
                if (
                    events.count("reference_runtime") != 1
                    or not events
                    or events[-1] != "case_verified"
                    or tuple(
                        observation.get("package")
                        for observation in expected
                        if observation["event"] == "reference_lookup"
                    )
                    != PACKAGES
                    or tuple(events[: len(PACKAGES)]) != ("reference_lookup",) * len(PACKAGES)
                    or (
                        "native_parse" in events
                        and events.index("native_parse") < events.index("reference_runtime")
                    )
                ):
                    violations.append(
                        f"Required call lacks reached runtime or case evidence: {nodeid}"
                    )
        for nodeid in sorted(set(counts) - self.manifest.cases):
            if nodeid.split("[", 1)[0] in self.manifest.definitions:
                violations.append(f"Unexpected parameter case for a required test: {nodeid}")
        return violations

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_sessionfinish(self, session: Any, exitstatus: int) -> Iterator[None]:
        """Convert a false success to failure while preserving existing failures."""
        with self.context("session-finish"):
            yield
        self.violations.extend(self.verify_results())
        if self.violations and exitstatus == 0 and session.exitstatus == 0:
            session.exitstatus = 1


def repository_identity() -> tuple[str, str, bool]:
    """Identify the commit, committed tree, and working-tree state."""
    revision = subprocess.run(
        ["git", "rev-parse", "HEAD", "HEAD^{tree}"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    commit, tree = revision.stdout.splitlines()
    status = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=ROOT,
        check=True,
        capture_output=True,
    )
    return commit, tree, bool(status.stdout)


def main() -> int:
    """Run the complete named suite and persist test and runtime evidence."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", required=True, type=Path, help="JSON evidence output")
    args = parser.parse_args()

    manifest = Manifest.from_definitions(TESTS, CHILD_DEFINITIONS)
    recorder = ReferenceRecorder(manifest)
    recorder.violations.extend(manifest.verify_definitions(ROOT))
    sources = sorted({definition.split("::", 1)[0] for definition in manifest.definitions})
    hashed = (
        *PRODUCTION_FILES,
        *sources,
        "tests/_instruction_rendered_reference_recording.py",
        "tests/_instruction_rendered_reference_child.py",
        MANIFEST,
        Path(__file__).resolve().relative_to(ROOT).as_posix(),
    )
    commit, tree, dirty = repository_identity()
    evidence = {
        "checkout": commit,
        "tree": tree,
        "dirty": dirty,
        "python": sys.version,
        "platform": platform.platform(),
        "terminal": {
            "stdin_is_tty": sys.stdin.isatty(),
            "stdout_is_tty": sys.stdout.isatty(),
            "stderr_is_tty": sys.stderr.isatty(),
        },
        "command": [
            sys.executable,
            "-m",
            "tests.instruction_rendered_reference",
            *sys.argv[1:],
        ],
        "pytest_version": pytest.__version__,
        "files_sha256": {
            path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest() for path in hashed
        },
        "expected_cases": sorted(manifest.cases),
        "static_violations": recorder.violations.copy(),
    }
    if recorder.violations:
        status = 1
    else:
        with recorder.context("session"):
            status = int(pytest.main(["-q", *sources], plugins=[recorder]))
    evidence.update(
        status=status,
        collected=recorder.collected,
        collection_reports=recorder.collection_reports,
        reports=recorder.reports,
        observations=recorder.observations,
        violations=recorder.violations,
    )
    args.evidence.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
    for violation in recorder.violations:
        print(violation, file=sys.stderr)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
