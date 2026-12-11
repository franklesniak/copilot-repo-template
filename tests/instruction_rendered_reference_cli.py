"""Run the actual enabled profile CLI with controlled child-only dependency faults."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from tests._instruction_rendered_reference_recording import OBSERVER, observe_reference
from tests._pytest_compat import pytest
from tests.test_instruction_profile import profile, write
from tests.test_validate_instruction_contracts import (
    _contracts,
    _marker,
    _write_common_contract_repo,
)
from tests.test_validate_instruction_contracts import _write_yaml as write_yaml

ROOT = Path(__file__).resolve().parents[1]
CLI = ".github/scripts/validate_instruction_profile.py"
PROFILE = ".github/instruction-profile.yml"
MODULES = ["agent-instructions", "template-sync-support"]


def cli_fixture(root: Path, topology: str, *, needs_render: bool) -> Path:
    """Build the retained scripts, canonical profile and catalog under a fixture root."""
    document = profile(root)
    name = "AGENTS.md"
    if topology != "standalone":
        shutil.copytree(
            ROOT / ".template-sync/scripts",
            root / ".template-sync/scripts",
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        _write_common_contract_repo(root, _contracts(required_phrases=["Agents MUST validate."]))
        if topology == "downstream":
            write_yaml(root, ".template-sync/marker.yml", _marker(MODULES))
        document = {"version": 1, "mode": "marker", "context": topology}
        name = "CLAUDE.md"
    document["required_phrase_mode"] = "rendered"
    write_yaml(root, PROFILE, document)
    phrase = "[Agents MUST validate.](u)" if needs_render else "Agents MUST validate."
    write(root, name, f"{phrase}\n\nAgents MUST preserve authority.\n")
    return root / CLI


@pytest.mark.parametrize("topology", ["standalone", "downstream", "upstream-template"])
@pytest.mark.parametrize(
    ("fault", "target", "diagnostic"),
    [
        pytest.param("none", "", "", id="working"),
        pytest.param(
            "missing-cmarkgfm",
            "cmarkgfm",
            "cmarkgfm: distribution 2025.10.22 is not installed",
            id="missing-cmark",
        ),
        pytest.param(
            "missing-html5lib",
            "html5lib",
            "html5lib: distribution 1.1 is not installed",
            id="missing-html",
        ),
        pytest.param(
            "missing-both",
            "cmarkgfm",
            "cmarkgfm: distribution 2025.10.22 is not installed",
            id="missing-both",
        ),
        pytest.param(
            "import-cmarkgfm",
            "cmarkgfm",
            "cmarkgfm: module could not be imported or loaded",
            id="broken-cmark-import",
        ),
        pytest.param(
            "import-html5lib",
            "html5lib",
            "html5lib: module could not be imported or loaded",
            id="broken-html-import",
        ),
        pytest.param(
            "native-load",
            "cmarkgfm._cmark",
            "cmarkgfm: module could not be imported or loaded",
            id="broken-native-load",
        ),
        pytest.param(
            "wrong-cmarkgfm",
            "cmarkgfm",
            "cmarkgfm: installed distribution must be version 2025.10.22",
            id="wrong-cmark",
        ),
        pytest.param(
            "wrong-html5lib",
            "html5lib",
            "html5lib: installed distribution must be version 1.1",
            id="wrong-html",
        ),
        pytest.param(
            "native-version",
            "cmark_version_string",
            "native cmark-gfm: loaded version must be 0.29.0.gfm.13",
            id="wrong-native",
        ),
        pytest.param(
            "missing-option",
            "CMARK_OPT_FOOTNOTES",
            "native cmark-gfm CMARK_OPT_FOOTNOTES: option must have value 8192",
            id="missing-option",
        ),
        pytest.param(
            "missing-extension",
            "tasklist",
            "native cmark-gfm extension tasklist: extension is unavailable",
            id="missing-extension",
        ),
    ],
)
def test_reference_configured_child(
    topology: str, fault: str, target: str, diagnostic: str, tmp_path: Path
) -> None:
    """Verify the child reaches the selected fault after reading real repository mode."""
    assert OBSERVER.get() is not None, "Run this suite through the strict comparison command"
    preloaded = [name for name in ("cmarkgfm", "html5lib") if name in sys.modules]
    assert not preloaded, "Run controlled child cases before in-process parser tests"
    fixture = tmp_path / "repository"
    command = [
        sys.executable,
        str(cli_fixture(fixture, topology, needs_render=not target)),
        "--repo-root",
        str(fixture),
    ]
    startup = tmp_path / "startup"
    startup.mkdir()
    shutil.copyfile(
        ROOT / "tests/_instruction_rendered_reference_child.py",
        startup / "sitecustomize.py",
    )
    evidence = tmp_path / "child.jsonl"
    inherited = os.environ.get("PYTHONPATH", "")
    import_paths = [str(startup), *([inherited] if inherited else [])]
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(import_paths),
        "INSTRUCTION_REFERENCE_CONTROL": fault,
        "INSTRUCTION_REFERENCE_CHILD_EVIDENCE": str(evidence),
    }
    observe_reference("child_invocation", argv=command, topology=topology, fault=fault)
    result = subprocess.run(
        command,
        cwd=fixture,
        env=env,
        check=False,
        capture_output=True,
        timeout=45,
        text=True,
        encoding="utf-8",
    )
    rows = [json.loads(line) for line in evidence.read_text(encoding="utf-8").splitlines()]
    observe_reference(
        "child_result",
        status=result.returncode,
        stdout=result.stdout,
        stderr=result.stderr,
        observer_pid=os.getpid(),
        observations=rows,
    )
    assert rows and all(row["pid"] != os.getpid() for row in rows)
    started = [row for row in rows if row["event"] == "child_started"]
    assert len(started) == (1 if topology == "standalone" else 2)
    assert all(row["fault"] == fault and not row["preloaded"] for row in started)
    lookups = [row for row in rows if row["event"] == "child_distribution_lookup"]
    assert lookups, result.stdout + result.stderr
    assert len({row["pid"] for row in lookups}) == 1
    if topology != "standalone":
        assert lookups[0]["pid"] == started[-1]["pid"]
    output = result.stdout + result.stderr
    reached = [row for row in rows if row["event"] == "child_fault_reached"]
    if target:
        assert [(row["target"], row["pid"]) for row in reached] == [(target, lookups[0]["pid"])]
        assert result.returncode == 1, output
        assert f"Required phrase mode 'rendered', prerequisite {diagnostic}" in output
        assert "missing required phrase:" not in output
    else:
        assert not reached
        assert result.returncode == 0, output
        assert "validation passed" in output
        assert f"Mode: {topology}" in output
    assert not any(name in sys.modules for name in ("cmarkgfm", "html5lib"))
    observe_reference(
        "child_verified",
        topology=topology,
        fault=fault,
        expected_status=int(bool(target)),
    )
