"""Tests for the exact template placeholder replacement helper."""

from __future__ import annotations

import importlib
import importlib.util
import inspect
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, cast

import yaml  # type: ignore[import-untyped]

from tests._pytest_compat import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / ".github" / "scripts" / "replace-template-placeholders.py"
SCRIPT_SPEC = importlib.util.spec_from_file_location("replace_template_placeholders", SCRIPT_PATH)
if SCRIPT_SPEC is None or SCRIPT_SPEC.loader is None:
    raise RuntimeError(f"Unable to load placeholder helper module from {SCRIPT_PATH}")
placeholder_helper = importlib.util.module_from_spec(SCRIPT_SPEC)
sys.modules[SCRIPT_SPEC.name] = placeholder_helper
SCRIPT_SPEC.loader.exec_module(placeholder_helper)
StructuredObject = dict[str, Any]
RAW_CONTRIBUTING_CLONE_BLOCK = (
    "### 1. Clone the Repository\n\n"
    "<!-- CUSTOMIZE: Replace `OWNER/REPO` with your organization and repository name -->\n\n"
    "```bash\n"
    "git clone https://github.com/OWNER/REPO.git\n"
    "cd REPO\n"
    "```\n"
)


def write_file(path: Path, content: str) -> Path:
    """Create a UTF-8 test file and its parent directories."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def read_file(path: Path) -> str:
    """Read a UTF-8 test file."""
    return path.read_text(encoding="utf-8")


def write_json(path: Path, content: object) -> Path:
    """Write a strict JSON fixture file."""
    return write_file(path, json.dumps(content, indent=2) + "\n")


def build_context(**overrides: object) -> object:
    """Build a replacement context with test defaults."""
    values: dict[str, object] = {
        "repository": "octo/widget",
        "github_host": "github.com",
        "codeowners_owner": "@octo",
        "conduct_contact": "conduct@example.com",
        "security_contact": "security@example.com",
        "vscode_title": "widget",
    }
    values.update(overrides)
    return placeholder_helper.build_replacement_context(**values)


def copy_security_reporting_fixture(repo_root: Path) -> None:
    """Copy the repository's security-reporting template surfaces into a fixture."""
    for relative_path in (
        "SECURITY.md",
        "CODE_OF_CONDUCT.md",
        ".github/ISSUE_TEMPLATE/config.yml",
        ".github/ISSUE_TEMPLATE/bug_report.yml",
    ):
        destination = repo_root / relative_path
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO_ROOT / relative_path, destination)


def load_yaml(path: Path) -> object:
    """Load a YAML fixture after asserting it parses."""
    return yaml.safe_load(read_file(path))


def as_mapping(value: object, message: str) -> StructuredObject:
    """Return ``value`` after asserting it is a structured mapping."""
    assert isinstance(value, dict), message
    return cast(StructuredObject, value)


def as_list(value: object, message: str) -> list[Any]:
    """Return ``value`` after asserting it is a list."""
    assert isinstance(value, list), message
    return cast(list[Any], value)


def security_contact_link(config: object) -> dict[str, object]:
    """Return the security contact link from parsed issue-template config."""
    return contact_link_by_name(config, "Security Vulnerabilities")


def contact_link_by_name(config: object, name: str) -> dict[str, object]:
    """Return a named contact link from parsed issue-template config."""
    config_mapping = as_mapping(config, "issue-template config must be a mapping")
    contact_links = as_list(config_mapping["contact_links"], "contact_links must be a list")
    for contact_link in contact_links:
        contact_link_mapping = as_mapping(contact_link, "contact link must be a mapping")
        if contact_link_mapping.get("name") == name:
            return contact_link_mapping
    raise AssertionError(f"{name} contact link not found")


def assert_issue_form_shape(bug_report: object) -> None:
    """Assert the rendered bug-report issue form has the expected structure."""
    bug_report_mapping = as_mapping(bug_report, "bug-report form must be a mapping")
    body = as_list(bug_report_mapping["body"], "bug-report body must be a list")
    assert body
    for item in body:
        item_mapping = as_mapping(item, "bug-report body item must be a mapping")
        assert isinstance(item_mapping.get("type"), str)
        assert isinstance(item_mapping.get("attributes"), dict)


def test_owner_repo_token_paths_requires_the_owner_repo_token() -> None:
    """The renderer fails with an actionable error when the manifest lacks OWNER/REPO."""
    token = placeholder_helper.PlaceholderTokenSpec(
        name="repository",
        placeholder="OWNER/REPO",
        replacement_source="repository",
        replacement_style="literal",
        finding_kind="placeholder",
        paths=("README.md", "CONTRIBUTING.md"),
    )

    assert placeholder_helper.owner_repo_token_paths((token,)) == ("README.md", "CONTRIBUTING.md")
    with pytest.raises(placeholder_helper.PlaceholderError, match="OWNER/REPO"):
        placeholder_helper.owner_repo_token_paths(())


def test_approved_placeholder_replacement_does_not_mutate_normal_words(tmp_path: Path) -> None:
    """Exact placeholder replacement leaves REPORT, REPOSITORY, and REPOSITORIES unchanged."""
    write_file(
        tmp_path / ".github" / "ISSUE_TEMPLATE" / "config.yml",
        "url: https://github.com/OWNER/REPO/blob/HEAD/CONTRIBUTING.md\n",
    )
    write_file(
        tmp_path / ".github" / "ISSUE_TEMPLATE" / "bug_report.yml",
        "\n".join(
            [
                "url: https://github.com/OWNER/REPO/security/advisories/new",
                "url: https://github.com/OWNER/REPO/security",
                "url: https://github.com/OWNER/REPO/blob/HEAD/SECURITY.md",
            ]
        )
        + "\n",
    )
    write_file(
        tmp_path / ".github" / "pull_request_template.md",
        "See https://github.com/OWNER/REPO/blob/HEAD/CONTRIBUTING.md and OWNER/REPO.\n",
    )
    write_file(tmp_path / ".github" / "CODEOWNERS", "* @OWNER\n")
    write_file(tmp_path / "CODE_OF_CONDUCT.md", "Contact: [INSERT CONTACT METHOD]\n")
    write_file(
        tmp_path / "CONTRIBUTING.md",
        "\n".join(
            [
                "REPORT REPOSITORY REPOSITORIES",
                "git clone https://github.com/OWNER/REPO.git",
                "Issues: https://github.com/OWNER/REPO/issues",
                "cd REPO",
            ]
        )
        + "\n",
    )
    write_file(
        tmp_path / "SECURITY.md",
        "\n".join(
            [
                "See https://github.com/OWNER/REPO/security/advisories/new",
                "<!-- TODO: Replace with your security contact email -->",
                "Email: [security contact email]",
            ]
        )
        + "\n",
    )
    write_file(
        tmp_path / ".vscode" / "settings.json",
        '{"window.title": "Go to .vscode/settings.json and make this the name of the repo"}\n',
    )

    records = placeholder_helper.replace_placeholders(
        repo_root=tmp_path,
        context=build_context(),
    )
    findings = placeholder_helper.scan_repository(tmp_path, repository="octo/widget")

    assert records
    assert findings == ()
    contributing = read_file(tmp_path / "CONTRIBUTING.md")
    assert "REPORT REPOSITORY REPOSITORIES" in contributing
    assert "git clone https://github.com/octo/widget.git" in contributing
    assert "https://github.com/octo/widget/issues" in contributing
    assert "cd REPO" in contributing
    assert "@OWNER" not in read_file(tmp_path / ".github" / "CODEOWNERS")
    assert "conduct@example.com" in read_file(tmp_path / "CODE_OF_CONDUCT.md")
    security_text = read_file(tmp_path / "SECURITY.md")
    assert "security@example.com" in security_text
    assert "TODO: Replace" not in security_text
    assert "<!-- Security contact configured -->" in security_text
    assert "with your security contact email" not in security_text
    assert "widget" in read_file(tmp_path / ".vscode" / "settings.json")


def test_security_todo_marker_preserved_when_no_security_decision(tmp_path: Path) -> None:
    """A run that makes no security decision leaves the SECURITY.md TODO marker intact."""
    write_file(
        tmp_path / "SECURITY.md",
        "<!-- TODO: Replace with your security contact email -->\n",
    )
    context = placeholder_helper.build_replacement_context()
    assert context.security_reporting_mode is None
    assert context.security_todo_replacement is None

    placeholder_helper.replace_placeholders(repo_root=tmp_path, context=context)

    security_text = read_file(tmp_path / "SECURITY.md")
    assert "<!-- TODO: Replace with your security contact email -->" in security_text
    assert "intentionally omitted by reporting mode" not in security_text


def test_security_todo_replacement_reflects_security_decision() -> None:
    """The TODO replacement marks omission only when a security decision was actually made."""
    # Repository-less / package-metadata-only run with no security inputs -> leave the marker.
    assert (
        placeholder_helper.build_replacement_context(
            package_name="downstream-tools",
        ).security_todo_replacement
        is None
    )
    # An explicit reporting-mode decision that omits the contact -> intentional omission.
    omitted = placeholder_helper.build_replacement_context(
        security_reporting_mode="github-private-only",
    )
    assert omitted.security_todo_replacement == (
        "<!-- Security contact intentionally omitted by reporting mode -->"
    )
    # A configured security contact -> configured.
    configured = placeholder_helper.build_replacement_context(
        repository="octo/widget",
        security_contact="security@example.com",
    )
    assert configured.security_todo_replacement == "<!-- Security contact configured -->"


def test_ghes_host_substitution_is_limited_to_approved_template_urls(
    tmp_path: Path,
) -> None:
    """GHES replacement touches approved placeholder URLs, not arbitrary github.com URLs."""
    write_file(
        tmp_path / ".github" / "ISSUE_TEMPLATE" / "config.yml",
        "\n".join(
            [
                "url: https://github.com/OWNER/REPO/security",
                "example: https://github.com/example/other/security",
            ]
        )
        + "\n",
    )

    placeholder_helper.replace_placeholders(
        repo_root=tmp_path,
        context=build_context(github_host="github.company.com"),
    )

    text = read_file(tmp_path / ".github" / "ISSUE_TEMPLATE" / "config.yml")
    assert "https://github.company.com/octo/widget/security" in text
    assert "https://github.com/example/other/security" in text


def test_azure_devops_url_generation_encodes_paths_and_preserves_host_forms(
    tmp_path: Path,
) -> None:
    """Azure DevOps Services URLs are generated for both supported organization URL forms."""
    write_file(
        tmp_path / ".azuredevops" / "platform" / "adoption-guidance.md",
        "\n".join(
            [
                "AZURE_DEVOPS_ORGANIZATION_URL",
                "AZURE_DEVOPS_PROJECT_URL",
                "AZURE_DEVOPS_REPOSITORY_WEB_URL",
                "AZURE_DEVOPS_CLONE_URL",
            ]
        )
        + "\n",
    )
    context = placeholder_helper.build_replacement_context(
        host_provider="azure-devops-services",
        azure_devops_organization="contoso",
        azure_devops_project="Microsoft 365",
        azure_devops_repository="repo tools",
    )

    placeholder_helper.replace_placeholders(repo_root=tmp_path, context=context)

    text = read_file(tmp_path / ".azuredevops" / "platform" / "adoption-guidance.md")
    assert "https://dev.azure.com/contoso" in text
    assert "https://dev.azure.com/contoso/Microsoft%20365" in text
    assert "https://dev.azure.com/contoso/Microsoft%20365/_git/repo%20tools" in text

    visualstudio_context = placeholder_helper.build_replacement_context(
        host_provider="azure-devops-services",
        azure_devops_organization="contoso",
        azure_devops_organization_url="https://contoso.visualstudio.com",
        azure_devops_project="Microsoft 365",
        azure_devops_repository="repo tools",
    )

    assert visualstudio_context.azure_devops.project_url == (
        "https://contoso.visualstudio.com/Microsoft%20365"
    )
    assert visualstudio_context.azure_devops.repository_web_url == (
        "https://contoso.visualstudio.com/Microsoft%20365/_git/repo%20tools"
    )


def test_azure_devops_url_overrides_validate_without_double_encoding() -> None:
    """Azure DevOps URL overrides preserve supplied encoding and reject credentials."""
    context = placeholder_helper.build_replacement_context(
        host_provider="azure-devops-services",
        azure_devops_organization="contoso",
        azure_devops_project="Microsoft 365",
        azure_devops_project_url="https://dev.azure.com/contoso/Microsoft%20365",
        azure_devops_repository="repo tools",
        azure_devops_repository_url=(
            "https://dev.azure.com/contoso/Microsoft%20365/_git/repo%20tools"
        ),
    )

    assert context.azure_devops.project_url == "https://dev.azure.com/contoso/Microsoft%20365"
    assert "%2520" not in context.azure_devops.repository_web_url

    with pytest.raises(placeholder_helper.PlaceholderError, match="embedded credentials"):
        placeholder_helper.build_replacement_context(
            host_provider="azure-devops-services",
            azure_devops_organization="contoso",
            azure_devops_project="Platform",
            azure_devops_repository="downstream-template",
            azure_devops_clone_url=(
                "https://user:token@dev.azure.com/contoso/Platform/_git/downstream-template"
            ),
        )

    with pytest.raises(placeholder_helper.PlaceholderError, match="whitespace"):
        placeholder_helper.build_replacement_context(
            host_provider="azure-devops-services",
            azure_devops_organization="contoso",
            azure_devops_project="Microsoft 365",
            azure_devops_project_url="https://dev.azure.com/contoso/Microsoft 365",
            azure_devops_repository="downstream-template",
        )


def test_azure_provider_rejects_github_only_inputs_unless_dual() -> None:
    """Azure-only adoption rejects GitHub-only surfaces such as CODEOWNERS ownership."""
    with pytest.raises(placeholder_helper.PlaceholderError, match="codeowners-owner"):
        placeholder_helper.build_replacement_context(
            host_provider="azure-devops-services",
            azure_devops_organization="contoso",
            azure_devops_project="Platform",
            azure_devops_repository="downstream-template",
            codeowners_owner="@octo",
        )

    context = placeholder_helper.build_replacement_context(
        host_provider="dual",
        repository="octo/widget",
        codeowners_owner="@octo",
        security_contact="security@example.com",
        azure_devops_organization="contoso",
        azure_devops_project="Platform",
        azure_devops_repository="downstream-template",
    )

    assert context.host_provider == "dual"
    assert context.codeowners_owner == "@octo"
    assert context.azure_devops.repository_web_url == (
        "https://dev.azure.com/contoso/Platform/_git/downstream-template"
    )


@pytest.mark.parametrize(
    "security_reporting_mode",
    ["contact-only", "github-private-only", "both"],
)
def test_azure_only_rejects_security_reporting_mode(security_reporting_mode: str) -> None:
    """Azure-only adoption rejects --security-reporting-mode (a no-op for this provider)."""
    with pytest.raises(placeholder_helper.PlaceholderError, match="security-reporting-mode"):
        placeholder_helper.build_replacement_context(
            host_provider="azure-devops-services",
            azure_devops_organization="contoso",
            azure_devops_project="Platform",
            azure_devops_repository="downstream-template",
            security_contact="security@example.com",
            security_reporting_mode=security_reporting_mode,
        )


def test_azure_security_reporting_renders_security_md_without_github_urls(
    tmp_path: Path,
) -> None:
    """Azure-only SECURITY.md rendering does not use GitHub private advisory language."""
    shutil.copyfile(REPO_ROOT / "SECURITY.md", tmp_path / "SECURITY.md")
    context = placeholder_helper.build_replacement_context(
        host_provider="azure-devops-services",
        azure_devops_organization="contoso",
        azure_devops_project="Platform",
        azure_devops_repository="downstream-template",
        azure_security_intake_policy="security-contact",
        security_contact="security@example.com",
    )

    placeholder_helper.replace_placeholders(repo_root=tmp_path, context=context)

    security_text = read_file(tmp_path / "SECURITY.md")
    assert "Azure DevOps Services project" in security_text
    assert "Azure Boards work items" in security_text
    assert "security@example.com" in security_text
    assert "github.com/OWNER/REPO" not in security_text
    assert "private vulnerability reporting" not in security_text
    assert "[security contact email]" not in security_text


@pytest.mark.upstream_template_only
@pytest.mark.parametrize("marker", ["### What to Include", "### Local reporting checklist", None])
@pytest.mark.parametrize(
    ("reporting_mode", "guidance"),
    [
        pytest.param(None, b"using one of the following methods:", id="implicit"),
        pytest.param("contact-only", b"using the contact method below.", id="selected"),
    ],
)
def test_security_report_owned_body_preserves_adopter_tail(
    tmp_path: Path, caplog: Any, marker: str | None, reporting_mode: str | None, guidance: bytes
) -> None:
    """Implicit and selected rendering keep the note immediately after known text."""
    template = (REPO_ROOT / "SECURITY.md").read_bytes()
    boundary = template.index(b"\n### What to Include\n")
    tail = b"\nAdopter notes beyond the owned reporting section.\n\n"
    if marker is not None:
        tail += f"{marker}\n\nKeep the local checklist.\n".encode()
    path = tmp_path / "SECURITY.md"
    original = template[:boundary] + tail
    path.write_bytes(original)
    context = placeholder_helper.build_replacement_context(
        repository="synthetic/reference",
        security_reporting_mode=reporting_mode,
        security_contact="ops@example.invalid",
    )

    placeholder_helper.replace_placeholders(repo_root=tmp_path, context=context)
    first = path.read_bytes()

    assert first != original
    assert first.endswith(tail)
    rendered_body = first.removesuffix(tail)
    assert guidance in rendered_body
    assert b"- Contact: ops@example.invalid" in rendered_body
    assert not caplog.records
    placeholder_helper.replace_placeholders(repo_root=tmp_path, context=context)
    assert path.read_bytes() == first
    assert not caplog.records


@pytest.mark.upstream_template_only
def test_security_report_exact_custom_body_has_repeatable_ownership(tmp_path: Path) -> None:
    """A proven own body survives nested quotes and unowned reference definitions."""
    template = (REPO_ROOT / "SECURITY.md").read_bytes()
    boundary = template.index(b"\n### What to Include\n")
    tail = b"\n## Local links\n\n[adopter-note]: notes.md\n"
    path = tmp_path / "SECURITY.md"
    path.write_bytes(template[:boundary] + tail)
    contact_section = "### Local contact\n\n> > Contact the service desk.\n"
    context = placeholder_helper.build_replacement_context(
        repository="synthetic/reference",
        security_reporting_mode="contact-only",
        security_contact_section=contact_section,
    )

    placeholder_helper.replace_placeholders(repo_root=tmp_path, context=context)
    rendered = path.read_bytes()

    assert rendered.endswith(tail)
    assert contact_section.encode() in rendered
    placeholder_helper.replace_placeholders(repo_root=tmp_path, context=context)
    assert path.read_bytes() == rendered


@pytest.mark.upstream_template_only
@pytest.mark.parametrize(
    ("discarded", "retained"),
    [
        pytest.param(b"\n", None, id="shipped-supported-versions-table"),
        pytest.param(
            b"\n", b"  ## Local release notes\n\nKeep this section.\n\n", id="indented-atx"
        ),
        pytest.param(
            b"\n",
            b"Local release\nnotes\n------------------\n\nKeep this section.\n\n",
            id="multiline-setext",
        ),
        pytest.param(
            b"\n### Local example\n\nSeparate ordinary prose.\n\n",
            b"## Local release notes\n\n",
            id="lower-heading-and-prose",
        ),
        pytest.param(
            b"\n~~~md\n## Example heading\n~~~\n\n",
            b"## Local release notes\n\n",
            id="fenced-heading",
        ),
        pytest.param(
            b"\n<!--\n## Example heading\n-->\n\n",
            b"## Local release notes\n\n",
            id="html-comment",
        ),
        pytest.param(
            b"\n<div>\n## Example heading\n</div>\n\n",
            b"## Local release notes\n\n",
            id="html-div",
        ),
        # The recorded executable comparisons used cmark-gfm 0.29.0.gfm.13
        # (cmarkgfm wheel 2025.10.22) and markdown-it 15.0.1 and 15.0.2.
        # CommonMark 0.31.2 supplies the specification reading. The historical
        # cmark-gfm 0.29.0.gfm.3 comparison used its scanner source.
        pytest.param(
            b"<source>\n",
            b"## Local release notes\n\n## Next section\n\n",
            id="source-after-paragraph",
        ),
        pytest.param(
            b"<search>\n",
            b"## Local release notes\n\n## Next section\n\n",
            id="search-after-paragraph",
        ),
        pytest.param(
            b"\n<!a example\n",
            b"## Local release notes\n>\n\n## Next section\n\n",
            id="lowercase-declaration",
        ),
        pytest.param(
            b"\n<!A example\n## Example heading\n>\n\n",
            b"## Local release notes\n\n",
            id="uppercase-declaration",
        ),
        # Reading type 7 tags as ordinary text finds a candidate before the first
        # heading shown by the recorded renderers.
        pytest.param(
            b"\n<span>\n",
            b"## Candidate heading\n\n## Next section\n\n",
            id="span-candidate",
        ),
    ],
)
def test_security_report_unknown_body_preserves_live_tail(
    tmp_path: Path, caplog: Any, discarded: bytes, retained: bytes | None
) -> None:
    """Selected rendering keeps the earlier heading or candidate and all later bytes."""
    template = (REPO_ROOT / "SECURITY.md").read_bytes()
    marker = b"### What to Include\n"
    marker_start = template.index(marker)
    supported_start = template.index(b"## Supported Versions\n")
    if retained is None:
        # Move the shipped table and its surrounding prose ahead of the marker.
        retained = template[supported_start:] + b"\n"
    tail = retained + template[marker_start:supported_start]

    path = tmp_path / "SECURITY.md"
    path.write_bytes(template)
    context = placeholder_helper.build_replacement_context(
        repository="synthetic/reference",
        security_reporting_mode="contact-only",
        security_contact="ops@example.invalid",
    )

    placeholder_helper.replace_placeholders(repo_root=tmp_path, context=context)
    rendered_template = path.read_bytes()
    expected_body = rendered_template[: rendered_template.index(marker)]
    assert not caplog.records

    prefix = b"# Security Policy\n\n## Reporting a Vulnerability\n\nUnrecognized local body.\n"
    prefix += discarded
    endpoint_row = prefix.count(b"\n") + 1
    path.write_bytes(prefix + tail)

    placeholder_helper.replace_placeholders(repo_root=tmp_path, context=context)
    first = path.read_bytes()

    assert first == expected_body + tail
    assert len(caplog.records) == 1
    warning = caplog.records[0]
    assert warning.levelname == "WARNING"
    message = warning.getMessage()
    assert "SECURITY.md" in message
    assert "replaced unrecognized reporting text" in message
    assert f"Original line {endpoint_row} and all later text stay." in message
    caplog.clear()
    placeholder_helper.replace_placeholders(repo_root=tmp_path, context=context)
    assert path.read_bytes() == first
    assert not caplog.records


@pytest.mark.parametrize("final_marker", ["", "\n~~~markdown\n### What to Include\n~~~\n"])
def test_security_report_unknown_body_without_live_end_cannot_write(
    tmp_path: Path, final_marker: str
) -> None:
    """An unrelated live heading or a fenced example never supplies the fixed end."""
    content = (
        "# Security Policy\n\n## Reporting a Vulnerability\n\nUnknown local body.\n"
        "\n## Supported Versions\n\nKeep this section.\n" + final_marker
    )
    security_path = tmp_path / "SECURITY.md"
    security_path.write_bytes(content.encode())
    conduct_path = tmp_path / "CODE_OF_CONDUCT.md"
    conduct = b"To report a possible violation, contact us via: [INSERT CONTACT METHOD]\n"
    conduct_path.write_bytes(conduct)
    context = placeholder_helper.build_replacement_context(
        repository="synthetic/reference",
        security_reporting_mode="contact-only",
        security_contact="ops@example.invalid",
        conduct_contact="conduct@example.invalid",
    )

    with pytest.raises(placeholder_helper.PlaceholderError, match="SECURITY[.]md"):
        placeholder_helper.replace_placeholders(repo_root=tmp_path, context=context)

    assert security_path.read_bytes() == content.encode()
    assert conduct_path.read_bytes() == conduct


@pytest.mark.parametrize("reporting_mode", ["both", "contact-only"])
def test_selected_security_report_missing_heading_preserves_unowned_file(
    tmp_path: Path, caplog: Any, reporting_mode: str
) -> None:
    """A selected rendering does not rewrite placeholders in an unowned document."""
    path = tmp_path / "SECURITY.md"
    document = b"# Handbook\n\nExample: [security contact email]\n"
    path.write_bytes(document)
    context = placeholder_helper.build_replacement_context(
        repository="synthetic/reference",
        security_contact="ops@example.invalid",
        security_reporting_mode=reporting_mode,
    )

    records = placeholder_helper.replace_placeholders(repo_root=tmp_path, context=context)

    assert records == ()
    assert document == path.read_bytes()
    assert "SECURITY.md" in caplog.text and "section was not found" in caplog.text
    assert placeholder_helper.scan_repository(tmp_path, repository="synthetic/reference")


@pytest.mark.upstream_template_only
def test_known_security_report_with_separate_live_duplicate_refuses_update(tmp_path: Path) -> None:
    """A verified first body cannot select the intended section when another live start exists."""
    template = (REPO_ROOT / "SECURITY.md").read_bytes()
    original = (
        template + b"\n## Reporting a Vulnerability\n\nAnother independently written section.\n"
    )
    path = tmp_path / "SECURITY.md"
    path.write_bytes(original)
    context = placeholder_helper.build_replacement_context(
        repository="synthetic/reference",
        security_contact="ops@example.invalid",
        security_reporting_mode="contact-only",
    )

    with pytest.raises(placeholder_helper.PlaceholderError, match="multiple live"):
        placeholder_helper.replace_placeholders(repo_root=tmp_path, context=context)

    assert original == path.read_bytes()


@pytest.mark.parametrize("explicit", [False, True], ids=["implicit", "explicit"])
def test_security_report_preserves_markdown_after_the_fixed_marker(
    tmp_path: Path, caplog: Any, explicit: bool
) -> None:
    """A reference or nested quote after the reporting boundary does not need rewriting."""
    prefix = "## Reporting a Vulnerability\n\nLocal contact instructions.\n\n"
    tail = "### What to Include\n\n[local-guide]: guide.md\n\n> > Keep this note.\n"
    path = tmp_path / "SECURITY.md"
    path.write_bytes((prefix + tail).encode())
    context = placeholder_helper.build_replacement_context(
        repository="fixture/sample",
        security_contact="ops@example.invalid",
        security_reporting_mode="contact-only" if explicit else None,
    )

    records = placeholder_helper.replace_placeholders(tmp_path, context)

    assert path.read_bytes().endswith(tail.encode())
    if explicit:
        assert records
        rendered = path.read_bytes()
        assert b"ops@example.invalid" in rendered
        assert "original lines" in caplog.text
        caplog.clear()
        placeholder_helper.replace_placeholders(tmp_path, context)
        assert path.read_bytes() == rendered
        assert not caplog.records
    else:
        assert not records
        assert path.read_bytes() == (prefix + tail).encode()
        assert "kept unrecognized reporting text" in caplog.text


@pytest.mark.parametrize(
    ("prefix", "inside", "explicit", "row"),
    [
        ("[local-guide]: guide.md\n\n", "", False, 1),
        ("[local-guide]: guide.md\n\n", "", True, 1),
        ("", "[local-guide]: guide.md\n\n", True, 3),
    ],
    ids=["implicit-before-heading", "explicit-before-heading", "explicit-inside-reporting"],
)
def test_security_report_refuses_unproved_markdown_boundary(
    tmp_path: Path, prefix: str, inside: str, explicit: bool, row: int
) -> None:
    """Name the original boundary row before changing either document."""
    source = (
        prefix
        + "## Reporting a Vulnerability\n\n"
        + inside
        + "Local reporting instructions.\n\n### What to Include\n\nKeep this text.\n"
    )
    report = write_file(tmp_path / "SECURITY.md", source)
    readme = write_file(tmp_path / "README.md", "# Fixture\n\nhttps://github.com/OWNER/REPO\n")
    original = report.read_bytes(), readme.read_bytes()
    context = build_context(security_reporting_mode="contact-only" if explicit else None)

    with pytest.raises(
        placeholder_helper.PlaceholderError,
        match=rf"SECURITY\.md: cannot prove the reporting section boundary \(Markdown row {row}:",
    ):
        placeholder_helper.replace_placeholders(tmp_path, context)

    assert (report.read_bytes(), readme.read_bytes()) == original


@pytest.mark.parametrize("previous_provider", ["github", "azure-devops-services"])
def test_security_report_refuses_unverified_prior_configuration(
    tmp_path: Path, previous_provider: str
) -> None:
    """A known reporting warning alone does not identify the exact old endpoint."""
    if previous_provider == "github":
        previous = placeholder_helper.build_replacement_context(
            repository="fixture/sample",
            security_reporting_mode="contact-only",
            security_contact="previous@example.invalid",
        )
    else:
        previous = placeholder_helper.build_replacement_context(
            host_provider=previous_provider,
            azure_devops_organization="fixture-lab",
            azure_devops_project="Platform",
            azure_devops_repository="sample",
            azure_security_intake_policy="external-process",
        )
    prior = placeholder_helper.build_security_reporting_section(previous)
    fixture = prior + "\nLocal follow-up instructions.\n\n### What to Include\n"
    path = tmp_path / "SECURITY.md"
    path.write_bytes(fixture.encode())
    placeholder_helper.replace_placeholders(tmp_path, previous)
    original = path.read_bytes()
    assert b"Local follow-up instructions." in original
    if previous_provider == "github":
        assert b"previous@example.invalid" in original
    current = placeholder_helper.build_replacement_context(
        repository="fixture/sample",
        security_reporting_mode="contact-only",
        security_contact="ops@example.invalid",
    )

    with pytest.raises(placeholder_helper.PlaceholderError, match="keep any local edits"):
        placeholder_helper.replace_placeholders(tmp_path, current)

    assert path.read_bytes() == original


def test_security_report_missing_selected_section_warns_on_cli_stderr(tmp_path: Path) -> None:
    """A selected mode that leaves a non-matching document intact produces a visible warning."""
    doc = b"# Local security rules\n\nKeep the team's instructions.\n"
    path = tmp_path / "SECURITY.md"
    path.write_bytes(doc)
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            str(SCRIPT_PATH),
            "replace",
            "--repo-root",
            str(tmp_path),
            "--security-reporting-mode",
            "contact-only",
            "--security-contact",
            "ops@example.invalid",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=15,
    )

    assert result.returncode == 0, result.stderr
    assert "SECURITY.md: required Reporting a Vulnerability section was not found." in result.stderr
    assert path.read_bytes() == doc


@pytest.mark.parametrize("line_ending", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_security_report_fallback_preserves_zero_padded_list_heading(
    tmp_path: Path, caplog: Any, line_ending: str
) -> None:
    """A decimal start value of one can interrupt a paragraph even with leading zeros."""
    prefix = "## Reporting a Vulnerability\n\nLocal paragraph.\n"
    tail = "01. ## Contact notes\n\nKeep my instructions.\n\n### What to Include\n"
    path = tmp_path / "SECURITY.md"
    path.write_bytes((prefix + tail).replace("\n", line_ending).encode())
    context = placeholder_helper.build_replacement_context(
        repository="synthetic/reference",
        security_contact="ops@example.invalid",
        security_reporting_mode="contact-only",
    )

    placeholder_helper.replace_placeholders(repo_root=tmp_path, context=context)
    rendered = path.read_bytes()

    assert rendered.endswith(tail.replace("\n", line_ending).encode())
    assert b"Local paragraph." not in rendered
    assert "line 4 and all later text stay" in caplog.text


def test_security_report_empty_body_warns_without_inverted_range(
    tmp_path: Path, caplog: Any
) -> None:
    """An adjacent fixed marker means the selected reporting section contains no body lines."""
    path = tmp_path / "SECURITY.md"
    path.write_bytes(b"## Reporting a Vulnerability\n### What to Include\n")
    context = placeholder_helper.build_replacement_context(
        repository="synthetic/reference",
        security_contact="ops@example.invalid",
        security_reporting_mode="contact-only",
    )

    placeholder_helper.replace_placeholders(repo_root=tmp_path, context=context)

    assert b"using the contact method below." in path.read_bytes()
    assert "filled the empty reporting section" in caplog.text


@pytest.mark.upstream_template_only
def test_security_report_mixed_old_and_local_content_is_not_owned(tmp_path: Path) -> None:
    """Changing contact settings does not authorize removing nearby adopter paragraphs."""
    path = tmp_path / "SECURITY.md"
    path.write_bytes((REPO_ROOT / "SECURITY.md").read_bytes())
    initial = placeholder_helper.build_replacement_context(
        repository="synthetic/reference",
        security_contact="old@example.invalid",
        security_reporting_mode="contact-only",
    )
    placeholder_helper.replace_placeholders(repo_root=tmp_path, context=initial)
    modified = (
        path.read_bytes()
        .replace(
            b"## Reporting a Vulnerability\n\n",
            b"## Reporting a Vulnerability\n\nOpen weekdays.\n\n",
            1,
        )
        .replace(
            b"- Contact: old@example.invalid\n",
            b"- Contact: old@example.invalid\n\nKeep this local handoff note.\n",
            1,
        )
    )
    path.write_bytes(modified)
    current = placeholder_helper.build_replacement_context(
        repository="synthetic/reference",
        security_contact="new@example.invalid",
        security_reporting_mode="contact-only",
    )

    with pytest.raises(placeholder_helper.PlaceholderError, match="known material"):
        placeholder_helper.replace_placeholders(repo_root=tmp_path, context=current)

    assert path.read_bytes() == modified


def test_implicit_reporting_does_not_use_unknown_body_fallback(tmp_path: Path) -> None:
    """Generic placeholder replacement cannot authorize replacing whole local sections."""
    path = tmp_path / "SECURITY.md"
    local = (
        b"## Reporting a Vulnerability\n\n"
        b"Local intake procedure documents [security contact email] as an example.\n\n"
        b"### What to Include\n"
    )
    path.write_bytes(local)
    context = placeholder_helper.build_replacement_context(
        repository="synthetic/reference", security_contact="ops@example.invalid"
    )

    assert placeholder_helper.replace_placeholders(repo_root=tmp_path, context=context) == ()
    assert path.read_bytes() == local


@pytest.mark.upstream_template_only
@pytest.mark.parametrize("mode", [None, "contact-only"])
def test_security_report_accepts_stock_body_with_expanded_urls(
    tmp_path: Path, mode: str | None
) -> None:
    """Earlier repository substitutions do not obscure an otherwise exact stock body."""
    template = (REPO_ROOT / "SECURITY.md").read_bytes()
    repository_url = b"https://git.example.invalid/team/tool"
    prior = template.replace(b"https://github.com/OWNER/REPO", repository_url)
    end = prior.index(b"### What to Include")
    path = tmp_path / "SECURITY.md"
    path.write_bytes(prior)
    context = placeholder_helper.build_replacement_context(
        repository="team/tool",
        github_host="git.example.invalid",
        security_contact="ops@example.invalid",
        security_reporting_mode=mode,
    )

    assert placeholder_helper.replace_placeholders(tmp_path, context)
    rendered = path.read_bytes()
    assert b"- Contact: ops@example.invalid" in rendered
    assert rendered.endswith(prior[end:])
    placeholder_helper.replace_placeholders(tmp_path, context)
    assert path.read_bytes() == rendered


def test_security_report_refuses_earlier_disputed_end_marker(tmp_path: Path) -> None:
    """An agreed second marker cannot authorize removing an earlier rendered one."""
    source = (
        b"## Reporting a Vulnerability\n\n"
        b"Local introduction.\n<search>\n"
        b"### What to Include\nKeep the first checklist.\n\n"
        b"### What to Include\nKeep the second checklist.\n"
    )
    path = tmp_path / "SECURITY.md"
    path.write_bytes(source)
    conduct = write_file(tmp_path / "CODE_OF_CONDUCT.md", "Contact: [INSERT CONTACT METHOD]\n")
    before = {file: file.read_bytes() for file in (path, conduct)}

    with pytest.raises(
        placeholder_helper.PlaceholderError, match=r"SECURITY\.md:.*first What to Include heading"
    ):
        placeholder_helper.replace_placeholders(
            tmp_path, build_context(security_reporting_mode="contact-only")
        )

    assert {file: file.read_bytes() for file in before} == before


@pytest.mark.upstream_template_only
def test_azure_only_baseline_docs_do_not_leave_github_placeholders(tmp_path: Path) -> None:
    """Azure-only rendering removes GitHub OWNER/REPO placeholders from baseline docs."""
    for relative_path in ("CONTRIBUTING.md", "SECURITY.md", "CODE_OF_CONDUCT.md"):
        shutil.copyfile(REPO_ROOT / relative_path, tmp_path / relative_path)
    context = placeholder_helper.build_replacement_context(
        host_provider="azure-devops-services",
        azure_devops_organization="contoso",
        azure_devops_project="Platform",
        azure_devops_repository="downstream-template",
        azure_boards_policy="work-items",
        security_contact="security@example.com",
    )

    placeholder_helper.replace_placeholders(repo_root=tmp_path, context=context)

    contributing_text = read_file(tmp_path / "CONTRIBUTING.md")
    assert "OWNER/REPO" not in contributing_text
    assert "git clone https://dev.azure.com/contoso/Platform/_git/downstream-template" in (
        contributing_text
    )
    assert "[Platform](https://dev.azure.com/contoso/Platform)" in contributing_text
    assert "Azure Boards intake policy: work-items" in contributing_text
    for boundary in ("begin", "end"):
        marker = f"<!-- template-sync: {boundary} markdown-reference-only -->"
        assert contributing_text.count(marker) == read_file(REPO_ROOT / "CONTRIBUTING.md").count(
            marker
        )
    assert placeholder_helper.scan_repository(tmp_path) == ()


@pytest.mark.parametrize(
    ("source", "expected_count"),
    [
        ("# Contributing\n\n## License\n\nAdopter text stays.\n", 0),
        ("# Contributing\n\n" + RAW_CONTRIBUTING_CLONE_BLOCK + "\n## License\n", 1),
        ("# Contributing\n\n~~~\n## Questions or Issues?\n~~~\n", 0),
    ],
    ids=["missing-section", "missing-after-clone", "fenced-heading-only"],
)
def test_azure_provider_docs_warn_when_questions_cannot_render(
    tmp_path: Path,
    caplog: Any,
    source: str,
    expected_count: int,
) -> None:
    """The Azure provider warns about Questions even when an optional renderer worked."""
    path = tmp_path / "CONTRIBUTING.md"
    path.write_bytes(source.encode("utf-8"))
    context = placeholder_helper.build_replacement_context(
        host_provider="azure-devops-services",
        azure_devops_organization="contoso",
        azure_devops_project="Platform",
        azure_devops_repository="downstream-template",
    )

    records = placeholder_helper.replace_placeholders(repo_root=tmp_path, context=context)

    assert sum(record.count for record in records) == expected_count
    assert len(caplog.records) == 1
    assert caplog.records[0].levelname == "WARNING"
    assert "CONTRIBUTING.md" in caplog.text
    assert "Questions or Issues?" in caplog.text
    assert "required Questions or Issues? heading is missing" in caplog.text
    if expected_count:
        assert "https://dev.azure.com/contoso/Platform/_git/downstream-template" in read_file(path)
    else:
        assert read_file(path) == source


@pytest.mark.upstream_template_only
@pytest.mark.parametrize("line_ending", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("tail_heading", ["## License", "## Local Terms"])
def test_azure_questions_preserve_local_text_after_owned_endpoint(
    tmp_path: Path, caplog: Any, line_ending: str, tail_heading: str
) -> None:
    """An adopter's paragraph and later headings survive the selected rewrite."""
    template = read_file(REPO_ROOT / "CONTRIBUTING.md")
    start = template.index("## Questions or Issues?")
    end = template.index("\n## License", start)
    owned = template[start:end]
    fence = "```"
    decoy = f"# Contributing\n\n{fence}markdown\n{owned}{fence}\n\n"
    tail = (
        "\nLocal escalation note.\n\n## Internal Support\n\n"
        f"Keep this runbook.\n\n{tail_heading}\n\nLocal terms.\n"
    )
    path = tmp_path / "CONTRIBUTING.md"
    path.write_bytes((decoy + owned + tail).replace("\n", line_ending).encode())
    context = placeholder_helper.build_replacement_context(
        host_provider="azure-devops-services",
        azure_devops_organization="contoso",
        azure_devops_project="Platform",
        azure_devops_repository="downstream-template",
    )

    records = placeholder_helper.replace_placeholders(repo_root=tmp_path, context=context)

    first = path.read_bytes()
    assert sum(record.count for record in records) == 1
    assert first.startswith(decoy.replace("\n", line_ending).encode())
    assert first.endswith(tail.replace("\n", line_ending).encode())
    assert first.count(b"Azure Boards intake policy:") == 1
    assert placeholder_helper.replace_placeholders(repo_root=tmp_path, context=context) == ()
    assert path.read_bytes() == first
    assert not caplog.records


@pytest.mark.parametrize(
    ("previous_policy", "current_policy"),
    [
        ("disabled", "manual-follow-up"),
        ("disabled", "work-items"),
        ("manual-follow-up", "disabled"),
        ("manual-follow-up", "work-items"),
        ("work-items", "disabled"),
        ("work-items", "manual-follow-up"),
    ],
)
def test_azure_questions_updates_a_previous_owned_boards_policy(
    tmp_path: Path, previous_policy: str, current_policy: str
) -> None:
    """Changing the Boards choice retains adopter text outside the proven block."""
    stock = read_file(REPO_ROOT / "CONTRIBUTING.md").encode()
    tail = b"\n## Local support\n\nKeep the maintainer's escalation instructions.\n"
    stock = stock[: stock.index(b"\n## License")] + tail
    path = tmp_path / "CONTRIBUTING.md"
    path.write_bytes(stock)
    previous = placeholder_helper.build_replacement_context(
        host_provider="azure-devops-services",
        azure_devops_organization="fixture-lab",
        azure_devops_project="Platform",
        azure_devops_repository="sample",
        azure_boards_policy=previous_policy,
    )
    current = placeholder_helper.build_replacement_context(
        host_provider="azure-devops-services",
        azure_devops_organization="fixture-lab",
        azure_devops_project="Platform",
        azure_devops_repository="sample",
        azure_boards_policy=current_policy,
    )

    assert placeholder_helper.replace_placeholders(tmp_path, previous)
    assert placeholder_helper.replace_placeholders(tmp_path, current)
    updated = path.read_bytes()
    assert f"Azure Boards intake policy: {current_policy}.".encode() in updated
    assert updated.endswith(tail)
    assert not placeholder_helper.replace_placeholders(tmp_path, current)
    assert path.read_bytes() == updated


@pytest.mark.parametrize("later_heading", ["## License", "## Local Terms", ""])
def test_azure_questions_refuse_unowned_text_before_any_write(
    tmp_path: Path, later_heading: str
) -> None:
    """Neither the old marker nor an adopter heading proves an unknown endpoint."""
    source = (
        "# Contributing\n\n"
        + RAW_CONTRIBUTING_CLONE_BLOCK
        + f"\n## Questions or Issues?\n\nLocal intake process.\n\n{later_heading}\n"
    )
    path = tmp_path / "CONTRIBUTING.md"
    path.write_bytes(source.encode())
    context = placeholder_helper.build_replacement_context(
        host_provider="azure-devops-services",
        azure_devops_organization="contoso",
        azure_devops_project="Platform",
        azure_devops_repository="downstream-template",
    )

    with pytest.raises(
        placeholder_helper.PlaceholderError,
        match=r"CONTRIBUTING\.md.*Update this section manually.*restore the exact stock section",
    ):
        placeholder_helper.replace_placeholders(repo_root=tmp_path, context=context)

    assert path.read_bytes() == source.encode()


@pytest.mark.upstream_template_only
def test_azure_questions_project_change_refuses_then_renders_stock_recovery(tmp_path: Path) -> None:
    """A changed project leaves local text intact until the adopter restores the stock span."""
    stock = (REPO_ROOT / "CONTRIBUTING.md").read_bytes()
    path = tmp_path / "CONTRIBUTING.md"
    path.write_bytes(stock)
    readme = write_file(tmp_path / "README.md", "# Fixture\n\nhttps://github.com/OWNER/REPO\n")
    settings = {
        "host_provider": "azure-devops-services",
        "azure_devops_organization": "fixture",
        "azure_devops_repository": "sample",
    }
    original = placeholder_helper.build_replacement_context(
        **settings, azure_devops_project="Before"
    )
    changed = placeholder_helper.build_replacement_context(**settings, azure_devops_project="After")
    assert placeholder_helper.replace_placeholders(tmp_path, original)
    prior = path.read_bytes()
    assert b"/Before" in prior
    before = readme.read_bytes()

    with pytest.raises(
        placeholder_helper.PlaceholderError,
        match=r"CONTRIBUTING\.md.*Update this section manually.*save any local text.*stock section",
    ):
        placeholder_helper.replace_placeholders(tmp_path, changed)

    assert (path.read_bytes(), readme.read_bytes()) == (prior, before)
    heading = b"## Questions or Issues?"
    stock_span = stock[stock.index(heading) :]
    prior_start = prior.index(heading)
    path.write_bytes(prior[:prior_start] + stock_span)
    assert placeholder_helper.replace_placeholders(tmp_path, changed)
    updated = path.read_bytes()
    assert b"/After" in updated[updated.index(heading) :]
    assert not placeholder_helper.replace_placeholders(tmp_path, changed)
    assert path.read_bytes() == updated


@pytest.mark.upstream_template_only
@pytest.mark.parametrize("literal_opener", ["~~~", "<!--"])
@pytest.mark.parametrize(
    ("prefix", "reason"),
    [
        ("- - # item\nplain\n  {opener}\n", "outdent"),
        ("> ---\n    > x\n<i>\n{opener}\n\n", "block quote"),
    ],
    ids=["nested-outdent", "indented-quote"],
)
def test_azure_questions_refuse_literal_after_ambiguous_container(
    tmp_path: Path, literal_opener: str, prefix: str, reason: str
) -> None:
    """Uncertain list and quote boundaries can hide a literal block opener."""
    template = read_file(REPO_ROOT / "CONTRIBUTING.md")
    start = template.index("## Questions or Issues?")
    end = template.index("\n## License", start)
    source = prefix.format(opener=literal_opener) + template[start:end]
    path = tmp_path / "CONTRIBUTING.md"
    path.write_bytes(source.encode())
    context = placeholder_helper.build_replacement_context(
        host_provider="azure-devops-services",
        azure_devops_organization="contoso",
        azure_devops_project="Platform",
        azure_devops_repository="downstream-template",
    )

    with pytest.raises(placeholder_helper.PlaceholderError, match=rf"CONTRIBUTING\.md.*{reason}"):
        placeholder_helper.replace_placeholders(repo_root=tmp_path, context=context)

    assert path.read_bytes() == source.encode()


@pytest.mark.upstream_template_only
@pytest.mark.parametrize("customized", [False, True])
@pytest.mark.parametrize("line_end", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_azure_strategy_comment_preserves_adopter_text(customized: bool, line_end: str) -> None:
    """Only the shipped strategy comment can be removed from the document prolog."""
    template = read_file(REPO_ROOT / "CONTRIBUTING.md")
    start = template.index("<!--\nTEMPLATE DESIGN DECISION: Placeholder Strategy")
    end = template.index("\n-->", start) + len("\n-->")
    prefix = template[:start]
    strategy = template[start:end]
    if customized:
        strategy = strategy.removesuffix("\n-->") + "\nLocal transition note.\n-->"
    tail = "An adjacent local paragraph stays.\n\n<!-- Independent local note. -->\n\n"
    source = (prefix + strategy + "\n" + tail).replace("\n", line_end)
    context = placeholder_helper.build_replacement_context(
        host_provider="azure-devops-services",
        azure_devops_organization="contoso",
        azure_devops_project="Platform",
        azure_devops_repository="downstream-template",
    )

    rendered, count = placeholder_helper.replace_contributing_placeholder_strategy_comment(
        source, context
    )

    assert (rendered, count) == (
        (source, 0) if customized else ((prefix + tail).replace("\n", line_end), 1)
    )
    assert placeholder_helper.replace_contributing_placeholder_strategy_comment(
        rendered, context
    ) == (rendered, 0)


@pytest.mark.upstream_template_only
def test_azure_strategy_comment_keeps_ambiguous_duplicate(tmp_path: Path) -> None:
    """An adjacent duplicate must not disappear one comment per adoption pass."""
    template = read_file(REPO_ROOT / "CONTRIBUTING.md")
    start = template.index("<!--\nTEMPLATE DESIGN DECISION: Placeholder Strategy")
    end = template.index("\n-->\n\n", start) + len("\n-->\n\n")
    source = template[:end] + template[start:end] + template[end:]
    path = tmp_path / "CONTRIBUTING.md"
    path.write_bytes(source.encode())
    context = placeholder_helper.build_replacement_context(
        host_provider="azure-devops-services",
        azure_devops_organization="contoso",
        azure_devops_project="Platform",
        azure_devops_repository="downstream-template",
    )

    placeholder_helper.replace_placeholders(repo_root=tmp_path, context=context)
    first = path.read_bytes()
    assert first.count(b"TEMPLATE DESIGN DECISION: Placeholder Strategy") == 2
    assert not placeholder_helper.replace_placeholders(repo_root=tmp_path, context=context)
    assert path.read_bytes() == first


@pytest.mark.upstream_template_only
def test_azure_provider_docs_healthy_repeat_has_no_questions_warning(
    tmp_path: Path,
    caplog: Any,
) -> None:
    """Azure provider reruns skip both optional renderers and preserve the document."""
    path = tmp_path / "CONTRIBUTING.md"
    shutil.copyfile(REPO_ROOT / path.name, path)
    context = placeholder_helper.build_replacement_context(
        host_provider="azure-devops-services",
        azure_devops_organization="contoso",
        azure_devops_project="Platform",
        azure_devops_repository="downstream-template",
    )

    placeholder_helper.replace_placeholders(repo_root=tmp_path, context=context)
    rendered = read_file(path)
    assert "Azure Boards intake policy:" in rendered
    assert "TEMPLATE DESIGN DECISION: Placeholder Strategy" not in rendered
    assert "https://dev.azure.com/contoso/Platform/_git/downstream-template" in rendered
    assert placeholder_helper.replace_contributing_placeholder_strategy_comment(
        rendered, context
    ) == (rendered, 0)
    assert placeholder_helper.replace_contributing_clone_block(rendered, context) == (rendered, 0)
    placeholder_helper.replace_placeholders(repo_root=tmp_path, context=context)

    assert read_file(path) == rendered
    assert not caplog.records


@pytest.mark.parametrize("host_provider", ["github", "dual"])
def test_non_azure_only_provider_docs_do_not_require_azure_questions(
    tmp_path: Path,
    caplog: Any,
    host_provider: str,
) -> None:
    """GitHub and dual provider selections leave Azure-only Questions inactive."""
    path = write_file(tmp_path / "CONTRIBUTING.md", "# Contributing\n")
    context = placeholder_helper.build_replacement_context(
        repository="synthetic/downstream-template",
        host_provider=host_provider,
        security_reporting_mode="github-private-only",
        azure_devops_organization="contoso" if host_provider == "dual" else None,
        azure_devops_project="Platform" if host_provider == "dual" else None,
        azure_devops_repository="downstream-template" if host_provider == "dual" else None,
    )

    assert placeholder_helper.replace_placeholders(repo_root=tmp_path, context=context) == ()
    assert read_file(path) == "# Contributing\n"
    assert not caplog.records


@pytest.mark.upstream_template_only
def test_raw_clone_fixture_matches_shipped_contributing_document() -> None:
    """The portable clone fixture stays identical to the shipped source block."""
    template = read_file(REPO_ROOT / "CONTRIBUTING.md")
    clone_start = template.index("### 1. Clone the Repository\n")
    clone_end = template.index("\n```\n", clone_start) + len("\n```\n")

    assert template[clone_start:clone_end] == RAW_CONTRIBUTING_CLONE_BLOCK


@pytest.mark.parametrize(
    "suffix",
    [
        "\n### Install Python\n\nKeep this setup.\n",
        (
            "\n<!-- template-sync: begin markdown-reference-only -->\n"
            "### 2. Install Node.js Dependencies\n\nKeep this setup.\n"
            "<!-- template-sync: end markdown-reference-only -->\n"
        ),
        "\nAdopter notes before another heading.\n\n## More\n",
        "",
    ],
)
def test_azure_clone_rendering_preserves_adjacent_content(suffix: str) -> None:
    """Clone rendering does not depend on or consume the next optional section."""
    context = placeholder_helper.build_replacement_context(
        host_provider="azure-devops-services",
        azure_devops_organization="contoso",
        azure_devops_project="Platform",
        azure_devops_repository="Project Tools",
    )
    text = "Prefix stays.\n\n" + RAW_CONTRIBUTING_CLONE_BLOCK + suffix
    expected = (
        "Prefix stays.\n\n### 1. Clone the Repository\n\n```bash\n"
        "git clone https://dev.azure.com/contoso/Platform/_git/Project%20Tools\n"
        "cd 'Project Tools'\n```\n" + suffix
    )

    rendered, count = placeholder_helper.replace_contributing_clone_block(text, context)

    assert count == 1
    assert rendered == expected
    assert placeholder_helper.replace_contributing_clone_block(rendered, context) == (rendered, 0)


def test_azure_clone_rendering_preserves_customized_github_clone() -> None:
    """Azure rendering does not retarget an adopter's customized GitHub clone block."""
    context = placeholder_helper.build_replacement_context(
        host_provider="azure-devops-services",
        azure_devops_organization="contoso",
        azure_devops_project="Platform",
        azure_devops_repository="downstream-template",
    )
    customized = RAW_CONTRIBUTING_CLONE_BLOCK.replace("OWNER/REPO", "octocat/hello-world").replace(
        "cd REPO", "cd hello-world"
    )

    assert placeholder_helper.replace_contributing_clone_block(customized, context) == (
        customized,
        0,
    )


@pytest.mark.parametrize("shape", ["custom-command", "missing-close", "duplicate"])
def test_azure_clone_unknown_shape_retains_placeholder_failure(tmp_path: Path, shape: str) -> None:
    """Unknown or ambiguous clone blocks stay intact and fail the unresolved scan."""
    context = placeholder_helper.build_replacement_context(
        host_provider="azure-devops-services",
        azure_devops_organization="contoso",
        azure_devops_project="Platform",
        azure_devops_repository="downstream-template",
    )
    text = RAW_CONTRIBUTING_CLONE_BLOCK
    if shape == "custom-command":
        text = text.replace("git clone ", "git clone --filter=blob:none ")
    elif shape == "missing-close":
        text = text.removesuffix("```\n")
    else:
        text += "\n" + text

    assert placeholder_helper.replace_contributing_clone_block(text, context) == (text, 0)
    write_file(tmp_path / "CONTRIBUTING.md", text)
    findings = placeholder_helper.scan_repository(tmp_path)
    assert any(finding.path == "CONTRIBUTING.md" for finding in findings)
    assert placeholder_helper.scan_has_failures(findings, "retained-hard")


def test_azure_clone_oracle_detects_optional_heading_dependency(tmp_path: Path) -> None:
    """An independent expected clone command rejects the old Node-heading assumption."""
    context = placeholder_helper.build_replacement_context(
        host_provider="azure-devops-services",
        azure_devops_organization="contoso",
        azure_devops_project="Platform",
        azure_devops_repository="downstream-template",
    )
    text = RAW_CONTRIBUTING_CLONE_BLOCK + "\n### Install Python\n"
    expected_command = "git clone https://dev.azure.com/contoso/Platform/_git/downstream-template"
    assert expected_command in placeholder_helper.replace_contributing_clone_block(text, context)[0]
    source = inspect.getsource(placeholder_helper.replace_contributing_clone_block)
    anchor = "    assert context.azure_devops is not None\n"
    assert source.count(anchor) == 1
    mutant_source = source.replace(
        anchor,
        anchor
        + '    if "### 2. Install Node.js Dependencies" not in text:\n        return text, 0\n',
        1,
    )
    mutant_path = write_file(
        tmp_path / "clone_mutant.py",
        "from __future__ import annotations\nimport shlex\n\n" + mutant_source,
    )
    mutant_spec = importlib.util.spec_from_file_location("clone_heading_mutant", mutant_path)
    assert mutant_spec is not None and mutant_spec.loader is not None
    mutant = importlib.util.module_from_spec(mutant_spec)
    mutant_spec.loader.exec_module(mutant)
    mutant_text, _count = mutant.replace_contributing_clone_block(text, context)
    with pytest.raises(AssertionError):
        assert expected_command in mutant_text


def test_azure_pr_template_materializes_service_links_and_policy_guidance(
    tmp_path: Path,
) -> None:
    """Azure PR template rendering uses service URLs and names service-backed policies."""
    destination = tmp_path / ".azuredevops" / "pull_request_template.md"
    write_file(
        destination,
        "\n".join(
            [
                "- Project: AZURE_DEVOPS_PROJECT (AZURE_DEVOPS_PROJECT_URL)",
                "- Repository: AZURE_DEVOPS_REPOSITORY (AZURE_DEVOPS_REPOSITORY_WEB_URL)",
                "- Default branch used for PR template discovery: `AZURE_DEVOPS_DEFAULT_BRANCH`.",
                "- Azure Boards intake policy: `AZURE_BOARDS_INTAKE_POLICY`.",
                "- Branch policy reviewer guidance: `AZURE_BRANCH_POLICY_REVIEWER_GUIDANCE`.",
                "- Pull request template policy: `AZURE_REPOS_PR_TEMPLATE_POLICY`.",
                (
                    "- Reviewer requirements are enforced by Azure Repos branch policies, "
                    "not by this Markdown template."
                ),
                (
                    "- Security-sensitive reports are handled through private security intake, "
                    "not public Azure Boards work items or PR comments."
                ),
                (
                    "- Security-sensitive findings use the private intake policy: "
                    "`AZURE_SECURITY_INTAKE_POLICY`."
                ),
            ]
        )
        + "\n",
    )
    context = placeholder_helper.build_replacement_context(
        host_provider="azure-devops-services",
        azure_devops_organization="contoso",
        azure_devops_project="Template Adoption",
        azure_devops_repository="downstream-template",
        azure_boards_policy="work-items",
        azure_branch_policy_reviewer_guidance="required-reviewers",
        azure_security_intake_policy="manual-follow-up",
    )

    records = placeholder_helper.replace_placeholders(repo_root=tmp_path, context=context)

    template_text = read_file(destination)
    assert any(record.path == ".azuredevops/pull_request_template.md" for record in records)
    assert "[Template Adoption](https://dev.azure.com/contoso/Template%20Adoption)" in (
        template_text
    )
    assert (
        "[downstream-template]"
        "(https://dev.azure.com/contoso/Template%20Adoption/_git/downstream-template)"
    ) in template_text
    assert "Default branch used for PR template discovery: `main`." in template_text
    assert "Azure Boards intake policy: `work-items`." in template_text
    assert "Branch policy reviewer guidance: `required-reviewers`." in template_text
    assert "not by this Markdown template" in template_text
    assert "public Azure Boards work items or PR comments" in template_text
    assert "AZURE_" not in template_text
    assert "github.com/OWNER/REPO" not in template_text
    assert placeholder_helper.scan_repository(tmp_path) == ()


def test_default_host_leaves_unrelated_github_com_occurrences_untouched(
    tmp_path: Path,
) -> None:
    """Default substitution does not rewrite unrelated github.com occurrences."""
    write_file(
        tmp_path / "CONTRIBUTING.md",
        "\n".join(
            [
                "git clone https://github.com/OWNER/REPO.git",
                "Upstream: https://github.com/actions/checkout",
            ]
        )
        + "\n",
    )

    placeholder_helper.replace_placeholders(repo_root=tmp_path, context=build_context())

    text = read_file(tmp_path / "CONTRIBUTING.md")
    assert "https://github.com/octo/widget.git" in text
    assert "https://github.com/actions/checkout" in text


def test_scan_reports_unresolved_placeholders(tmp_path: Path) -> None:
    """The audit reports unresolved allowlisted placeholders."""
    write_file(
        tmp_path / ".github" / "ISSUE_TEMPLATE" / "config.yml",
        "url: https://github.com/OWNER/REPO/security\n",
    )
    write_file(tmp_path / ".github" / "CODEOWNERS", "* @OWNER\n")

    findings = placeholder_helper.scan_repository(tmp_path)

    assert {finding.matched_text for finding in findings} == {
        "https://github.com/OWNER/REPO/security",
        "@OWNER",
    }


def test_scan_reports_unresolved_url_placeholders_inside_markdown_delimiters(
    tmp_path: Path,
) -> None:
    """Approved placeholder URLs followed by ) or ] are still reported as unresolved."""
    write_file(
        tmp_path / ".github" / "pull_request_template.md",
        "\n".join(
            [
                "[contrib](https://github.com/OWNER/REPO/blob/HEAD/CONTRIBUTING.md)",
                "[issues](https://github.com/OWNER/REPO/issues)",
                "ref [advisories](https://github.com/OWNER/REPO/security/advisories/new)",
                "bracketed [https://github.com/OWNER/REPO/security]",
            ]
        )
        + "\n",
    )

    findings = placeholder_helper.scan_repository(tmp_path)
    matched = {finding.matched_text for finding in findings}

    assert "https://github.com/OWNER/REPO/blob/HEAD/CONTRIBUTING.md" in matched
    assert "https://github.com/OWNER/REPO/issues" in matched
    assert "https://github.com/OWNER/REPO/security/advisories/new" in matched
    assert "https://github.com/OWNER/REPO/security" in matched


def test_scan_ignores_didactic_owner_repo_text_outside_allowlisted_files(
    tmp_path: Path,
) -> None:
    """Didactic OWNER/REPO prose outside replacement targets is not a failure."""
    write_file(tmp_path / "GETTING_STARTED_NEW_REPO.md", "Replace OWNER/REPO during setup.\n")

    findings = placeholder_helper.scan_repository(tmp_path)

    assert findings == ()


def test_scan_reports_common_corruption_patterns(tmp_path: Path) -> None:
    """The audit catches common REPORT/REPOSITORY/REPOSITORIES corruption."""
    write_file(
        tmp_path / "README.md",
        "\n".join(
            [
                "This octo/widgetRT should have been REPORT.",
                "This widgetSITORY should have been REPOSITORY.",
                "This widgetSITORIES should have been REPOSITORIES.",
            ]
        )
        + "\n",
    )

    findings = placeholder_helper.scan_repository(tmp_path, repository="octo/widget")

    assert {finding.matched_text for finding in findings} == {
        "octo/widgetRT",
        "widgetSITORY",
        "widgetSITORIES",
    }


def test_helper_defines_expected_allowlist_without_standalone_repo_token() -> None:
    """The concrete allowlist covers approved URL shapes and omits broad REPO replacement."""
    assert ".git" in placeholder_helper.APPROVED_GITHUB_URL_SUFFIXES
    assert "/blob/HEAD/CONTRIBUTING.md" in placeholder_helper.APPROVED_GITHUB_URL_SUFFIXES
    assert "/blob/HEAD/SECURITY.md" in placeholder_helper.APPROVED_GITHUB_URL_SUFFIXES
    assert "/security/advisories/new" in placeholder_helper.APPROVED_GITHUB_URL_SUFFIXES
    assert "#support" in placeholder_helper.APPROVED_GITHUB_URL_SUFFIXES
    token_placeholders = {
        placeholder
        for _name, placeholder, _paths, _attribute in placeholder_helper.TOKEN_REPLACEMENT_SPECS
    }
    assert "OWNER/REPO" in token_placeholders
    assert "REPO" not in token_placeholders


def test_replace_help_documents_security_reporting_modes(
    capsys: Any,
) -> None:
    """The replace help output documents every supported reporting mode."""
    with pytest.raises(SystemExit) as error:
        placeholder_helper.main(["replace", "--help"])

    captured = capsys.readouterr()
    assert error.value.code == 0
    assert "github-private-only" in captured.out
    assert "contact-only" in captured.out
    assert "both" in captured.out


def test_cli_rejects_missing_security_mode_and_contact(
    tmp_path: Path,
    capsys: Any,
) -> None:
    """The helper rejects ambiguous reporting configuration."""
    result = placeholder_helper.main(
        ["replace", "--repository", "octo/widget", "--repo-root", str(tmp_path)]
    )

    captured = capsys.readouterr()
    assert result == 1
    assert "Either --security-reporting-mode or --security-contact is required" in captured.err


def test_repository_less_security_overrides_without_mode_fail_fast(
    tmp_path: Path,
    capsys: Any,
) -> None:
    """Security overrides that cannot render fail fast instead of being silently ignored."""
    # A repository-less section override with no explicit reporting mode is rejected
    # rather than silently dropped (the security reporting section is not rendered).
    with pytest.raises(placeholder_helper.PlaceholderError, match="security-reporting-mode"):
        placeholder_helper.build_replacement_context(
            security_contact_section="### Security Intake\n\nReach us.\n",
        )
    with pytest.raises(placeholder_helper.PlaceholderError):
        placeholder_helper.build_replacement_context(security_contact="security@example.com")

    # The CLI surfaces the actionable error.
    result = placeholder_helper.main(
        [
            "replace",
            "--repo-root",
            str(tmp_path),
            "--security-contact-section",
            "### Security Intake\n\nReach us.\n",
        ]
    )
    captured = capsys.readouterr()
    assert result == 1
    assert "--security-reporting-mode" in captured.err

    # An explicit contact-only mode makes a repository-less override valid, and
    # Code-of-Conduct-only inputs remain valid repository-less (not a security override).
    context = placeholder_helper.build_replacement_context(
        security_contact_section="### Security Intake\n\nReach us.\n",
        security_reporting_mode="contact-only",
    )
    assert context.security_reporting_mode == "contact-only"
    assert (
        placeholder_helper.build_replacement_context(
            conduct_contact="conduct@example.com",
        ).security_reporting_mode
        is None
    )


def test_json_args_file_supplies_shell_sensitive_identity_and_package_metadata(
    tmp_path: Path,
) -> None:
    """JSON args files carry shell-sensitive identity values and package metadata."""
    write_file(tmp_path / ".github" / "CODEOWNERS", "* @OWNER\n")
    write_file(tmp_path / "CODE_OF_CONDUCT.md", "Contact: [INSERT CONTACT METHOD]\n")
    write_file(
        tmp_path / "SECURITY.md",
        "\n".join(
            [
                "## Reporting a Vulnerability",
                "",
                "**Please do NOT report security vulnerabilities through public GitHub issues.**",
                "",
                (
                    "If you discover a security vulnerability in this project, report it privately "
                    "using the contact method below."
                ),
                "",
                "### Security Contact",
                "",
                "Contact the maintainers directly at:",
                "",
                "<!-- TODO: Replace with your security contact email -->",
                (
                    "<!-- Do not use a users.noreply.github.com address as a security "
                    "intake channel. -->"
                ),
                "- Contact: [security contact email]",
                "",
                "### What to Include",
            ]
        )
        + "\n",
    )
    write_json(
        tmp_path / "package.json",
        {
            "name": "copilot-repo-template",
            "version": "1.0.0",
            "description": "Template repository with Copilot instructions",
            "private": True,
            "keywords": ["template"],
            "author": "Frank Lesniak",
        },
    )
    write_json(
        tmp_path / "package-lock.json",
        {
            "name": "copilot-repo-template",
            "version": "1.0.0",
            "lockfileVersion": 3,
            "packages": {
                "": {
                    "name": "copilot-repo-template",
                    "version": "1.0.0",
                    "dependencies": {"left-pad": "1.3.0"},
                },
                "node_modules/left-pad": {
                    "version": "1.3.0",
                    "resolved": "https://registry.npmjs.org/left-pad/-/left-pad-1.3.0.tgz",
                },
            },
        },
    )
    args_file = write_json(
        tmp_path / "identity.args.json",
        {
            "repository": "octo/widget",
            "security_reporting_mode": "contact-only",
            "security_contact": "sec$ops, hotline@example.com",
            "conduct_contact": "conduct team, $literal inbox",
            "codeowners_owner": "@octo/platform-team",
            "package_name": "widget-docs",
            "package_description": "Docs, tools, and $literal examples",
            "package_author": "Example Org",
            "package_keywords": ["docs", "ops team"],
        },
    )

    result = placeholder_helper.main(
        ["replace", "--repo-root", str(tmp_path), "--args-file", str(args_file)]
    )

    assert result == 0
    assert "* @octo/platform-team" in read_file(tmp_path / ".github" / "CODEOWNERS")
    assert "conduct team, $literal inbox" in read_file(tmp_path / "CODE_OF_CONDUCT.md")
    assert "sec$ops, hotline@example.com" in read_file(tmp_path / "SECURITY.md")

    package_json = json.loads(read_file(tmp_path / "package.json"))
    assert package_json["name"] == "widget-docs"
    assert package_json["version"] == "1.0.0"
    assert package_json["description"] == "Docs, tools, and $literal examples"
    assert package_json["author"] == "Example Org"
    assert package_json["keywords"] == ["docs", "ops team"]

    package_lock = json.loads(read_file(tmp_path / "package-lock.json"))
    assert package_lock["name"] == "widget-docs"
    assert package_lock["version"] == "1.0.0"
    assert package_lock["packages"][""]["name"] == "widget-docs"
    assert package_lock["packages"][""]["version"] == "1.0.0"
    assert package_lock["packages"]["node_modules/left-pad"]["version"] == "1.3.0"


def test_cli_values_take_precedence_over_args_file_values(tmp_path: Path) -> None:
    """Direct CLI flags override lower-priority args-file values."""
    write_file(tmp_path / ".github" / "CODEOWNERS", "* @OWNER\n")
    args_file = write_json(
        tmp_path / "identity.json",
        {
            "repository": "octo/widget",
            "security_contact": "security@example.com",
            "codeowners_owner": "@octo/from-file",
        },
    )

    result = placeholder_helper.main(
        [
            "replace",
            "--repo-root",
            str(tmp_path),
            "--args-file",
            str(args_file),
            "--codeowners-owner",
            "@octo/from-cli",
        ]
    )

    assert result == 0
    assert read_file(tmp_path / ".github" / "CODEOWNERS") == "* @octo/from-cli\n"


def test_values_beginning_with_at_work_without_args_file_magic(tmp_path: Path) -> None:
    """A CODEOWNERS owner beginning with @ is a normal value, not an args-file marker."""
    write_file(tmp_path / ".github" / "CODEOWNERS", "* @OWNER\n")

    result = placeholder_helper.main(
        [
            "replace",
            "--repo-root",
            str(tmp_path),
            "--repository",
            "octo/widget",
            "--security-contact",
            "security@example.com",
            "--codeowners-owner",
            "@octo/platform-team",
        ]
    )

    assert result == 0
    assert read_file(tmp_path / ".github" / "CODEOWNERS") == "* @octo/platform-team\n"


def test_yaml_args_file_is_supported_when_yaml_parser_is_available(tmp_path: Path) -> None:
    """YAML args files parse through the retained YAML parser path."""
    write_file(tmp_path / ".github" / "CODEOWNERS", "* @OWNER\n")
    args_file = tmp_path / "identity.yml"
    write_file(
        args_file,
        yaml.safe_dump(
            {
                "repository": "octo/widget",
                "security_contact": "security@example.com",
                "codeowners_owner": "@octo/yaml-team",
            },
            sort_keys=False,
        ),
    )

    result = placeholder_helper.main(
        ["replace", "--repo-root", str(tmp_path), "--args-file", str(args_file)]
    )

    assert result == 0
    assert read_file(tmp_path / ".github" / "CODEOWNERS") == "* @octo/yaml-team\n"


@pytest.mark.upstream_template_only
def test_placeholder_args_file_reader_uses_basename_rules(tmp_path: Path) -> None:
    """The standalone reader selects supported formats by basename."""
    write_file(tmp_path / "..json", '{"package_name": "test"}')
    for name in ("ARGS.YML", "a.yaml", "args.unknown"):
        write_file(tmp_path / name, "package_name: test\n")
    write_file(tmp_path / ".json", '{"package_name": "test"}')

    for name in ("..json", "ARGS.YML", "a.yaml"):
        assert placeholder_helper.load_args_file_mapping(str(tmp_path / name), None) == {
            "package_name": "test"
        }
    with pytest.raises(
        placeholder_helper.PlaceholderError, match="Unable to determine --args-file format"
    ):
        placeholder_helper.load_args_file_mapping(str(tmp_path / ".json"), None)
    assert placeholder_helper.load_args_file_mapping(str(tmp_path / "args.unknown"), "yaml") == {
        "package_name": "test"
    }


def test_yaml_args_file_unavailable_message_is_actionable(tmp_path: Path) -> None:
    """Unavailable YAML support tells operators to use JSON or enable YAML support."""
    args_file = write_file(tmp_path / "identity.yml", "repository: octo/widget\n")

    def missing_yaml(_module_name: str) -> object:
        raise ImportError("yaml unavailable")

    with pytest.raises(placeholder_helper.PlaceholderError) as excinfo:
        placeholder_helper.load_args_file_mapping(
            str(args_file),
            "yaml",
            yaml_module_loader=missing_yaml,
        )

    message = str(excinfo.value)
    assert "Convert the args file to JSON" in message
    assert "enable the repository's retained YAML support" in message


def test_args_format_override_and_unknown_extension_diagnostics(
    tmp_path: Path,
    capsys: Any,
) -> None:
    """Unknown extensions require --args-format, and explicit format wins."""
    write_file(tmp_path / ".github" / "CODEOWNERS", "* @OWNER\n")
    args_file = write_json(
        tmp_path / "identity.arguments",
        {
            "repository": "octo/widget",
            "security_contact": "security@example.com",
            "codeowners_owner": "@octo/format-team",
        },
    )

    missing_format = placeholder_helper.main(
        ["replace", "--repo-root", str(tmp_path), "--args-file", str(args_file)]
    )
    missing_format_output = capsys.readouterr()
    assert missing_format == 1
    assert "Unable to determine --args-file format" in missing_format_output.err

    explicit_format = placeholder_helper.main(
        [
            "replace",
            "--repo-root",
            str(tmp_path),
            "--args-file",
            str(args_file),
            "--args-format",
            "json",
        ]
    )

    assert explicit_format == 0
    assert read_file(tmp_path / ".github" / "CODEOWNERS") == "* @octo/format-team\n"

    write_file(tmp_path / ".github" / "CODEOWNERS", "* @OWNER\n")
    json_named_yaml = write_json(
        tmp_path / "identity.yaml",
        {
            "repository": "octo/widget",
            "security_contact": "security@example.com",
            "codeowners_owner": "@octo/json-override-team",
        },
    )
    override_recognized_extension = placeholder_helper.main(
        [
            "replace",
            "--repo-root",
            str(tmp_path),
            "--args-file",
            str(json_named_yaml),
            "--args-format",
            "json",
        ]
    )

    assert override_recognized_extension == 0
    assert read_file(tmp_path / ".github" / "CODEOWNERS") == "* @octo/json-override-team\n"


@pytest.mark.parametrize(
    ("args_data", "expected"),
    [
        pytest.param({"unknown": "value"}, "Unknown --args-file field", id="unknown-field"),
        pytest.param({"repository": ["octo/widget"]}, "must be a string", id="invalid-type"),
    ],
)
def test_args_file_schema_errors_are_actionable(
    tmp_path: Path,
    capsys: Any,
    args_data: dict[str, object],
    expected: str,
) -> None:
    """Unknown fields and type errors name the args-file problem."""
    args_file = write_json(tmp_path / "identity.json", args_data)

    result = placeholder_helper.main(["replace", "--args-file", str(args_file)])

    captured = capsys.readouterr()
    assert result == 1
    assert expected in captured.err


def test_missing_args_file_is_actionable(
    tmp_path: Path,
    capsys: Any,
) -> None:
    """Missing args files report an actionable read failure."""
    result = placeholder_helper.main(["replace", "--args-file", str(tmp_path / "missing.json")])

    captured = capsys.readouterr()
    assert result == 1
    assert "--args-file: unable to read file" in captured.err


def test_args_file_with_utf8_bom_is_parsed(tmp_path: Path) -> None:
    """A UTF-8 BOM (e.g. PowerShell Set-Content -Encoding UTF8) in an args file is tolerated."""
    args_file = tmp_path / "adoption-identity.json"
    args_file.write_bytes(
        b"\xef\xbb\xbf" + json.dumps({"repository": "octo/widget"}).encode("utf-8")
    )

    mapping = placeholder_helper.load_args_file_mapping(str(args_file), None)

    assert mapping == {"repository": "octo/widget"}


@pytest.mark.upstream_template_only
def test_contact_sentence_and_security_section_overrides(tmp_path: Path) -> None:
    """Whole-sentence and whole-section contact overrides avoid awkward token grammar."""
    copy_security_reporting_fixture(tmp_path)
    conduct_sentence = (
        "Report possible Code of Conduct violations using the private conduct form "
        "at https://example.com/conduct."
    )
    security_section = (
        "### Security Intake\n\n"
        "Use the monitored security desk at security@example.com; include impact details.\n"
    )

    result = placeholder_helper.main(
        [
            "replace",
            "--repo-root",
            str(tmp_path),
            "--repository",
            "octo/widget",
            "--security-reporting-mode",
            "contact-only",
            "--conduct-contact-sentence",
            conduct_sentence,
            "--security-contact-section",
            security_section,
        ]
    )

    assert result == 0
    code_of_conduct = read_file(tmp_path / "CODE_OF_CONDUCT.md")
    security_text = read_file(tmp_path / "SECURITY.md")
    assert conduct_sentence in code_of_conduct
    assert "[INSERT CONTACT METHOD]" not in code_of_conduct
    assert "### Security Intake" in security_text
    assert "[security contact email]" not in security_text
    assert "TODO: Replace" not in security_text


def test_package_lock_version_changes_only_when_package_version_is_explicit(
    tmp_path: Path,
) -> None:
    """Lockfile root versions stay fixed unless --package-version is supplied."""
    package_json = {
        "name": "copilot-repo-template",
        "version": "1.0.0",
        "description": "Template repository",
        "author": "Frank Lesniak",
    }
    package_lock = {
        "name": "copilot-repo-template",
        "version": "1.0.0",
        "lockfileVersion": 3,
        "packages": {
            "": {
                "name": "copilot-repo-template",
                "version": "1.0.0",
            },
            "node_modules/example": {"version": "9.9.9"},
        },
    }
    write_json(tmp_path / "package.json", package_json)
    write_json(tmp_path / "package-lock.json", package_lock)

    name_only_context = placeholder_helper.build_replacement_context(
        package_name="downstream-package"
    )
    placeholder_helper.replace_placeholders(tmp_path, name_only_context)
    name_only_lock = json.loads(read_file(tmp_path / "package-lock.json"))
    assert name_only_lock["name"] == "downstream-package"
    assert name_only_lock["version"] == "1.0.0"
    assert name_only_lock["packages"][""]["name"] == "downstream-package"
    assert name_only_lock["packages"][""]["version"] == "1.0.0"

    version_context = placeholder_helper.build_replacement_context(package_version="2.0.0")
    placeholder_helper.replace_placeholders(tmp_path, version_context)
    versioned_package = json.loads(read_file(tmp_path / "package.json"))
    versioned_lock = json.loads(read_file(tmp_path / "package-lock.json"))
    assert versioned_package["version"] == "2.0.0"
    assert versioned_lock["version"] == "2.0.0"
    assert versioned_lock["packages"][""]["version"] == "2.0.0"
    assert versioned_lock["packages"]["node_modules/example"]["version"] == "9.9.9"


def test_package_lock_without_packages_object_yields_actionable_error() -> None:
    """A lockfileVersion 1 package-lock.json gives an actionable error for identity updates."""
    file_texts = {
        "package-lock.json": json.dumps(
            {"name": "x", "version": "1.0.0", "lockfileVersion": 1, "dependencies": {}}
        )
        + "\n"
    }
    context = placeholder_helper.build_replacement_context(package_name="downstream-tools")

    with pytest.raises(placeholder_helper.PlaceholderError) as excinfo:
        placeholder_helper.update_package_lock_identity(file_texts, context)

    message = str(excinfo.value)
    assert "lockfileVersion" in message
    assert "npm install --package-lock-only" in message


def test_check_placeholders_workflow_delegates_hard_fail_allowlist_to_helper() -> None:
    """The workflow hard-fail path uses the helper's allowlist-backed scan."""
    workflow = read_file(REPO_ROOT / ".github" / "workflows" / "check-placeholders.yml")

    assert "replace-template-placeholders.py scan" in workflow
    assert "hard-fail allowlist lives" in workflow


def test_placeholder_manifest_paths_resolve_through_template_manifest() -> None:
    """Placeholder manifest path scopes are classified by the template manifest."""
    _modules, mappings = placeholder_helper.load_template_sync_manifest_context(
        REPO_ROOT,
        ".template-sync/manifest.yml",
    )

    placeholder_helper.validate_placeholder_manifest_path_scopes(
        placeholder_helper.PLACEHOLDER_MANIFEST,
        mappings,
    )
    schema_relation = placeholder_helper.selected_relation_for_path(
        "schemas/template-placeholders.schema.json",
        mappings,
    )
    assert schema_relation is not None
    assert schema_relation.requires_all == frozenset()
    assert schema_relation.requires_any == frozenset({"baseline", "template-sync-support"})

    data_ci_relation = placeholder_helper.selected_relation_for_path(
        ".github/workflows/data-ci.yml",
        mappings,
    )
    assert data_ci_relation is not None
    assert data_ci_relation.requires_all == frozenset({"baseline", "github-actions"})
    assert data_ci_relation.requires_any == frozenset()


def test_classified_scan_preserves_all_contexts(tmp_path: Path) -> None:
    """Classified scans expose retained, pruned, local, delete, and unknown contexts."""
    write_file(tmp_path / "CONTRIBUTING.md", "See OWNER/REPO.\n")
    write_file(tmp_path / ".github" / "pull_request_template.md", "See OWNER/REPO.\n")
    write_file(tmp_path / "SECURITY.md", "See OWNER/REPO.\n")
    write_file(
        tmp_path / ".vscode" / "settings.json",
        '{"window.title": "Go to .vscode/settings.json and make this the name of the repo"}\n',
    )
    write_file(tmp_path / "UNKNOWN.md", "A broad replacement made widgetRT.\n")
    _modules, mappings = placeholder_helper.load_template_sync_manifest_context(
        REPO_ROOT,
        ".template-sync/manifest.yml",
    )
    classification_context = placeholder_helper.ScanClassificationContext(
        mappings=mappings,
        included_modules=frozenset({"baseline"}),
        local_overrides=(placeholder_helper.LocalOverride(path="SECURITY.md", is_directory=False),),
        template_only_delete_paths=frozenset({".vscode/settings.json"}),
    )

    findings = placeholder_helper.scan_repository(
        tmp_path,
        repository="octo/widget",
        classification_context=classification_context,
    )

    contexts_by_path = {finding.path: finding.context for finding in findings}
    assert contexts_by_path["CONTRIBUTING.md"] == "retained-path"
    assert contexts_by_path[".github/pull_request_template.md"] == "excluded-module-path"
    assert contexts_by_path["SECURITY.md"] == "local-override"
    assert contexts_by_path[".vscode/settings.json"] == "template-only-delete"
    assert contexts_by_path["UNKNOWN.md"] == "unknown-path"
    dispositions_by_path = {finding.path: finding.failure_disposition for finding in findings}
    assert dispositions_by_path["CONTRIBUTING.md"] == "retained-hard-failure"
    assert dispositions_by_path[".github/pull_request_template.md"] == "pruned-informational"
    assert dispositions_by_path["SECURITY.md"] == "retained-hard-failure"
    assert dispositions_by_path[".vscode/settings.json"] == "pruned-informational"
    assert dispositions_by_path["UNKNOWN.md"] == "unknown-owner-review"
    assert placeholder_helper.scan_has_failures(findings, "report") is False
    assert placeholder_helper.scan_has_failures(findings, "retained-hard") is True


def test_placeholder_waiver_matching_is_narrow(tmp_path: Path) -> None:
    """A structured waiver suppresses only the matching token/path finding."""
    write_file(tmp_path / "CONTRIBUTING.md", "See OWNER/REPO.\n")
    write_file(tmp_path / "SECURITY.md", "See OWNER/REPO.\n")
    _modules, mappings = placeholder_helper.load_template_sync_manifest_context(
        REPO_ROOT,
        ".template-sync/manifest.yml",
    )
    classification_context = placeholder_helper.ScanClassificationContext(
        mappings=mappings,
        included_modules=frozenset({"baseline"}),
        waivers=(
            placeholder_helper.PlaceholderWaiver(
                path_pattern="CONTRIBUTING.md",
                token_or_kind="owner-repo token",
                reason="Reviewed placeholder is temporary.",
                authorization_basis="Owner approved the temporary waiver.",
                reviewed_scope="CONTRIBUTING.md only.",
            ),
        ),
    )

    findings = placeholder_helper.scan_repository(
        tmp_path,
        classification_context=classification_context,
    )

    findings_by_path = {finding.path: finding for finding in findings}
    assert findings_by_path["CONTRIBUTING.md"].failure_disposition == "waived-informational"
    assert findings_by_path["CONTRIBUTING.md"].waiver_state == "applied"
    assert findings_by_path["SECURITY.md"].failure_disposition == "retained-hard-failure"
    assert placeholder_helper.scan_has_failures(findings, "retained-hard") is True


@pytest.mark.parametrize(
    ("mode_args", "expected_mode"),
    [
        pytest.param(
            ["--security-contact", "security@example.com"],
            "both",
            id="omitted-mode-backward-compatible-both",
        ),
        pytest.param(
            [
                "--security-reporting-mode",
                "both",
                "--security-contact",
                "security@example.com",
            ],
            "both",
            id="explicit-both",
        ),
        pytest.param(
            [
                "--security-reporting-mode",
                "contact-only",
                "--security-contact",
                "security@example.com",
            ],
            "contact-only",
            id="contact-only",
        ),
        pytest.param(
            ["--security-reporting-mode", "github-private-only"],
            "github-private-only",
            id="github-private-only",
        ),
    ],
)
@pytest.mark.upstream_template_only
def test_security_reporting_modes_render_consistent_surfaces(
    tmp_path: Path,
    mode_args: list[str],
    expected_mode: str,
) -> None:
    """Security reporting modes render SECURITY.md and issue templates consistently."""
    copy_security_reporting_fixture(tmp_path)

    result = placeholder_helper.main(
        [
            "replace",
            "--repo-root",
            str(tmp_path),
            "--repository",
            "octo/widget",
            "--conduct-contact",
            "conduct@example.com",
            *mode_args,
        ]
    )

    assert result == 0
    assert placeholder_helper.scan_repository(tmp_path, repository="octo/widget") == ()
    assert "[INSERT CONTACT METHOD]" not in read_file(tmp_path / "CODE_OF_CONDUCT.md")
    assert "conduct@example.com" in read_file(tmp_path / "CODE_OF_CONDUCT.md")

    config = load_yaml(tmp_path / ".github" / "ISSUE_TEMPLATE" / "config.yml")
    contact_link = security_contact_link(config)
    assert set(contact_link) == {"name", "url", "about"}
    assert_issue_form_shape(load_yaml(tmp_path / ".github" / "ISSUE_TEMPLATE" / "bug_report.yml"))

    security_text = read_file(tmp_path / "SECURITY.md")
    config_text = read_file(tmp_path / ".github" / "ISSUE_TEMPLATE" / "config.yml")
    bug_text = read_file(tmp_path / ".github" / "ISSUE_TEMPLATE" / "bug_report.yml")
    combined_security_surfaces = "\n".join((security_text, config_text, bug_text))

    assert "[security contact email]" not in security_text
    assert "TODO: Replace" not in security_text

    # Regression: the rendered reporting section must keep a blank line before the
    # following heading so downstream markdownlint (MD022/MD032) does not fail.
    assert "\n\n### What to Include" in security_text

    if expected_mode == "contact-only":
        assert "security@example.com" in security_text
        assert contact_link["url"] == "https://github.com/octo/widget/blob/HEAD/SECURITY.md"
        assert "/security/advisories/new" not in combined_security_surfaces
        assert "GitHub Security Advisories" not in combined_security_surfaces
        assert "private vulnerability reporting" not in combined_security_surfaces
        assert "private reporting form" not in combined_security_surfaces
    elif expected_mode == "github-private-only":
        assert "security@example.com" not in security_text
        assert "Security Contact" not in security_text
        assert "Contact:" not in security_text
        # The issue chooser link always points at SECURITY.md (always reachable),
        # even though SECURITY.md itself renders the advisory form for this mode.
        assert contact_link["url"] == "https://github.com/octo/widget/blob/HEAD/SECURITY.md"
        assert "GitHub Security Advisories" in security_text
        assert "private vulnerability reporting" in combined_security_surfaces
    else:
        assert "security@example.com" in security_text
        assert contact_link["url"] == "https://github.com/octo/widget/blob/HEAD/SECURITY.md"
        assert "GitHub Security Advisories" in security_text
        assert "private vulnerability reporting" in combined_security_surfaces


CHOOSER_SECURITY_HEADING = (
    "  # =============================================================================\n"
    "  # SECURITY LINK CONFIGURATION\n"
    "  # =============================================================================\n"
    "  # CUSTOMIZE: Replace `OWNER/REPO` with your org/repo name.\n"
    "  # GHES users must also replace github.com with their GHES host.\n"
)


def old_chooser_security_entry(repo_url: str, mode: str) -> str:
    """Reproduce either managed chooser block emitted before all modes used SECURITY.md."""
    if mode == "contact-only":
        return (
            CHOOSER_SECURITY_HEADING
            + "  # Security reports are handled through SECURITY.md in this mode.\n"
            "  # Keep this link pointed at the policy file unless you intentionally\n"
            "  # replace it with a validated external contact URL.\n"
            "  - name: Security Vulnerabilities\n"
            f"    url: {repo_url}/blob/HEAD/SECURITY.md\n"
            "    about: Report security issues using the private contact instructions in "
            "SECURITY.md. Do not open a public issue.\n"
        )
    return (
        CHOOSER_SECURITY_HEADING
        + "  # Private vulnerability reporting must be enabled in GitHub settings\n"
        "  # before this direct advisory-reporting URL can receive reports.\n"
        "  - name: Security Vulnerabilities\n"
        f"    url: {repo_url}/security/advisories/new\n"
        "    about: Report security issues privately. Maintainers must enable private "
        "vulnerability reporting before relying on this link.\n"
    )


def test_selected_chooser_security_reports_missing_managed_entry(
    tmp_path: Path, caplog: Any
) -> None:
    """A selected security policy reports an unowned chooser without editing it."""
    local = "blank_issues_enabled: false\n"
    path = write_file(tmp_path / ".github/ISSUE_TEMPLATE/config.yml", local)
    original = path.read_bytes()

    assert not placeholder_helper.replace_placeholders(
        tmp_path, build_context(security_reporting_mode="contact-only")
    )
    assert path.read_bytes() == original
    assert "config.yml" in caplog.text and "managed security link" in caplog.text


@pytest.mark.parametrize(
    "format_url", ["{url}", "'{url}'", "{url} # local note", "|-\n      {url}"]
)
@pytest.mark.parametrize("with_owned_link", [False, True])
def test_selected_chooser_security_refuses_partly_owned_direct_link(
    tmp_path: Path, format_url: str, with_owned_link: bool
) -> None:
    """A customized historical direct link cannot silently satisfy contact-only mode."""
    legacy = old_chooser_security_entry("https://github.com/octo/widget", "both")
    url = "https://github.com/octo/widget/security/advisories/new"
    offset = legacy.index("    url:")
    source = "contact_links:\n"
    if with_owned_link:
        source += old_chooser_security_entry("https://github.com/OWNER/REPO", "contact-only")
    source += legacy[:offset] + "    about: Our local guidance.\n"
    source += "    url: " + format_url.format(url=url) + "\n"
    path = write_file(tmp_path / ".github/ISSUE_TEMPLATE/config.yml", source)
    original = path.read_bytes()

    with pytest.raises(
        placeholder_helper.PlaceholderError, match=r"config\.yml:.*customized.*security link"
    ):
        placeholder_helper.replace_placeholders(
            tmp_path, build_context(security_reporting_mode="contact-only")
        )
    assert path.read_bytes() == original


@pytest.mark.parametrize("current_shape", ["block", "inline", "alias", "merge"])
def test_selected_chooser_security_refuses_migration_with_managed_current_link(
    tmp_path: Path, current_shape: str
) -> None:
    """Migrating a legacy entry must not introduce a duplicate live security link."""
    legacy = old_chooser_security_entry("https://github.com/OWNER/REPO", "both")
    fields = (
        "{name: Security Vulnerabilities, "
        "url: 'https://github.com/octo/widget/blob/HEAD/SECURITY.md', about: Local guidance.}"
    )
    sources = {
        "block": "contact_links:\n" + placeholder_helper.CONFIG_SECURITY_CURRENT,
        "inline": f"contact_links:\n  - {fields}",
        "alias": f"local: &current {fields}\ncontact_links:\n  - *current",
        "merge": f"local: &current {fields}\ncontact_links:\n  - <<: *current",
    }
    source = sources[current_shape] + "\n\n" + legacy
    path = write_file(tmp_path / ".github/ISSUE_TEMPLATE/config.yml", source)
    original = path.read_bytes()

    detail = "YAML merge" if current_shape == "merge" else "multiple managed security links"
    with pytest.raises(placeholder_helper.PlaceholderError, match=rf"config\.yml:.*{detail}"):
        placeholder_helper.replace_placeholders(
            tmp_path, build_context(security_reporting_mode="contact-only")
        )
    assert path.read_bytes() == original


@pytest.mark.parametrize(
    ("previous_mode", "old_repository", "eol", "next_heading"),
    [
        pytest.param(
            "both",
            "https://github.com/OWNER/REPO",
            "\n",
            "  # DISCUSSIONS LINK (OPTIONAL)\n",
            id="shipped-advisory-link",
        ),
        pytest.param(
            "contact-only",
            "https://git.example.invalid/team/tool",
            "\r\n",
            "",
            id="configured-contact-link-without-discussions",
        ),
    ],
)
def test_selected_chooser_security_migrates_only_managed_entry(
    tmp_path: Path, previous_mode: str, old_repository: str, eol: str, next_heading: str
) -> None:
    """Real legacy blocks migrate without owning other fields or list entries."""
    relative = ".github/ISSUE_TEMPLATE/config.yml"
    prefix = "# Stay in place.\nblank_issues_enabled: false\ncontact_links:\n"
    tail = (
        "    local_details:\n"
        "      checked:\n"
        "        severity: optional\n"
        "\n"
        "  # Add this local link to keep the old chooser useful.\n"
        "  - name: Team handbook\n"
        "    url: https://example.invalid/handbook\n"
        "    about: Use the adopter handbook.\n"
        "\n" + next_heading + "# Separate top-level setting follows.\n"
        "local_message: Keep this too.\n"
    )
    legacy = old_chooser_security_entry(old_repository, previous_mode)
    if "OWNER/REPO" not in old_repository:
        legacy = legacy.replace("OWNER/REPO", "team/tool")
    original = (prefix + legacy + tail).replace("\n", eol)
    config = tmp_path / relative
    config.parent.mkdir(parents=True)
    config.write_bytes(original.encode())
    context = build_context(
        repository="team/tool",
        github_host="git.example.invalid",
        security_reporting_mode="contact-only",
    )

    proposed = placeholder_helper.replace_placeholders(tmp_path, context, dry_run=True)
    assert proposed
    assert config.read_bytes() == original.encode()
    placeholder_helper.replace_placeholders(tmp_path, context)

    first = config.read_bytes()
    assert first.startswith(prefix.replace("\n", eol).encode())
    assert first.endswith(tail.replace("\n", eol).encode())
    if eol == "\r\n":
        assert b"\n" not in first.replace(b"\r\n", b"")
    chooser = as_mapping(load_yaml(config), "chooser must stay a YAML mapping")
    security = security_contact_link(chooser)
    assert security["url"] == "https://git.example.invalid/team/tool/blob/HEAD/SECURITY.md"
    assert security["about"] == (
        "Report security issues privately using the instructions in SECURITY.md. "
        "Do not open a public issue."
    )
    assert security["local_details"] == {"checked": {"severity": "optional"}}
    assert chooser["local_message"] == "Keep this too."
    assert not placeholder_helper.replace_placeholders(tmp_path, context)
    assert config.read_bytes() == first


@pytest.mark.upstream_template_only
@pytest.mark.parametrize("selection", ["security", "discussions", "implicit-security"])
def test_selected_chooser_preserves_local_placeholder_literals(
    tmp_path: Path, selection: str
) -> None:
    """Selected rewrites expand managed links and preserve token-bearing local YAML."""
    relative = ".github/ISSUE_TEMPLATE/config.yml"
    source = read_file(REPO_ROOT / relative)
    banner = "# IMPORTANT: contact_links URLs MUST be absolute URLs"
    local_banner = "# This local note keeps the literal OWNER/REPO.\n" * 16
    assert source.count(banner) == 1
    source = source.replace(banner, local_banner + banner)
    security_about = (
        "    about: Report security issues privately using the instructions in SECURITY.md. "
        "Do not open a public issue.\n"
    )
    nested = "    local_details:\n      keep_literal: OWNER/REPO\n"
    assert source.count(security_about) == 1
    source = source.replace(security_about, security_about + nested)
    local = (
        "\n  # Keep OWNER/REPO in the adopter's examples.\n"
        "  - name: Team handbook\n"
        "    url: https://example.invalid/OWNER/REPO\n"
        "    about: The literal is OWNER/REPO.\n"
        "local_reference: OWNER/REPO\n"
        "local_example: |\n"
        "  - name: Security Vulnerabilities\n"
        "    url: https://github.com/OWNER/REPO/blob/HEAD/SECURITY.md\n"
    )
    config = tmp_path / relative
    config.parent.mkdir(parents=True)
    original = (source + local).replace("\n", "\r\n").encode()
    config.write_bytes(original)
    selected: dict[str, str] = {}
    if selection == "security":
        selected["security_reporting_mode"] = "contact-only"
    elif selection == "discussions":
        selected["discussions_policy"] = "enabled"
    context = build_context(repository="octo/widget", **selected)

    assert placeholder_helper.replace_placeholders(tmp_path, context, dry_run=True)
    assert config.read_bytes() == original
    assert placeholder_helper.replace_placeholders(tmp_path, context)
    first = config.read_bytes()
    assert first.endswith(local.replace("\n", "\r\n").encode())
    assert nested.replace("\n", "\r\n").encode() in first
    assert local_banner.replace("\n", "\r\n").encode() in first
    assert b"# You MUST replace octo/widget with your actual org/repo" in first
    parsed = as_mapping(load_yaml(config), "chooser must stay a YAML mapping")
    assert (
        security_contact_link(parsed)["url"]
        == "https://github.com/octo/widget/blob/HEAD/SECURITY.md"
    )
    assert b"https://github.com/octo/widget/blob/HEAD/CONTRIBUTING.md" in first
    if selection == "discussions":
        assert contact_link_by_name(parsed, "Questions & Discussions")["url"] == (
            "https://github.com/octo/widget/discussions"
        )
    else:
        assert b"#   url: https://github.com/octo/widget/discussions" in first
    assert not placeholder_helper.replace_placeholders(tmp_path, context)
    assert config.read_bytes() == first


@pytest.mark.parametrize(
    "local",
    [
        pytest.param(
            "  - name: Security Vulnerabilities\n"
            "    url: https://github.com/OWNER/REPO/blob/HEAD/SECURITY.md\n"
            "    about: This local example explains how to configure a different project.\n"
            "    local_details: {keep: OWNER/REPO}\n",
            id="customized-lookalike",
        ),
        pytest.param(
            "  - name: Security Vulnerabilities\n"
            "    about: A local block scalar at the end of the file.\n"
            "    url: |\n"
            "      https://example.invalid/OWNER/REPO\n",
            id="block-scalar-at-eof",
        ),
    ],
)
def test_selected_chooser_scopes_complete_template_entries(tmp_path: Path, local: str) -> None:
    """A complete stock entry can be updated without claiming local lookalikes."""
    stock = (
        "contact_links:\n"
        "  - name: 📝 Contributing Guide\n"
        "    url: https://github.com/OWNER/REPO/blob/HEAD/CONTRIBUTING.md\n"
        "    about: Read the contributing guide before opening an issue\n"
    )
    target = write_file(tmp_path / ".github/ISSUE_TEMPLATE/config.yml", stock + local)
    context = build_context(security_reporting_mode="contact-only")
    assert placeholder_helper.replace_placeholders(tmp_path, context)
    assert read_file(target) == stock.replace("OWNER/REPO", "octo/widget") + local
    assert not placeholder_helper.replace_placeholders(tmp_path, context)


@pytest.mark.upstream_template_only
def test_selected_chooser_expands_activated_stock_support(tmp_path: Path) -> None:
    """The documented opt-in Support link still receives stock substitutions."""
    relative = ".github/ISSUE_TEMPLATE/config.yml"
    source = read_file(REPO_ROOT / relative)
    stock_support = (
        "  # - name: ❓ Support / FAQ\n"
        "  #   url: https://github.com/OWNER/REPO#support\n"
        "  #   about: Common questions, FAQs, and support guidance"
    )
    assert source.count(stock_support) == 1
    target = write_file(
        tmp_path / relative,
        source.replace(stock_support, stock_support.replace("  # ", "  ")),
    )
    context = build_context(security_reporting_mode="contact-only")
    assert placeholder_helper.replace_placeholders(tmp_path, context)
    parsed = as_mapping(load_yaml(target), "chooser must stay a YAML mapping")
    assert contact_link_by_name(parsed, "❓ Support / FAQ")["url"] == (
        "https://github.com/octo/widget#support"
    )
    assert not placeholder_helper.replace_placeholders(tmp_path, context)


@pytest.mark.parametrize("mode", ["contact-only", "github-private-only", "both"])
def test_selected_chooser_warns_before_preserving_an_empty_list(
    tmp_path: Path, caplog: Any, mode: str
) -> None:
    """A selected mode reports the absence of an adopter-omitted chooser entry."""
    relative = ".github/ISSUE_TEMPLATE/config.yml"
    path = tmp_path / relative
    path.parent.mkdir(parents=True)
    original = b"contact_links: []\n"
    path.write_bytes(original)
    context = build_context(security_reporting_mode=mode)

    assert not placeholder_helper.replace_placeholders(tmp_path, context)

    assert path.read_bytes() == original
    assert [record.getMessage() for record in caplog.records] == [
        f"{relative}: selected reporting mode found no managed security link."
    ]


def test_selected_chooser_skips_token_plan_without_a_chooser_rule(tmp_path: Path) -> None:
    """A selected no-op does not validate a chooser structure it never rewrites."""
    source = (
        "contact_links: []\n"
        "local_example: |\n"
        "    url: https://github.com/OWNER/REPO/blob/HEAD/SECURITY.md\n"
    )
    target = write_file(tmp_path / ".github/ISSUE_TEMPLATE/config.yml", source)
    before = target.read_bytes()
    context = build_context(repository=None, security_reporting_mode="contact-only")
    assert not placeholder_helper.replace_placeholders(tmp_path, context)
    assert target.read_bytes() == before


def test_selected_chooser_security_leaves_yaml_scalar_example_intact(tmp_path: Path) -> None:
    """A managed-looking example in a different scalar is never an owned entry."""
    example = old_chooser_security_entry("https://git.example.invalid/team/tool", "both").replace(
        "OWNER/REPO", "team/tool"
    )
    source = (
        "note: 'Example chooser block\n" + example + "'\n"
        "contact_links:\n"
        "  # DISCUSSIONS LINK (OPTIONAL)\n"
        "  - name: Team handbook\n"
        "    url: https://example.invalid/handbook\n"
        "    about: Use the adopter handbook.\n"
    )
    config = write_file(tmp_path / ".github/ISSUE_TEMPLATE/config.yml", source)
    before = config.read_bytes()
    context = build_context(
        repository="team/tool",
        github_host="git.example.invalid",
        security_reporting_mode="contact-only",
    )

    assert not placeholder_helper.replace_placeholders(tmp_path, context)
    assert config.read_bytes() == before


def test_selected_chooser_security_refuses_partial_scalar_before_any_write(tmp_path: Path) -> None:
    """A continued local about value is not a complete managed security field."""
    example = old_chooser_security_entry("https://github.com/octo/widget", "both").replace(
        "OWNER/REPO", "octo/widget"
    )
    config = write_file(
        tmp_path / ".github/ISSUE_TEMPLATE/config.yml",
        "contact_links:\n" + example + "      Continue with the local triage desk.\n",
    )
    conduct = write_file(
        tmp_path / "CODE_OF_CONDUCT.md",
        "To report a possible violation, contact us via: [INSERT CONTACT METHOD]\n",
    )
    original = {path: path.read_bytes() for path in (config, conduct)}
    context = build_context(security_reporting_mode="contact-only")

    with pytest.raises(
        placeholder_helper.PlaceholderError, match="config[.]yml:.*end.*about field"
    ):
        placeholder_helper.replace_placeholders(tmp_path, context)

    assert {path: path.read_bytes() for path in original} == original


@pytest.mark.parametrize(
    ("prefix", "suffix"),
    [
        ("saved_links: &links\n", "contact_links: *links\n"),
        ("contact_links: !!seq &links\n", "saved_links: *links\n"),
    ],
)
def test_selected_chooser_security_refuses_shared_yaml_alias(
    tmp_path: Path, prefix: str, suffix: str
) -> None:
    """Updating an inherited list cannot change another field through an alias."""
    example = old_chooser_security_entry("https://github.com/octo/widget", "both").replace(
        "OWNER/REPO", "octo/widget"
    )
    config = write_file(tmp_path / ".github/ISSUE_TEMPLATE/config.yml", prefix + example + suffix)
    original = config.read_bytes()

    with pytest.raises(placeholder_helper.PlaceholderError, match="config[.]yml:.*YAML alias"):
        placeholder_helper.replace_placeholders(
            tmp_path, build_context(security_reporting_mode="contact-only")
        )

    assert config.read_bytes() == original


@pytest.mark.upstream_template_only
@pytest.mark.parametrize("eol", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_selected_bug_form_keeps_unowned_text_and_fields(tmp_path: Path, eol: str) -> None:
    """Selected reporting and label rewrites keep local values and physical text."""
    relative = ".github/ISSUE_TEMPLATE/bug_report.yml"
    source = read_file(REPO_ROOT / relative)
    top_notice_end = "\n\n  - type: checkboxes\n"
    extra_notice = (
        "\n        Consult the team's local reporting checklist.\n"
        "      local_notice:\n"
        "        settings:\n"
        "          limit: 2\n"
    )
    severity_end = "        in GitHub settings, or review SECURITY.md.\n      options:"
    extra_severity = (
        "        in GitHub settings, or review SECURITY.md.\n"
        "        Keep this local triage note after the warning.\n"
        "      local_severity:\n"
        "        required: false\n"
        "      options:"
    )
    labels_end = "# CUSTOMIZE: Uncomment and update to specify an issue type"
    extra_label = "# Retain this local label-policy note.\nlocal_triage:\n  notify: false\n"
    for marker in (top_notice_end, severity_end, labels_end):
        assert source.count(marker) == 1
    source = source.replace(top_notice_end, extra_notice + top_notice_end[1:])
    source = source.replace(severity_end, extra_severity)
    source = source.replace(labels_end, extra_label + labels_end)
    target = tmp_path / relative
    target.parent.mkdir(parents=True)
    original = source.replace("\n", eol).encode()
    target.write_bytes(original)
    context = build_context(security_reporting_mode="contact-only", issue_label_policy="omit")

    assert placeholder_helper.replace_placeholders(tmp_path, context, dry_run=True)
    assert target.read_bytes() == original
    assert placeholder_helper.replace_placeholders(tmp_path, context)
    actual = target.read_bytes()
    for snippet in (extra_notice, extra_severity.split("\n", 1)[1], extra_label):
        assert snippet.replace("\n", eol).encode() in actual
    parsed = as_mapping(load_yaml(target), "issue form must stay a YAML mapping")
    assert parsed["local_triage"] == {"notify": False}
    assert "labels" not in parsed
    assert_issue_form_shape(parsed)
    assert b"private vulnerability reporting form" not in actual
    placeholder_helper.replace_placeholders(tmp_path, context)
    assert target.read_bytes() == actual


@pytest.mark.upstream_template_only
@pytest.mark.parametrize("next_heading", ["", "# Local assignment policy\n"])
def test_bug_form_round_trip_without_optional_heading(
    tmp_path: Path, next_heading: str, caplog: Any
) -> None:
    """Switch reporting modes and verify both exact stock output and local text."""
    relative = ".github/ISSUE_TEMPLATE/bug_report.yml"
    stock = read_file(REPO_ROOT / relative)
    heading = "# CUSTOMIZE: Uncomment and update to specify an issue type (defined at the organization level).\n"
    local = (
        "local_settings:\n  repository: OWNER/REPO\n  url: https://github.com/OWNER/REPO/security\n"
    )
    assert stock.count(heading) == 1
    target = write_file(tmp_path / relative, stock.replace(heading, local + next_heading))
    selected = build_context(
        security_reporting_mode="contact-only",
        issue_label_policy="omit",
        github_host="code.example.com",
    )
    assert placeholder_helper.replace_placeholders(tmp_path, selected)
    assert local + next_heading in read_file(target)
    assert "private reporting form" not in read_file(target)
    assert not placeholder_helper.replace_placeholders(tmp_path, selected)
    assert not caplog.messages

    # Prior contact-only and omit output also have provable endpoints.
    restored = build_context(
        security_reporting_mode="both",
        issue_label_policy="existing",
        github_host="code.example.com",
    )
    assert placeholder_helper.replace_placeholders(tmp_path, restored)
    start = stock.index("# CUSTOMIZE: Update these labels")
    expected = (
        stock[:start]
        + (
            "# CUSTOMIZE: Update these labels to match your repository's label taxonomy.\n"
            "# Template-sync issue-label policy: existing\n"
            "# These labels are expected to exist before this template is used.\n"
            "labels:\n"
            '  - "bug"\n'
            '  - "triage"\n'
        )
        + stock[stock.index(heading) :]
    )
    expected = expected.replace(
        "https://github.com/OWNER/REPO", "https://code.example.com/octo/widget"
    ).replace("OWNER/REPO", "octo/widget")
    assert read_file(target) == expected.replace(heading, local + next_heading)
    assert not placeholder_helper.replace_placeholders(tmp_path, restored)
    assert not caplog.messages


@pytest.mark.upstream_template_only
@pytest.mark.parametrize(
    "policy_options",
    [
        {"issue_label_policy": "custom", "issue_labels": ("local, priority", "team/project")},
        {
            "issue_label_policy": "create-manual-follow-up",
            "collaboration_policy_follow_up_status": "Create labels.\nConfirm locally.",
        },
    ],
)
def test_bug_form_reuses_previous_generated_label_source(
    tmp_path: Path, policy_options: dict[str, Any], monkeypatch: Any
) -> None:
    """Standalone stock and previous output work without installing PyYAML."""
    relative = ".github/ISSUE_TEMPLATE/bug_report.yml"
    target = write_file(tmp_path / relative, read_file(REPO_ROOT / relative))
    monkeypatch.setitem(sys.modules, "yaml", None)
    context = build_context(security_reporting_mode="contact-only", **policy_options)
    assert placeholder_helper.replace_placeholders(tmp_path, context)
    rendered = target.read_bytes()
    assert not placeholder_helper.replace_placeholders(tmp_path, context)
    assert target.read_bytes() == rendered


@pytest.mark.upstream_template_only
@pytest.mark.parametrize("line_ending", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize(
    ("previous_policy", "current_policy", "expected_labels"),
    [
        ("custom", "custom", ["ops-c", "ops-d"]),
        ("custom", "existing", ["bug", "triage"]),
        ("custom", "omit", None),
        ("create-manual-follow-up", "existing", ["bug", "triage"]),
        ("create-manual-follow-up", "create-manual-follow-up", ["bug", "triage"]),
    ],
)
def test_bug_form_updates_fingerprinted_dynamic_policy(
    tmp_path: Path,
    previous_policy: str,
    current_policy: str,
    expected_labels: list[str] | None,
    line_ending: str,
) -> None:
    """Confirmed generated labels can change without consuming the adopter's tail."""
    relative = ".github/ISSUE_TEMPLATE/bug_report.yml"
    tail = "\n# Local form maintenance notes.\n"
    target = tmp_path / relative
    target.parent.mkdir(parents=True)
    stock = read_file(REPO_ROOT / relative) + tail
    target.write_bytes(stock.replace("\n", line_ending).encode())
    prior = build_context(
        security_reporting_mode="contact-only",
        issue_label_policy=previous_policy,
        issue_labels=["ops-a", "ops-b"] if previous_policy == "custom" else None,
        collaboration_policy_follow_up_status=(
            "Review the old label changes."
            if previous_policy == "create-manual-follow-up"
            else None
        ),
    )
    current = build_context(
        security_reporting_mode="contact-only",
        issue_label_policy=current_policy,
        issue_labels=["ops-c", "ops-d"] if current_policy == "custom" else None,
        collaboration_policy_follow_up_status=(
            "Review the new label changes." if current_policy == "create-manual-follow-up" else None
        ),
    )

    assert placeholder_helper.replace_placeholders(tmp_path, prior)
    assert placeholder_helper.BUG_LABEL_FINGERPRINT_PREFIX in read_file(target)
    assert placeholder_helper.replace_placeholders(tmp_path, current)
    rendered = target.read_bytes()
    assert rendered.endswith(tail.replace("\n", line_ending).encode())
    assert yaml.safe_load(rendered).get("labels") == expected_labels
    assert b"Review the old label changes." not in rendered
    if current_policy == "create-manual-follow-up":
        assert b"Review the new label changes." in rendered
    assert not placeholder_helper.replace_placeholders(tmp_path, current)
    assert target.read_bytes() == rendered


@pytest.mark.upstream_template_only
@pytest.mark.parametrize(
    ("policy", "original", "edited"),
    [
        ("custom", '  - "ops-b"', '  - "local-label"'),
        ("custom", '  - "ops-b"', '  - "ops-b"\n  - "local-label"'),
        (
            "create-manual-follow-up",
            "#   Review the old label changes.",
            "#   Keep the maintainer's follow-up.",
        ),
    ],
)
def test_bug_form_refuses_an_edited_fingerprinted_policy(
    tmp_path: Path, policy: str, original: str, edited: str
) -> None:
    """Later adopter edits invalidate ownership even when they use the same format."""
    relative = ".github/ISSUE_TEMPLATE/bug_report.yml"
    target = write_file(tmp_path / relative, read_file(REPO_ROOT / relative))
    context = build_context(
        security_reporting_mode="contact-only",
        issue_label_policy=policy,
        issue_labels=["ops-a", "ops-b"] if policy == "custom" else None,
        collaboration_policy_follow_up_status=(
            "Review the old label changes." if policy == "create-manual-follow-up" else None
        ),
    )
    assert placeholder_helper.replace_placeholders(tmp_path, context)
    rendered = read_file(target)
    assert rendered.count(original) == 1
    edited_text = rendered.replace(original, edited, 1).encode()
    target.write_bytes(edited_text)
    other = write_file(tmp_path / "README.md", "https://github.com/OWNER/REPO\n")
    other_before = other.read_bytes()
    current = build_context(security_reporting_mode="contact-only", issue_label_policy="omit")

    with pytest.raises(placeholder_helper.PlaceholderError, match="cannot verify ownership"):
        placeholder_helper.replace_placeholders(tmp_path, current)

    assert target.read_bytes() == edited_text
    assert other.read_bytes() == other_before


@pytest.mark.upstream_template_only
def test_bug_form_legacy_custom_requires_the_same_old_inputs_for_upgrade(tmp_path: Path) -> None:
    """The old exact-input path adds proof before a later policy change."""
    relative = ".github/ISSUE_TEMPLATE/bug_report.yml"
    target = write_file(tmp_path / relative, read_file(REPO_ROOT / relative))
    prior = build_context(
        security_reporting_mode="contact-only", issue_label_policy="custom", issue_labels=["ops-a"]
    )
    current = build_context(security_reporting_mode="contact-only", issue_label_policy="omit")
    assert placeholder_helper.replace_placeholders(tmp_path, prior)
    old = target.read_bytes()
    prefix = placeholder_helper.BUG_LABEL_FINGERPRINT_PREFIX.encode()
    assert len([row for row in old.splitlines() if row.startswith(prefix)]) == 1
    legacy = b"".join(row for row in old.splitlines(keepends=True) if not row.startswith(prefix))
    target.write_bytes(legacy)

    with pytest.raises(placeholder_helper.PlaceholderError, match="cannot verify ownership"):
        placeholder_helper.replace_placeholders(tmp_path, current)
    assert target.read_bytes() == legacy
    assert placeholder_helper.replace_placeholders(tmp_path, prior)
    assert target.read_bytes() == old
    assert placeholder_helper.replace_placeholders(tmp_path, current)
    assert prefix not in target.read_bytes()
    assert yaml.safe_load(target.read_bytes()).get("labels") is None


@pytest.mark.upstream_template_only
@pytest.mark.parametrize(
    ("original", "edited", "field"),
    [
        (
            "        If that form is unavailable, review",
            "        The local team maintains this reporting policy.",
            "security notice",
        ),
        (
            "via the private vulnerability reporting form after maintainers enable it",
            "via a local channel",
            "severity notice",
        ),
        (
            "(report those using SECURITY.md or the private reporting form)",
            "(report those to the local team)",
            "security checkbox",
        ),
        ("      value: |\n", "      value: &shared_notice |\n", "value"),
    ],
)
def test_bug_form_refuses_unverified_source_before_any_write(
    tmp_path: Path, original: str, edited: str, field: str
) -> None:
    """An incomplete managed fragment or an anchored value has no writable span."""
    relative = ".github/ISSUE_TEMPLATE/bug_report.yml"
    stock = read_file(REPO_ROOT / relative)
    assert stock.count(original) == 1
    target = write_file(tmp_path / relative, stock.replace(original, edited))
    conduct = write_file(
        tmp_path / "CODE_OF_CONDUCT.md",
        "To report a possible violation, contact us via: [INSERT CONTACT METHOD]\n",
    )
    before = {path: path.read_bytes() for path in (target, conduct)}
    with pytest.raises(placeholder_helper.PlaceholderError, match=rf"bug_report[.]yml:.*{field}"):
        placeholder_helper.replace_placeholders(
            tmp_path, build_context(security_reporting_mode="contact-only")
        )
    assert {path: path.read_bytes() for path in before} == before


@pytest.mark.upstream_template_only
@pytest.mark.parametrize(
    "local_notes",
    [
        'local_notes: ["First line\n  a continuation"]',
        '? "First line\n  a continuation"\n: local note',
    ],
    ids=["flow-value", "mapping-key"],
)
def test_bug_form_tracks_scalar_rows_outside_owned_fields(local_notes: str) -> None:
    """Scalar ranges include continuations without absorbing the next top-level field."""
    source = local_notes + "\nlabels:\n  - bug\n"
    _, _, fields, scalar_rows = placeholder_helper.bug_form_source(source)
    assert any(1 in span for span in scalar_rows)
    assert not any(fields[("labels",)].start in span for span in scalar_rows)


@pytest.mark.upstream_template_only
@pytest.mark.parametrize("has_managed_labels", [True, False], ids=["managed", "unmanaged"])
def test_bug_form_ignores_label_header_in_description(
    tmp_path: Path, caplog: Any, has_managed_labels: bool
) -> None:
    """A description may quote the header without giving the writer ownership of its rows."""
    relative = ".github/ISSUE_TEMPLATE/bug_report.yml"
    stock = read_file(REPO_ROOT / relative)
    header = placeholder_helper.BUG_LABEL_HEADER
    description = f'description: "Local label instructions.\n{header}\nSee our contributor guide."'
    source = stock.replace("description: Report a bug or unexpected behavior", description, 1)
    if not has_managed_labels:
        source = source.replace(placeholder_helper.BUG_LABEL_STOCK, "# Labels are set locally.")
    path = write_file(tmp_path / relative, source)
    original = load_yaml(path)
    assert isinstance(original, dict)
    assert header in original["description"]
    context = placeholder_helper.build_replacement_context(issue_label_policy="omit")

    rendered, applied = placeholder_helper.replace_bug_report_label_block(source, context)

    assert description in rendered
    if has_managed_labels:
        assert applied == 1
        assert "Labels intentionally omitted for downstream policy" in rendered
        assert not caplog.records
        restored_context = placeholder_helper.build_replacement_context(
            issue_label_policy="existing"
        )
        restored, applied = placeholder_helper.replace_bug_report_label_block(
            rendered, restored_context
        )
        assert applied == 1
        assert description in restored
        restored_form = load_yaml(write_file(path, restored))
        assert isinstance(restored_form, dict)
        assert restored_form["description"] == original["description"]
        assert restored_form["labels"] == ["bug", "triage"]
    else:
        assert applied == 0
        assert rendered == source
        assert f"{relative}: required issue-label policy section was not found" in caplog.text


@pytest.mark.upstream_template_only
def test_bug_form_requires_root_boundary_for_commented_labels(tmp_path: Path) -> None:
    """The label-policy comment between local list items does not authorize a root insertion."""
    relative = ".github/ISSUE_TEMPLATE/bug_report.yml"
    stock = read_file(REPO_ROOT / relative)
    omit = placeholder_helper.build_replacement_context(issue_label_policy="omit")
    existing = placeholder_helper.build_replacement_context(issue_label_policy="existing")
    comment = placeholder_helper.build_bug_report_label_block(omit)
    local = "local_notes:\n  - First note\n" + comment + "  - Second note"
    source = stock.replace(placeholder_helper.BUG_LABEL_STOCK, local)
    path = write_file(tmp_path / relative, source)
    form = load_yaml(path)
    assert isinstance(form, dict)
    assert form["local_notes"] == ["First note", "Second note"]
    before = path.read_bytes()
    with pytest.raises(placeholder_helper.PlaceholderError, match="bug_report[.]yml:.*issue-label"):
        placeholder_helper.replace_placeholders(tmp_path, existing)
    assert path.read_bytes() == before


@pytest.mark.upstream_template_only
@pytest.mark.parametrize("position", ["before-field", "at-end", "before-document-end"])
def test_bug_form_refuses_label_restore_at_indented_yaml_root(
    tmp_path: Path, position: str
) -> None:
    """A root-level comment cannot justify adding a zero-indented field to an indented root."""
    relative = ".github/ISSUE_TEMPLATE/bug_report.yml"
    stock = read_file(REPO_ROOT / relative)
    omit = placeholder_helper.build_replacement_context(issue_label_policy="omit")
    existing = placeholder_helper.build_replacement_context(issue_label_policy="existing")
    comment = placeholder_helper.build_bug_report_label_block(omit)
    before, after = stock.split(placeholder_helper.BUG_LABEL_STOCK)
    indented_before = "".join("  " + line for line in before.splitlines(keepends=True))
    indented_after = "".join("  " + line for line in after.splitlines(keepends=True))
    if position == "before-field":
        source = indented_before + comment + indented_after
    else:
        source = indented_before + indented_after + "\n" + comment
        if position == "before-document-end":
            source += "...\n"
    path = write_file(tmp_path / relative, source)
    form = load_yaml(path)
    assert isinstance(form, dict)
    assert "labels" not in form
    unchanged = path.read_bytes()
    with pytest.raises(placeholder_helper.PlaceholderError, match="bug_report[.]yml:.*issue-label"):
        placeholder_helper.replace_placeholders(tmp_path, existing)
    assert path.read_bytes() == unchanged


@pytest.mark.upstream_template_only
def test_bug_form_refuses_label_restore_outside_flow_root(tmp_path: Path) -> None:
    """Block labels cannot be appended to a complete flow-style form."""
    omit = placeholder_helper.build_replacement_context(issue_label_policy="omit")
    existing = placeholder_helper.build_replacement_context(issue_label_policy="existing")
    source = "{name: Local form, description: Local notes}\n"
    source += placeholder_helper.build_bug_report_label_block(omit)
    form = write_file(tmp_path / ".github/ISSUE_TEMPLATE/bug_report.yml", source)
    assert load_yaml(form) == {"name": "Local form", "description": "Local notes"}
    original = form.read_bytes()

    with pytest.raises(placeholder_helper.PlaceholderError, match="bug_report[.]yml:.*issue-label"):
        placeholder_helper.replace_placeholders(tmp_path, existing)

    assert form.read_bytes() == original


@pytest.mark.upstream_template_only
def test_label_policy_with_repository_requires_security_mode_before_writes(
    tmp_path: Path, capsys: Any
) -> None:
    """The CLI rejects a partial decision before changing the selected form."""
    relative = ".github/ISSUE_TEMPLATE/bug_report.yml"
    form = write_file(tmp_path / relative, read_file(REPO_ROOT / relative))
    original = form.read_bytes()
    result = placeholder_helper.main(
        [
            "replace",
            "--repo-root",
            str(tmp_path),
            "--repository",
            "test/example",
            "--issue-label-policy",
            "omit",
        ]
    )

    assert result == 1
    assert (
        "Either --security-reporting-mode or --security-contact is required"
        in capsys.readouterr().err
    )
    assert form.read_bytes() == original


@pytest.mark.upstream_template_only
def test_bug_form_refuses_unowned_nested_labels_before_any_write(tmp_path: Path) -> None:
    """An unknown label mapping and its nested fields survive a refused update."""
    relative = ".github/ISSUE_TEMPLATE/bug_report.yml"
    stock = read_file(REPO_ROOT / relative)
    original = stock.replace(
        "  - bug\n", "  - bug\n  - local_policy:\n      routing:\n        weight: 2\n"
    )
    target = write_file(tmp_path / relative, original)
    conduct = write_file(
        tmp_path / "CODE_OF_CONDUCT.md",
        "To report a possible violation, contact us via: [INSERT CONTACT METHOD]\n",
    )
    before = {path: path.read_bytes() for path in (target, conduct)}
    with pytest.raises(
        placeholder_helper.PlaceholderError,
        match="bug_report[.]yml:.*local_policy.*routing.*weight",
    ):
        placeholder_helper.replace_placeholders(
            tmp_path,
            build_context(issue_label_policy="omit", security_reporting_mode="contact-only"),
        )
    assert {path: path.read_bytes() for path in before} == before


@pytest.mark.upstream_template_only
@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("  # - triage  # ACTION ITEM:", "  - triage  # ACTION ITEM:"),
        ("labels:\n  - bug", 'labels: ["bug"]'),
        ("labels:\n  - bug", "labels: [bug]"),
        ("name: 🐛 Bug Report", "name: '🐛 Bug Report'"),
        (
            "# =============================================================================\n# BUG REPORT TEMPLATE",
            "---\n# =============================================================================\n# BUG REPORT TEMPLATE",
        ),
    ],
    ids=["inline-comment", "json-list", "yaml-list", "single-quoted-name", "document-start"],
)
def test_bug_form_unowned_yaml_preserved_during_security_update(
    tmp_path: Path, old: str, new: str
) -> None:
    """Ordinary YAML outside the security fields survives notice replacement."""
    relative = ".github/ISSUE_TEMPLATE/bug_report.yml"
    stock = read_file(REPO_ROOT / relative)
    assert old in stock
    path = write_file(tmp_path / relative, stock.replace(old, new, 1))
    context = build_context(security_reporting_mode="contact-only")

    assert placeholder_helper.replace_placeholders(tmp_path, context)
    rendered = read_file(path)
    assert new in rendered
    assert "private contact instructions in" in rendered
    assert not placeholder_helper.replace_placeholders(tmp_path, context)
    assert read_file(path) == rendered


@pytest.mark.upstream_template_only
@pytest.mark.parametrize(
    ("parser", "flow"),
    [("json", '["bug"]'), ("yaml", "[bug]")],
    ids=["json-reader", "yaml-reader"],
)
def test_bug_form_translates_standalone_read_failure_without_fallback(
    tmp_path: Path, monkeypatch: Any, parser: str, flow: str
) -> None:
    """A simulated runtime exception aborts the real writer before any composed fallback."""
    relative = ".github/ISSUE_TEMPLATE/bug_report.yml"
    stock = read_file(REPO_ROOT / relative)
    assert "labels:\n  - bug" in stock
    source = stock.replace("labels:\n  - bug", f"labels: {flow}", 1)
    bug_form = write_file(tmp_path / relative, source)
    readme = write_file(tmp_path / "README.md", "# Fixture\n\nhttps://github.com/OWNER/REPO\n")
    original = bug_form.read_bytes(), readme.read_bytes()
    context = build_context(security_reporting_mode="contact-only")
    assert placeholder_helper.composed_bug_form_fields(source, len(source.splitlines())) is not None

    def fail_on_flow_parser(value: Any, *args: Any, **kwargs: Any) -> Any:
        if value == flow:
            raise RecursionError("simulated standalone reader failure")
        return read(value, *args, **kwargs)

    def reject_fallback(*_args: object, **_kwargs: object) -> None:
        pytest.fail("The composed reader was called after a terminal standalone read error")

    module, call = (json, "loads") if parser == "json" else (yaml, "compose")
    read = getattr(module, call)
    monkeypatch.setattr(module, call, fail_on_flow_parser)
    monkeypatch.setattr(placeholder_helper, "composed_bug_form_fields", reject_fallback)

    with pytest.raises(
        placeholder_helper.PlaceholderError,
        match=r"bug_report\.yml: cannot complete the standalone YAML read",
    ) as caught:
        placeholder_helper.replace_placeholders(tmp_path, context)

    assert isinstance(caught.value.__cause__, RecursionError)
    assert (bug_form.read_bytes(), readme.read_bytes()) == original


@pytest.mark.upstream_template_only
@pytest.mark.parametrize("style", ["indentless", "bare-item", "empty-with-note", "quoted-note"])
def test_bug_form_preserves_valid_yaml_layout_during_notice_update(
    tmp_path: Path, style: str
) -> None:
    """Supported YAML layouts retain their own comments, list entries, and indentation."""
    relative = ".github/ISSUE_TEMPLATE/bug_report.yml"
    stock = read_file(REPO_ROOT / relative)
    if style == "indentless":
        prefix, body = stock.split("\nbody:\n", 1)
        source = (
            prefix
            + "\nbody:\n"
            + "".join(line.removeprefix("  ") for line in body.splitlines(keepends=True))
        )
        preserved = "\n- type: markdown\n  attributes:"
    elif style == "bare-item":
        preserved = "  -\n    type: markdown\n"
        source = stock.replace("  - type: markdown\n", preserved, 1)
    elif style == "empty-with-note":
        preserved = "local_note: # Keep this empty field"
        source = stock.replace("\nbody:\n", f"\n{preserved}\nbody:\n", 1)
    else:
        preserved = 'title: "[Bug] " # Keep this local note'
        source = stock.replace('title: "[Bug] "', preserved, 1)
    path = write_file(tmp_path / relative, source)
    context = build_context(security_reporting_mode="contact-only")

    assert placeholder_helper.replace_placeholders(tmp_path, context)
    actual = read_file(path)
    assert preserved in actual
    assert "private contact instructions in" in actual
    assert "report those using SECURITY.md)" in actual
    assert "OWNER/REPO" not in actual
    assert_issue_form_shape(load_yaml(path))
    assert not placeholder_helper.replace_placeholders(tmp_path, context)
    assert read_file(path) == actual


@pytest.mark.upstream_template_only
def test_bug_form_keeps_mixed_notice_ownership(tmp_path: Path, caplog: Any) -> None:
    """A complete notice does not establish ownership of a separate partial notice."""
    relative = ".github/ISSUE_TEMPLATE/bug_report.yml"
    stock = read_file(REPO_ROOT / relative)
    start = stock.index("  - type: markdown\n")
    stop = stock.index("  - type: checkboxes\n", start)
    complete = stock[start:stop]
    partial = complete.replace(
        "        If that form is unavailable, review",
        "        The local team maintains this reporting policy.",
    )
    assert complete != partial
    source = stock[:stop] + partial + stock[stop:]
    path = write_file(tmp_path / relative, source)
    before = path.read_bytes()

    with pytest.raises(
        placeholder_helper.PlaceholderError, match="bug_report[.]yml:.*security notice"
    ):
        placeholder_helper.replace_placeholders(
            tmp_path, build_context(security_reporting_mode="contact-only")
        )
    assert path.read_bytes() == before

    rendered, _ = placeholder_helper.replace_bug_report_notices(source, build_context())
    assert complete + partial in rendered
    assert "security notice" in caplog.text


@pytest.mark.upstream_template_only
@pytest.mark.parametrize("quote", ["'", '"'])
@pytest.mark.parametrize("indentless", [False, True], ids=["standalone", "composed"])
def test_bug_form_matches_quoted_notice_selectors(
    tmp_path: Path, caplog: Any, quote: str, indentless: bool
) -> None:
    """Both readers use the quoted identifier values while preserving the physical rows."""
    relative = ".github/ISSUE_TEMPLATE/bug_report.yml"
    source = read_file(REPO_ROOT / relative)
    for key, value in (("type", "markdown"), ("id", "severity")):
        source = source.replace(f"{key}: {value}\n", f"{key}: {quote}{value}{quote}\n", 1)
    if indentless:
        prefix, body = source.split("\nbody:\n", 1)
        source = (
            prefix
            + "\nbody:\n"
            + "".join(row.removeprefix("  ") for row in body.splitlines(keepends=True))
        )
    path = write_file(tmp_path / relative, source)
    context = build_context(security_reporting_mode="contact-only")

    assert placeholder_helper.replace_placeholders(tmp_path, context)
    rendered = read_file(path)
    assert f"type: {quote}markdown{quote}" in rendered
    assert f"id: {quote}severity{quote}" in rendered
    assert "private contact instructions in" in rendered
    assert "using the contact instructions in SECURITY.md." in rendered
    assert "OWNER/REPO" not in rendered
    assert not placeholder_helper.replace_placeholders(tmp_path, context)
    assert read_file(path) == rendered
    assert not caplog.records


@pytest.mark.upstream_template_only
def test_bug_form_github_private_only_repeats(tmp_path: Path, caplog: Any) -> None:
    """The exact private-only notices remain recognized after their first render."""
    relative = ".github/ISSUE_TEMPLATE/bug_report.yml"
    path = write_file(tmp_path / relative, read_file(REPO_ROOT / relative))
    context = placeholder_helper.build_replacement_context(
        repository="octo/widget", security_reporting_mode="github-private-only"
    )

    assert placeholder_helper.replace_placeholders(tmp_path, context)
    first = path.read_bytes()
    assert b"https://github.com/octo/widget/security/advisories/new" in first
    assert not placeholder_helper.replace_placeholders(tmp_path, context)
    assert path.read_bytes() == first
    assert not caplog.records


@pytest.mark.upstream_template_only
def test_bug_form_ignores_reporting_examples_in_other_fields(tmp_path: Path) -> None:
    """Managed-looking lines in another scalar have no effect on ownership."""
    relative = ".github/ISSUE_TEMPLATE/bug_report.yml"
    stock = read_file(REPO_ROOT / relative)
    start = stock.index("        **Security Notice:**")
    end = stock.index("\n\n", start)
    example = "local_example: |\n" + stock[start:end] + "\n"
    local_markdown = (
        "  - type: markdown\n"
        "    attributes:\n"
        "      value: |\n"
        "        ## Local examples\n" + stock[start:end] + "\n"
    )
    first_item = stock.index("  - type: markdown\n")
    form = write_file(
        tmp_path / relative, example + stock[:first_item] + local_markdown + stock[first_item:]
    )
    assert placeholder_helper.replace_placeholders(
        tmp_path, build_context(security_reporting_mode="contact-only")
    )
    assert read_file(form).startswith(example)
    assert local_markdown in read_file(form)
    assert read_file(form).count("private vulnerability reporting form") == 2


def test_bug_form_warns_for_missing_selected_sections(tmp_path: Path, caplog: Any) -> None:
    """Missing managed fields produce path-specific diagnostics and keep local values."""
    relative = ".github/ISSUE_TEMPLATE/bug_report.yml"
    form = write_file(tmp_path / relative, "name: Local form\nlocal: OWNER/REPO\n")
    before = form.read_bytes()
    assert not placeholder_helper.replace_placeholders(
        tmp_path, build_context(security_reporting_mode="contact-only", issue_label_policy="omit")
    )
    assert form.read_bytes() == before
    assert len(caplog.messages) == 2
    assert all(relative in message for message in caplog.messages)
    assert all(
        name in caplog.messages[0]
        for name in ("security notice", "security checkbox", "severity notice")
    )
    assert "issue-label policy section" in caplog.messages[1]


@pytest.mark.upstream_template_only
def test_collaboration_policy_renders_labels_and_discussions(
    tmp_path: Path,
) -> None:
    """Collaboration policy inputs render issue labels and Discussions contact links."""
    copy_security_reporting_fixture(tmp_path)
    follow_up_status = "Enable labels and Discussions before accepting public intake."

    result = placeholder_helper.main(
        [
            "replace",
            "--repo-root",
            str(tmp_path),
            "--repository",
            "octo/widget",
            "--security-contact",
            "security@example.com",
            "--conduct-contact",
            "conduct@example.com",
            "--issue-label-policy",
            "create-manual-follow-up",
            "--discussions-policy",
            "deferred-planned-render",
            "--collaboration-policy-follow-up-status",
            follow_up_status,
        ]
    )

    assert result == 0
    assert placeholder_helper.scan_repository(tmp_path, repository="octo/widget") == ()

    bug_report = as_mapping(
        load_yaml(tmp_path / ".github" / "ISSUE_TEMPLATE" / "bug_report.yml"),
        "bug-report form must be a mapping",
    )
    assert bug_report["labels"] == ["bug", "triage"]
    config = load_yaml(tmp_path / ".github" / "ISSUE_TEMPLATE" / "config.yml")
    discussions_link = contact_link_by_name(config, "Questions & Discussions")
    assert discussions_link["url"] == "https://github.com/octo/widget/discussions"

    combined_text = "\n".join(
        (
            read_file(tmp_path / ".github" / "ISSUE_TEMPLATE" / "bug_report.yml"),
            read_file(tmp_path / ".github" / "ISSUE_TEMPLATE" / "config.yml"),
        )
    )
    assert "_TODO-repo-init.md dependent-file status remains open" in combined_text
    assert follow_up_status in combined_text


@pytest.mark.upstream_template_only
def test_collaboration_policy_can_omit_labels_and_disable_discussions(
    tmp_path: Path,
) -> None:
    """Omit/disabled policies remove active label and Discussions output."""
    copy_security_reporting_fixture(tmp_path)

    result = placeholder_helper.main(
        [
            "replace",
            "--repo-root",
            str(tmp_path),
            "--repository",
            "octo/widget",
            "--security-contact",
            "security@example.com",
            "--conduct-contact",
            "conduct@example.com",
            "--issue-label-policy",
            "omit",
            "--discussions-policy",
            "disabled",
        ]
    )

    assert result == 0
    bug_report = as_mapping(
        load_yaml(tmp_path / ".github" / "ISSUE_TEMPLATE" / "bug_report.yml"),
        "bug-report form must be a mapping",
    )
    assert "labels" not in bug_report
    config_text = read_file(tmp_path / ".github" / "ISSUE_TEMPLATE" / "config.yml")
    assert "/discussions" not in config_text
    assert "Support / FAQ" not in config_text
    assert_issue_form_shape(bug_report)


@pytest.mark.parametrize("header", ["contact_links:", '"contact_links": # keep this'])
@pytest.mark.parametrize("eol", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_empty_chooser_fallback_enables_and_restores_discussions(
    tmp_path: Path, header: str, eol: str
) -> None:
    """An empty managed list remains editable across the full Discussions lifecycle."""
    prefix = "blank_issues_enabled: true # adopter preference\n" + header + "\n"
    section = "\n".join(
        (
            placeholder_helper.CONFIG_SECTION_RULE,
            placeholder_helper.CONFIG_DISCUSSIONS_TITLE,
            placeholder_helper.CONFIG_SECTION_RULE,
            placeholder_helper.CONFIG_DISCUSSIONS_SHORT_EXAMPLE,
        )
    )
    suffix = "\n  # Keep local OWNER/REPO guidance.\nlocal_preference: keep-this\n"
    chooser = tmp_path / ".github/ISSUE_TEMPLATE/config.yml"
    chooser.parent.mkdir(parents=True)
    chooser.write_bytes((prefix + section + suffix).replace("\n", eol).encode())
    enabled = placeholder_helper.build_replacement_context(
        repository="synthetic/chooser",
        security_contact="ops@example.invalid",
        discussions_policy="enabled",
    )
    disabled = placeholder_helper.build_replacement_context(
        repository="synthetic/chooser",
        security_contact="ops@example.invalid",
        discussions_policy="disabled",
    )

    assert placeholder_helper.replace_placeholders(tmp_path, enabled)
    active = chooser.read_bytes()
    link = contact_link_by_name(load_yaml(chooser), "Questions & Discussions")
    assert link["url"] == "https://github.com/synthetic/chooser/discussions"
    assert active.startswith(prefix.replace("\n", eol).encode())
    assert active.endswith(suffix.replace("\n", eol).encode())
    assert not placeholder_helper.replace_placeholders(tmp_path, enabled)
    assert chooser.read_bytes() == active

    assert placeholder_helper.replace_placeholders(tmp_path, disabled)
    inactive = chooser.read_bytes()
    assert b"Discussions policy: disabled" in inactive
    assert b"https://github.com/synthetic/chooser/discussions" not in inactive
    assert not placeholder_helper.replace_placeholders(tmp_path, disabled)
    assert chooser.read_bytes() == inactive
    assert placeholder_helper.replace_placeholders(tmp_path, enabled)
    assert chooser.read_bytes() == active


@pytest.mark.parametrize("value", ["null", "[]", "!!null", "&links"])
def test_chooser_fallback_does_not_rewrite_an_explicit_empty_value(value: str, caplog: Any) -> None:
    """The empty-list fallback does not treat authored YAML values as unowned comments."""
    lines = (
        "blank_issues_enabled: true # adopter preference",
        f"contact_links: {value}",
        placeholder_helper.CONFIG_SECTION_RULE,
        placeholder_helper.CONFIG_DISCUSSIONS_TITLE,
        placeholder_helper.CONFIG_SECTION_RULE,
        placeholder_helper.CONFIG_DISCUSSIONS_SHORT_EXAMPLE,
        "local_preference: keep-this",
        "",
    )
    text = "\n".join(lines)
    enabled = placeholder_helper.build_replacement_context(discussions_policy="enabled")

    assert placeholder_helper.replace_config_discussions_block(text, enabled) == (text, 0)
    assert "inside a writable contact_links list" in caplog.text


@pytest.mark.parametrize(
    "mapping",
    [
        "  contact_links: []",
        "{contact_links: []}",
    ],
)
def test_chooser_warns_for_declared_empty_list_in_other_root_layouts(
    caplog: Any, mapping: str
) -> None:
    """Key presence comes from the YAML source reader across legal root layouts."""
    text = "\n".join(
        (
            mapping,
            placeholder_helper.CONFIG_SECTION_RULE,
            placeholder_helper.CONFIG_DISCUSSIONS_TITLE,
            placeholder_helper.CONFIG_SECTION_RULE,
            placeholder_helper.CONFIG_DISCUSSIONS_SHORT_EXAMPLE,
        )
    )
    context = placeholder_helper.build_replacement_context(discussions_policy="enabled")

    assert placeholder_helper.replace_config_discussions_block(text, context) == (text, 0)
    assert "inside a writable contact_links list" in caplog.text


@pytest.mark.parametrize("phase", ["compose", "parse"])
def test_chooser_translates_parser_recursion_before_any_write(
    tmp_path: Path, monkeypatch: Any, phase: str
) -> None:
    """A parser failure produces the same file-specific refusal from either phase."""
    relative = ".github/ISSUE_TEMPLATE/config.yml"
    fixture = "\n".join(
        (
            "blank_issues_enabled: true # local preference",
            "contact_links:",
            placeholder_helper.CONFIG_SECTION_RULE,
            placeholder_helper.CONFIG_DISCUSSIONS_TITLE,
            placeholder_helper.CONFIG_SECTION_RULE,
            placeholder_helper.CONFIG_DISCUSSIONS_SHORT_EXAMPLE,
            "",
        )
    )
    chooser = write_file(tmp_path / relative, fixture)
    other = write_file(tmp_path / "README.md", "https://github.com/OWNER/REPO\n")
    originals = chooser.read_bytes(), other.read_bytes()
    context = build_context(discussions_policy="enabled")

    def fail_parse(*_args: object, **_kwargs: object) -> object:
        raise RecursionError("simulated reader failure")

    monkeypatch.setattr(yaml, phase, fail_parse)
    with pytest.raises(
        placeholder_helper.PlaceholderError, match="config.yml: cannot read a deeply nested chooser"
    ) as caught:
        placeholder_helper.replace_placeholders(tmp_path, context)

    assert isinstance(caught.value.__cause__, RecursionError)
    assert (chooser.read_bytes(), other.read_bytes()) == originals


@pytest.mark.parametrize("eol", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_empty_chooser_standalone_deferred_keeps_no_final_line_break(
    monkeypatch: Any, eol: str
) -> None:
    """The standalone reader can apply deferred policies to an empty contact list."""
    monkeypatch.setitem(sys.modules, "yaml", None)
    text = eol.join(
        (
            "blank_issues_enabled: true",
            "contact_links:",
            placeholder_helper.CONFIG_SECTION_RULE,
            placeholder_helper.CONFIG_DISCUSSIONS_TITLE,
            placeholder_helper.CONFIG_SECTION_RULE,
        )
    )
    with_link = placeholder_helper.build_replacement_context(
        repository="fixture/sample",
        security_contact="ops@example.invalid",
        discussions_policy="deferred-planned-render",
        collaboration_policy_follow_up_status="Approve the discussion settings later.",
    )
    without_link = placeholder_helper.build_replacement_context(
        repository="fixture/sample",
        security_contact="ops@example.invalid",
        discussions_policy="deferred-not-rendered",
        collaboration_policy_follow_up_status="Confirm the disabled discussions settings.",
    )

    active, count = placeholder_helper.replace_config_discussions_block(text, with_link)
    assert count == 1 and "/discussions" in active
    assert not active.endswith(("\n", "\r"))
    assert placeholder_helper.CONFIG_DISCUSSIONS_STATUS_FINGERPRINT in active
    assert placeholder_helper.replace_config_discussions_block(active, with_link) == (active, 0)

    inactive, count = placeholder_helper.replace_config_discussions_block(active, without_link)
    assert count == 1 and "/discussions" not in inactive
    assert not inactive.endswith(("\n", "\r"))
    assert "Confirm the disabled discussions settings." in inactive
    assert placeholder_helper.replace_config_discussions_block(inactive, with_link) == (active, 1)


def test_empty_chooser_disallows_managed_lookalike_in_next_root_scalar() -> None:
    """A following scalar never becomes part of the empty chooser block."""
    lines = (
        "blank_issues_enabled: true # adopter preference",
        "contact_links:",
        "local_preference: |",
        placeholder_helper.CONFIG_SECTION_RULE,
        placeholder_helper.CONFIG_DISCUSSIONS_TITLE,
        placeholder_helper.CONFIG_SECTION_RULE,
        placeholder_helper.CONFIG_DISCUSSIONS_SHORT_EXAMPLE,
        "",
    )
    text = "\n".join(lines)
    enabled = placeholder_helper.build_replacement_context(discussions_policy="enabled")

    assert placeholder_helper.replace_config_discussions_block(text, enabled) == (text, 0)


def chooser_source_for_reader(source: str, standalone: bool, monkeypatch: Any) -> tuple[str, str]:
    """Build ordinary input that proves which of the two real chooser readers is used."""
    root_setting = "blank_issues_enabled: true\n"
    assert source.count(root_setting) == 1
    if standalone:
        assert placeholder_helper.flat_config_contact_list(source.splitlines())[1] is not None
        monkeypatch.setitem(sys.modules, "yaml", None)
    else:
        annotated_setting = "blank_issues_enabled: true # Retain this fixture setting\n"
        source = source.replace(root_setting, annotated_setting, 1)
        root_setting = annotated_setting
        rows = source.splitlines()
        assert placeholder_helper.flat_config_contact_list(rows)[1] is None
        assert placeholder_helper.config_contact_list(source, rows)[1] is not None
    return source, root_setting


@pytest.mark.upstream_template_only
@pytest.mark.parametrize(
    "policy", ["enabled", "disabled", "deferred-planned-render", "deferred-not-rendered"]
)
@pytest.mark.parametrize("eol", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize(
    "example_mode", ["commented-stock", "activated-stock", "activated-expanded"]
)
@pytest.mark.parametrize("standalone", [False, True], ids=["composed", "standalone"])
@pytest.mark.parametrize("tail", ["terminated", "unterminated", "local-entry"])
def test_discussions_removes_only_the_proven_stock_separator(
    monkeypatch: Any, policy: str, eol: str, example_mode: str, standalone: bool, tail: str
) -> None:
    """The whole shipped stock interval proves one separator and both file endings remain usable."""
    path = REPO_ROOT / ".github/ISSUE_TEMPLATE/config.yml"
    stock = read_file(path)
    if example_mode.startswith("activated"):
        example = placeholder_helper.CONFIG_DISCUSSIONS_TEMPLATE_EXAMPLE
        active_example = "\n".join(row.replace("  # ", "  ", 1) for row in example.splitlines())
        assert stock.count(example) == 1
        if example_mode == "activated-expanded":
            active_example = active_example.replace(
                "https://github.com/OWNER/REPO", "https://github.com/octo/widget"
            )
        stock = stock.replace(example, active_example, 1)
    local = "\n  - name: Extra help\n    url: https://example.invalid/help\n    about: Keep this entry.\n"
    if tail == "local-entry":
        stock += local
    elif tail == "unterminated":
        stock = stock.removesuffix("\n")
    stock, root_setting = chooser_source_for_reader(stock, standalone, monkeypatch)
    context = build_context(
        discussions_policy=policy,
        collaboration_policy_follow_up_status=(
            "Review the fixture choice later." if policy.startswith("deferred") else None
        ),
    )

    rendered, count = placeholder_helper.replace_config_discussions_block(
        stock.replace("\n", eol), context
    )

    assert count == 1
    assert "SUPPORT / FAQ LINK" not in rendered
    assert root_setting.replace("\n", eol) in rendered.splitlines(keepends=True)
    assert eol * 3 not in rendered
    if tail == "local-entry":
        assert rendered.endswith(local.replace("\n", eol))
    elif tail == "unterminated":
        assert not rendered.endswith(("\n", "\r"))
    else:
        assert rendered.endswith(eol) and not rendered.endswith(eol * 2)
    assert placeholder_helper.replace_config_discussions_block(rendered, context) == (rendered, 0)


@pytest.mark.upstream_template_only
@pytest.mark.parametrize("eol", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("case", ["local-comment", "extra-blank", "generated-policy"])
@pytest.mark.parametrize("standalone", [False, True], ids=["composed", "standalone"])
def test_discussions_does_not_normalize_unproved_separators(
    monkeypatch: Any, eol: str, case: str, standalone: bool
) -> None:
    """A removable Support span alone cannot prove ownership of earlier bytes."""
    stock = read_file(REPO_ROOT / ".github/ISSUE_TEMPLATE/config.yml")
    support = placeholder_helper.CONFIG_SUPPORT_TEMPLATE
    assert stock.endswith(support + "\n")
    prefix = stock.removesuffix(support + "\n")
    context = build_context(discussions_policy="enabled")
    if case == "local-comment":
        local = "  # Keep this adopter comment.\n"
        source = prefix + local + support
        preserved_tail = local
    elif case == "extra-blank":
        source = prefix + "\n" + support
        preserved_tail = "\n\n\n"
    else:
        original_policy = build_context(discussions_policy="disabled")
        header = "\n".join(
            (placeholder_helper.CONFIG_SECTION_RULE, placeholder_helper.CONFIG_DISCUSSIONS_TITLE)
        )
        generated = placeholder_helper.build_config_discussions_block(original_policy)
        offset = prefix.index(header)
        source = prefix[:offset] + generated + "\n" + support + "\n"
        preserved_tail = "\n\n"

    source, root_setting = chooser_source_for_reader(source, standalone, monkeypatch)
    rendered, count = placeholder_helper.replace_config_discussions_block(
        source.replace("\n", eol), context
    )

    assert count == 1 and "SUPPORT / FAQ LINK" not in rendered
    assert root_setting.replace("\n", eol) in rendered.splitlines(keepends=True)
    assert rendered.endswith(preserved_tail.replace("\n", eol))
    assert placeholder_helper.replace_config_discussions_block(rendered, context) == (rendered, 0)


def test_replace_config_discussions_block_preserves_trailing_content() -> None:
    """Rendering the Discussions policy keeps contact-link content after Support/FAQ."""
    text = (
        "contact_links:\n"
        "  # =============================================================================\n"
        "  # DISCUSSIONS LINK (OPTIONAL)\n"
        "  # =============================================================================\n"
        "  # CUSTOMIZE: Uncomment to enable Discussions.\n"
        "  # - name: Questions & Discussions\n"
        "  #   url: https://github.com/OWNER/REPO/discussions\n"
        "\n"
        "  # =============================================================================\n"
        "  # SUPPORT / FAQ LINK (OPTIONAL)\n"
        "  # =============================================================================\n"
        "  # - name: Support / FAQ\n"
        "  #   url: https://github.com/OWNER/REPO#support\n"
        "\n"
        "  # =============================================================================\n"
        "  # ENTERPRISE SUPPORT LINK\n"
        "  # =============================================================================\n"
        "  - name: Enterprise Support\n"
        "    url: https://github.com/OWNER/REPO/enterprise\n"
    )
    context = placeholder_helper.build_replacement_context(discussions_policy="disabled")

    rendered, count = placeholder_helper.replace_config_discussions_block(text, context)

    assert count == 1
    assert "SUPPORT / FAQ LINK" not in rendered
    assert "/discussions" not in rendered
    assert "Discussions policy: disabled" in rendered
    # Content after the superseded Support/FAQ section must be preserved verbatim.
    assert "# ENTERPRISE SUPPORT LINK" in rendered
    assert "name: Enterprise Support" in rendered
    assert rendered.endswith(
        "  - name: Enterprise Support\n    url: https://github.com/OWNER/REPO/enterprise\n"
    )


@pytest.mark.upstream_template_only
@pytest.mark.parametrize("keep_stock_support", [False, True])
@pytest.mark.parametrize("activate_template_link", [False, True])
def test_discussions_policy_keeps_adopter_entries_and_repeats(
    tmp_path: Path, keep_stock_support: bool, activate_template_link: bool
) -> None:
    """Updating stock notes and links neither duplicates nor drops other chooser entries."""
    relative = ".github/ISSUE_TEMPLATE/config.yml"
    template = (REPO_ROOT / relative).read_bytes()
    optional_support = template.index(
        b"  # =============================================================================\n"
        b"  # SUPPORT / FAQ LINK (OPTIONAL)\n"
    )
    before_support = template[:optional_support]
    if activate_template_link:
        before_support = before_support.replace(
            "  # - name: 💬 Questions & Discussions\n".encode(),
            "  - name: 💬 Questions & Discussions\n".encode(),
        ).replace(
            b"  #   url: https://github.com/OWNER/REPO/discussions\n"
            b"  #   about: Ask questions and discuss ideas (not for bug reports)\n",
            b"    url: https://github.com/OWNER/REPO/discussions\n"
            b"    about: Ask questions and discuss ideas (not for bug reports)\n",
        )
    local = (
        b"  # Local Support / FAQ section with a retained active link.\n"
        b"  - name: Support / FAQ\n"
        b"    url: https://example.invalid/help\n"
        b"    about: Get help from our support team.\n"
        b"    local_settings:\n"
        b"      available: true\n\n"
    )
    tail = b"# Independent local field.\nlocal_notice: Keep this line.\n"
    original = before_support + local + (template[optional_support:] if keep_stock_support else b"")
    config = tmp_path / relative
    config.parent.mkdir(parents=True)
    config.write_bytes((original + tail).replace(b"\n", b"\r\n"))
    context = build_context(
        repository="team/tool",
        github_host="git.example.invalid",
        discussions_policy="enabled",
    )

    assert placeholder_helper.replace_placeholders(tmp_path, context)
    first = config.read_bytes()

    discussions = contact_link_by_name(load_yaml(config), "Questions & Discussions")
    assert discussions["url"] == "https://git.example.invalid/team/tool/discussions"
    assert first.count(b"/discussions\r\n") == 1
    assert b"# SUPPORT / FAQ LINK (OPTIONAL)" not in first
    assert local.replace(b"\n", b"\r\n") in first
    assert first.endswith(tail.replace(b"\n", b"\r\n"))
    assert b"\n" not in first.replace(b"\r\n", b"")
    assert not placeholder_helper.replace_placeholders(tmp_path, context)
    assert config.read_bytes() == first


@pytest.mark.parametrize("with_local_entry", [False, True])
def test_discussions_policy_replaces_prior_duplicates_then_disables(
    tmp_path: Path, with_local_entry: bool
) -> None:
    """Known generated duplicates are rewritten once across explicit policy transitions."""
    header = (
        "contact_links:\n"
        "  # =============================================================================\n"
        "  # DISCUSSIONS LINK (OPTIONAL)\n"
        "  # =============================================================================\n"
        "  # Template-sync Discussions policy: enabled.\n"
    )
    entry = (
        "  - name: Questions & Discussions\n"
        "    url: https://github.com/octo/widget/discussions\n"
        "    about: Ask questions and discuss ideas (not for bug reports)\n"
    )
    suffix = (
        "\n  # Team contact stays through each transition.\n"
        "  - name: Team handbook\n"
        "    url: https://example.invalid/guide\n"
        "    about: Read the handbook.\n"
    )
    local_note = "  # Our team maintains this chooser.\n"
    local_entry = (
        "  - name: Incident handbook\n"
        "    url: https://example.invalid/incident\n"
        "    local_settings:\n"
        "      contact: maintainer\n"
        if with_local_entry
        else ""
    )
    config = write_file(
        tmp_path / ".github/ISSUE_TEMPLATE/config.yml",
        header + local_entry + entry + local_note + entry + suffix,
    )
    for policy, count in (("enabled", 1), ("disabled", 0)):
        context = build_context(discussions_policy=policy)
        assert placeholder_helper.replace_placeholders(tmp_path, context)
        data = config.read_bytes()
        assert data.count(b"- name: Questions & Discussions") == count
        assert local_note.strip().encode() in data
        if with_local_entry:
            local = contact_link_by_name(load_yaml(config), "Incident handbook")
            assert local["local_settings"] == {"contact": "maintainer"}
            assert local_entry.replace("\n", "\r\n" if b"\r\n" in data else "\n").encode() in data
        assert data.endswith(suffix.replace("\n", "\r\n" if b"\r\n" in data else "\n").encode())
        assert not placeholder_helper.replace_placeholders(tmp_path, context)
        assert config.read_bytes() == data


def test_discussions_policy_warns_for_missing_actual_list(tmp_path: Path, caplog: Any) -> None:
    """A heading in another YAML list cannot authorize a chooser rewrite."""
    source = (
        "local_links:\n"
        "  # =============================================================================\n"
        "  # DISCUSSIONS LINK (OPTIONAL)\n"
        "  # =============================================================================\n"
        "  # Template-sync Discussions policy: disabled.\n"
        "  - name: Team handbook\n"
        "    url: https://example.invalid/guide\n"
        "    about: Read the handbook.\n"
    )
    config = write_file(tmp_path / ".github/ISSUE_TEMPLATE/config.yml", source)
    original = config.read_bytes()

    assert not placeholder_helper.replace_placeholders(
        tmp_path, build_context(discussions_policy="enabled")
    )

    assert config.read_bytes() == original
    assert len(caplog.records) == 1
    assert caplog.records[0].levelname == "WARNING"
    assert "config.yml: required Discussions contact-link section was not found" in caplog.text


def test_discussions_policy_refuses_custom_fields_before_any_write(tmp_path: Path) -> None:
    """Removing a managed-shaped link cannot discard fields from its local adopter."""
    source = (
        "contact_links:\n"
        "  # =============================================================================\n"
        "  # DISCUSSIONS LINK (OPTIONAL)\n"
        "  # =============================================================================\n"
        "  # Template-sync Discussions policy: enabled.\n"
        "  - name: Questions & Discussions\n"
        "    url: https://github.com/octo/widget/discussions\n"
        "    about: Ask questions and discuss ideas (not for bug reports)\n"
        "    local_alert:\n"
        "      tags: [support]\n"
        "      groups:\n"
        "        - recovery: local\n"
    )
    config = write_file(tmp_path / ".github/ISSUE_TEMPLATE/config.yml", source)
    conduct = write_file(
        tmp_path / "CODE_OF_CONDUCT.md",
        "To report a possible violation, contact us via: [INSERT CONTACT METHOD]\n",
    )
    original = {path: path.read_bytes() for path in (config, conduct)}

    with pytest.raises(
        placeholder_helper.PlaceholderError, match="config[.]yml:.*local_alert"
    ) as caught:
        placeholder_helper.replace_placeholders(
            tmp_path, build_context(discussions_policy="disabled")
        )

    for field_name in ("local_alert.tags", "local_alert.groups[0].recovery"):
        assert field_name in str(caught.value)
    assert {path: path.read_bytes() for path in original} == original


@pytest.mark.parametrize(
    "sequence",
    [
        " [\n  {name: Handbook, url: https://example.invalid, about: Keep this}\n]\n",
        "\n- name: Handbook\n  url: https://example.invalid\n  about: Keep this\n",
    ],
    ids=["flow-list", "indentless-list"],
)
def test_discussions_policy_refuses_incompatible_list_shape(tmp_path: Path, sequence: str) -> None:
    """A block-form renderer must not insert invalid YAML into another list shape."""
    heading = (
        "  # =============================================================================\n"
        "  # DISCUSSIONS LINK (OPTIONAL)\n"
        "  # =============================================================================\n"
        "  # Template-sync Discussions policy: disabled.\n"
    )
    index = sequence.index("\n") + 1
    source = "contact_links:" + sequence[:index] + heading + sequence[index:]
    config = write_file(tmp_path / ".github/ISSUE_TEMPLATE/config.yml", source)
    original = config.read_bytes()
    assert as_mapping(load_yaml(config), "test fixture must be valid YAML")["contact_links"]

    with pytest.raises(placeholder_helper.PlaceholderError, match="config[.]yml:.*block list"):
        placeholder_helper.replace_placeholders(
            tmp_path, build_context(discussions_policy="enabled")
        )

    assert config.read_bytes() == original


def test_discussions_follow_up_keeps_a_local_note_across_policy_changes(tmp_path: Path) -> None:
    """Only a verified generated note can remove local-looking legacy continuation rows."""
    status = "Enable Discussions in repository settings."
    local_note = "  #   Local triage notes: keep this sentence.\n"
    source = (
        "contact_links:\n"
        "  # =============================================================================\n"
        "  # DISCUSSIONS LINK (OPTIONAL)\n"
        "  # =============================================================================\n"
        "  # Template-sync Discussions policy: deferred-planned-render.\n"
        "  # Follow-up: _TODO-repo-init.md dependent-file status remains open:\n"
        f"  #   {status}\n"
        f"{local_note}"
        "  - name: Questions & Discussions\n"
        "    url: https://github.com/octo/widget/discussions\n"
        "    about: Ask questions and discuss ideas (not for bug reports)\n"
        "  - name: Handbook\n"
        "    url: https://example.invalid\n"
        "    about: Keep this\n"
    )
    config = write_file(tmp_path / ".github/ISSUE_TEMPLATE/config.yml", source)
    original = config.read_bytes()
    disabled = build_context(discussions_policy="disabled")

    with pytest.raises(placeholder_helper.PlaceholderError, match="cannot verify.*follow-up"):
        placeholder_helper.replace_placeholders(tmp_path, disabled)

    assert config.read_bytes() == original
    deferred = build_context(
        discussions_policy="deferred-planned-render",
        collaboration_policy_follow_up_status=status,
    )
    placeholder_helper.replace_placeholders(tmp_path, deferred)
    assert "follow-up SHA-256:" in read_file(config)
    assert local_note in read_file(config)
    assert not placeholder_helper.replace_placeholders(tmp_path, deferred)

    placeholder_helper.replace_placeholders(tmp_path, disabled)
    result = read_file(config)
    assert status not in result
    assert local_note in result
    assert "/discussions" not in result
    assert "- name: Handbook" in result


@pytest.mark.upstream_template_only
def test_standalone_chooser_updates_historical_security_and_discussions(tmp_path: Path) -> None:
    """The copied chooser helper can migrate an ordinary file without site packages."""
    script = _copy_standalone_placeholder_tool(tmp_path / "installed")
    relative = ".github/ISSUE_TEMPLATE/config.yml"
    template = (REPO_ROOT / relative).read_bytes().decode("utf-8")
    heading = template.index(CHOOSER_SECURITY_HEADING)
    discussions = template.index("  # DISCUSSIONS LINK (OPTIONAL)\n", heading)
    separator = (
        "  # =============================================================================\n"
    )
    start_discussions = template.rindex(separator, heading, discussions)
    legacy = old_chooser_security_entry("https://github.com/OWNER/REPO", "both")
    root = tmp_path / "adopter"
    config = write_file(
        root / relative, template[:heading] + legacy + "\n" + template[start_discussions:]
    )
    command = [
        sys.executable,
        "-S",
        "-B",
        "-X",
        "utf8",
        str(script),
        "replace",
        "--repo-root",
        str(root),
        "--repository",
        "octo/widget",
        "--security-reporting-mode",
        "contact-only",
        "--security-contact",
        "security@example.invalid",
        "--discussions-policy",
        "enabled",
    ]
    result = subprocess.run(command, capture_output=True, text=True, check=False, encoding="utf-8")
    assert result.returncode == 0, result.stderr
    first = config.read_bytes()
    assert b"https://github.com/octo/widget/blob/HEAD/SECURITY.md" in first
    assert b"/security/advisories/new" not in first
    assert first.count(b"https://github.com/octo/widget/discussions") == 1

    repeated = subprocess.run(
        command, capture_output=True, text=True, check=False, encoding="utf-8"
    )
    assert repeated.returncode == 0, repeated.stderr
    assert not repeated.stderr
    assert config.read_bytes() == first


def test_collaboration_policy_validates_custom_labels_and_deferred_status() -> None:
    """Invalid collaboration policy combinations fail before rendering."""
    with pytest.raises(placeholder_helper.PlaceholderError) as custom_exc:
        placeholder_helper.build_replacement_context(issue_label_policy="custom")
    assert "--issue-label-policy custom requires" in str(custom_exc.value)

    with pytest.raises(placeholder_helper.PlaceholderError) as follow_up_exc:
        placeholder_helper.build_replacement_context(
            discussions_policy="deferred-planned-render",
        )
    assert "--collaboration-policy-follow-up-status is required" in str(follow_up_exc.value)


@pytest.mark.parametrize(
    ("mode_args", "expected_fragment"),
    [
        pytest.param(
            ["--security-reporting-mode", "github-private-only"],
            "/blob/HEAD/SECURITY.md",
            id="github-private-only",
        ),
        pytest.param(
            [
                "--security-reporting-mode",
                "contact-only",
                "--security-contact",
                "security@example.com",
            ],
            "/blob/HEAD/SECURITY.md",
            id="contact-only",
        ),
        pytest.param(
            ["--security-reporting-mode", "both", "--security-contact", "security@example.com"],
            "/blob/HEAD/SECURITY.md",
            id="both",
        ),
    ],
)
@pytest.mark.upstream_template_only
def test_security_reporting_modes_preserve_github_host_override(
    tmp_path: Path,
    mode_args: list[str],
    expected_fragment: str,
) -> None:
    """GHES host substitution works for every security reporting mode."""
    copy_security_reporting_fixture(tmp_path)

    result = placeholder_helper.main(
        [
            "replace",
            "--repo-root",
            str(tmp_path),
            "--repository",
            "octo/widget",
            "--github-host",
            "github.company.com",
            "--conduct-contact",
            "conduct@example.com",
            *mode_args,
        ]
    )

    assert result == 0
    config = load_yaml(tmp_path / ".github" / "ISSUE_TEMPLATE" / "config.yml")
    contact_link = security_contact_link(config)
    assert contact_link["url"] == f"https://github.company.com/octo/widget{expected_fragment}"
    for relative_path in (
        "SECURITY.md",
        ".github/ISSUE_TEMPLATE/config.yml",
        ".github/ISSUE_TEMPLATE/bug_report.yml",
    ):
        text = read_file(tmp_path / relative_path)
        assert "https://github.com/octo/widget" not in text
    assert placeholder_helper.scan_repository(tmp_path, repository="octo/widget") == ()


@pytest.mark.upstream_template_only
def test_github_private_only_requires_conduct_contact_when_code_of_conduct_retained(
    tmp_path: Path,
    capsys: Any,
) -> None:
    """A missing security contact is not silently reused for Code of Conduct contact."""
    copy_security_reporting_fixture(tmp_path)

    result = placeholder_helper.main(
        [
            "replace",
            "--repo-root",
            str(tmp_path),
            "--repository",
            "octo/widget",
            "--security-reporting-mode",
            "github-private-only",
        ]
    )

    captured = capsys.readouterr()
    assert result == 1
    assert "CODE_OF_CONDUCT.md contains [INSERT CONTACT METHOD]" in captured.err


@pytest.mark.parametrize(
    "argv",
    [
        ["replace", "--repository", "octo/widget", "--security-contact", ""],
        [
            "replace",
            "--repository",
            "octo/widget",
            "--security-contact",
            "security@example.com",
            "--github-host",
            "https://github.company.com",
        ],
    ],
)
def test_cli_rejects_empty_or_unsafe_values(
    tmp_path: Path,
    argv: list[str],
    capsys: Any,
) -> None:
    """The CLI rejects empty required values and unsafe host overrides."""
    result = placeholder_helper.main([*argv, "--repo-root", str(tmp_path)])

    captured = capsys.readouterr()
    assert result == 1
    assert captured.err.startswith("ERROR:")


def test_url_replacement_does_not_rewrite_unapproved_longer_urls(tmp_path: Path) -> None:
    """The bare https://github.com/OWNER/REPO placeholder must not prefix-rewrite longer URLs."""
    write_file(
        tmp_path / "CONTRIBUTING.md",
        "\n".join(
            [
                "Issues: https://github.com/OWNER/REPO/issues",
                "Other: https://github.com/OWNER/REPO/contributions",
                "Stars: https://github.com/OWNER/REPO/stargazers",
            ]
        )
        + "\n",
    )

    placeholder_helper.replace_placeholders(repo_root=tmp_path, context=build_context())

    text = read_file(tmp_path / "CONTRIBUTING.md")
    assert "https://github.com/octo/widget/issues" in text
    assert "https://github.com/OWNER/REPO/contributions" in text
    assert "https://github.com/OWNER/REPO/stargazers" in text


def test_replace_placeholders_does_not_rewrite_unchanged_files(tmp_path: Path) -> None:
    """Files without any approved-placeholder replacements keep their original mtime."""
    unchanged = write_file(
        tmp_path / "CODE_OF_CONDUCT.md",
        "Contact: conduct@already-replaced.example\n",
    )
    changed = write_file(
        tmp_path / "CONTRIBUTING.md",
        "git clone https://github.com/OWNER/REPO.git\n",
    )
    import os

    old_mtime_ns = 1700000000_000000000
    os.utime(unchanged, ns=(old_mtime_ns, old_mtime_ns))
    os.utime(changed, ns=(old_mtime_ns, old_mtime_ns))

    placeholder_helper.replace_placeholders(repo_root=tmp_path, context=build_context())

    assert unchanged.stat().st_mtime_ns == old_mtime_ns
    assert changed.stat().st_mtime_ns != old_mtime_ns
    assert "octo/widget" in read_file(changed)
    assert read_file(unchanged) == "Contact: conduct@already-replaced.example\n"


def test_owner_repo_token_does_not_replace_prefix_of_longer_token(tmp_path: Path) -> None:
    """OWNER/REPO must not match when it is a prefix of a longer repo-name token."""
    write_file(
        tmp_path / "CONTRIBUTING.md",
        "\n".join(
            [
                "Mirror to OWNER/REPOSITORY for archival.",
                "Mirror to OWNER/REPORT for archival.",
                "Mirror to OWNER/REPO_TEST for archival.",
                "Mirror to OWNER/REPO-TEST for archival.",
                "Mirror to OWNER/REPO123 for archival.",
                "Replace OWNER/REPO. End of sentence.",
                "Standalone OWNER/REPO works.",
            ]
        )
        + "\n",
    )

    placeholder_helper.replace_placeholders(repo_root=tmp_path, context=build_context())

    text = read_file(tmp_path / "CONTRIBUTING.md")
    assert "OWNER/REPOSITORY" in text
    assert "OWNER/REPORT" in text
    assert "OWNER/REPO_TEST" in text
    assert "OWNER/REPO-TEST" in text
    assert "OWNER/REPO123" in text
    assert "Replace octo/widget. End of sentence." in text
    assert "Standalone octo/widget works." in text


def test_resolve_repo_path_rejects_symlinked_allowlisted_file(tmp_path: Path) -> None:
    """An allowlisted path that is itself a symlink is rejected before resolution."""
    target = tmp_path / "real_codeowners"
    target.write_text("* @real\n", encoding="utf-8")
    link = tmp_path / ".github" / "CODEOWNERS"
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError) as error:
        pytest.skip(f"symlink creation not supported in this environment: {error}")

    with pytest.raises(placeholder_helper.PlaceholderError, match="must not traverse a symlink"):
        placeholder_helper.resolve_repo_path(tmp_path, ".github/CODEOWNERS")


def test_resolve_repo_path_rejects_symlinked_parent_directory(tmp_path: Path) -> None:
    """An allowlisted path whose parent is a symlink is rejected before resolution."""
    real_dir = tmp_path / "real_dot_github"
    real_dir.mkdir()
    (real_dir / "CODEOWNERS").write_text("* @real\n", encoding="utf-8")
    try:
        (tmp_path / ".github").symlink_to(real_dir)
    except (OSError, NotImplementedError) as error:
        pytest.skip(f"symlink creation not supported in this environment: {error}")

    with pytest.raises(placeholder_helper.PlaceholderError, match="must not traverse a symlink"):
        placeholder_helper.resolve_repo_path(tmp_path, ".github/CODEOWNERS")


@pytest.mark.upstream_template_only
@pytest.mark.parametrize("noncanonical", ["<owner>/<repo>", "<OWNER>/<REPO>", "your-org/your-repo"])
def test_live_yaml_placeholders_are_canonical_and_replaced(
    tmp_path: Path, noncanonical: str
) -> None:
    """Reject alternate live URL tokens without interpreting schematic documentation as config."""
    import re

    def assert_live_urls(document: dict[str, Any]) -> None:
        values = [item["url"] for item in document.get("contact_links", [])]
        values.extend(
            item["attributes"]["value"]
            for item in document.get("body", [])
            if item.get("type") == "markdown"
        )
        assert values
        for value in values:
            assert not re.search(
                r"https://[^/\s]+/(?:<owner>/<repo>|<OWNER>/<REPO>|your-org/your-repo)(?:/|$)",
                value,
            )

    for relative in (".github/ISSUE_TEMPLATE/config.yml", ".github/ISSUE_TEMPLATE/bug_report.yml"):
        source = read_file(REPO_ROOT / relative)
        document = yaml.safe_load(source)
        assert_live_urls(document)
        assert "https://github.com/OWNER/REPO/" in source
        invalid = source.replace(
            "https://github.com/OWNER/REPO/", f"https://github.com/{noncanonical}/"
        )
        with pytest.raises(AssertionError):
            assert_live_urls(yaml.safe_load(invalid))
        write_file(tmp_path / relative, source)
    schematic = "Schematic upstream URL: https://github.com/<owner>/<repo>/releases/latest\n"
    write_file(tmp_path / "docs/schematic.md", schematic)
    placeholder_helper.replace_placeholders(repo_root=tmp_path, context=build_context())
    for relative in (".github/ISSUE_TEMPLATE/config.yml", ".github/ISSUE_TEMPLATE/bug_report.yml"):
        rendered = read_file(tmp_path / relative)
        assert "https://github.com/OWNER/REPO/" not in rendered
        assert "https://github.com/octo/widget/" in rendered
    assert read_file(tmp_path / "docs/schematic.md") == schematic
    # The existing live manifest loader also refuses redefining the canonical token.
    manifest = json.loads(read_file(REPO_ROOT / ".github/template-placeholders.json"))
    token = next(
        token for token in manifest["tokens"] if token["replacementStyle"] == "owner-repo-token"
    )
    token["placeholder"] = noncanonical
    schema = json.loads(read_file(REPO_ROOT / "schemas/template-placeholders.schema.json"))
    with pytest.raises(placeholder_helper.PlaceholderError, match="OWNER/REPO.*was expected"):
        placeholder_helper.validate_placeholder_manifest(manifest, schema=schema)


@pytest.mark.parametrize("reader", ["classification", "args"])
@pytest.mark.parametrize(
    "text",
    [
        "key: one\nkey: two\n",
        "outer: {key: one, key: two}\n",
        "rows: [{key: one, key: two}]\n",
        "base: &base {key: one, key: two}\nmerged: {<<: *base}\n",
        "base: &base {key: one}\nmerged: {<<: *base, <<: *base}\n",
        "true: one\n1: two\n",
        "key: one\n'key': one\n",
    ],
)
def test_yaml_readers_reject_duplicate_explicit_keys(
    tmp_path: Path, reader: str, text: str
) -> None:
    """Both public YAML readers reject ambiguity before classification."""
    path = write_file(tmp_path / "operator.yml", text)
    with pytest.raises(placeholder_helper.PlaceholderError, match="duplicate explicit mapping key"):
        if reader == "classification":
            placeholder_helper.load_yaml_mapping(path, "operator.yml")
        else:
            placeholder_helper.load_yaml_args_file(path)


@pytest.mark.parametrize("reader", ["classification", "args"])
def test_yaml_readers_preserve_merge_alias_and_scalar_key_semantics(
    tmp_path: Path, reader: str
) -> None:
    """Original-key checks distinguish inherited overrides and reused aliases."""
    path = write_file(
        tmp_path / "operator.yml",
        "\ufeffbase: &base {key: inherited}\n"
        "other: &other {key: later, extra: yes}\n"
        "override: &override {<<: *base, key: explicit}\n"
        "reuse: {<<: *override}\n"
        "sequence: {<<: [*base, *other]}\n"
        "nested: {<<: {<<: {1: number, '1': text}}}\n"
        "literal: {'<<': literal, =: equals}\n",
    )
    if reader == "classification":
        result = placeholder_helper.load_yaml_mapping(path, "operator.yml")
    else:
        result = placeholder_helper.load_yaml_args_file(path)
    assert result["override"] == {"key": "explicit"}
    assert result["reuse"] == {"key": "explicit"}
    assert result["sequence"] == {"key": "inherited", "extra": True}
    assert list(result["nested"].items()) == [(1, "number"), ("1", "text")]
    assert result["literal"] == {"<<": "literal", "=": "equals"}


@pytest.mark.parametrize("reader", ["classification", "args"])
@pytest.mark.parametrize("reverse", [False, True])
def test_yaml_readers_keep_first_source_value_for_shared_aliased_key(
    tmp_path: Path, reader: str, reverse: bool
) -> None:
    """Both standalone routes preserve precedence when source key nodes are shared."""
    sources = "*second, *first" if reverse else "*first, *second"
    path = write_file(
        tmp_path / "operator.yml",
        "key: &key setting\n"
        "first: &first {*key : first}\n"
        "second: &second {*key : second}\n"
        f"result: {{<<: [{sources}]}}\n",
    )
    if reader == "classification":
        result = placeholder_helper.load_yaml_mapping(path, "operator.yml")
    else:
        result = placeholder_helper.load_yaml_args_file(path)
    assert result["first"] == {"setting": "first"}
    assert result["second"] == {"setting": "second"}
    assert result["result"] == {"setting": "second" if reverse else "first"}


def test_standalone_merge_refuses_malformed_discarded_source() -> None:
    """The standalone compatibility block preserves its permissive source check."""

    # Public routes reject duplicate directives separately. Exercise this retained
    # block's permissive policy directly so that rejection cannot mask a regression.
    def load(text: str) -> object:
        return placeholder_helper._load_yaml_with_merge_compatibility(
            text, yaml, yaml.SafeLoader, dependency_error=placeholder_helper.PlaceholderError
        )

    assert load("settings: {<<: {label: final}}\n") == {"settings": {"label": "final"}}
    with pytest.raises(yaml.constructor.ConstructorError, match="expected a mapping.*scalar"):
        load("settings: {<<: [ordinary], <<: {label: final}}\n")


@pytest.mark.parametrize("text", ["key: !unknown value\n", "? [a, b]\n: value\n", "[", "[]"])
def test_yaml_reader_preserves_invalid_input_failures(tmp_path: Path, text: str) -> None:
    """Unsafe tags, nonhashable keys and malformed shapes remain domain failures."""
    path = write_file(tmp_path / "operator.yml", text)
    with pytest.raises(placeholder_helper.PlaceholderError):
        placeholder_helper.load_yaml_args_file(path)


def _copy_standalone_placeholder_tool(root: Path) -> Path:
    """Copy only the baseline helper and its retained placeholder manifest."""
    for relative in (
        ".github/scripts/replace-template-placeholders.py",
        ".github/scripts/fixed_input_spelling.py",
        ".github/template-placeholders.json",
        "schemas/template-placeholders.schema.json",
    ):
        destination = root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO_ROOT / relative, destination)
    assert not (root / ".template-sync").exists()
    assert not (root / ".github/scripts/instruction_contract_support.py").exists()
    return root / ".github/scripts/replace-template-placeholders.py"


def _classification_manifest_fixture(root: Path) -> Path:
    """Declare fixed module ownership without needing retained sync source files."""
    return write_file(
        root / "external-manifest.yml",
        "template_manifest:\n  modules:\n    - name: baseline\n    - name: github-actions\n"
        "  path_mappings:\n    - pattern: '**'\n      requires_all: [baseline]\n",
    )


@pytest.mark.parametrize("source", ["marker", "args"])
@pytest.mark.parametrize("mutate", [False, True])
def test_native_placeholder_duplicate_yaml_guard(tmp_path: Path, source: str, mutate: bool) -> None:
    """Native failure depends on the guard, not another schema or lint gate."""
    script = _copy_standalone_placeholder_tool(tmp_path / "installed")
    if mutate:
        text = read_file(script)
        guard = (
            "return _load_yaml_with_merge_compatibility(\n"
            "        text, yaml_module, UniqueKeySafeLoader, dependency_error=PlaceholderError\n"
            "    )"
        )
        assert text.count(guard) == 1
        write_file(script, text.replace(guard, "return yaml_module.safe_load(text)"))
    target = tmp_path / "target"
    write_file(target / "CONTRIBUTING.md", "See OWNER/REPO.\n")
    arguments = ["--scan-mode", "retained-hard"]
    if source == "marker":
        write_file(
            target / ".template-sync/marker.yml",
            "template_sync:\n  included_modules: [baseline]\n"
            "  included_modules: [github-actions]\n",
        )
    else:
        path = write_file(
            tmp_path / "external-args.yml",
            "retained_modules: [baseline]\nretained_modules: [github-actions]\n",
        )
        arguments.extend(["--args-file", str(path)])
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            str(script),
            "scan",
            "--repo-root",
            str(target),
            "--manifest",
            str(_classification_manifest_fixture(tmp_path)),
            *arguments,
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    if mutate:
        assert result.returncode == 0, result.stderr
        assert "pruned-informational" in result.stdout
        with pytest.raises(AssertionError):
            assert result.returncode == 1
    else:
        assert result.returncode == 1, result.stdout
        assert "duplicate explicit mapping key" in result.stderr
        assert "--args-file" in result.stderr if source == "args" else "marker.yml" in result.stderr


def test_baseline_only_placeholder_json_works_without_site_packages(
    tmp_path: Path,
) -> None:
    """JSON/default scans need neither PyYAML nor instruction/sync runtime files."""
    script = _copy_standalone_placeholder_tool(tmp_path / "installed")
    target = tmp_path / "target"
    write_file(target / "README.md", "Ready.\n")
    json_args = write_file(tmp_path / "external.json", '\ufeff{"repository": "octo/widget"}\n')
    command = [
        sys.executable,
        "-S",
        "-B",
        str(script),
        "scan",
        "--repo-root",
        str(target),
    ]
    result = subprocess.run(
        [*command, "--args-file", str(json_args)],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    yaml_args = write_file(tmp_path / "external.yml", "repository: octo/widget\n")
    missing_yaml = subprocess.run(
        [*command, "--args-file", str(yaml_args)],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert missing_yaml.returncode == 1
    assert "YAML --args-file support is unavailable" in missing_yaml.stderr


@pytest.mark.parametrize(
    "text",
    [
        '{"repository":"a/b","repository":"c/d"}',
        '{"metadata":{"name":"one","name":"two"}}',
        '{"repository":"a/b","repos\\u0069tory":"a/b"}',
    ],
)
def test_json_args_reject_duplicate_object_names(tmp_path: Path, text: str) -> None:
    """Repeated decoded names fail before argument/schema interpretation."""
    path = write_file(tmp_path / "external.json", text)
    with pytest.raises(placeholder_helper.PlaceholderError, match="--args-file: duplicate JSON"):
        placeholder_helper.load_json_args_file(path)


def test_json_args_allow_name_reuse_in_separate_objects(tmp_path: Path) -> None:
    """Uniqueness belongs to each object, not the whole document."""
    path = write_file(tmp_path / "external.json", '{"one":{"key":1},"two":{"key":2}}')
    assert placeholder_helper.load_json_args_file(path) == {
        "one": {"key": 1},
        "two": {"key": 2},
    }


@pytest.mark.parametrize("mutate", [False, True])
def test_native_placeholder_duplicate_json_guard(tmp_path: Path, mutate: bool) -> None:
    """Removing only the JSON hook restores the original false success."""
    script = _copy_standalone_placeholder_tool(tmp_path / "installed")
    if mutate:
        text = read_file(script)
        guard = "json.loads(text, object_pairs_hook=unique_object)"
        assert text.count(guard) == 1
        write_file(script, text.replace(guard, "json.loads(text)"))
    target = tmp_path / "target"
    write_file(target / "CONTRIBUTING.md", "See OWNER/REPO.\n")
    path = write_file(
        tmp_path / "external.json",
        '{"retained_modules":["baseline"],"retained_modules":["github-actions"]}',
    )
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            str(script),
            "scan",
            "--repo-root",
            str(target),
            "--manifest",
            str(_classification_manifest_fixture(tmp_path)),
            "--scan-mode",
            "retained-hard",
            "--args-file",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    if mutate:
        assert result.returncode == 0, result.stderr
        assert "pruned-informational" in result.stdout
        with pytest.raises(AssertionError):
            assert result.returncode == 1
    else:
        assert result.returncode == 1, result.stdout
        assert "--args-file: duplicate JSON object key" in result.stderr


@pytest.mark.parametrize("encoding", ["json", "yaml"])
@pytest.mark.parametrize(
    ("module", "override", "expected_exit", "disposition"),
    [
        ("baseline", False, 1, "retained-hard-failure"),
        ("github-actions", False, 0, "pruned-informational"),
        ("github-actions", True, 1, "retained-hard-failure"),
    ],
)
def test_native_placeholder_unique_module_selection_and_cli_precedence(
    tmp_path: Path,
    encoding: str,
    module: str,
    override: bool,
    expected_exit: int,
    disposition: str,
) -> None:
    """Valid external arguments retain pruning and explicit CLI precedence."""
    target = tmp_path / "target"
    write_file(target / "CONTRIBUTING.md", "See OWNER/REPO.\n")
    data = {"retained_modules": [module]}
    text = json.dumps(data) if encoding == "json" else yaml.safe_dump(data)
    path = write_file(tmp_path / f"external.{encoding}", "\ufeff" + text)
    command = [
        sys.executable,
        "-B",
        str(SCRIPT_PATH),
        "scan",
        "--repo-root",
        str(target),
        "--manifest",
        str(_classification_manifest_fixture(tmp_path)),
        "--scan-mode",
        "retained-hard",
        "--args-file",
        str(path),
    ]
    if override:
        command.extend(["--retained-module", "baseline"])
    result = subprocess.run(command, capture_output=True, text=True, check=False, timeout=15)
    assert result.returncode == expected_exit, result.stderr
    assert disposition in result.stdout


def run_placeholder_schema_control(
    root: Path,
    adapter: str,
    *,
    broken_dependency: bool = False,
    missing_import: str | None = None,
    validator_case: str | None = None,
    unsafe_default: bool = False,
    missing_transitive: str | None = None,
    broken_import: str | None = None,
    capture_fallback_debug: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Execute either standalone adapter with a safe public network seam."""
    filename = (
        "replace-template-placeholders.py"
        if adapter == "manifest"
        else "validate-placeholder-schema-examples.py"
    )
    command = (
        ["scan", "--repo-root", str(root / "scan-root")]
        if adapter == "manifest"
        else ["--repo-root", str(root)]
    )
    program = (
        f"import importlib, io, json, logging, runpy, sys, types, urllib.request\n"
        f"if {capture_fallback_debug!r}:\n"
        f"    logger = logging.getLogger('__main__')\n"
        f"    logger.setLevel(logging.DEBUG)\n"
        f"    logger.addHandler(logging.StreamHandler(sys.stdout))\n"
        f"missing_transitive = {missing_transitive!r}\n"
        f"if missing_transitive is not None:\n"
        f"    sys.modules[missing_transitive] = None\n"
        f"calls = []\n"
        f"def retrieve(request, *args, **kwargs):\n"
        f"    calls.append(request.full_url)\n"
        f"    return io.BytesIO(b'{{}}')\n"
        f"urllib.request.urlopen = retrieve\n"
        f"sys.dont_write_bytecode = True\n"
        f"if {unsafe_default!r}:\n"
        f"    import jsonschema\n"
        f"    from referencing import Registry, Resource\n"
        f"    from referencing.jsonschema import DRAFT202012\n"
        f"    original_validator = jsonschema.Draft202012Validator\n"
        f"    def retrieve_schema(uri):\n"
        f"        with urllib.request.urlopen(urllib.request.Request(uri)) as response:\n"
        f"            return Resource(contents=json.load(response), specification=DRAFT202012)\n"
        f"    def dependency_default(schema, *args, **kwargs):\n"
        f"        if 'registry' not in kwargs:\n"
        f"            kwargs['registry'] = Registry(retrieve=retrieve_schema)\n"
        f"        return original_validator(schema, *args, **kwargs)\n"
        f"    dependency_default.check_schema = original_validator.check_schema\n"
        f"    jsonschema.Draft202012Validator = dependency_default\n"
        f"original_import = importlib.import_module\n"
        f"def optional_import(name, *args, **kwargs):\n"
        f"    if ({broken_dependency!r} and name == 'jsonschema') or name == {broken_import!r}:\n"
        f"        raise ImportError('private broken optional dependency')\n"
        f"    if name == {missing_import!r}:\n"
        f"        raise ModuleNotFoundError('private missing optional dependency', name=name)\n"
        f"    case = {validator_case!r}\n"
        f"    if name == 'jsonschema' and case is not None:\n"
        f"        def old_validator(schema):\n"
        f"            raise AssertionError('Old validator reached')\n"
        f"        def broken_validator(schema, *, registry):\n"
        f"            raise RuntimeError('unrelated validator failure')\n"
        f"        choices = {{'old': old_validator, 'absent': None, 'unrelated': broken_validator}}\n"
        f"        return types.SimpleNamespace(Draft202012Validator=choices[case])\n"
        f"    return original_import(name, *args, **kwargs)\n"
        f"importlib.import_module = optional_import\n"
        f"sys.argv = {[str(root / '.github/scripts' / filename), *command]!r}\n"
        f"try:\n"
        f"    runpy.run_path(sys.argv[0], run_name='__main__')\n"
        f"finally:\n"
        f"    print('REFERENCE_RETRIEVALS=' + json.dumps(calls))\n"
    )
    return subprocess.run(
        [sys.executable, "-c", program],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )


def copy_placeholder_schema_adapter(root: Path, adapter: str) -> Path:
    """Deploy each adapter independently of instruction/sync runtime files."""
    if adapter == "manifest":
        script = _copy_standalone_placeholder_tool(root)
        write_file(root / "scan-root/README.md", "Clean application documentation.\n")
    else:
        script = root / ".github/scripts/validate-placeholder-schema-examples.py"
        write_file(script, read_file(REPO_ROOT / ".github/scripts" / script.name))
        write_json(
            root / "schemas/template-placeholders.schema.json",
            {"type": "object", "required": ["required"]},
        )
        write_json(root / "schemas/examples/template-placeholders/invalid/missing.json", {})
    assert not (root / ".template-sync").exists()
    assert not (root / ".github/scripts/instruction_contract_support.py").exists()
    return script


@pytest.mark.parametrize("adapter", ["manifest", "examples"])
@pytest.mark.parametrize("keyword", ["$ref", "$dynamicRef"])
@pytest.mark.parametrize("reference", ["https://schema.invalid/private", "file:///private.json"])
def test_placeholder_schema_adapters_refuse_external_retrieval(
    tmp_path: Path, adapter: str, keyword: str, reference: str
) -> None:
    """Both real CLIs reject unreachable schemas without touching their URI."""
    copy_placeholder_schema_adapter(tmp_path, adapter)
    path = tmp_path / "schemas/template-placeholders.schema.json"
    schema = json.loads(read_file(path))
    schema["allOf"] = [{keyword: reference}]
    write_json(path, schema)
    result = run_placeholder_schema_control(tmp_path, adapter)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Unable to resolve a placeholder" in result.stderr
    assert "REFERENCE_RETRIEVALS=[]" in result.stdout
    assert "Traceback" not in result.stderr
    assert reference not in result.stderr


@pytest.mark.parametrize("adapter", ["manifest", "examples"])
def test_placeholder_schema_registry_removal_has_native_failure_oracle(
    tmp_path: Path, adapter: str
) -> None:
    """Only restoring implicit retrieval changes a fixed failure into success."""
    script = copy_placeholder_schema_adapter(tmp_path, adapter)
    path = tmp_path / "schemas/template-placeholders.schema.json"
    schema = json.loads(read_file(path))
    schema["allOf"] = [{"$ref": "https://schema.invalid/private"}]
    write_json(path, schema)
    rejected = run_placeholder_schema_control(tmp_path, adapter, unsafe_default=True)
    assert rejected.returncode == 1, rejected.stdout + rejected.stderr
    assert "REFERENCE_RETRIEVALS=[]" in rejected.stdout
    source = read_file(script)
    anchor = ", registry=referencing_module.Registry()"
    assert source.count(anchor) == 1
    write_file(script, source.replace(anchor, ""))
    mutant = run_placeholder_schema_control(tmp_path, adapter, unsafe_default=True)
    assert mutant.returncode == 0, mutant.stdout + mutant.stderr
    assert 'REFERENCE_RETRIEVALS=["https://schema.invalid/private"]' in mutant.stdout
    assert "Traceback" not in mutant.stderr


@pytest.mark.parametrize("adapter", ["manifest", "examples"])
@pytest.mark.parametrize(
    "case",
    ["fragment", "annotations", "missing-fragment", "missing-dependency", "broken-dependency"],
)
def test_placeholder_schema_adapter_compatibility(tmp_path: Path, adapter: str, case: str) -> None:
    """Local references and optional import behavior survive independent deployment."""
    copy_placeholder_schema_adapter(tmp_path, adapter)
    path = tmp_path / "schemas/template-placeholders.schema.json"
    schema = json.loads(read_file(path))
    if case == "fragment":
        schema.setdefault("$defs", {})["local"] = {"type": "object"}
        schema["allOf"] = [{"$ref": "#/$defs/local"}]
    elif case == "annotations":
        schema["examples"] = [{"$ref": 7, "$dynamicRef": "https://schema.invalid/data"}]
    elif case == "missing-fragment":
        schema["allOf"] = [{"$ref": "#/$defs/missing"}]
    write_json(path, schema)
    result = run_placeholder_schema_control(
        tmp_path,
        adapter,
        missing_import="jsonschema" if case == "missing-dependency" else None,
        broken_dependency=case == "broken-dependency",
    )
    expected = (
        1
        if case == "missing-fragment"
        or (case in {"missing-dependency", "broken-dependency"} and adapter == "examples")
        else 0
    )
    assert result.returncode == expected, result.stdout + result.stderr
    assert "REFERENCE_RETRIEVALS=[]" in result.stdout
    if case == "missing-dependency" and adapter == "examples":
        assert "jsonschema>=4.18.0" in result.stderr
    if case == "broken-dependency" and adapter == "examples":
        assert result.stderr.startswith(
            "ERROR: Required dependency loading failed while importing jsonschema."
        )
        assert "already installed" in result.stderr
        assert "broken or shadowed dependency" in result.stderr
        assert "Install or upgrade" in result.stderr
        assert len(result.stderr.splitlines()) == 1
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize("adapter", ["manifest", "examples"])
@pytest.mark.parametrize("dependency", ["jsonschema", "referencing", "referencing.exceptions"])
def test_placeholder_schema_broken_bundle_imports_keep_caller_policy(
    tmp_path: Path, adapter: str, dependency: str
) -> None:
    """Broken companions keep optional fallback or the required CLI domain diagnostic."""
    copy_placeholder_schema_adapter(tmp_path, adapter)
    result = run_placeholder_schema_control(tmp_path, adapter, broken_import=dependency)
    assert result.returncode == (0 if adapter == "manifest" else 1), result.stdout + result.stderr
    assert "REFERENCE_RETRIEVALS=[]" in result.stdout
    assert "Traceback" not in result.stderr
    if adapter == "examples":
        assert result.stderr.startswith(
            f"ERROR: Required dependency loading failed while importing {dependency}."
        )
        assert "broken or shadowed dependency" in result.stderr
        assert "jsonschema>=4.18.0" in result.stderr
        assert len(result.stderr.splitlines()) == 1


def test_placeholder_invalid_example_adapter_still_rejects_valid_examples(tmp_path: Path) -> None:
    """Offline resolution must not turn the invalid-example gate into unconditional success."""
    copy_placeholder_schema_adapter(tmp_path, "examples")
    write_json(
        tmp_path / "schemas/examples/template-placeholders/invalid/missing.json", {"required": 1}
    )
    result = run_placeholder_schema_control(tmp_path, "examples")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "expected rejection but validation passed" in result.stdout
    assert "REFERENCE_RETRIEVALS=[]" in result.stdout


def test_placeholder_bootstrap_preserves_import_errors_and_clean_cli_failure(
    tmp_path: Path,
) -> None:
    """The CLI wrapper suppresses chained details without changing library exceptions."""
    script = copy_placeholder_schema_adapter(tmp_path, "manifest")
    path = tmp_path / "schemas/template-placeholders.schema.json"
    schema = json.loads(read_file(path))
    schema["allOf"] = [{"$ref": "https://schema.invalid/private"}]
    write_json(path, schema)
    rejected = run_placeholder_schema_control(tmp_path, "manifest")
    assert rejected.returncode == 1, rejected.stdout + rejected.stderr
    assert (
        rejected.stderr.strip()
        == "ERROR: Unable to resolve a placeholder manifest schema reference."
    )
    assert "REFERENCE_RETRIEVALS=[]" in rejected.stdout
    program = (
        "import importlib.util, io, sys, urllib.request\n"
        "sys.dont_write_bytecode = True\n"
        "calls = []\n"
        "def retrieve(request, *args, **kwargs):\n"
        "    calls.append(request.full_url)\n"
        "    return io.BytesIO(b'{}')\n"
        "urllib.request.urlopen = retrieve\n"
        f"spec = importlib.util.spec_from_file_location('imported_placeholder', {str(script)!r})\n"
        "module = importlib.util.module_from_spec(spec)\n"
        "sys.modules[spec.name] = module\n"
        "try:\n"
        "    spec.loader.exec_module(module)\n"
        "except module.PlaceholderError as error:\n"
        "    print('LIBRARY_DOMAIN_ERROR=' + str(error))\n"
        "else:\n"
        "    raise AssertionError('Library import must reject the unresolved schema')\n"
        "assert calls == []\n"
    )
    imported = subprocess.run(
        [sys.executable, "-c", program],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert imported.returncode == 0, imported.stdout + imported.stderr
    assert "LIBRARY_DOMAIN_ERROR=Unable to resolve" in imported.stdout
    assert "Traceback" not in imported.stderr
    source = read_file(script)
    wrapper = (
        "try:\n"
        "    PLACEHOLDER_MANIFEST = load_placeholder_manifest()\n"
        "except PlaceholderError as error:\n"
        '    if __name__ == "__main__":\n'
        '        print(f"ERROR: {error}", file=sys.stderr)\n'
        "        raise SystemExit(1) from error\n"
        "    raise\n"
    )
    assert source.count(wrapper) == 1
    write_file(
        script, source.replace(wrapper, "PLACEHOLDER_MANIFEST = load_placeholder_manifest()\n")
    )
    mutant = run_placeholder_schema_control(tmp_path, "manifest")
    assert mutant.returncode == 1, mutant.stdout + mutant.stderr
    assert "REFERENCE_RETRIEVALS=[]" in mutant.stdout
    assert "Traceback" in mutant.stderr
    assert "https://schema.invalid/private" in mutant.stderr


@pytest.mark.parametrize("reader", ["classification", "args"])
def test_standalone_yaml_reader_marks_unverified_merge_runtime(
    tmp_path: Path, monkeypatch: Any, reader: str
) -> None:
    """Both lazy readers keep literal keys and give an actionable version error."""
    monkeypatch.setattr(yaml, "__version__", "unverified")
    literal = write_file(tmp_path / "literal.yml", "key: {'<<': literal}\n")
    merged = write_file(tmp_path / "merged.yml", "key: {<<: {label: ordinary}}\n")

    def read(path: Path) -> object:
        if reader == "classification":
            return placeholder_helper.load_yaml_mapping(path, "operator.yml")
        return placeholder_helper.load_yaml_args_file(path)

    assert read(literal) == {"key": {"<<": "literal"}}
    with pytest.raises(placeholder_helper.PlaceholderError, match="unsupported PyYAML"):
        read(merged)


def _rename_spelling_fixture(path: Path, new_name: str) -> Path:
    """Change a fixture's stored spelling on both case-sensitive and aliasing hosts."""
    temporary = path.with_name(path.name + ".unused-rename")
    assert not temporary.exists()
    path.rename(temporary)
    destination = path.with_name(new_name)
    assert not destination.exists()
    temporary.rename(destination)
    return destination


@pytest.mark.parametrize(
    "relative",
    [".github/template-placeholders.json", "schemas/template-placeholders.schema.json"],
    ids=["catalog", "catalog-schema"],
)
@pytest.mark.parametrize("mode", ["cli", "import"], ids=str)
def test_standalone_startup_checks_installed_catalog_spelling(
    tmp_path: Path, relative: str, mode: str
) -> None:
    """The installed JSON pair fails cleanly before parsing, including under -S."""
    script = _copy_standalone_placeholder_tool(tmp_path / "installed")
    path = script.parents[2] / relative
    _rename_spelling_fixture(path, path.name.upper())
    if mode == "cli":
        command = [sys.executable, "-S", "-B", str(script), "scan"]
    else:
        checker = write_file(
            tmp_path / "check-import.py",
            (
                "import importlib.util, sys\n"
                "spec = importlib.util.spec_from_file_location('selected_placeholder', sys.argv[1])\n"
                "module = importlib.util.module_from_spec(spec)\n"
                "sys.modules[spec.name] = module\n"
                "try:\n    spec.loader.exec_module(module)\n"
                "except RuntimeError as error:\n"
                "    assert type(error).__name__ == 'PlaceholderError'\n"
                "    assert 'Incorrect spelling' in str(error)\n"
                "    assert type(error.__cause__).__name__ == 'FixedInputSpellingError'\n"
                "    print('Expected library-domain failure verified.')\n"
                "else:\n    raise AssertionError('Missing startup spelling failure')\n"
            ),
        )
        command = [sys.executable, "-S", "-B", str(checker), str(script)]
    result = subprocess.run(command, capture_output=True, text=True, check=False, timeout=15)
    if mode == "cli":
        assert result.returncode == 1
        assert "Incorrect spelling" in result.stderr
    else:
        assert result.returncode == 0, result.stderr
        assert "Expected library-domain failure verified." in result.stdout
    assert "Traceback" not in result.stderr


def test_missing_standalone_provider_is_not_a_disabled_check(tmp_path: Path) -> None:
    """An incomplete manual bundle reports its missing dependency cleanly."""
    script = _copy_standalone_placeholder_tool(tmp_path / "installed")
    provider = script.parent / "fixed_input_spelling.py"
    assert provider.is_relative_to(tmp_path)
    provider.unlink()
    result = subprocess.run(
        [sys.executable, "-S", "-B", str(script), "scan"],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert result.returncode == 1
    assert "Installed fixed-input spelling helper is missing" in result.stderr
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize("reader", ["manifest", "marker"], ids=str)
def test_direct_classification_inputs_check_local_spelling_before_read(
    tmp_path: Path, monkeypatch: Any, reader: str
) -> None:
    """Direct classification readers translate spelling failures before YAML access."""
    path = f".template-sync/{reader}.yml"
    actual = Path(path).with_name(Path(path).name.upper())
    write_file(tmp_path / actual, "unparsed\n")

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("YAML read preceded fixed-input spelling validation.")

    monkeypatch.setattr(placeholder_helper, "load_yaml_mapping", forbidden)
    loader = (
        placeholder_helper.load_template_sync_manifest_context
        if reader == "manifest"
        else placeholder_helper.load_marker_scan_state
    )
    with pytest.raises(placeholder_helper.PlaceholderError, match="Incorrect spelling") as caught:
        loader(tmp_path, path)
    assert type(caught.value.__cause__).__name__ == "FixedInputSpellingError"


def test_implicit_marker_spelling_is_checked_only_when_consulted(tmp_path: Path) -> None:
    """Implicit inference checks marker aliases; explicit modules leave them unused."""
    target = tmp_path / "target"
    write_file(target / ".template-sync/Marker.yml", "unused\n")
    manifest = _classification_manifest_fixture(tmp_path)
    arguments = [
        "scan",
        "--repo-root",
        str(target),
        "--scan-mode",
        "retained-hard",
        "--manifest",
        str(manifest),
    ]
    implicit = placeholder_helper.parse_args(arguments)
    with pytest.raises(placeholder_helper.PlaceholderError, match="Incorrect spelling"):
        placeholder_helper.build_scan_classification_context(implicit, target)
    explicit = placeholder_helper.parse_args([*arguments, "--retained-module", "baseline"])
    context = placeholder_helper.build_scan_classification_context(explicit, target)
    assert context.included_modules == frozenset({"baseline"})


def test_classification_preserves_materializer_external_manifest_and_marker(tmp_path: Path) -> None:
    """Explicit source-installation data stays distinct from the staging target root."""
    target = tmp_path / "staging"
    target.mkdir()
    source_manifest = _classification_manifest_fixture(tmp_path / "source")
    modules, mappings = placeholder_helper.load_template_sync_manifest_context(
        target, str(source_manifest)
    )
    assert modules == frozenset({"baseline", "github-actions"})
    assert mappings
    marker = write_file(
        tmp_path / "source/selected-marker.yml", "template_sync:\n  included_modules: [baseline]\n"
    )
    marker_modules, overrides, waivers = placeholder_helper.load_marker_scan_state(
        target, str(marker)
    )
    assert marker_modules == frozenset({"baseline"})
    assert overrides == waivers == ()


def test_manifest_expands_user_before_selected_root_spelling_check(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """The preflight uses the manifest owner's existing user-directory interpretation."""
    home = tmp_path / "home"
    manifest = _classification_manifest_fixture(home)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    modules, mappings = placeholder_helper.load_template_sync_manifest_context(
        home, "~/" + manifest.name
    )
    assert modules and mappings
    _rename_spelling_fixture(manifest, manifest.name.upper())
    with pytest.raises(placeholder_helper.PlaceholderError, match="Incorrect spelling"):
        placeholder_helper.load_template_sync_manifest_context(home, "~/" + manifest.name)


def test_fixed_scan_input_spelling_precedes_read(tmp_path: Path, monkeypatch: Any) -> None:
    """The concrete scan roster checks actual names before reading a host alias."""
    write_file(tmp_path / "contributing.md", "ordinary content\n")

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("Scan read preceded fixed-input spelling validation.")

    monkeypatch.setattr(placeholder_helper, "read_text", forbidden)
    with pytest.raises(placeholder_helper.PlaceholderError, match="Incorrect spelling"):
        placeholder_helper.scan_unresolved_placeholders(tmp_path)


def test_correct_untracked_scan_input_remains_readable(tmp_path: Path) -> None:
    """The same actual scan receiver accepts the exact untracked declaration."""
    write_file(tmp_path / "CONTRIBUTING.md", "ordinary content\n")
    assert placeholder_helper.scan_unresolved_placeholders(tmp_path) == ()


@pytest.mark.parametrize("dry_run", [False, True], ids=["write", "dry-run"])
def test_replacement_input_spelling_precedes_resolution_and_read(
    tmp_path: Path, monkeypatch: Any, dry_run: bool
) -> None:
    """Selected replacement aliases refuse before resolution and preserve every byte."""
    target = write_file(tmp_path / "CONTRIBUTING.md", "https://github.com/OWNER/REPO\n")
    target = _rename_spelling_fixture(target, "contributing.md")
    original_bytes = target.read_bytes()
    original_resolve = placeholder_helper.resolve_repo_path

    def resolve(root: Path, relative: str) -> Path:
        assert relative != "CONTRIBUTING.md", "Resolution preceded spelling validation."
        return cast(Path, original_resolve(root, relative))

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("Replacement read or write preceded spelling validation.")

    monkeypatch.setattr(placeholder_helper, "resolve_repo_path", resolve)
    monkeypatch.setattr(placeholder_helper, "read_text", forbidden)
    monkeypatch.setattr(placeholder_helper, "write_text", forbidden)
    with pytest.raises(placeholder_helper.PlaceholderError, match="Incorrect spelling") as caught:
        placeholder_helper.replace_placeholders(tmp_path, build_context(), dry_run=dry_run)
    assert type(caught.value.__cause__).__name__ == "FixedInputSpellingError"
    assert target.read_bytes() == original_bytes


@pytest.mark.parametrize("scan_mode", ["default", "report", "retained-hard"], ids=str)
def test_cli_future_scan_spelling_refusal_precedes_any_replacement_write(
    tmp_path: Path, monkeypatch: Any, capsys: Any, scan_mode: str
) -> None:
    """An unselected Azure scan input cannot cause refusal after a GitHub write."""
    target = write_file(tmp_path / "CONTRIBUTING.md", "https://github.com/OWNER/REPO\n")
    azure_path = ".azuredevops/pull_request_template.md"
    assert azure_path in placeholder_helper.AZURE_DEVOPS_URL_TOKEN_PATHS
    azure = write_file(tmp_path / azure_path, "unchanged Azure content\n")
    azure = _rename_spelling_fixture(azure, azure.name.upper())
    originals = {path: path.read_bytes() for path in (target, azure)}
    manifest = _classification_manifest_fixture(tmp_path / "source")

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("A known future scan spelling refusal followed a replacement write.")

    monkeypatch.setattr(placeholder_helper, "write_text", forbidden)
    result = placeholder_helper.main(
        [
            "replace",
            "--repo-root",
            str(tmp_path),
            "--repository",
            "octo/widget",
            "--security-contact",
            "security@example.com",
            "--scan-mode",
            scan_mode,
            "--manifest",
            str(manifest),
            "--retained-module",
            "baseline",
        ]
    )
    assert result == 1
    assert "Incorrect spelling" in capsys.readouterr().err
    assert {path: path.read_bytes() for path in originals} == originals


@pytest.mark.parametrize("mode", ["direct", "dry-run"], ids=str)
def test_replacement_leaves_unused_scan_inputs_unconsulted(tmp_path: Path, mode: str) -> None:
    """Direct and dry-run replacement preserve the boundary of their selected inputs."""
    target = write_file(tmp_path / "CONTRIBUTING.md", "https://github.com/OWNER/REPO\n")
    azure = write_file(tmp_path / ".azuredevops/PULL_REQUEST_TEMPLATE.MD", "unused\n")
    azure_original = azure.read_bytes()
    original = target.read_bytes()
    if mode == "direct":
        records = placeholder_helper.replace_placeholders(tmp_path, build_context())
        assert records
        assert target.read_text(encoding="utf-8") == "https://github.com/octo/widget\n"
    else:
        assert (
            placeholder_helper.main(
                [
                    "replace",
                    "--repo-root",
                    str(tmp_path),
                    "--repository",
                    "octo/widget",
                    "--security-contact",
                    "security@example.com",
                    "--dry-run",
                ]
            )
            == 0
        )
        assert target.read_bytes() == original
    assert azure.read_bytes() == azure_original


@pytest.mark.parametrize("reader", ["manifest", "marker", "implicit-marker"], ids=str)
def test_cli_classification_spelling_refusal_precedes_any_replacement_write(
    tmp_path: Path, monkeypatch: Any, capsys: Any, reader: str
) -> None:
    """The actual future classification context must qualify before replacement writes."""
    target = write_file(tmp_path / "CONTRIBUTING.md", "https://github.com/OWNER/REPO\n")
    original = target.read_bytes()
    manifest = _classification_manifest_fixture(tmp_path / "source")
    arguments = [
        "replace",
        "--repo-root",
        str(tmp_path),
        "--repository",
        "octo/widget",
        "--security-contact",
        "security@example.com",
        "--scan-mode",
        "report",
        "--manifest",
        str(manifest),
    ]
    if reader == "manifest":
        _rename_spelling_fixture(manifest, manifest.name.upper())
        arguments.extend(["--retained-module", "baseline"])
    else:
        marker = write_file(tmp_path / ".template-sync/marker.yml", "unused\n")
        _rename_spelling_fixture(marker, "MARKER.yml")
        if reader == "marker":
            arguments.extend(["--marker", ".template-sync/marker.yml"])

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("Classification spelling refusal followed a replacement write.")

    monkeypatch.setattr(placeholder_helper, "write_text", forbidden)
    assert placeholder_helper.main(arguments) == 1
    assert "Incorrect spelling" in capsys.readouterr().err
    assert target.read_bytes() == original


@pytest.mark.skipif(sys.platform == "win32", reason="Controlled POSIX ordinary directory lookup")
@pytest.mark.parametrize("reader", ["manifest", "marker"], ids=str)
def test_ordinary_root_alias_refuses_classification_input_before_yaml_read(
    tmp_path: Path, monkeypatch: Any, reader: str
) -> None:
    """Both explicit receivers keep repository spelling policy through a root alias."""
    root = tmp_path / "repository"
    root.mkdir()
    alias = root.with_name("REPOSITORY")
    write_file(root / f".template-sync/{reader.upper()}.yml", "unused\n")
    ordinary_lstat = Path.lstat

    def lookup(path: Path, *args: Any, **kwargs: Any) -> Any:
        return ordinary_lstat(root if path == alias else path, *args, **kwargs)

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("YAML read preceded repository suffix validation.")

    monkeypatch.setattr(Path, "lstat", lookup)
    monkeypatch.setattr(placeholder_helper, "load_yaml_mapping", forbidden)
    loader = (
        placeholder_helper.load_template_sync_manifest_context
        if reader == "manifest"
        else placeholder_helper.load_marker_scan_state
    )
    with pytest.raises(placeholder_helper.PlaceholderError, match="Incorrect spelling"):
        loader(root, str(alias / f".template-sync/{reader}.yml"))


@pytest.mark.parametrize("reader", ["manifest", "marker"], ids=str)
def test_replacement_classification_parses_custom_input_after_rendering(
    tmp_path: Path, monkeypatch: Any, reader: str
) -> None:
    """Spelling preflight must preserve post-render contents of custom selected inputs."""
    manifest = _classification_manifest_fixture(tmp_path / "source")
    if reader == "manifest":
        content = manifest.read_text(encoding="utf-8") + "\nrendered_repository: OWNER/REPO\n"
    else:
        content = (
            "template_sync:\n  included_modules: [baseline]\n"
            "  local_overrides:\n    - path: OWNER/REPO\n"
        )
    target = write_file(tmp_path / "CONTRIBUTING.md", content)
    original_loader = placeholder_helper.load_yaml_mapping
    seen = []

    def load(path: Path, *args: Any, **kwargs: Any) -> Any:
        if path == target:
            rendered = path.read_text(encoding="utf-8")
            assert "octo/widget" in rendered and "OWNER/REPO" not in rendered
            seen.append(path)
        return original_loader(path, *args, **kwargs)

    def scan(*, repo_root: Path, repository: str, classification_context: Any) -> tuple[()]:
        assert repo_root == tmp_path and repository == "octo/widget"
        if reader == "marker":
            assert classification_context.local_overrides[0].path == "octo/widget"
        return ()

    monkeypatch.setattr(placeholder_helper, "load_yaml_mapping", load)
    monkeypatch.setattr(placeholder_helper, "scan_repository", scan)
    arguments = [
        "replace",
        "--repo-root",
        str(tmp_path),
        "--repository",
        "octo/widget",
        "--security-contact",
        "security@example.com",
        "--scan-mode",
        "report",
        "--manifest",
        str(target if reader == "manifest" else manifest),
    ]
    if reader == "manifest":
        arguments.extend(["--retained-module", "baseline"])
    else:
        arguments.extend(["--marker", "CONTRIBUTING.md"])
    assert placeholder_helper.main(arguments) == 0
    assert seen == [target]


def test_dry_replacement_leaves_classification_inputs_unused(tmp_path: Path) -> None:
    """A dry run keeps future classification inputs outside its consulted boundary."""
    target = write_file(tmp_path / "CONTRIBUTING.md", "https://github.com/OWNER/REPO\n")
    write_file(tmp_path / ".template-sync/MANIFEST.yml", "unused\n")
    write_file(tmp_path / ".template-sync/MARKER.yml", "unused\n")
    original = target.read_bytes()
    assert (
        placeholder_helper.main(
            [
                "replace",
                "--repo-root",
                str(tmp_path),
                "--repository",
                "octo/widget",
                "--security-contact",
                "security@example.com",
                "--dry-run",
                "--scan-mode",
                "report",
                "--manifest",
                ".template-sync/manifest.yml",
                "--marker",
                ".template-sync/marker.yml",
            ]
        )
        == 0
    )
    assert target.read_bytes() == original


@pytest.mark.parametrize("installed", [True, False], ids=["installed", "missing"])
def test_standalone_provider_ignores_ambient_module_collisions(
    tmp_path: Path, installed: bool
) -> None:
    """Neither ambient import paths nor module caches replace the installed runtime."""
    script = _copy_standalone_placeholder_tool(tmp_path / "installed")
    if not installed:
        (script.parent / "fixed_input_spelling.py").unlink()
    ambient = tmp_path / "ambient"
    sentinel = tmp_path / "ambient-executed"
    write_file(
        ambient / "fixed_input_spelling.py", "raise AssertionError('Ambient module executed')\n"
    )
    checker = write_file(
        tmp_path / "check-collision.py",
        (
            "import importlib.util, pathlib, sys, types\n"
            "sys.path.insert(0, sys.argv[2])\n"
            "ambient = types.ModuleType('fixed_input_spelling')\n"
            "def fail(*args, **kwargs):\n    pathlib.Path(sys.argv[3]).write_text('executed')\n    raise AssertionError('Ambient cache used')\n"
            "ambient.checked_input_value = fail\nambient.refuse_misspelled_input = fail\n"
            "sys.modules['fixed_input_spelling'] = ambient\n"
            "spec = importlib.util.spec_from_file_location('selected_placeholder', sys.argv[1])\n"
            "module = importlib.util.module_from_spec(spec)\nsys.modules[spec.name] = module\n"
            "try:\n    spec.loader.exec_module(module)\n"
            "except RuntimeError as error:\n"
            "    assert sys.argv[4] == 'missing'\n"
            "    assert type(error).__name__ == 'PlaceholderError'\n"
            "    assert 'Installed fixed-input spelling helper is missing' in str(error)\n"
            "else:\n    assert sys.argv[4] == 'installed'\n"
            "assert not pathlib.Path(sys.argv[3]).exists()\n"
            "print('Installed provider boundary verified.')\n"
        ),
    )
    result = subprocess.run(
        [
            sys.executable,
            "-S",
            "-B",
            str(checker),
            str(script),
            str(ambient),
            str(sentinel),
            "installed" if installed else "missing",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert "Installed provider boundary verified." in result.stdout
    assert not sentinel.exists()


@pytest.mark.parametrize("adapter", ["manifest", "examples"])
@pytest.mark.parametrize(
    ("missing_import", "validator_case", "diagnostic"),
    [
        ("jsonschema", None, "Unable to import jsonschema."),
        ("referencing", "old", "Unable to import referencing."),
        ("referencing.exceptions", None, "Unable to import referencing.exceptions."),
        (None, "old", "is unavailable or does not support the registry keyword."),
        (None, "absent", "is unavailable or does not support the registry keyword."),
    ],
)
def test_placeholder_schema_adapters_check_dependencies_before_validation(
    tmp_path: Path,
    adapter: str,
    missing_import: str | None,
    validator_case: str | None,
    diagnostic: str,
) -> None:
    """An unavailable schema dependency never runs the optional or required validator."""
    copy_placeholder_schema_adapter(tmp_path, adapter)
    result = run_placeholder_schema_control(
        tmp_path, adapter, missing_import=missing_import, validator_case=validator_case
    )
    if adapter == "examples":
        assert result.returncode == 1
        assert diagnostic in result.stderr
        assert len(result.stderr.splitlines()) == 1
        assert sys.executable in result.stderr
        assert "--upgrade" in result.stderr
        assert "jsonschema>=4.18.0" in result.stderr
        assert "that environment's Python" in result.stderr
        assert "pre-commit run" not in result.stderr
    else:
        assert result.returncode == 0, result.stderr
        assert not result.stderr
        path = tmp_path / ".github/template-placeholders.json"
        original = read_file(path)
        manifest = json.loads(original)
        missing_source = next(
            f"no-such-source-{index}"
            for index in range(len(manifest["replacementSources"]) + 1)
            if f"no-such-source-{index}" not in manifest["replacementSources"]
        )
        missing_group = next(
            f"no-such-group-{index}"
            for index in range(len(manifest["pathGroups"]) + 1)
            if f"no-such-group-{index}" not in manifest["pathGroups"]
        )
        for kind, expected in (
            ("version", "Placeholder manifest version must be 1"),
            ("token", f"unknown replacementSource {missing_source}"),
            ("path", "must not contain empty or traversal segments"),
            ("renderer", f"rendererPathGroups.probe: unknown {missing_group}"),
        ):
            manifest = json.loads(original)
            if kind == "version":
                manifest["version"] = 2
            elif kind == "token":
                manifest["tokens"][0]["replacementSource"] = missing_source
            elif kind == "path":
                manifest["pathGroups"]["githubRepositoryUrls"] = ["../outside.md"]
            else:
                manifest["rendererPathGroups"]["probe"] = [missing_group]
            write_json(path, manifest)
            rejected = run_placeholder_schema_control(
                tmp_path, adapter, missing_import=missing_import, validator_case=validator_case
            )
            assert rejected.returncode == 1, rejected.stdout + rejected.stderr
            assert expected in rejected.stderr
            assert "Traceback" not in rejected.stderr
            assert "REFERENCE_RETRIEVALS=[]" in rejected.stdout
    assert "Traceback" not in result.stderr
    assert "REFERENCE_RETRIEVALS=[]" in result.stdout


@pytest.mark.parametrize("missing", ["referencing.jsonschema", "referencing.exceptions"])
def test_placeholder_schema_adapter_names_missing_transitive_companion(
    tmp_path: Path, missing: str
) -> None:
    """The diagnostic names a companion even when jsonschema encounters it first."""
    copy_placeholder_schema_adapter(tmp_path, "examples")
    result = run_placeholder_schema_control(tmp_path, "examples", missing_transitive=missing)
    assert result.returncode == 1
    assert result.stderr.startswith(f"ERROR: Unable to import {missing}.")
    assert len(result.stderr.splitlines()) == 1
    assert sys.executable in result.stderr
    assert "--upgrade" in result.stderr
    assert "jsonschema>=4.18.0" in result.stderr


@pytest.mark.parametrize("adapter", ["manifest", "examples"])
def test_placeholder_schema_adapters_preserve_unrelated_errors(
    tmp_path: Path, adapter: str
) -> None:
    """A supported validator's execution error remains visible."""
    copy_placeholder_schema_adapter(tmp_path, adapter)
    result = run_placeholder_schema_control(tmp_path, adapter, validator_case="unrelated")
    assert result.returncode == 1
    assert "RuntimeError: unrelated validator failure" in result.stderr


@pytest.mark.upstream_template_only
@pytest.mark.parametrize(
    ("missing_import", "validator_case", "diagnostic"),
    [
        ("jsonschema", None, "Unable to import jsonschema."),
        ("referencing", None, "Unable to import referencing."),
        ("referencing.exceptions", None, "Unable to import referencing.exceptions."),
        (None, "old", "is unavailable or does not support the registry keyword."),
    ],
)
def test_placeholder_schema_adapter_offers_actual_retained_hook(
    tmp_path: Path,
    missing_import: str | None,
    validator_case: str | None,
    diagnostic: str,
) -> None:
    """Each unavailable bundle state offers advice from the current real hook declaration."""
    config = REPO_ROOT / ".pre-commit-config.yaml"
    assert config.is_file(), "Upstream hook integration requires .pre-commit-config.yaml"
    copy_placeholder_schema_adapter(tmp_path, "examples")
    shutil.copyfile(config, tmp_path / config.name)
    result = run_placeholder_schema_control(
        tmp_path, "examples", missing_import=missing_import, validator_case=validator_case
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert len(result.stderr.splitlines()) == 1 and "Traceback" not in result.stderr
    assert diagnostic in result.stderr
    assert "pre-commit run validate-template-placeholders-invalid-examples" in result.stderr
    assert sys.executable in result.stderr
    assert "jsonschema>=4.18.0" in result.stderr and "--upgrade" in result.stderr
    assert "that environment's Python" in result.stderr
    assert "externally managed" in result.stderr and "virtual environment" in result.stderr
    assert result.stdout.strip() == "REFERENCE_RETRIEVALS=[]"


@pytest.mark.parametrize(
    ("missing_import", "validator_case", "broken_import", "reason"),
    [
        ("jsonschema", None, None, "a required schema import is unavailable"),
        ("referencing", None, None, "a required schema import is unavailable"),
        ("referencing.exceptions", None, None, "a required schema import is unavailable"),
        (None, None, "referencing", "a required schema import is unavailable"),
        (None, "old", None, "the validator lacks registry support"),
        (None, "absent", None, "the validator lacks registry support"),
        (None, None, None, None),
    ],
)
def test_placeholder_schema_adapter_explains_optional_fallback_at_debug(
    tmp_path: Path,
    missing_import: str | None,
    validator_case: str | None,
    broken_import: str | None,
    reason: str | None,
) -> None:
    """Explicit DEBUG capture explains fallback without exposing raw import failures."""
    copy_placeholder_schema_adapter(tmp_path, "manifest")
    result = run_placeholder_schema_control(
        tmp_path,
        "manifest",
        missing_import=missing_import,
        validator_case=validator_case,
        broken_import=broken_import,
        capture_fallback_debug=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert not result.stderr
    assert "REFERENCE_RETRIEVALS=[]" in result.stdout
    expected = (
        []
        if reason is None
        else [
            f"Skipping optional placeholder schema validation because {reason}; continuing standard-library checks."
        ]
    )
    observed = [
        line
        for line in result.stdout.splitlines()
        if line.startswith("Skipping optional placeholder schema validation")
    ]
    assert observed == expected
    assert "private" not in result.stdout
