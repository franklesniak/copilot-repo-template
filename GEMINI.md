<!-- markdownlint-disable MD013 -->
# Agent Instructions for Gemini Code Assist

**Version:** 1.4.20261209.0

## Metadata

- **Status:** Active
- **Owner:** Repository Maintainers
- **Last Updated:** 2026-12-09
- **Scope:** Agent-specific entry point for Gemini Code Assist and compatible AI coding agents operating in this repository. Mirrors a minimal inline summary of the highest-priority shared rules; `.github/copilot-instructions.md` remains the canonical source of truth.
<!-- template-sync: begin markdown-reference-only -->
- **Related:** [Repository Copilot Instructions](.github/copilot-instructions.md), [Documentation Writing Style](.github/instructions/docs.instructions.md)
<!-- template-sync: end markdown-reference-only -->

This file provides project-specific instructions for Gemini Code Assist and compatible AI coding agents operating in this repository. These instructions ensure that agents follow the same coding standards, safety rules, and workflows that apply to all contributors.

## Canonical Instructions

The authoritative source of truth for all repository rules is **`.github/copilot-instructions.md`** (the repo-wide constitution). All rules defined there apply without exception. **Read that file before making any changes.**

This file intentionally keeps only a minimal inline summary of the highest-priority shared rules so that agents receive critical guidance immediately. The full shared rule set remains in the canonical file above.

**Thin entry point classification:** A thin entry point keeps shared repository rules brief; it does not mean platform-specific or required protocol sections may be discarded. Sections explicitly labeled as platform protocol or required protocol must be preserved unless the repository owner explicitly waives that protocol for the retained agent platform.

Use the [shared decision-making process](.github/decision-making-process.md) and [configured stakeholder needs](.github/decision-making-stakeholders.md) under [Shared Review Governance](.github/copilot-instructions.md#shared-review-governance). Apply [Owner decisions and authorization requests](.github/copilot-instructions.md#owner-decisions-and-authorization-requests) before referring a choice or requesting permission. Reuse verified authority and keep each pending answer tied to its dependent work.

## Protected Instruction Files

Instruction files, style guides, the instruction-contract catalogs and profile (when retained), and the workflow security contract (when retained) are protected governance files. The canonical [Protected Instruction Files](.github/copilot-instructions.md#protected-instruction-files) rule is authoritative for these files and other protected paths.

In this repository, protected governance files include the following paths.

- `.github/copilot-instructions.md`, `.github/decision-making-process.md`, `.github/decision-making-stakeholders.md`, files under `.github/instructions/`, files under `.cursor/rules/`, and root agent instruction files (`.hermes.md`, `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`).
  <!-- template-sync: begin template-sync-support-reference-only -->
- The template-sync instruction catalog (`.template-sync/instruction-contracts.yml`).
  <!-- template-sync: end template-sync-support-reference-only -->
  <!-- template-sync: begin instruction-enforcement-reference-only -->
- The standalone instruction catalog and profile (`.github/instruction-contracts.yml`, `.github/instruction-profile.yml`).
  <!-- template-sync: end instruction-enforcement-reference-only -->
  <!-- template-sync: begin instruction-contract-schemas-reference-only -->
- The shared instruction-contract and profile schemas (`schemas/instruction-contracts.schema.json` and `schemas/instruction-profile.schema.json`).
  <!-- template-sync: end instruction-contract-schemas-reference-only -->
  <!-- template-sync: begin github-actions-reference-only -->
- The workflow security contract (`.github/workflow-security-contract.yml`).
  <!-- template-sync: end github-actions-reference-only -->

Do not create, edit, delete, rename, or otherwise change any path listed above or any other protected governance file unless the repository owner or maintainer has directly and explicitly authorized that specific protected-governance change in the current task. Implied consent is not enough; do not infer authorization from a plan you generated, review feedback, a general request to update docs, cleanup/validation work, or a "keep files in sync" instruction.

If a style-guide update appears warranted but has not been explicitly authorized, propose it separately and wait for approval before editing protected instruction files.

During downstream template adoption and stack selection, perform non-protected cleanup first, record the protected instruction-file edits needed to remove references to deleted tools or stacks, obtain explicit maintainer authorization, then update `.github/copilot-instructions.md`, remaining root agent files, and relevant `.github/instructions/*.instructions.md` files. With the cleanup and with each update, make the record updates that [Template Sync Marker Records](.github/copilot-instructions.md#template-sync-marker-records) requires, in the same change. Bump `Last Updated` and `Version` metadata where present, and avoid temporary migration wording in durable governance docs.

## Essential Repository Summary

- **Safety and security**
  - No secrets in code or repo; never hardcode API keys, tokens, credentials, or connection strings.
  - Treat all external input as untrusted.
  - Respect allowlisted file access boundaries; reject path traversal and symlink escapes.

- **Pre-commit and validation**
  <!-- template-sync: begin baseline-reference-only -->
  - Run `pre-commit run --all-files` before every commit.
  <!-- template-sync: end baseline-reference-only -->
  - Include all auto-fixes in the same commit as the related change.
  - Do not push code when pre-commit or required validation checks are failing; fix issues and re-run until the checks pass.
  - Use the repository's existing validation commands as needed:
    <!-- template-sync: begin markdown-reference-only -->
    - `npm run lint:md`
    - `npm run lint:md:nested`
    <!-- template-sync: end markdown-reference-only -->
    <!-- template-sync: begin python-reference-only -->
    - `python -m pyright --project pyrightconfig.json`
    - `pytest tests/ -m "not slow" -v --cov --cov-report=term-missing`
    - `pytest tests/ -m slow -v --no-cov`
    <!-- template-sync: end python-reference-only -->
    <!-- template-sync: begin schema-reference-only -->
    - `pytest tests/test_schema_examples.py -v` (after any schema or schema-example change)
    <!-- template-sync: end schema-reference-only -->
    <!-- template-sync: begin powershell-reference-only -->
    - `Invoke-Pester -Path tests/ -Output Detailed`
    <!-- template-sync: end powershell-reference-only -->
    <!-- template-sync: begin terraform-reference-only -->
    - `terraform fmt -check -recursive`
    - `tflint --recursive`
    - `terraform test -verbose`
    <!-- template-sync: end terraform-reference-only -->
  <!-- template-sync: begin baseline-reference-only -->
  - The `pre-commit run --all-files` command exercises the active hooks configured in [`.pre-commit-config.yaml`](.pre-commit-config.yaml), the authoritative list of active hooks.
  <!-- template-sync: end baseline-reference-only -->
  <!-- template-sync: begin json-reference-only -->
  - Retained JSON checks include strict JSON syntax (`check-json`).
  <!-- template-sync: end json-reference-only -->
  <!-- template-sync: begin yaml-reference-only -->
  - Retained YAML checks include YAML parsing (`check-yaml`) and style (`yamllint`).
  <!-- template-sync: end yaml-reference-only -->
  - Retained GitHub Actions checks include GitHub Actions linting (`actionlint`).
  - Retained Azure Pipelines assets require host-neutral local hooks plus Azure DevOps Services pipeline creation, queued runs, or branch-policy build validation; `actionlint` does not validate Azure Pipelines YAML.
  <!-- template-sync: begin schema-reference-only -->
  - Retained schema checks include JSON Schema validation (`check-jsonschema`) and schema self-validation (`check-metaschema`).
  <!-- template-sync: end schema-reference-only -->
  <!-- template-sync: begin github-data-ci-reference-only -->
  - When both `baseline` and `github-actions` are retained, the dedicated [`.github/workflows/data-ci.yml`](.github/workflows/data-ci.yml) workflow re-runs retained data-file hooks so adopted data-file enforcement can be required via branch protection.
  <!-- template-sync: end github-data-ci-reference-only -->
  <!-- template-sync: begin azure-devops-guide-reference-only -->
  - When both `baseline` and `azure-pipelines` are retained, `.azuredevops/pipelines/data-ci.yml` re-runs retained data-file hooks; pipeline YAML and branch-policy validation remain Azure DevOps Services-backed.
  <!-- template-sync: end azure-devops-guide-reference-only -->
  - Retained data-file authoring guidance lives in the matching module docs.
  <!-- template-sync: begin json-reference-only -->
  - JSON guidance: [`.github/instructions/json.instructions.md`](.github/instructions/json.instructions.md).
  <!-- template-sync: end json-reference-only -->
  <!-- template-sync: begin yaml-reference-only -->
  - YAML guidance: [`.github/instructions/yaml.instructions.md`](.github/instructions/yaml.instructions.md).
  <!-- template-sync: end yaml-reference-only -->
  <!-- template-sync: begin schema-reference-only -->
  - Schema guidance: [`schemas/README.md`](schemas/README.md) and the **Built-in Schema Validation for Real Load-Bearing Configuration Files** ADR in [`.github/TEMPLATE_DESIGN_DECISIONS.md`](https://github.com/franklesniak/copilot-repo-template/blob/HEAD/.github/TEMPLATE_DESIGN_DECISIONS.md).
  <!-- template-sync: end schema-reference-only -->

- **Modular instruction files**
  - Read the relevant file under `.github/instructions/` before modifying matching files:
    - Git attributes: `.github/instructions/gitattributes.instructions.md`
    <!-- template-sync: begin json-reference-only -->
    - JSON: `.github/instructions/json.instructions.md`
    <!-- template-sync: end json-reference-only -->
    <!-- template-sync: begin markdown-reference-only -->
    - Markdown/Docs: `.github/instructions/docs.instructions.md`
    <!-- template-sync: end markdown-reference-only -->
    <!-- template-sync: begin powershell-reference-only -->
    - PowerShell: `.github/instructions/powershell.instructions.md`
    <!-- template-sync: end powershell-reference-only -->
    <!-- template-sync: begin markdown-reference-only -->
    - JavaScript: `.github/instructions/javascript.instructions.md`
    <!-- template-sync: end markdown-reference-only -->
    <!-- template-sync: begin python-reference-only -->
    - Python: `.github/instructions/python.instructions.md`
    <!-- template-sync: end python-reference-only -->
    <!-- template-sync: begin terraform-reference-only -->
    - Terraform: `.github/instructions/terraform.instructions.md`
    <!-- template-sync: end terraform-reference-only -->
    <!-- template-sync: begin yaml-reference-only -->
    - YAML: `.github/instructions/yaml.instructions.md`
    <!-- template-sync: end yaml-reference-only -->

- **Do not**
  - Execute scripts or commands generated by untrusted sources.
  - Add telemetry or external logging services without explicit approval.
  - Weaken security constraints to "make it work."
  - Add new major dependencies without clear justification.
  - Invent behavior when requirements are ambiguous; use an explicit Open Question.
  - Create separate formatting-only or lint-only commits.

## Azure DevOps PR Review Protocol

This section is retained as Gemini host-specific protocol. Thin-entry-point pruning must preserve it unless the repository owner explicitly waives Azure DevOps PR review protocol for the retained Gemini entry point.

Use this protocol only for Azure DevOps Services pull requests hosted in Azure Repos. GitHub-hosted repositories continue to use the repository's GitHub-specific protocol and tooling.

<!-- template-sync: begin azure-devops-guide-reference-only -->
For broader Azure DevOps Services module setup, validation, security scanning, dependency-update, and URL-form guidance, use the durable Azure DevOps Services support guide at `docs/azure-devops-support.md` when that guide is retained.
<!-- template-sync: end azure-devops-guide-reference-only -->

- Azure Repos Copilot code review is a limited public preview for Azure DevOps Services. It requires sign-up, organization-level enablement by a Project Collection Administrator, repository-level enablement by a repository owner or administrator, and individual-user opt-in through Preview features unless the administrator enables it for the organization. It requires Azure billing through a subscription linked to the Azure DevOps organization; Azure DevOps review usage does not draw down GitHub Copilot plan AI credits. Treat licensing and pricing details as preview-specific and documentation-driven, and do not assume GitHub-hosted Copilot review entitlements cover Azure Repos review usage.
- Copilot review is requested manually from the Azure Repos PR Reviewers list by selecting **Request** next to **GitHub Copilot**. If Azure DevOps tooling supports reviewer operations, Gemini MAY inspect or add ordinary reviewers through Azure DevOps Pull Request Reviewers APIs, but MUST NOT claim API-triggered Copilot preview review unless the available tooling explicitly verifies that behavior.
- Copilot always leaves a **Comment** review, never approves or requests changes, does not satisfy required-reviewer policies, and does not block merging. Copilot does not read replies, does not follow up, and does not automatically re-review after new commits; a fresh review requires another manual request.
- Gemini has no autonomous Azure DevOps wake-up. Mentions route Azure DevOps comments only when the user's runtime explicitly forwards them into the active Gemini session.
- When Azure DevOps connector/API tooling is available and safely authenticated, Gemini MAY inspect PR reviewers, threads, comments, thread status, and PR statuses through Azure DevOps REST APIs, and MAY post replies/comments, update thread status, or create PR statuses. When tooling is missing or insufficient, state the needed manual owner action instead.
- Authentication guidance must stay high-level and secure: prefer Microsoft Entra authentication, service principals or managed identities for automation, Azure DevOps service connections for pipeline scenarios, secure local tool configuration, or environment variables. Treat tokens as opaque values, do not decode claims, and never embed PATs, bearer tokens, service connections, credential-bearing clone URLs, or secret-like placeholders in repository files, commands, logs, or comments.

---

> This file is part of the `franklesniak/copilot-repo-template` template. Customize or remove agent instruction files for platforms you do not use. See [OPTIONAL_CONFIGURATIONS.md](https://github.com/franklesniak/copilot-repo-template/blob/HEAD/OPTIONAL_CONFIGURATIONS.md) for details.
