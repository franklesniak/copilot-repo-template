<!-- markdownlint-disable MD013 -->

# Getting Started: Adding Template Features to an Existing Repository

This guide walks you through adopting features from `franklesniak/copilot-repo-template` into your **existing repository**. Unlike creating a new repository from a template, integrating template features into an existing project requires careful planning to avoid conflicts with your current configuration.

> **Looking to create a new repository?** See [GETTING_STARTED_NEW_REPO.md](GETTING_STARTED_NEW_REPO.md) instead.

**Recommendation:** Read through this entire guide before starting. This helps you plan which features to adopt and in what order.

**Estimated time to complete:** 15-60 minutes (varies based on scope of adoption)

---

## Table of Contents

- [What This Template Provides](#what-this-template-provides)
- [Prerequisites](#prerequisites)
  - [Existing Repository Requirements](#existing-repository-requirements)
  - [Tools Needed](#tools-needed)
- [Planning Your Adoption](#planning-your-adoption)
  - [Feature Decision Matrix](#feature-decision-matrix)
  - [First-Adoption Preflight Checklist](#first-adoption-preflight-checklist)
  - [Classify Planning Documents Before Import](#classify-planning-documents-before-import)
  - [Structural Convention Assessment](#structural-convention-assessment)
  - [Required Structural Alignment Catalog](#required-structural-alignment-catalog)
  - [Post-Adoption Issue Drafting](#post-adoption-issue-drafting)
  - [Stack Selection Cleanup Checklist](#stack-selection-cleanup-checklist)
  - [Recommended Adoption Order](#recommended-adoption-order)
  - [Repo Layout Examples](#repo-layout-examples)
- [Getting the Template Files](#getting-the-template-files)
  - [Files to Skip (Example/Demonstration Code)](#files-to-skip-exampledemonstration-code)
- [Adopting Simple Standalone Files](#adopting-simple-standalone-files)
  - [CODEOWNERS](#codeowners)
  - [Dependabot](#dependabot)
  - [Security Policy](#security-policy)
  - [LICENSE File](#license-file)
  - [Code of Conduct](#code-of-conduct)
  - [VS Code Settings](#vs-code-settings)
- [Adopting Issue Templates](#adopting-issue-templates)
  - [Full Adoption](#full-adoption-recommended-if-you-have-none)
  - [Partial Adoption](#partial-adoption-if-you-have-existing-templates)
  - [Customizing Area Dropdowns](#customizing-area-dropdowns)
  - [Creating Required Labels](#creating-required-labels)
- [Adopting PR Template](#adopting-pr-template)
  - [Simple Adoption](#simple-adoption)
  - [Customization Needed](#customization-needed)
  - [Merging with Existing PR Template](#merging-with-existing-pr-template)
- [Adopting GitHub Copilot Instructions](#adopting-github-copilot-instructions)
  - [Protected-File Adoption Step](#protected-file-adoption-step)
  - [Main Instructions File](#main-instructions-file)
  - [Modular Instructions](#modular-instructions)
  - [Merging with Existing Copilot Instructions](#merging-with-existing-copilot-instructions)
  - [Creating Instructions for Other Languages](#creating-instructions-for-other-languages)
  - [Agent Instruction Files (Multi-Platform Support)](#agent-instruction-files-multi-platform-support)
- [Adopting Markdown Linting](#adopting-markdown-linting)
  - [If You Don't Have package.json](#if-you-dont-have-packagejson)
  - [If You Already Have package.json](#if-you-already-have-packagejson)
  - [Copying the Configuration](#copying-the-configuration)
  - [Testing Markdown Linting](#testing-markdown-linting)
- [Adopting Pre-commit Hooks](#adopting-pre-commit-hooks)
  - [Local Validation Prerequisites](#local-validation-prerequisites)
  - [If You Don't Have Pre-commit Configured](#if-you-dont-have-pre-commit-configured)
  - [If You Already Have Pre-commit Configured](#if-you-already-have-pre-commit-configured)
  - [Customizing Hooks](#customizing-hooks)
- [Adopting JSON/YAML Toolchain](#adopting-jsonyaml-toolchain)
- [Adopting CI Workflows](#adopting-ci-workflows)
  - [Understanding Workflow Dependencies](#understanding-workflow-dependencies)
  - [Pre-commit-Only CI Without Python Project CI](#pre-commit-only-ci-without-python-project-ci)
  - [Markdown Lint Workflow](#markdown-lint-workflow)
  - [Auto-fix Pre-commit Workflow](#auto-fix-pre-commit-workflow)
  - [Placeholder Check Workflow](#placeholder-check-workflow)
  - [Python CI Workflow](#python-ci-workflow)
    - [If You Already Have pyproject.toml](#if-you-already-have-pyprojecttoml)
  - [PowerShell CI Workflow](#powershell-ci-workflow)
  - [Merging with Existing CI](#merging-with-existing-ci)
- [Adopting PSScriptAnalyzer Configuration](#adopting-psscriptanalyzer-configuration)
  - [Copying the Configuration](#copying-the-configuration-1)
  - [Using the Configuration](#using-the-configuration)
  - [Analyzer Debt Triage for Existing Repositories](#analyzer-debt-triage-for-existing-repositories)
  - [Customizing Rules](#customizing-rules)
- [Validation and Testing](#validation-and-testing)
  - [Verify All Configurations Work](#verify-all-configurations-work)
  - [Troubleshooting Common Issues](#troubleshooting-common-issues)
- [Cleanup and Documentation](#cleanup-and-documentation)
  - [Files to Review After Adoption](#files-to-review-after-adoption)
  - [Updating Your Project Documentation](#updating-your-project-documentation)
- [Migration Notes for Existing Terraform Repos](#migration-notes-for-existing-terraform-repos)
- [Next Steps](#next-steps)
- [Summary Checklist](#summary-checklist)

---

## What This Template Provides

This template repository includes several features you can adopt individually or together:

| Feature | Description |
| --- | --- |
| **GitHub Copilot Instructions** | Comprehensive coding standards that guide AI-assisted development |
| **Issue Templates** | Structured templates for bug reports, feature requests, and documentation issues |
| **PR Template** | Checklist-based template for consistent pull request reviews |
| **CI Workflows** | GitHub Actions workflows for linting, testing, and validation |
| **Pre-commit Hooks** | Automated code quality checks before commits |
| **Linting Configurations** | Pre-configured settings for markdownlint, PSScriptAnalyzer, TFLint, and yamllint |
| **Data-File Validation** | JSON, YAML, GitHub Actions, and JSON Schema example validation through pre-commit and `data-ci.yml` |
| **Template Sync Support** | `.template-sync/marker.yml`, `.template-sync/manifest.yml`, `.template-sync/instruction-contracts.yml`, the first-adoption working-tree runner, the marker-aware retained-state and instruction-contract validation helpers, the adoption difficulties journal helper and scaffold, and the candidate table generator with read-only first-adoption preflight/questionnaire, raw state reporting, and future-sync ledger modes |
| **Dependabot** | Automated dependency update monitoring |
| **CODEOWNERS** | Automatic reviewer assignment for pull requests |
| **Multi-Agent Support** | Instruction files for Cursor Agent, Hermes Agent, Claude Code, OpenAI Codex CLI, and Gemini Code Assist |

---

## Prerequisites

### Existing Repository Requirements

Before adopting template features, ensure your repository meets these requirements:

- [ ] **GitHub remote configured:** Your repository must be hosted on GitHub
- [ ] **Clean working tree:** All changes should be committed (`git status` shows no pending changes)
- [ ] **Working on a feature branch:** Recommended to avoid issues with your main branch

**Create a feature branch for this work:**

```bash
# Navigate to your repository
cd /path/to/your/repository

# Ensure you're on your main branch and up to date
git checkout main
git pull origin main

# Create a feature branch for template adoption
git checkout -b feature/adopt-template-features
```

### Tools Needed

The tools you need depend on which features you plan to adopt:

| Feature | Required Tools |
| --- | --- |
| Issue Templates, PR Template, CODEOWNERS, Dependabot | None (GitHub web interface only) |
| Copilot Instructions | None |
| Markdown Linting | Node.js |
| Pre-commit Hooks | Python, pre-commit; Terraform and TFLint if retaining Terraform hooks |
| Template Sync Support | Python plus the schema validation dependencies installed with the template's development or pre-commit tooling |
| Python CI Workflow | Python |
| PowerShell CI Workflow | PowerShell |

> **Python runtime note:** Python can remain a development-tool runtime even when your repository does not contain Python project source. Keep Python available anywhere you run `pre-commit`, `check-jsonschema`, `check-metaschema`, or repo-local Python hooks. Removing `.github/workflows/python-ci.yml`, `src/`, or Python tests does not by itself remove Python from validation tooling.

**Verify your installations:**

**Windows (PowerShell):**

```powershell
# Check Git version
git --version

# Check Python version (if adopting Python features or pre-commit)
# Python 3.14 or 3.15 is required by this template's pre-commit hooks and CI workflows
python --version

# Check pip version (if adopting Python features or pre-commit)
python -m pip --version

# Check Node.js version (if adopting markdown linting)
node --version
```

**macOS/Linux/FreeBSD:**

```bash
# Check Git version
git --version

# Check Python version (if adopting Python features or pre-commit)
# Python 3.14 or 3.15 is required by this template's pre-commit hooks and CI workflows
python3 --version

# Check pip version (if adopting Python features or pre-commit)
pip3 --version

# Check Node.js version (if adopting markdown linting)
node --version
```

> **Need to install these tools?** See the [Prerequisites section in GETTING_STARTED_NEW_REPO.md](GETTING_STARTED_NEW_REPO.md#prerequisites) for detailed installation instructions.

---

## Planning Your Adoption

### Feature Decision Matrix

Use this matrix to decide which features to adopt based on complexity and dependencies:

| Feature | Files Involved | Dependencies | Complexity |
| --- | --- | --- | --- |
| Issue Templates | `.github/ISSUE_TEMPLATE/` | None | Low |
| PR Template | `.github/pull_request_template.md` | None | Low |
| Copilot Instructions | `.github/copilot-instructions.md`, `.github/instructions/` | None | Low |
| CODEOWNERS | `.github/CODEOWNERS` | None | Low |
| Dependabot | `.github/dependabot.yml` | None | Low |
| Security Policy | `SECURITY.md` | None | Low |
| VS Code Settings | `.vscode/settings.json` | None | Low |
| Markdown Linting | `.markdownlint.jsonc`, `package.json`, npm scripts | Node.js | Medium |
| Pre-commit Hooks | `.pre-commit-config.yaml`, `.github/scripts/terraform_hooks.py` if retaining Terraform hooks | Python, pre-commit; Terraform and TFLint for Terraform hooks | Medium |
| Template Sync Support | `.template-sync/marker.yml`, `.template-sync/manifest.yml`, `.template-sync/instruction-contracts.yml`, `.template-sync/scripts/materialize_downstream_adoption.py`, `.template-sync/scripts/run_first_adoption_checks.py`, `.template-sync/scripts/validate_marker.py`, `.template-sync/scripts/validate_instruction_contracts.py`, `.template-sync/scripts/generate_sync_candidates.py` (`--preflight` / `--questionnaire`, `--full-state`, `--ledger`, `--ledger-only`), `.template-sync/scripts/initialize_adoption_journal.py`, `templates/adoption/_TEMPLATE-ADOPTION-DIFFICULTIES.md`, `schemas/template-sync-marker.schema.json`, `schemas/template-sync-manifest.schema.json`, `schemas/template-sync-instruction-contracts.schema.json` | Python and schema validation dependencies | Medium |
| PowerShell CI Workflow | `.github/workflows/powershell-ci.yml` | PowerShell, Pester | Medium |
| PSScriptAnalyzer Config | `.github/linting/PSScriptAnalyzerSettings.psd1` | PowerShell | Low |
| Python CI Workflow | `.github/workflows/python-ci.yml` | Python project structure | High |
| Agent Instruction Files | `.cursor/rules/repository-instructions.mdc`, `.hermes.md`, `CLAUDE.md`, `AGENTS.md`, `GEMINI.md` | Adopt `.github/copilot-instructions.md` first | Low |

### First-Adoption Preflight Checklist

When this is the first import of template content into an existing repository, create or update a root `_TODO-repo-init.md` checklist before adopting template files whose contents depend on unresolved maintainer choices. If the repository already records these answers in `_TODO-repo-init.md`, `.template-sync/marker.yml`, or an equivalent committed adoption note named by a prior adoption procedure, carry those answers forward and do not re-ask resolved questions.

#### Review intended public artifacts for private context

Bootstrap, read-only preflight, and the first-adoption ledger and summary reports stop when the authoritative structured state block is malformed or has an unsupported schema version. Have the maintainer correct the state before rerunning the helper.

Use this checkpoint for a new repository or the first import into an existing repository. You can do the review by hand without template helpers, language lint tools, or a scanner.

1. **Identify the audience and artifacts.** Include selected existing material and new output. Review the README and other documents, code comments, tests, fixtures, contribution guidance, issue templates, issue drafts, and generated reports. Include examples, fenced text, and ignored files selected for sharing. Git ignore rules and parser exclusions do not determine who will see the material.
2. **Translate before writing public content.** The maintainer or an authorized agent can turn a necessary private planning fact into a requirement readers can verify from the repository or link to a public reference they can inspect. Private context includes both material unsuitable for the destination and explanations that rely on sources readers cannot access. Examples include private paths, tenant or device identifiers, customer identities or data, and unpublished roadmap, presentation, or event plans. Verify authorization and suitability for the specific destination before including any such material. Syntax and escaping do not establish suitability.
3. **Ask a question safe for the intended audience when translation is blocked.** Name the decision needed without requesting or repeating the private source. Leave the affected material out of the candidate and keep the affected files and publications open. Continue independent authorized work.
4. **Review the actual artifacts before final validation.** The maintainer checks the files and outputs in the form readers will see, including rendered text and generated drafts. A checked box, a claim that private inputs were never used, successful lint or path checks, and zero scan matches cannot establish this review. If material changes after review, have the maintainer review the affected additions or changes and make a fresh decision before completion.
5. **Record the maintainer's decision in `_TODO-repo-init.md`.** Resolve the checkpoint only when private dependencies have been removed or safely replaced, the maintainer has reviewed the current artifacts, and no known private-context item remains. Only the maintainer makes this decision. An authorized agent may record it with attribution to the maintainer.

Use the stable key `privacy.private_context_quarantine`. The bootstrap checklist, read-only preflight, and first-adoption ledger display the same structured decision. If you use a manual checklist, add the item under **First-Adoption Privacy Review** from the example below. Record the maintainer's decision by updating its visible `State` value in `_TODO-repo-init.md`.

| State | When to use it |
| --- | --- |
| `not_yet_asked` | The review question is unanswered. Start here and keep affected work unfinalized. |
| `asked_and_deferred` | The maintainer deliberately postponed review. Keep affected files and publications unfinalized. |
| `unavailable_manual_review_required` | Available safe tools or context cannot support completion. Keep affected work unfinalized until the maintainer can review it. |
| `resolved` | The maintainer resolved the checkpoint for the material reviewed at that time. Use the current review to finalize. |

On resume, use the recorded decision and check whether the intended artifacts have changed. A saved resolution records an earlier decision. Confirm maintainer attribution independently and confirm that the review covers the current artifacts before finalizing. The maintainer can correct a decision by returning it to an unresolved state.

Bootstrap prints a proposal by default. Use `--write --update-existing-todo-state` for an authorized update confined to its owned block. If the visible reminder is missing, propose the item for insertion or update a generated block already authorized for editing. If the selected workflow reserves the checklist to the maintainer, give the maintainer the proposed item to add. The decision supplies no edit authority. Obtain protected-file authorization separately.

If you adopt the helpers after manual review, have the maintainer or an explicitly authorized agent transfer the confirmed decision to the bootstrap-owned structured record under the same key. Set `status` to the confirmed state. For `resolved`, set both `answer` and `dependent_file_status` to `reviewed`. For an unresolved state, keep `answer` empty and set `dependent_file_status` to `not_finalized`. The structured `owner` and `evidence` fields may be empty. Regeneration preserves the recorded structured decision without inferring it from visible text or the checkbox.

Use the structured record to check the current stored value in a bootstrap-managed checklist. The generated visible status shows the value at generation time.

Keep the structured decision limited to its prescribed fields and values. Record process evidence in the adoption journal. Record only that private planning context was omitted, a neutral category when safe, the remaining public requirement, the review state, and a safe follow-up. Keep raw values, private excerpts and source paths, raw scan markers, and hashes of private values out of answers, notes, evidence, file lists, journal entries, generated Markdown, console output, and hidden JSON. Review existing state, manually supplied free text, and generated reports for the intended audience before sharing.

The maintainer can complete the review by hand. If you choose a local scan, run it against the final intended artifacts before final validation. Repeat affected checks after content or scan configuration changes. Record scan use in public-safe prose, outside the structured decision.

- **performed** when the scan completed. Describe its limited scope without recording raw markers.
- **not run** when you did not run a scan.
- **not applicable** when the scan does not fit the artifacts. Give a reason safe for the intended audience.
- **incomplete** when the scan was partial or failed.

The maintainer reviews the actual artifacts in all four cases.

- **Translation.** For a fictional tile game, publish “When the tile bag is empty, skip the draw step,” and add a matching test. Omit the private planning detail. A fictional public example path such as `examples/tile-game/empty-bag.txt` can appear in ordinary guidance when suitable for the destination.
- **Deferral.** The fictional game fixture still needs a publishable illustration. Leave it out of the candidate and ask, “Can we use an original drawing for the empty-bag fixture?” Keep the work unfinalized until the replacement and review are complete.
- **Optional scan.** For the fictional game instructions, record, “Scan not applicable because this example has no suitable marker set. The maintainer reviewed the intended text.” The maintainer can resolve the checkpoint when the review conditions are met. Review any later addition before completion.

#### Inspect adoption state and prepare the candidate

If you want an AI coding agent to help run this discovery step, use [Prompt 0: Existing Repository Adoption Preflight](https://github.com/franklesniak/copilot-repo-template/blob/HEAD/COPILOT_CHAT_PROMPTS.md#prompt-0-existing-repository-adoption-preflight) in `COPILOT_CHAT_PROMPTS.md`. The prompt is an operator aid for collecting preflight facts and questions; this guide and [TEMPLATE_UPDATE_PROCEDURE.md](https://github.com/franklesniak/copilot-repo-template/blob/HEAD/TEMPLATE_UPDATE_PROCEDURE.md) remain the authoritative adoption and sync procedures.

After copying `.template-sync/manifest.yml`, `.template-sync/scripts/generate_sync_candidates.py`, `.template-sync/scripts/validate_marker.py`, and the template-sync schemas, run the read-only preflight mode before finalizing `_TODO-repo-init.md` or policy-dependent files:

```bash
python .template-sync/scripts/generate_sync_candidates.py --preflight
```

Use `--include-github-metadata` only when the maintainer explicitly opts in to read-only GitHub metadata lookup through the `gh` CLI. Without that flag, the report labels GitHub-only settings as manual-review items instead of guessing.

#### Supply recorded GitHub settings evidence

Use `--github-settings-evidence-stdin` when you already have public-safe evidence to show in the new checklist. The preflight and bootstrap commands read the same UTF-8 JSON from standard input only when you pass the flag. The evidence flag reads the supplied records locally and leaves the existing state block alone. Bootstrap copies the rendered evidence to a new checklist only with its existing authorized `--write` option. If the checklist already exists, the evidence appears in the proposal and the maintainer can apply it to their visible notes.

```bash
python .template-sync/scripts/generate_sync_candidates.py --preflight --github-settings-evidence-stdin < settings-evidence.json
python .template-sync/scripts/bootstrap_first_adoption.py --github-settings-evidence-stdin < settings-evidence.json
```

In PowerShell 7, pass the file through the pipeline. This script block sets UTF-8 output for the native Python commands in its own scope.

```powershell
& {
    $OutputEncoding = [System.Text.UTF8Encoding]::new($false)
    Get-Content -LiteralPath ./settings-evidence.json -Raw -Encoding utf8 |
        python .template-sync/scripts/generate_sync_candidates.py --preflight --github-settings-evidence-stdin
    Get-Content -LiteralPath ./settings-evidence.json -Raw -Encoding utf8 |
        python .template-sync/scripts/bootstrap_first_adoption.py --github-settings-evidence-stdin
}
```

Set `host` and `repository` to match the downstream Git remote. The commands prefer `origin` when present and otherwise use eligible non-template remotes. A JSON object alone cannot identify the target without a matching remote. For GitHub Enterprise Server, also pass the explicit `--github-api-base` for that remote. This identifies the host locally when you supply evidence. The separately optional metadata flag still controls live lookup. To identify a GitHub Enterprise Server target before any settings have been observed, supply the identity with an empty `settings` object, such as `{"host":"git.example.com","repository":"example/project","settings":{}}`, and add `--github-api-base https://git.example.com/api/v3` to the command. The checklist leaves remote state unobserved. Under `settings`, enter only the available records for `private_vulnerability_reporting`, `discussions`, `labels`, `default_branch`, or `branch_protection`. Use the target host's official documentation and record the **actual** HTTPS URL checked on `docs.github.com`. For GitHub Enterprise Server, choose the deployed version and use an `/enterprise-server@` path segment. For github.com, use a URL without that segment. Use `YYYY-MM-DD` UTC calendar dates for `confirmed_on`, `checked_on`, and `observed_on`. Supply a date on or before the current UTC date. A host observation, a reported completed action, and a documentation check each have their own date and source.

When live lookup uses GitHub CLI for the public service, confirm that `gh` targets `github.com`, including the value of `GH_HOST` if it is set. If the lookup host is uncertain, leave the corresponding observation unresolved and verify the setting on the target repository.

Use `owner_decision` for the recorded `choice` and `source`. Use `owner_confirmation` for actual state, with `setting`, `value`, `actor`, `confirmed_on`, and `source`. Each settings entry accepts one confirmation. Under `branch_protection`, choose either a rulesets confirmation or a classic protection confirmation. Independently available provider observations can still describe both. A policy choice or reported completed action does not establish actual host state.

| `settings` entry | `owner_confirmation.setting` | Actual `value` |
| --- | --- | --- |
| `private_vulnerability_reporting` | `private_vulnerability_reporting` | `true` or `false` |
| `discussions` | `discussions` | `true` or `false` |
| `labels` | `labels` | Complete array of label names for an owner confirmation |
| `default_branch` | `default_branch` | Nonempty branch name |
| `branch_protection` | `rulesets` | Array of observed names or objects with a `name` and any observed `id`, `target`, `enforcement`, or `bypass_actors_count` fields |
| `branch_protection` | `branch_protection` | A Boolean, an object of observed protection details, or `null` for confirmed absence |

Use an empty array only for a confirmed empty collection. A nonempty ruleset list reports the rulesets you observed. Omitted names in that list do not establish absence. If two observed rulesets share a name, include their distinct positive integer IDs and verify them manually when a name-based comparison is ambiguous. Use nonnegative integers for bypass actor counts. Leave an unavailable observation unresolved. When observed states disagree, keep dependent work pending while you reconcile them.

Use `action_completion` to name an action the owner reports completing. Include `action`, `actor`, `confirmed_on`, and `source`. Record any remaining action and dependent status separately. Use `documentation_check` for the actual official `url` and `checked_on` date.

```json
{
  "host": "github.com",
  "repository": "example/project",
  "settings": {
    "discussions": {
      "owner_decision": {
        "choice": "Enable Discussions and add a live link",
        "source": "Maintainer decision recorded in the adoption checklist"
      },
      "owner_confirmation": {
        "setting": "discussions",
        "value": true,
        "actor": "Maintainer",
        "confirmed_on": "2026-06-03",
        "source": "Maintainer checked the Discussions tab after enabling"
      },
      "action_completion": {
        "action": "Enabled Discussions",
        "actor": "Maintainer",
        "confirmed_on": "2026-06-03",
        "source": "Maintainer recorded the completed Settings change"
      },
      "documentation_check": {
        "url": "https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/enabling-features-for-your-repository/enabling-or-disabling-github-discussions-for-a-repository",
        "checked_on": "2026-06-02"
      },
      "action": "Verify the issue template link",
      "owner": "Maintainer",
      "trigger": "Once the link change is ready for review",
      "dependent_status": "Issue template pending"
    }
  }
}
```

For required CI checks, supply `completed_checks` under `branch_protection`. Include `revision` (the full commit SHA), `source` (the run or checked collection), `observed_on`, `pagination` (`complete` or `partial`), `workflows_complete` (true only once the applicable runs have finished), and `checks` (the observed records). Each record has `name`, `head_sha`, `status`, `conclusion`, `started_at`, and `completed_at`. Use offset-bearing timestamps for `started_at` and `completed_at`. A check must finish by the end of the collection's UTC date and by the current instant. Include optional `diagnostics` to explain missing evidence. Review exact observed names only after the first applicable runs finish and your collection is complete. The checklist leaves an incomplete collection pending and lists each observed completed context once for the maintainer to consider. For the selected revision, completed `success`, `failure`, `neutral`, `timed_out`, and `action_required` checks count as executed when their timestamps satisfy the collection limits. Completed `skipped` and `stale` checks and checks from other revisions are excluded. An applicable `cancelled` check keeps the collection pending.

The preflight report includes a **Raw First-Adoption State** section. Use it to separate initialized template-sync state from local clutter:

- **Marker Evidence** reports `.template-sync/` directory presence separately from `.template-sync/marker.yml`. A `.template-sync/` directory without `.template-sync/marker.yml` means sync support files may be present, but authoritative marker state is not initialized.
- **Adoption Notes** reports existing `_TODO-repo-init.md` and `_ADOPTION-DIFFICULTIES.md` files. `_TODO-repo-init.md` records decisions; `_ADOPTION-DIFFICULTIES.md` records process evidence.
- **Tracked Files**, **Untracked Files**, and **Ignored Files And Directories** are Git state. Use these sections to spot uncommitted adoption files, ignored generated content, and unexpected local files before copying template content.
- **Physical Empty Directory Trees** are filesystem state, not Git adoption state. Git does not track empty directories, so treat these as layout evidence only.
- **Missing State Files** calls out absent `_TODO-repo-init.md`, `_ADOPTION-DIFFICULTIES.md`, and `.template-sync/marker.yml` separately so a missing marker is not hidden by the presence of `.template-sync/`.
- **High-Signal Path Inventory** summarizes `.template-sync/`, `.github/`, root agent files, `.cursor/`, `.claude/`, `.codex/`, `.vscode/`, and `node_modules/` without deeply listing generated dependency trees by default.

Default raw state output is bounded and deterministic: each category prints a count, a lexicographically ordered sample, and an explicit remainder count when more entries exist. When you need every entry, rerun preflight in full-state mode:

```bash
python .template-sync/scripts/generate_sync_candidates.py --preflight --full-state
```

Create an adoption difficulties journal when the adoption work exposes blockers, surprises, manual workarounds, or risks that should survive context loss but are not maintainer decisions:

```bash
python .template-sync/scripts/initialize_adoption_journal.py
```

The helper creates `_ADOPTION-DIFFICULTIES.md` only when it is absent and never overwrites existing content. Use `--journal-path` to keep the journal somewhere else:

```bash
python .template-sync/scripts/initialize_adoption_journal.py --journal-path notes/adoption-difficulties.md
```

Use the journal for timestamped or phase-based evidence: what happened, why it mattered, impact or risk, resolution or workaround, follow-up, related files, and related commands. Do not use it as the source of truth for selected modules, protected-file decisions, reviewed template commits, or unresolved policy decisions; those remain in `.template-sync/marker.yml` and `_TODO-repo-init.md`.

After context loss, interruption, or compaction, reread `_ADOPTION-DIFFICULTIES.md` when present, `_TODO-repo-init.md`, `.template-sync/marker.yml` when present, and the current raw repository state before continuing.

After retained modules, source repository, a reviewed source checkout or locally available upstream ref, and protected-file decisions are known, you may run the one-shot materialization helper against a target working tree:

```bash
python .template-sync/scripts/materialize_downstream_adoption.py --help
```

The helper copies only retained manifest-owned files, removes inline blocks for excluded modules, optionally reuses the approved placeholder replacement helper against a staging tree, and refuses to overwrite non-identical existing target files unless a path-scoped decision authorizes or records the conflict. Use `--template-root` for an existing source checkout, or use `--template-ref REF` / `--template-revision FULL_SHA` with `--template-repo PATH` to let the helper create and remove a private detached source worktree from locally available Git objects. The helper does not fetch, pull, merge, or rebase.

For `--template-root`, the summary can report an observed source commit when the local root is a complete, clean Git worktree at its top level. That reported commit is source-checkout identity only; it is not automatically reviewed state and is not written to `template_sync.last_reviewed_template_commit` by default. After completing adoption review, rerun with `--stamp-resolved-source-as-reviewed`, or pass `--last-reviewed-template-commit FULL_SHA`. The stamp flag is an operator assertion that review is complete and that the clean local source commit is the intended upstream lineage; a clean local `HEAD` proves local checkout state, not lineage by itself.

Local-root stampability covers tracked content and rejects dirty tracked files plus non-ignored untracked files; ignored untracked files are outside the stampability gate. A `--template-root` inside a subdirectory of a larger Git worktree is not stampable and is not promoted to the worktree root. Sparse checkout, skip-worktree, and assume-unchanged states are not stampable because tracked files can be absent or hidden while ordinary status remains clean. On Git older than 2.36, or when Git version parsing fails, configured `core.fsmonitor` also makes a local root not stampable; use a Git executable detected as 2.36 or newer, or pass `--last-reviewed-template-commit FULL_SHA` after review. Template sources that record submodule gitlinks are not stampable because the materializer neither initializes nor verifies submodules. Restore a full template source checkout before materializing from it when any of these conditions apply.

For `--template-ref` and `--template-revision`, the helper reports the supplied source ref or revision, resolved source SHA, source repository, diagnostic temporary checkout path, cleanup status, and target root, then rejects a reviewed SHA that differs from the resolved source SHA. Do not copy any materialized source SHA into `template_sync.last_reviewed_template_commit` until adoption review is complete. In a non-empty repository, conflicts for existing files such as `README.md`, `LICENSE`, and `.gitignore` are expected first-adoption decisions. Resolve them per path through `template_sync.local_overrides`, `template_sync.protected_file_decisions`, or `template_sync.deferred_protected_candidates`; they are not runtime/tool failures.

When an existing repository already has owner-approved license text under an alternate root filename such as `LICENSE.txt` or `LICENSE.md`, the materializer can normalize that text to the platform-standard root `LICENSE` path:

```bash
python .template-sync/scripts/materialize_downstream_adoption.py \
  --target-root /path/to/downstream \
  --source-repo https://github.com/franklesniak/copilot-repo-template.git \
  --included-module baseline \
  --preserve-existing-license \
  --license-source-path LICENSE.txt
```

This preservation path copies the existing source text byte for byte to root `LICENSE`, suppresses the template `LICENSE`, and records a `template_sync.local_overrides` `SKIP` decision for `LICENSE` when template-sync support is retained. It leaves the source in place and reports it for [separate manual review](OPTIONAL_CONFIGURATIONS.md#review-a-preserved-alternate-license-before-removal). If the downstream repository already has root `LICENSE`, use the ordinary same-path `template_sync.local_overrides` `SKIP` decision. Do not use the alternate-path flags in that case.

Use generated review artifacts to focus source inspection around materialization. Run `python .template-sync/scripts/generate_sync_candidates.py --ledger-only --first-adoption` for the ledger with the privacy checkpoint. Replace `--ledger-only` with `--summary` for a concise first-adoption handoff. During routine sync, use `--ledger` with a candidate delta or `--ledger-only` for full reconciliation. Use `--summary` for a general handoff. To save a ledger snapshot, add `--write-ledger PATH`. Use separate repository-relative paths for separate snapshots because a later write to the same path replaces the earlier snapshot.

Use the concrete `_TODO-repo-init.md` example in [GETTING_STARTED_NEW_REPO.md](GETTING_STARTED_NEW_REPO.md#first-adoption-preflight-checklist) and keep only the items that are unresolved for this repository. Discovery may inspect files and Git metadata first, but agents and maintainers MUST NOT invent contact emails, reporting channels, branch protection policy, CODEOWNERS identities, GHES hosts, label availability, GitHub repository settings, or adoption modes beyond the documented default.

When governance, security, community, CODEOWNERS, issue-template, PR-template, or other template-derived file content depends on unknown owner policy, ask the owner a concrete question before finalizing that file. The checklist records the answer or deferral state; it does not replace asking, and generated or adopted files MUST NOT ship unresolved placeholders or misleading policy defaults.

The default adoption mode for protected files and template-derived governance, community, process, workflow, and collaboration files is `minimal-preservation`: keep upstream wording and structure, substitute placeholders, trim sections owned by unadopted manifest modules, fix broken links, and record required local overrides in `.template-sync/marker.yml` when template sync support is retained. Select `tailored` only when the maintainer explicitly approves an edit beyond `minimal-preservation`, such as one new local rule or a broader rewrite, for a specific file or file set. For protected files, record that choice in `template_sync.protected_file_decisions` with the required authorization fields before editing. For non-protected files, record that choice before editing in `_TODO-repo-init.md`, an applicable marker override, or another committed adoption note. When the marker remains after adoption, also make the applicable same-change marker record updates. Use the local Template Sync Marker Records subsection when available, or the [upstream subsection](https://github.com/franklesniak/copilot-repo-template/blob/HEAD/.github/copilot-instructions.md#template-sync-marker-records). If the marker after the change has a `last_reviewed_template_commit` that contains the subsection, replace `HEAD` in the link with that commit.

Separate the checklist into:

- **Discoverable repository state:** owner/name, default branch, existing files, existing `.template-sync/marker.yml`, and any committed adoption notes.
- **Manual GitHub settings:** private vulnerability reporting, Discussions, labels such as `triage`, and default-branch protection or rulesets.
- **Maintainer policy decisions:** Code of Conduct contact method, security reporting channel, CODEOWNERS owner/team identity, adoption mode for protected and template-derived files, explicit `tailored` opt-ins, and any GHES host override.
- **Protected-file adoption decisions:** protected instruction-file identification, edit authorization, removal authorization, and marker updates.
- **Unresolved settings:** concrete owner questions, exactly one deferral state, and dependent file/status impact.
- **Resolution evidence:** proof of resolved settings, intentionally deferred items, and placeholder/default safety.

Maintainers should expect concrete questions before adoption is finalized, especially:

- Which contact path should `CODE_OF_CONDUCT.md` publish?
- Which vulnerability reporting channel should `SECURITY.md` publish?
- Which CODEOWNERS owner or team and label-dependent issue-template behavior should be used?
- Should the recorded default branch be kept or renamed, surfaced neutrally even when it is not `main`?

Use this copyable starting point and remove only items that are already resolved for this repository:

```markdown
# Repository Initialization Checklist

This file records first-adoption decisions for this downstream repository. It is downstream-owned state, not an upstream template file, and is excluded from upstream template sync candidate review.

Keep unresolved items in this file until the maintainer completes them through the GitHub UI, an authorized GitHub connector, a safe API call, or a later maintainer action. Do not create this file in the upstream template repository unless the template manifest and sync procedure are deliberately changed to handle it.

When a template-derived file depends on unknown governance, security, community, CODEOWNERS, issue-template, PR-template, or other owner policy, ask the owner a concrete question before finalizing that file. Record unresolved dependent-file items only after the question and the dependent file/status impact are identified.

## Discoverable Repository State

- [ ] Repository owner/name recorded from the GitHub URL or Git remote: `OWNER/REPO`
- [ ] Repository visibility recorded: `[public, private, or internal]`
- [ ] Repository default branch recorded neutrally from GitHub or `git remote show origin`: `[recorded default branch]`
- [ ] Existing `SECURITY.md`, `CODE_OF_CONDUCT.md`, `.github/CODEOWNERS`, issue templates, PR template, and `.github/dependabot.yml` reviewed before replacement.
- [ ] Existing `.template-sync/marker.yml`, `_TODO-repo-init.md`, or equivalent adoption note checked before asking repeated questions.
- [ ] Existing labels reviewed in GitHub under **Issues** > **Labels**.
- [ ] Existing Discussions state reviewed in GitHub under **Settings** > **General** > **Features**.
- [ ] Existing repository rulesets or branch protection reviewed in GitHub under **Settings** > **Rules**.

## Manual GitHub Settings

Use these fields after you identify a GitHub adoption target. If the host is still unknown, keep the five GitHub decisions pending until you identify it. Check the official documentation for the host and, for GitHub Enterprise Server, its deployed version. Use the GitHub UI for supported features when `gh` is unavailable. Use a connector or API only when that read is authorized and supported. Keep inaccessible and incomplete observations unresolved. A dated owner confirmation of a completed action counts as owner evidence. A choice to act or a local file edit supplies no evidence of a host change.

- [ ] Private vulnerability reporting decision: `[enable, leave disabled, or not available]`
  - **Owner decision:** `[not yet asked, choice, or intentional deferral]`
  - **Remote state verified:** `[value, completeness, source, observation date, and diagnostics]` Check **Settings** > **Advanced Security** where available.
  - **Manual action required:** `[action, owner, target date or trigger, completion evidence, and SECURITY.md status]` After enabling, verify the reporting option and any related `SECURITY.md` links before finalizing them.
  - **Official documentation URL checked:** Unchecked. [Configuring private vulnerability reporting for a repository](https://docs.github.com/en/code-security/how-tos/report-and-fix-vulnerabilities/configure-vulnerability-reporting/configure-for-a-repository) Record the actual URL and check date.
- [ ] GitHub Discussions decision: `[enable or leave disabled]`
  - **Owner decision:** `[not yet asked, choice, or intentional deferral]`
  - **Remote state verified:** `[value, completeness, source, observation date, and diagnostics]` Check **Settings** > **General** > **Features** where available.
  - **Manual action required:** `[action, owner, target date or trigger, completion evidence, and issue-template status]` If the owner chooses a live Discussions link, ask them to enable Discussions first. Keep the link pending until enablement is verified.
  - **Official documentation URL checked:** Unchecked. [Enabling or disabling GitHub Discussions for a repository](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/enabling-features-for-your-repository/enabling-or-disabling-github-discussions-for-a-repository) Record the actual URL and check date.
- [ ] Labels decision, including `triage`: `[create, skip, or already present]`
  - **Owner decision:** `[not yet asked, choice, or intentional deferral]`
  - **Remote state verified:** `[labels observed, completeness, source, observation date, and diagnostics]` Check **Issues** > **Labels** where available. A partial list leaves omitted labels unverified.
  - **Manual action required:** `[action, owner, target date or trigger, completion evidence, and issue-template status]` Review `triage` with description `Needs triage` and color `d4c5f9` unless the owner chooses a different label. Keep a deferred label pending until its trigger. Apply permission to render a future label only to that label's recorded decision.
  - **Official documentation URL checked:** Unchecked. [Managing labels](https://docs.github.com/en/issues/using-labels-and-milestones-to-track-work/managing-labels) Record the actual URL and check date.
- [ ] Default branch decision: `[keep recorded default branch, rename, or defer]`
  - **Owner decision:** `[not yet asked, choice, or intentional deferral]`
  - **Remote state verified:** `[default branch, completeness, source, observation date, and diagnostics]` Record the current branch without recommending a rename. On GitHub.com, use the repository branch dropdown, then **View all branches** > **All**. The default branch is listed first. If you can open repository **Settings**, you can also check **Default branch** there. For GitHub Enterprise Server, follow the deployed version's documentation.
  - **Manual action required:** `[action, owner, target date or trigger, completion evidence, and dependent status]` Keep a deferral pending until its trigger. If the owner elects to rename, account for clones, open PRs, protection or rulesets, documentation, and CI references.
  - **Official documentation URL checked:** Unchecked. [Viewing branches in your repository](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-branches-in-your-repository/viewing-branches-in-your-repository) or [Changing the default branch](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-branches-in-your-repository/changing-the-default-branch) Record the actual URL and check date.
- [ ] Repository ruleset or branch-protection decision for the default branch: `[create ruleset, use classic branch protection, leave unchanged, or defer]`
  - **Owner decision:** `[not yet asked, choice, or intentional deferral]`
  - **Remote state verified:** `[ruleset and protection observations, completeness, source, observation date, and diagnostics]` Check **Settings** > **Rules** where available.
  - **Manual action required:** `[action, owner, target date or trigger, completion evidence, and workflow status]` Review required checks, reviews, push and deletion restrictions, bypass roles, and enforcement. If the owner chooses required CI checks, wait for the first applicable workflows to finish. Record the exact names of checks that ran and completed, including renamed checks, from a complete collection associated with the relevant run or revision. Count each selected context once and leave unmatched examples out. The owner selects and configures the required checks.
  - **Official documentation URL checked:** Unchecked. [Creating rulesets for a repository](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/creating-rulesets-for-a-repository) or [Managing a classic branch protection rule](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/managing-a-branch-protection-rule) Record the actual URL and check date.

Keep documentation check dates, host observation dates, and completed-action dates separate. Record UTC dates and resolve conflicting observations before finalizing work that depends on them. These visible fields guide the maintainer's checklist. Resume with the maintainer's existing notes and answers, and use the existing structured-state update option only for the owned state block. The fields provide no permissions to edit protected files or change GitHub settings.

## Maintainer Policy Decisions

- [ ] Code of Conduct reporting contact method: `[explicit contact email/address, repository-maintainer profile contact, another maintainer-approved contact path, or intentionally deferred (dependent file status recorded)]`
- [ ] Security vulnerability reporting channel: `[private vulnerability reporting, monitored email, both, or intentionally deferred (dependent file status recorded)]`
- [ ] CODEOWNERS owner/team identity: `[@user or @org/team]`
- [ ] Label-dependent issue-template behavior: `[use template labels, choose alternate labels, remove label metadata, or intentionally deferred (dependent file status recorded)]`
- [ ] Adoption mode for protected and template-derived governance, community, process, workflow, and collaboration files: `minimal-preservation` by default; list any specific `tailored` opt-ins.
- [ ] GHES host override: `[none or github.company.com]`

## Protected-File Adoption Decisions

- [ ] Protected instruction files identified before editing: `.github/copilot-instructions.md`, `.github/instructions/*.instructions.md`, `.cursor/rules/*.mdc`, `.hermes.md`, `AGENTS.md`, `CLAUDE.md`, and `GEMINI.md`.
- [ ] When `agent-instructions` is retained, `.github/decision-making-process.md` and `.github/decision-making-stakeholders.md` identified as separate protected paths before editing.
- [ ] Protected-file edits authorized by maintainer: `[none, path-scoped authorization, or deferred]`
- [ ] Protected-file removals authorized by maintainer: `[none, path-scoped authorization, or deferred]`
- [ ] Protected-file authorization bundle selected: `[full selected-agent bundle, Copilot + Codex only, Copilot + Claude Code only, defer all protected files, or path-by-path tailored selection]`
- [ ] `.github/instructions/*.instructions.md` scope expanded to concrete retained-module instruction files: `[list concrete paths]`
- [ ] Copy-ready maintainer authorization wording captured for each authorized protected edit or removal and mapped to marker fields (`authorization_basis`, `authorized_scope`, and `tailored_authorization_basis` for `tailored` records).
- [ ] Unselected protected agent files recorded separately as `[SKIP, REMOVE-LOCAL, DEFER, PROTECTED-REVIEW, or left untouched with rationale]`; smaller bundle selection alone does not authorize deletion.
- [ ] `.template-sync/marker.yml` protected-file decisions updated if template sync support is retained.

## First-Adoption Privacy Review

- [ ] Has the maintainer reviewed the intended public artifacts for private context? Decision key: `privacy.private_context_quarantine`. State: `not_yet_asked`.

## Unresolved Settings

Tag each unresolved item with exactly one deferral state:

- `not yet asked`: the concrete owner question is identified but has not been asked.
- `asked and deferred`: the owner was asked and intentionally deferred the answer; dependent-file status is recorded.
- `unavailable through current safe tooling / manual review required`: the answer could not be determined through current safe tooling and requires owner or manual reviewer action.

- [ ] Items that must be completed later:
  - Question: `[concrete owner question]`; state: `[not yet asked, asked and deferred, or unavailable through current safe tooling / manual review required]`; owner: `[person/team]`; target date or trigger: `[date/event]`; dependency: `[file, workflow, or GitHub setting]`; dependent-file status: `[not finalized, blocked, placeholder removed, local default withheld, or other concrete status]`
- [ ] Dependent files that must not be considered finalized until the unresolved items are complete:
  - `[path]` depends on `[concrete owner question]`; state: `[same deferral state used above]`; status: `[dependent-file status]`

## Resolution Evidence

- [ ] Every unresolved dependent-file item was recorded only after the concrete owner question and dependent file/status impact were identified.
- [ ] Dependent files are finalized only after their policy questions are resolved, or after the owner intentionally chooses `asked and deferred` and the dependent-file status avoids placeholders and misleading defaults.
- [ ] No generated or adopted file ships unresolved placeholders or misleading policy defaults.
- [ ] Evidence captured for every resolved GitHub setting or policy decision: `[commit, PR, screenshot/link, connector result, API response note, or maintainer note]`
- [ ] Deferred items copied into the adoption PR description, sync summary, issue, or other maintainer-owned follow-up with their deferral state.
```

Downstream work may assume a checklist item is complete only after it is recorded as resolved, or after the owner intentionally chooses `asked and deferred` with dependent-file status, in `_TODO-repo-init.md`, `.template-sync/marker.yml`, or the equivalent committed adoption note named by the adoption procedure. Items tagged `not yet asked` or `unavailable through current safe tooling / manual review required` keep dependent files unfinalized.

### Classify Planning Documents Before Import

Before copying or generating planning Markdown for adoption, classify it by its current purpose and framing. Record the intended audience, which work it governs, and which other documents take precedence.

- **Active contract.** Keep requirements used for current implementation, review, or operation under the repository's current validators. A copied `Archived` label has no effect on the classification.
- **Draft work.** State the decisions that are still open and when the draft takes effect. Apply ordinary validation to every imported or generated draft, including drafts that have yet to take effect.
- **Historical provenance.** Apply the non-normative historical-artifact rules for the H1 marker, adjacent explanatory note, source attribution, and safety checks. For mixed material, keep the active requirements in a validated document and place historical excerpts with their framing and attribution intact. [Historical-artifact rules](https://github.com/franklesniak/copilot-repo-template/blob/HEAD/.github/instructions/docs.instructions.md#non-normative-historical-artifacts)

For any imported or generated Markdown, including transcripts and quotations, keep uncertain-origin material, private plans, local paths, and sensitive identifiers in restricted intake outside the public working tree. This includes customer and device identifiers. Ask the responsible owner for a privacy decision about the exact material and proposed public destination. Describe the scope without repeating sensitive text in a shared question, log, or report.

Before including any affected material in a public file, commit, or review artifact, record both the attributable owner decision allowing that inclusion and applicable source permission. Require both records for artifacts labeled `Archived` as well. Preserve the license and required attribution. Continue classification and validation on independent material while either prerequisite is outstanding. Apply the existing safety rules to every artifact, including approved history. Before committing or publishing, inspect the staged diff, rendered documents, and public reports for restricted or unapproved material.

Keep lint, link, and placeholder checks active for repository instructions, contributor documentation, product content, and new guidance. Keep secret, security, and privacy checks active for all artifacts, including preserved history. When the responsible authority approves a quality-rule exception for preserved history, record the approval, exact repository-relative file, validator and rule, reason, and checks that still apply in `_TODO-repo-init.md` or its equivalent committed adoption note. Keep private permission evidence in restricted intake. Limit any validator configuration to the approved file and rule. A directory containing both history and current guidance needs individual decisions. Withdraw the exception when the artifact moves, the path is reused for different content, or the file becomes active. Keep the old record as provenance and reassess any new exception on its own scope. First-adoption path-reference suppressions apply only to quality-debt reporting.

For a downstream repository using markdownlint-cli2 v0.23.3 and a root `.markdownlint.jsonc`, this example belongs in `docs/history/.markdownlint-cli2.jsonc` when `docs/history/` has no subdirectories or competing lint configuration. The exception changes the required list style to asterisks only for the approved file, `docs/history/framework.md`. The file itself keeps its original bytes. [Markdownlint CLI2 configuration](https://github.com/DavidAnson/markdownlint-cli2/blob/v0.23.3/README.md#markdownlint-cli2jsonc)

```json
{
  "config": { "extends": "../../.markdownlint.jsonc" },
  "overrides": [
    {
      "filter": ["framework.md"],
      "config": { "MD004": { "style": "asterisk" } },
      "combine": "merge"
    }
  ]
}
```

Run the retained hook and CI lint entry points to verify that the exception affects only the approved file and rule. Verify that other rules still run on the historical file and that the same defect still fails in active files, including files with the same name elsewhere. Recheck the scope when the file layout or lint configuration changes. If the retained tooling cannot enforce the approved scope, retain ordinary validation and withhold the affected material until a permitted form passes.

State what end users need to read or use the adopted material. Qualify claims of no or minimal tooling for that audience. Separately name the package, hook, schema, template-sync, and Markdown tools the maintainers actually keep. Open the rendered Markdown and check its headings and adjacent labels. Use a readable list or equivalent layout for labels such as status, participation, and artifact. Check moved links and anchors, and record the disposition of any you cannot resolve. When a source agreement requires verbatim bytes, compare the required bytes in the staged file with the source after hooks run and before publishing. If they differ, hold that artifact until a permitted representation preserves the required bytes. Continue independent work. Record accepted legacy formatting alongside its reason and scope.

### Structural Convention Assessment

Run this assessment before copying, moving, renaming, or deleting structure during first adoption. The assessment is a scope-control tool: it separates structure that must change for selected template modules to work from modernization that can wait.

Inspect at least these repository surfaces:

- Source layout: package roots, module directories, generated source, and language-specific source conventions.
- Test layout: test roots, naming conventions, fixture adjacency, and paths referenced by CI, coverage, or package metadata.
- Fixture and data layout: schema examples, test fixtures, sample configuration, seed data, and generated data outputs.
- License filename: root license file name and whether the repository platform recognizes it without extra configuration.
- CI layout: `.github/workflows/`, workflow names, workflow roots, action inputs, matrix assumptions, and path filters.
- Package and tooling metadata: `package.json`, `pyproject.toml`, `.pre-commit-config.yaml`, `.yamllint.yml`, `.markdownlint.jsonc`, `.tflint.hcl`, and other retained tool entry points.
- Docs location: README, contributing docs, runbooks, ADRs, generated docs, and command references.
- Generated-output patterns: ignored build outputs, generated reports, lock files, schema examples, and cache directories.
- Language-specific conventions: the repository's established ecosystem norms for test names, module roots, fixture placement, lock files, and config locations.
- Template-module assumptions: retained modules from the [Stack Selection Cleanup Checklist](#stack-selection-cleanup-checklist), the module taxonomy in [TEMPLATE_UPDATE_PROCEDURE.md](https://github.com/franklesniak/copilot-repo-template/blob/HEAD/TEMPLATE_UPDATE_PROCEDURE.md#step-6-use-the-authoritative-module-taxonomy), and any `.template-sync/marker.yml` local overrides or protected-file decisions.

For each structural question, list the realistic options and score them from 1 to 5 against this lightweight rubric:

| Criterion | Score 1 | Score 5 |
| --- | --- | --- |
| Runtime compatibility | Breaks or risks runtime behavior | Preserves runtime behavior |
| User ergonomics | Makes normal commands harder or surprising | Keeps commands discoverable and familiar |
| Ecosystem-convention alignment | Conflicts with common conventions for the stack | Matches common conventions for the stack |
| Template compatibility | Requires repeated local exceptions or broken retained tooling | Works with retained template modules and validators |
| Validation/test readiness | Leaves CI, tests, or linters ambiguous | Keeps validation paths executable and documented |
| Migration burden | Requires broad moves, rewrites, or user retraining | Is small, reversible, or already mostly true |
| Documentation burden | Requires many docs to change or risks stale commands | Keeps user-facing docs easy to update |
| Blast radius | Touches unrelated ownership or behavior | Stays limited to the adoption boundary |

Classify every convention finding with exactly one classification:

| Classification | Use when | Adoption disposition |
| --- | --- | --- |
| **Required for selected template modules** | A retained module, platform feature, validator, or instruction contract cannot work correctly without the structure. | Include the change in adoption or update the retained tool/workflow to the downstream path before adoption is complete. |
| **Strongly recommended during adoption** | The structure is not strictly required, but changing it now materially reduces confusion, drift, or follow-up churn. | Include only when the migration burden and blast radius are low enough for the adoption change. |
| **Post-adoption follow-up** | The change is modernization, cleanup, or repository improvement that is useful but not required for template adoption. | Draft a follow-up issue using [Post-Adoption Issue Drafting](#post-adoption-issue-drafting). |
| **Intentionally not recommended** | The downstream layout is better for the repository, or the template convention would create churn without enough benefit. | Record the rationale and, when template sync support is retained, capture durable path-specific treatment in `.template-sync/marker.yml` local overrides. |

Post-adoption modernization MUST NOT be bundled into template adoption unless the repository owner explicitly authorizes that modernization in the adoption scope. A high rubric score for modernization does not make it adoption scope by itself.

### Required Structural Alignment Catalog

Required structural alignment means a path, filename, directory, or command shape that must exist, or must be explicitly remapped, for a selected template module, repository platform feature, validator, or retained instruction contract to work. It is different from optional modernization or preference-based cleanup.

Use this catalog with the [Stack Selection Cleanup Checklist](#stack-selection-cleanup-checklist). The checklist tells you which module families remain; this catalog tells you which retained structures must align or be explicitly remapped to keep working, with any intentional deviation additionally recorded.

| Category | Required alignment examples | Required vs. recommended boundary |
| --- | --- | --- |
| Platform-recognized root files | A standard root `LICENSE` filename when relying on repository-platform license detection; community-health files at platform-recognized paths when those files are adopted. | Required when platform detection or template links depend on the standard path. Recommended when the existing alternate path is already linked and platform behavior is not needed. |
| Test roots expected by CI | `tests/`, `tests/PowerShell/`, Terraform test paths, schema example fixtures, or other roots referenced by retained workflows, package metadata, or pre-commit hooks. | Required when retained validation invokes those paths. Deferred when test reorganization is cleanup and every retained command already points at the downstream path. |
| Template sync marker and schema support | `.template-sync/marker.yml`, `.template-sync/manifest.yml`, instruction contracts, schemas, and validation scripts retained by `template-sync-support`. | Required when future template sync support is retained. Not required when the downstream repository deliberately excludes the module and records that choice. |
| Workflow and config locations | `.github/workflows/**`, `.pre-commit-config.yaml`, `.yamllint.yml`, `.markdownlint.jsonc`, `package.json` scripts, schema files, and other locations consumed by retained validators. | Required when the tool or platform only reads the conventional path, or when the retained workflow references that path. Recommended when a tool supports an explicit alternate path and the alternate path is already documented. |
| Instruction-contract files | `.github/copilot-instructions.md`, `.github/decision-making-process.md`, `.github/decision-making-stakeholders.md`, `.github/instructions/*.instructions.md`, root agent files, and `.cursor/rules/**` retained by the `agent-instructions` module. | Required when retained instruction-contract validation expects the file and no authorized removal or waiver exists. Protected-file authorization is still required before changing protected instruction files. |
| Documentation command references | README, contributing docs, runbooks, issue templates, PR templates, and onboarding docs that name adopted commands or paths. | Required whenever adopted structure changes a user-facing command, workflow name, path, prerequisite, or validation step. |

For any move or rename, record which reason applies:

- **Required for platform/template compatibility:** The retained platform feature, validator, workflow, template-sync support, or instruction contract expects the path. Move or rename during adoption, or update the retained consumer to the downstream path and document the mapping.
- **Recommended by convention:** The ecosystem normally expects the path, but retained tooling already works with the downstream layout. Include only when the change is low-risk and owner-approved for adoption scope.
- **Deferred as post-adoption cleanup:** The change is useful modernization but not needed for the adopted template modules. Draft a follow-up issue instead of bundling it.

When a downstream repository intentionally keeps a different layout, record the deviation through `.template-sync/marker.yml` `local_overrides` if template sync support is retained. Use the existing local-override mechanism described in [TEMPLATE_UPDATE_PROCEDURE.md](https://github.com/franklesniak/copilot-repo-template/blob/HEAD/TEMPLATE_UPDATE_PROCEDURE.md#local-overrides); do not invent a second override file or hidden exception list. The override reason should name the local layout decision, the affected path, and the default future sync disposition.

Line-ending and `.gitattributes` effects are separate from content moves. If adoption changes `.gitattributes` or introduces new EOL attributes for retained files, follow the Step 8 normalization guidance in [TEMPLATE_UPDATE_PROCEDURE.md](https://github.com/franklesniak/copilot-repo-template/blob/HEAD/TEMPLATE_UPDATE_PROCEDURE.md#normalize-line-endings-after-gitattributes-changes) and record normalization separately from structural moves or content edits.

Whenever adopted structure changes a user-facing command, update the affected docs and workflows in the same adoption change. Examples include changing a test root referenced by CI, moving schema examples, renaming workflow files, changing package scripts, or replacing a copied template command with the downstream repository's command.

### Post-Adoption Issue Drafting

When a structural finding is classified as **Post-adoption follow-up**, draft one or more GitHub Issue descriptions before finalizing adoption. Each draft should be sized for a sophisticated coding agent: self-contained enough to implement without rediscovering adoption context, but narrow enough to review as a normal PR.

Each drafted issue MUST:

- Assume template adoption is already complete.
- Be self-contained to one repository and require no cloning, inspecting, or accessing another repository.
- Include scope, non-goals, acceptance criteria, validation steps, and notes on preserving downstream behavior.
- Include a step to bump `Last Updated` and synchronize any `**Version:**` line for every touched file that carries that metadata.
- State whether protected instruction files are in scope; if they are, require explicit maintainer authorization before editing them.
- Avoid bundling unrelated modernization. Post-adoption modernization MUST NOT be folded back into template adoption unless the owner explicitly authorizes it.

Use this issue-draft skeleton and replace the bracketed text with repository-specific content:

```markdown
## Context

Template adoption is complete. This issue handles one deferred structural follow-up in this repository only.

## Scope

- [Specific paths, commands, or workflow roots to change]
- [Downstream behavior that must be preserved]
- Protected instruction files in scope: [yes/no]. If yes, obtain explicit maintainer authorization before editing them.

## Non-Goals

- Do not revisit template adoption decisions.
- Do not change unrelated structure or formatting.

## Acceptance Criteria

- [Observable result 1]
- [Observable result 2]
- Any touched file with `Last Updated` or `**Version:**` metadata has `Last Updated` bumped and any `**Version:**` line synchronized.

## Validation

- [Command or manual check 1]
- [Command or manual check 2]

## Preservation Notes

- Preserve [runtime behavior, user command, CI behavior, or local policy].
- If protected instruction files become necessary, stop and obtain explicit maintainer authorization before editing them.
```

#### Worked Examples

The following examples use the same issue-draft skeleton fields above. Copy the example that matches the deferred follow-up, then edit only the repository-specific details that differ.

##### Rename Default Branch to `main`

```markdown
## Context

Template adoption is complete. This issue handles the deferred decision to rename this repository's default branch to `main`, if the maintainer confirms that rename is still intended.

## Scope

- Confirm the repository's current default branch from GitHub settings or `git remote show origin` before proposing or making any branch rename.
- Confirm maintainer intent to rename the default branch to `main` before any GitHub setting, connector, API, or local branch action.
- Use the default-branch decision item in the [First-Adoption Preflight Checklist](#first-adoption-preflight-checklist) as the coordination checklist, including local clones, open PR bases, branch protection or rulesets, documentation, and CI references.
- Update repository-local references to the renamed branch after the GitHub default-branch change is maintainer-authorized and complete.
- Protected instruction files in scope: no. If a branch-name reference in a protected instruction file must change, obtain explicit maintainer authorization before editing it.

## Non-Goals

- Do not rename the default branch before the current branch, maintainer intent, and downstream coordination plan are confirmed.
- Do not change repository rulesets, branch protections, CI behavior, or required checks except where the branch rename requires a target-branch update.
- Do not revisit template adoption decisions.
- Do not change unrelated structure or formatting.

## Acceptance Criteria

- The current default branch and maintainer-approved target branch are recorded in the issue or pull request before any rename occurs.
- Open PR bases, branch protection or rulesets, CI references, documentation links, and local-clone communication have been reviewed using the First-Adoption Preflight Checklist default-branch item as the source of truth.
- The GitHub default branch is renamed to `main` only through a maintainer-authorized GitHub UI, connector, or API action.
- Repository-local references that must follow the rename are updated in the same pull request or explicitly recorded as separate follow-up work.
- Any touched file with `Last Updated` or `**Version:**` metadata has `Last Updated` bumped and any `**Version:**` line synchronized.

## Validation

- Verify the repository default branch in GitHub settings after the maintainer-authorized change.
- Verify open pull requests target the intended base branch or have been intentionally retargeted.
- Run the repository's retained CI, lint, and documentation validation commands affected by the rename.
- Search the repository for stale references to the previous default branch and document any intentionally retained historical references.

## Preservation Notes

- Preserve existing branch history, open pull request content, release references, and contributor access.
- Preserve existing ruleset or branch-protection intent while updating only the branch target needed for the rename.
- If protected instruction files become necessary, stop and obtain explicit maintainer authorization before editing them.
```

##### Configure Repository Rulesets After CI Exists

```markdown
## Context

Template adoption is complete. CI now exists in this repository, so this issue handles the deferred setup of repository rulesets for the default branch.

## Scope

- Review the current GitHub rulesets documentation, including [Creating rulesets for a repository](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/creating-rulesets-for-a-repository), before proposing settings.
- Inventory the repository's current CI workflow names, required status checks, review expectations, force-push policy, deletion policy, bypass roles, and enforcement mode.
- Configure or document a repository ruleset for the current default branch only after the maintainer authorizes the GitHub UI, connector, or API action that changes repository settings.
- Protected instruction files in scope: no. If ruleset policy must be documented in a protected instruction file, obtain explicit maintainer authorization before editing it.

## Non-Goals

- Do not imply that a coding agent may change GitHub settings without maintainer authorization.
- Do not replace classic branch protection unless the maintainer explicitly chooses that migration path.
- Do not add new CI jobs solely to satisfy a ruleset.
- Do not revisit template adoption decisions.
- Do not change unrelated structure or formatting.

## Acceptance Criteria

- The proposed ruleset targets the current default branch and references the repository's actual CI check names.
- The ruleset plan identifies required status checks, pull request review requirements, force-push restrictions, deletion restrictions, bypass roles, and enforcement mode.
- Any GitHub settings change is performed only through a maintainer-authorized GitHub UI, connector, or API action.
- The issue or pull request links to current GitHub rulesets documentation rather than branch-protection-only guidance.
- Any touched file with `Last Updated` or `**Version:**` metadata has `Last Updated` bumped and any `**Version:**` line synchronized.

## Validation

- Verify the ruleset appears under **Settings** > **Rules** > **Rulesets** with the intended target branch and enforcement mode.
- Verify required checks in the ruleset exactly match the current CI check names shown by a pull request or workflow run.
- Open or inspect a pull request targeting the default branch to confirm the expected ruleset checks are visible.

## Preservation Notes

- Preserve existing collaborator access, bypass expectations, and release workflow unless the maintainer explicitly approves a change.
- Preserve existing CI workflow behavior; this issue configures repository policy around CI that already exists.
- If protected instruction files become necessary, stop and obtain explicit maintainer authorization before editing them.
```

##### Reorganize a Script-Heavy Repository After Adoption

```markdown
## Context

Template adoption is complete. This issue handles the deferred cleanup of a script-heavy repository whose root-level or mixed-location scripts should be reorganized after baseline validation is stable.

## Scope

- Move repository-owned utility scripts into a consistent `scripts/` or language-specific subdirectory chosen for this repository.
- Update workflows, package scripts, pre-commit hook entries, documentation commands, and test references that invoke the moved scripts.
- Keep script names, command-line arguments, outputs, exit codes, and working-directory assumptions compatible unless a breaking change is explicitly documented and approved.
- Protected instruction files in scope: no. If a protected instruction file references the old script layout, obtain explicit maintainer authorization before editing it.

## Non-Goals

- Do not rewrite script behavior while moving files.
- Do not introduce a new task runner or major dependency.
- Do not reorganize application source code unrelated to the scripts.
- Do not revisit template adoption decisions.
- Do not change unrelated structure or formatting.

## Acceptance Criteria

- Scripts covered by this issue live in the chosen script directory and no retained workflow or documented command points to the old path.
- Existing script invocations continue to work through updated paths or intentionally retained compatibility wrappers.
- CI, pre-commit hooks, package scripts, and developer documentation reference the same script paths.
- The pull request lists any intentionally retained compatibility wrappers and when they may be removed.
- Any touched file with `Last Updated` or `**Version:**` metadata has `Last Updated` bumped and any `**Version:**` line synchronized.

## Validation

- Run the repository's retained pre-commit checks that invoke or inspect scripts.
- Run each moved script's documented command from the repository root.
- Run the retained CI-equivalent commands for workflows that call the moved scripts.
- Search the repository for stale references to old script paths.

## Preservation Notes

- Preserve existing command behavior for contributors and CI.
- Preserve file permissions, line endings, shell targets, and PowerShell compatibility requirements for moved scripts.
- If protected instruction files become necessary, stop and obtain explicit maintainer authorization before editing them.
```

##### Add Tests After Adopting CI

```markdown
## Context

Template adoption is complete. CI now provides a stable validation surface, so this issue adds tests for existing repository behavior without changing that behavior.

## Scope

- Add focused tests for existing scripts, helpers, schemas, or configuration behavior that the repository already relies on.
- Place tests under the repository's retained test root and use the test framework already adopted by the repository.
- Wire the test command into existing CI only when the adopted CI does not already run that test root.
- Protected instruction files in scope: no. If test guidance in a protected instruction file must change, obtain explicit maintainer authorization before editing it.

## Non-Goals

- Do not change runtime behavior to make tests easier to write.
- Do not add a new test framework when an adopted framework already covers the repository's retained stack.
- Do not broaden CI beyond the behavior covered by these tests.
- Do not revisit template adoption decisions.
- Do not change unrelated structure or formatting.

## Acceptance Criteria

- New tests cover the selected existing behavior with at least one passing case and one failure or edge case where applicable.
- The tests run from the repository root with the documented retained test command.
- CI runs the new tests or the issue records the maintainer-approved reason they remain local-only.
- Test fixtures do not contain secrets, private identifiers, or environment-specific absolute paths.
- Any touched file with `Last Updated` or `**Version:**` metadata has `Last Updated` bumped and any `**Version:**` line synchronized.

## Validation

- Run the retained test command for the affected stack.
- Run pre-commit checks that apply to the added tests and fixtures.
- Confirm CI configuration invokes the same test command when CI integration is in scope.

## Preservation Notes

- Preserve existing behavior; tests should characterize current expectations before any later refactor changes them.
- Preserve existing test-root and fixture conventions unless the maintainer approves a structural change.
- If protected instruction files become necessary, stop and obtain explicit maintainer authorization before editing them.
```

##### Consolidate Duplicated Helper Code After Baseline Validation

```markdown
## Context

Template adoption is complete. Baseline validation is in place, so this issue consolidates duplicated helper code that was intentionally left alone during adoption.

## Scope

- Identify duplicated helper logic within this repository's scripts, tests, workflows, or small support modules.
- Extract a shared helper in the repository's existing language and directory conventions.
- Update each duplicate call site to use the shared helper without changing observable behavior.
- Add or update tests for the shared helper and at least one representative call site.
- Protected instruction files in scope: no. If helper usage guidance in a protected instruction file must change, obtain explicit maintainer authorization before editing it.

## Non-Goals

- Do not redesign the surrounding workflow, command-line interface, or module architecture.
- Do not introduce a new package, build system, or major dependency for the shared helper.
- Do not consolidate code that has intentionally different behavior.
- Do not revisit template adoption decisions.
- Do not change unrelated structure or formatting.

## Acceptance Criteria

- Duplicate helper logic is replaced by one shared implementation in the repository's existing helper location.
- Updated call sites preserve inputs, outputs, errors, logging, and exit codes.
- Tests cover the shared helper and demonstrate that at least one updated call site still follows existing behavior.
- The pull request documents any duplicate code intentionally left separate because its behavior differs.
- Any touched file with `Last Updated` or `**Version:**` metadata has `Last Updated` bumped and any `**Version:**` line synchronized.

## Validation

- Run the retained test command for the affected helper and call sites.
- Run pre-commit checks that apply to the changed language and documentation files.
- Run or inspect the affected scripts, workflow steps, or commands to confirm they call the shared helper.

## Preservation Notes

- Preserve current user-facing commands, CI behavior, validation output, and local policy.
- Preserve compatibility with the repository's supported shells, runtimes, and operating systems.
- If protected instruction files become necessary, stop and obtain explicit maintainer authorization before editing them.
```

### Stack Selection Cleanup Checklist

Use this checklist when adopting only part of the template's language/tooling stack. Remove files as a set so CI, pre-commit hooks, Dependabot, and agent instructions do not keep pointing at deleted tools. For any named cleanup that affects a protected file or a local policy, follow the [Protected-File Adoption Step](#protected-file-adoption-step) for authorization and applicable same-change record updates.

#### Python Project/Source Stack

Keep these only when the repository has Python project source, Python tests, or Python packaging metadata:

- `pyproject.toml`
- `src/` or other Python package/source directories
- Python tests such as `tests/test_example.py` and `tests/__init__.py`
- `templates/python/`
- The `# template-sync: begin python-only` … `# template-sync: end python-only` block in `.pre-commit-config.yaml` (contains the Black and Ruff hooks; template-sync strips it automatically when the `python` module is excluded)
- `.github/workflows/python-ci.yml` (type-check + tests). Note: `.github/workflows/precommit-ci.yml` is baseline-scoped and stays even when Python project source is removed.
- `.github/instructions/python.instructions.md`
- Python validation references in `.github/copilot-instructions.md`, `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `README.md`, `CONTRIBUTING.md`, and PR/issue templates

If you remove Python source but keep `pre-commit`, `check-jsonschema`, `check-metaschema`, or repo-local hook wrappers, keep Python installed as development tooling and make that distinction explicit in your docs and CI names.

Keep `requirements-pre-commit.txt` with baseline pre-commit tooling. Keep the Dependabot `pip` ecosystem when baseline or Python is retained, because it updates the runner requirement as well as optional Python project dependencies.

#### Terraform/HCL Stack

Keep these only when the repository contains Terraform or HCL infrastructure code:

- `.tflint.hcl`
- Terraform examples, modules, templates, and tests, including `templates/terraform/`
- `.github/workflows/terraform-ci.yml`
- Terraform hooks in `.pre-commit-config.yaml`: `terraform-fmt`, `terraform-validate`, and `terraform-tflint`
- `.github/scripts/terraform_hooks.py` if any remaining hook or workflow uses it
- Terraform docs and validation commands
- Any Terraform Dependabot ecosystem added downstream
- `.github/instructions/terraform.instructions.md`
- Terraform validation references in `.github/copilot-instructions.md`, `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `README.md`, and `CONTRIBUTING.md`

#### PowerShell Stack

Keep these only when the repository contains PowerShell scripts or Pester tests:

- `.github/workflows/powershell-ci.yml`
- `.github/linting/PSScriptAnalyzerSettings.psd1`
- `tests/PowerShell/`
- `templates/powershell/`
- `.github/instructions/powershell.instructions.md`
- The "PowerShell-Specific (if applicable)" checklist in `.github/pull_request_template.md`
- PowerShell validation references in `.github/copilot-instructions.md`, `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `README.md`, and `CONTRIBUTING.md`

### Recommended Adoption Order

For the smoothest experience, adopt features in this order:

1. **Simple standalone files first** — CODEOWNERS, Dependabot, Security Policy
2. **Issue/PR templates** — Low complexity, immediate usability improvements
3. **Copilot instructions** — Enhances AI-assisted development
4. **Linting configurations** — Establishes code quality standards
5. **CI workflows** — Most complex, most dependencies; adopt last

> **Tip:** You don't need to adopt everything. Pick the features that provide the most value for your project.

### Repo Layout Examples

Before starting adoption, understand how your repository is structured. Here are two common patterns:

**Root-Only Repo (Single Configuration):**

A repository with a single Terraform or application configuration:

```text
my-project/
├── .github/
│   ├── copilot-instructions.md
│   ├── instructions/
│   └── workflows/
├── main.tf              # Primary configuration
├── variables.tf         # Input variables
├── outputs.tf           # Output values
├── versions.tf          # Provider version constraints
├── .terraform.lock.hcl  # Dependency lock file
└── README.md
```

**Module-Based Repo:**

A repository containing reusable modules with examples and tests:

```text
my-modules/
├── .github/
│   ├── copilot-instructions.md
│   ├── instructions/
│   └── workflows/
├── modules/
│   └── vpc/
│       ├── main.tf
│       ├── variables.tf
│       ├── outputs.tf
│       ├── versions.tf
│       └── README.md
├── examples/
│   └── basic-vpc/
│       ├── main.tf
│       └── README.md
├── tests/
│   └── vpc.tftest.hcl
└── README.md
```

Choose your adoption approach based on your repository's structure.

---

## Getting the Template Files

Choose the method that works best for your situation:

### Option A: Clone Template Separately (Recommended)

This method gives you easy access to all template files for reference and copying.

**Windows (PowerShell):**

```powershell
# Create a temporary directory
mkdir $env:USERPROFILE\template-source
cd $env:USERPROFILE\template-source

# Clone the template repository
git clone https://github.com/franklesniak/copilot-repo-template.git
```

**macOS/Linux/FreeBSD:**

```bash
# Create a temporary directory
mkdir ~/template-source
cd ~/template-source

# Clone the template repository
git clone https://github.com/franklesniak/copilot-repo-template.git
```

### Option B: Download as ZIP

1. Navigate to <https://github.com/franklesniak/copilot-repo-template>
2. Click the green **Code** button
3. Select **Download ZIP**
4. Extract to a known location (e.g., `~/template-source/` or `C:\template-source\`)

### Option C: Use GitHub's Web Interface

Best for adopting just one or two files:

1. Navigate to the file you want in the template repository
2. Click the file to view its contents
3. Click the **Raw** button to see the raw content
4. Copy the content and paste into a new file in your repository

### Files to Skip (Example/Demonstration Code)

The template repository includes example Python source code and tests that demonstrate coding standards. These files are intended for new repositories created from the template and should **NOT** be copied to existing repositories:

| File/Directory | Purpose | Action |
| --- | --- | --- |
| `src/copilot_repo_template/` | Example Python package demonstrating coding standards | Do not copy |
| `tests/test_example.py` | Example pytest tests for the demo package | Do not copy |
| `tests/__init__.py` | Package marker with template-specific docstring | Do not copy |
| `pyproject.toml` | Configured for the template's example package | Copy only if you need a starting point, then heavily customize |

If you already have Python tests in your existing repository, these template example files would conflict with your existing setup.

**What you SHOULD copy:**

- `.github/` directory contents (workflows, instructions, templates)
- Configuration files (`.markdownlint.jsonc`, `.pre-commit-config.yaml`)
- Community health files (`CONTRIBUTING.md`, `SECURITY.md`, `CODE_OF_CONDUCT.md`)
- `templates/` directory (reference templates for starting new test files)

If your existing repository lacks Python project structure and you want to adopt the template's Python CI workflow, see the [Python CI Workflow](#python-ci-workflow) section below for guidance on setting up your own `pyproject.toml` and test structure.

---

## Adopting Simple Standalone Files

These files can be copied directly with minimal modifications.

After copying any placeholder-bearing template files, prefer the helper in `.github/scripts/replace-template-placeholders.py` over ad hoc global find/replace. It replaces only the approved template placeholders and GitHub URL shapes, supports `--security-reporting-mode` (`github-private-only`, `contact-only`, or `both`), supports `--github-host` for GitHub Enterprise Server URL contexts, can read shell-safe JSON or YAML args files, and scans afterward for unresolved placeholders and common broad-replacement corruption such as mutated `REPORT`, `REPOSITORY`, or `REPOSITORIES` text.

Example after copying the helper and the files you intend to adopt:

**Windows (PowerShell):**

```powershell
@'
{
  "repository": "your-username/your-repo-name",
  "security_reporting_mode": "both",
  "security_contact": "security@example.com",
  "conduct_contact": "conduct@example.com",
  "codeowners_owner": "@your-org/maintainers",
  "vscode_title": "your-repo-name"
}
'@ | Set-Content -Encoding UTF8 .\adoption-identity.json

python .github/scripts/replace-template-placeholders.py replace `
    --args-file .\adoption-identity.json
```

**macOS/Linux/FreeBSD (Bash):**

```bash
cat > adoption-identity.json <<'JSON'
{
  "repository": "your-username/your-repo-name",
  "security_reporting_mode": "both",
  "security_contact": "security@example.com",
  "conduct_contact": "conduct@example.com",
  "codeowners_owner": "@your-org/maintainers",
  "vscode_title": "your-repo-name"
}
JSON

python .github/scripts/replace-template-placeholders.py replace \
    --args-file ./adoption-identity.json
```

Use `python3` instead of `python` on systems where Python 3 is exposed only as `python3`. JSON args files are always supported; `.yaml` and `.yml` args files are supported when the retained YAML parser is available. For GitHub Enterprise Server, add `"github_host": "github.company.com"` to the args file; the helper limits host substitution to approved template URL placeholders and does not rewrite unrelated `github.com` links. Direct CLI flags remain supported for simple values and take precedence over values from `--args-file`.

### CODEOWNERS

The CODEOWNERS file automatically assigns reviewers to pull requests based on file paths.

**Location:** `.github/CODEOWNERS`

**Steps:**

1. **If you don't have a CODEOWNERS file:**
   - Copy `.github/CODEOWNERS` from the template to your `.github/` directory
   - Replace `@OWNER` with your GitHub username or team name

2. **If you already have a CODEOWNERS file:**
   - Review the template's file for patterns you may want to add
   - Merge entries manually, keeping your existing ownership rules

**Example customization:**

```text
# Default owners for everything in the repo
* @your-username

# Workflow files require maintainer review
.github/workflows/ @your-username

# Copilot instructions require maintainer review
.github/copilot-instructions.md @your-username
.github/instructions/ @your-username
```

### Dependabot

Dependabot automatically creates pull requests to update retained dependency and automation surfaces.

**Location:** `.github/dependabot.yml`

`.github/dependabot.yml` itself is owned by the `github-platform` module in [`.template-sync/manifest.yml`](https://github.com/franklesniak/copilot-repo-template/blob/HEAD/.template-sync/manifest.yml). The ecosystem entries inside it scan files owned by other modules. Use the upstream manifest as the source of truth for template file/module ownership, then keep each ecosystem only when the scanned manifest, lock file, configuration file, or workflow surface remains in your adopted repository. Remove any ecosystem whose scanned surface was not retained.

The [Stack Selection Cleanup Checklist](#stack-selection-cleanup-checklist) calls out stack-level cleanup for the `pip` ecosystem and any downstream Terraform ecosystem. Use this matrix for the per-ecosystem keep/remove decision:

| Dependabot ecosystem | Scanned file or surface | Target surface module | Keep by default |
| --- | --- | --- | --- |
| `npm` | `package.json` | `markdown` (Markdown tooling, not a Node application) | When the `markdown` module and `package.json` are retained |
| `pip` | `requirements-pre-commit.txt`, `pyproject.toml`, or another Python dependency manifest | `baseline` or `python` | When baseline runner requirements or Python project dependencies are retained |
| `github-actions` | `.github/workflows/**` | `github-actions` | When any workflows are retained |
| `pre-commit` | `.pre-commit-config.yaml` | `baseline` | When `.pre-commit-config.yaml` is retained |
| `terraform` | Terraform sources | `terraform` | Only when the `terraform` module is retained and a Terraform Dependabot ecosystem is added downstream; this template does not ship one by default |

**Steps:**

1. **If you don't have a dependabot.yml file:**
   - Copy `.github/dependabot.yml` from the template
   - Remove ecosystem entries for scanned surfaces you did not retain
   - Keep the template's grouping strategy for any ecosystem you retain unless your repository already has a different update grouping policy

2. **If you already have a dependabot.yml file:**
   - Review the template's grouping strategy (groups minor/patch updates)
   - Consider adopting the commit message prefix convention (`chore(deps)`)
   - Merge only the ecosystem entries whose scanned surfaces you retained

**Example: recommended tailored config for a non-Python repository that retains Markdown tooling, GitHub Actions workflows, and pre-commit:**

This example removes `pip` because no Python dependency manifest is retained, keeps `npm` for Markdown tooling, and keeps `pre-commit` because `.pre-commit-config.yaml` remains present.

```yaml
version: 2
updates:
  # Markdown tooling dependencies (package.json)
  - package-ecosystem: "npm"
    directory: "/"
    schedule:
      interval: "weekly"
    groups:
      npm-minor-patch:
        patterns:
          - "*"
        update-types:
          - "minor"
          - "patch"
    commit-message:
      prefix: "chore(deps)"
    open-pull-requests-limit: 10

  # GitHub Actions (workflows)
  - package-ecosystem: "github-actions"
    directory: "/"
    schedule:
      interval: "weekly"
    groups:
      actions-minor-patch:
        patterns:
          - "*"
        update-types:
          - "minor"
          - "patch"
    commit-message:
      prefix: "chore(deps)"
    open-pull-requests-limit: 10

  # Pre-commit hooks (.pre-commit-config.yaml)
  - package-ecosystem: "pre-commit"
    directory: "/"
    schedule:
      interval: "weekly"
    groups:
      pre-commit-minor-patch:
        patterns:
          - "*"
        update-types:
          - "minor"
          - "patch"
    commit-message:
      prefix: "chore(deps)"
    open-pull-requests-limit: 10
```

### Security Policy

The security policy tells users how to report security vulnerabilities.

**Location:** `SECURITY.md` (repository root)

**Steps:**

1. **If you don't have a SECURITY.md file:**
   - Copy `SECURITY.md` from the template to your repository root
   - Choose `--security-reporting-mode github-private-only`, `contact-only`, or `both` when running the placeholder helper
   - Provide `--security-contact` for `contact-only` or `both`; omit it for `github-private-only`
   - Provide `--conduct-contact` when `CODE_OF_CONDUCT.md` is retained and no security contact is supplied
   - Replace `OWNER/REPO` in the direct private-reporting URL `https://github.com/OWNER/REPO/security/advisories/new` with your repository's `owner/repo` when the selected mode includes GitHub private vulnerability reporting
     - **GHES only:** also replace `github.com` with your GHES host in that URL
   - Enable private vulnerability reporting in GitHub settings before relying on `github-private-only` or the GitHub private-reporting half of `both`

2. **If you already have a SECURITY.md file:**
   - Review the template's structure for ideas
   - Consider adding sections you may be missing (response timeline, disclosure policy)

> **Note:** Private vulnerability reporting via GitHub Security Advisories is only available for **public repositories**. If your repository is private, use `contact-only` or `both` with a monitored security contact in `SECURITY.md`; do not use a `users.noreply.github.com` address as a real security intake channel.

### LICENSE File

The template includes an MIT License file with the template author's name as the copyright holder.

**Location:** `LICENSE`

**Steps:**

1. **If the owner chooses the template's MIT terms for a repository without an existing license:**
   - Copy the template's `LICENSE` to the repository root when the owner authorizes its adoption.
   - Replace `Frank Lesniak` with the verified and authorized copyright holder.
   - Apply any authorized copyright year change.

2. **If you already have a LICENSE file:**
   - Keep your existing license text unless the repository owner explicitly requests a license-text edit
   - When using the first-adoption materializer, preserve the downstream root `LICENSE` through `template_sync.local_overrides` with `default_decision: SKIP`; do not use the alternate-path license normalization flags for same-path preservation

3. **If you already have license text under an alternate path such as `LICENSE.txt` or `LICENSE.md`:**
   - Confirm with the repository owner that this is the license text to preserve
   - Run the first-adoption materializer with `--preserve-existing-license --license-source-path LICENSE.txt` or the owner-approved source path
   - Review the generated root `LICENSE` and the residual source path reported by the materializer
   - Apply the [three separate removal checks](OPTIONAL_CONFIGURATIONS.md#review-a-preserved-alternate-license-before-removal) before any optional manual removal

4. **If you want a different license type:**
   - See [License Customization](OPTIONAL_CONFIGURATIONS.md#license-customization) for the existing software-license workflow
   - For owner-supplied content terms, complete the [content license and attribution review](OPTIONAL_CONFIGURATIONS.md#review-content-license-and-attribution-changes) before changing affected text, attribution, or metadata

### Code of Conduct

The code of conduct defines community standards and expectations for behavior.

**Location:** `CODE_OF_CONDUCT.md` (repository root)

**Steps:**

1. **If you don't have a CODE_OF_CONDUCT.md file:**
   - Copy `CODE_OF_CONDUCT.md` from the template to your repository root
   - Replace `[INSERT CONTACT METHOD]` with an email address, form URL, or other contact method for reporting violations
   - You may use wording such as "contact the repository owners using the contact links on their GitHub profiles" for general conduct contact, but do not use a `users.noreply.github.com` address as the intake channel

2. **If you already have a CODE_OF_CONDUCT.md file:**
   - Review the template's structure for ideas
   - Consider adding sections you may be missing (enforcement ladder, scope definition)

> **Note:** Small personal projects or projects that don't accept external contributions may choose to delete this file entirely. The placeholder check workflow treats the file as optional.

### VS Code Settings

The `.vscode/settings.json` file customizes VS Code behavior for your repository. The template includes a placeholder window title.

**Location:** `.vscode/settings.json`

**Steps:**

1. **If you don't have a `.vscode/settings.json` file:**
   - Copy `.vscode/settings.json` from the template to your `.vscode/` directory
   - Replace the `window.title` value with your repository name

2. **If you already have a `.vscode/settings.json` file:**
   - Review the template's file for settings you may want to add
   - Consider adding the `window.title` setting for easier workspace identification

**Example customization:**

```json
{
    "window.title": "my-awesome-project"
}
```

---

## Adopting Issue Templates

The template includes three issue templates: bug reports, feature requests, and documentation issues.

### Full Adoption (Recommended if You Have None)

If your repository doesn't have issue templates, adopt the full set:

1. Copy the entire `.github/ISSUE_TEMPLATE/` directory to your repository's `.github/` directory

2. **Update `config.yml`:** Replace `OWNER/REPO` placeholders with your actual organization/username and repository name:

   ```yaml
   # Before
   url: https://github.com/OWNER/REPO/blob/HEAD/CONTRIBUTING.md

   # After
   url: https://github.com/your-username/your-repo/blob/HEAD/CONTRIBUTING.md
   ```

3. **Update `bug_report.yml`:** Replace `OWNER/REPO` placeholders in the security-notice URLs selected by your security reporting mode. These URLs use the same `https://github.com/OWNER/REPO/...` form as `config.yml`. If you also adopt and keep `.github/workflows/check-placeholders.yml` (an optional adoption step), CI will fail until this substitution is made; if you do not adopt that workflow or you remove it after initial setup, no CI guardrail catches a missed substitution and you must verify the replacement manually.

   **GHES adopters:** In both `config.yml` and `bug_report.yml`, also replace `github.com` with your GHES host (e.g., `github.company.com`). The host substitution is not validated by `.github/workflows/check-placeholders.yml`, but inline YAML comments above the affected blocks (in both files) note the requirement.

4. **Review and customize each template** (see [Customizing Area Dropdowns](#customizing-area-dropdowns))

### Partial Adoption (If You Have Existing Templates)

If you already have issue templates:

1. Compare the template files with your existing templates
2. Copy specific templates you want to add (e.g., just `documentation_issue.yml`)
3. If you have a `config.yml`, merge the `contact_links` sections
4. **If you adopt `bug_report.yml`** (in whole or in part), remember to replace `OWNER/REPO` in the security-notice URLs — and, on GHES, the `github.com` host as well.

### Customizing Area Dropdowns

The issue templates include an "Area" dropdown with default options. Customize for your project:

**In `bug_report.yml` and `feature_request.yml`:**

```yaml
# Default options - modify for your project
options:
  - Python
  - PowerShell
  - Markdown / Documentation
  - GitHub Actions / CI
  - Cross-language / Integration
  - Cross-cutting / Repo-wide
  - Other (describe/specify in Additional Context)
```

**Example for a JavaScript/TypeScript project:**

```yaml
options:
  - Frontend (React)
  - Backend (Node.js)
  - API
  - Documentation
  - CI/CD
  - Other (describe in Additional Context)
```

> **Tip:** Update the Area dropdown in both template files to keep them consistent.

### Creating Required Labels

The issue templates use labels that should exist in your repository:

**Default GitHub labels (already exist in most repositories):**

- `bug` — Used by bug_report.yml
- `enhancement` — Used by feature_request.yml
- `documentation` — Used by documentation_issue.yml

**Optional label to create:**

The templates include a commented-out `triage` label. To use it:

**Windows (PowerShell) / macOS / Linux:**

```bash
# Using GitHub CLI
gh label create triage --description "Needs triage" --color "d4c5f9"
```

**Or via GitHub web UI:**

1. Go to your repository
2. Click **Issues** or **Pull requests**
3. Above the list, click **Labels**
4. Click **New label**
5. Under "Label name", type `triage`
6. Under "Description", type `Needs triage`
7. Edit the color hexadecimal number to `d4c5f9` (light purple)
8. Click **Create label**

After creating the label, uncomment the `- triage` line in each issue template.

---

## Adopting PR Template

The pull request template provides a checklist for contributors.

### Simple Adoption

If you don't have a PR template:

1. Copy `.github/pull_request_template.md` to your `.github/` directory
2. Review the sections and remove any that don't apply to your project

### Customization Needed

Review these sections and modify as needed:

**Language-specific sections:**

- **Python-Specific:** Remove if your project doesn't use Python
- **PowerShell-Specific:** Remove if your project doesn't use PowerShell

**Pre-commit section:**

- Remove the "Pre-commit Verification" section if you're not adopting pre-commit hooks

**Contributing guidelines link:**

The template uses an absolute URL with the `OWNER/REPO` placeholder for the contributing guidelines link in the PR template:

```markdown
[contributing guidelines](https://github.com/OWNER/REPO/blob/HEAD/CONTRIBUTING.md)
```

Replace `OWNER/REPO` with your actual organization and repository name, preferably by running `.github/scripts/replace-template-placeholders.py` after copying the template files you intend to keep. If you also adopt and keep `.github/workflows/check-placeholders.yml` (an optional adoption step), CI will fail until this substitution is made; if you do not adopt that workflow or you remove it after initial setup, no CI guardrail catches a missed substitution and you must verify the replacement manually. If your CONTRIBUTING.md is in a different location, update the path inside the URL accordingly. **GHES adopters** must additionally replace `github.com` with their GHES host (e.g., `github.company.com`); the helper supports this with `--github-host`, but the host substitution is not validated by `.github/workflows/check-placeholders.yml` even when that workflow is kept. Absolute URLs are required in `.github/ISSUE_TEMPLATE/*.yml` and `.github/pull_request_template.md`; see the **Issue and PR templates** carve-out in `.github/instructions/docs.instructions.md` and the [Pull Request Template Customization](OPTIONAL_CONFIGURATIONS.md#contributing-guidelines-link) section in `OPTIONAL_CONFIGURATIONS.md`.

### Merging with Existing PR Template

If you already have a PR template:

1. **Keep your existing structure** — Don't replace what's working
2. **Add relevant checklist items** from the template that you're missing
3. **Consider adopting:**
   - The "Type of Change" section (if you don't have one)
   - Language-specific checklists
   - The pre-commit verification checkbox (if adopting pre-commit)

**Example: Adding a "Type of Change" section to your existing template:**

```markdown
## Type of Change

<!-- Check all that apply -->

- [ ] Bug fix (non-breaking change which fixes an issue)
- [ ] New feature (non-breaking change which adds functionality)
- [ ] Breaking change (fix or feature that would cause existing functionality to not work as expected)
- [ ] Documentation update
- [ ] Dependencies update
- [ ] Configuration/tooling change
```

---

## Adopting GitHub Copilot Instructions

GitHub Copilot Instructions guide AI-assisted development by providing project-specific coding standards and rules. The template includes both a main instructions file and language-specific instruction files.

### Protected-File Adoption Step

The template treats `.github/copilot-instructions.md`, `.github/decision-making-process.md`, `.github/decision-making-stakeholders.md`, `.github/instructions/**`, `.cursor/rules/**`, root agent instruction files such as `.hermes.md`, `AGENTS.md`, `CLAUDE.md`, and `GEMINI.md`, and the retained `.template-sync/instruction-contracts.yml` catalog as protected governance files. When adopting into an existing repository:

1. Perform non-protected cleanup first, including unused workflows, source examples, tests, templates, and lint configuration.
2. Record the adoption mode for the protected files that remain. Use `minimal-preservation` by default; choose `tailored` only when the maintainer explicitly approves an edit beyond `minimal-preservation`, such as one new local rule or a broader rewrite, for named files.
3. Record the protected-file changes still needed after stack selection.
4. Obtain explicit maintainer authorization for those protected-file edits or removals. `minimal-preservation` limits the scope of an authorized edit but does not authorize protected-file changes by itself.
5. When `.template-sync/marker.yml` will exist after the change, make the applicable marker record updates in the same change as the cleanup and any protected edits or removals. Use the local Template Sync Marker Records subsection when available, or the [upstream subsection](https://github.com/franklesniak/copilot-repo-template/blob/HEAD/.github/copilot-instructions.md#template-sync-marker-records). If the marker after the change has a `last_reviewed_template_commit` that contains the subsection, replace `HEAD` in the link with that commit. Before editing or removing a protected file in a change that retains the marker, apply the applicable `template_sync.protected_file_decisions` rule. `TAKE` and `MERGE` records need `adoption_mode`, `authorization_basis`, and `authorized_scope`; `tailored` records also need `tailored_authorization_basis`; `REMOVE-LOCAL` records need explicit removal authorization, `authorized_scope`, and a substantive `reason`.
6. For a `REMOVE-LOCAL` record, make `authorization_basis` name the removed file and mention removal, deletion, or equivalent wording. Reviewers should verify that wording before approving; maintainers who want an automated brittle check can run `python .template-sync/scripts/validate_marker.py --require-marker --strict-remove-local-phrasing`.
7. If the change retains the marker and an authorized edit omits a required anchor from `.template-sync/instruction-contracts.yml`, record the matching `template_sync.instruction_contract_waivers` entry in the same change with `path`, `anchor`, `reason`, and `authorization_basis`. A waiver is visible validation state, not protected-file edit or removal authorization.
8. Update `.github/copilot-instructions.md`, remaining root agent files, and relevant `.github/instructions/*.instructions.md` files so they match the stacks and tools actually retained.
9. Remove references to deleted tools, workflows, hooks, and validation commands.
10. Bump `Last Updated` and `Version` metadata where those fields exist.
11. Avoid ephemeral implementation-stage language in durable governance docs.

Use this copy-ready checklist for step 4. Its marker directions apply when the marker will exist after the change. The protected-file authorization applies in either case. Maintainer wording MAY use globs for readability, but implementation MUST expand every glob to concrete protected paths before editing, removing, skipping, deferring, or sending files through protected review. Do not write a glob such as `.github/instructions/*.instructions.md` into `template_sync.protected_file_decisions[].path`; expand it to the concrete instruction files for retained modules. For example, include `.github/instructions/docs.instructions.md` only when the Markdown module is retained, `.github/instructions/yaml.instructions.md` only when the YAML module is retained, and so on. The bundle scope is the retained-module instruction files, not every optional language instruction file in the template.

`minimal-preservation` is the default protected-file adoption mode, but it still requires explicit maintainer authorization before any protected path is edited. Under `minimal-preservation`, the authorized edit scope is limited to placeholder substitution, removal of unadopted-module sections, link fixes, and recorded local overrides required by the downstream repository. It does not authorize broad rewriting, new policy, or structural redesign.

When `template-sync-support` is retained, obtain a separate catalog decision even if no agent platform is retained. The selected-agent bundles below do not authorize catalog changes. The catalog stays intact across profiles; `requires_modules` controls which obligations apply. Copy-ready wording for a reviewed, unchanged catalog copy is:

```text
I authorize minimal-preservation TAKE of .template-sync/instruction-contracts.yml from the reviewed template revision. Authorized scope: create or replace that catalog with the reviewed bytes, without changing or pruning its obligation inventory. This authorization is separate from the selected-agent instruction bundle.
```

Record that decision under `template_sync.protected_file_decisions` with the exact catalog path, `decision: TAKE`, `adoption_mode: minimal-preservation`, the maintainer's wording as `authorization_basis`, and the stated scope as `authorized_scope`. A substantive catalog `MERGE` needs its own explicitly bounded authorization. Candidate-local validation does not prove that authorization. Excluding `template-sync-support` does not require a catalog decision or retain the catalog.

When you retain `agent-instructions`, record separate exact-path decisions for
`.github/decision-making-process.md` and `.github/decision-making-stakeholders.md`.
Authorize the reviewed process copy and either the default roster or a specific
tailored roster. The agent bundles below cover their listed paths. If you retain
template sync support, follow the roster selection in Same-Sync Protected Edits
in `TEMPLATE_UPDATE_PROCEDURE.md` for subsequent syncs.

1. **Full selected-agent bundle (`minimal-preservation`)**

   Use this bundle when the repository is retaining the full selected protected agent set. Copy-ready maintainer wording:

   ```text
   I authorize minimal-preservation TAKE or MERGE edits for this protected instruction-file bundle: .github/copilot-instructions.md; the concrete .github/instructions/*.instructions.md files for retained modules; .cursor/rules/repository-instructions.mdc; .hermes.md; AGENTS.md; CLAUDE.md; and GEMINI.md. Authorized scope: substitute repository placeholders, remove unadopted-module sections, fix links affected by retained stack selection, and record required local overrides; no broad rewriting is authorized.
   ```

   Record one concrete `template_sync.protected_file_decisions` entry per retained path with `decision: TAKE` or `decision: MERGE`, `adoption_mode: minimal-preservation`, the copied sentence as `authorization_basis`, and the "Authorized scope" sentence as `authorized_scope`.

2. **Copilot + Codex only (`minimal-preservation`)**

   Use this bundle when the repository is retaining GitHub Copilot guidance and Codex guidance but not other protected agent entry points. Copy-ready maintainer wording:

   ```text
   I authorize minimal-preservation TAKE or MERGE edits for this Copilot + Codex protected instruction-file bundle: .github/copilot-instructions.md; the concrete .github/instructions/*.instructions.md files for retained modules; and AGENTS.md. Authorized scope: substitute repository placeholders, remove unadopted-module sections, fix links affected by retained stack selection, preserve required Codex platform protocol, and record required local overrides; no broad rewriting is authorized.
   ```

   Record one concrete `template_sync.protected_file_decisions` entry per retained path with the same `TAKE` or `MERGE` fields described above. Excluding `.cursor/rules/repository-instructions.mdc`, `.hermes.md`, `CLAUDE.md`, or `GEMINI.md` from this smaller bundle does not authorize deletion. Removal needs separate, explicit authorization. When the change retains the marker, apply the protected-file removal rule, including removal-specific wording, `authorized_scope`, and `reason` for any applicable `REMOVE-LOCAL` record; deferral or protected review requires a separate `DEFER` or `PROTECTED-REVIEW` record with `reason`; a deliberate no-action decision requires a separate `SKIP` record with `reason`.

3. **Copilot + Claude Code only (`minimal-preservation`)**

   Use this bundle when the repository is retaining GitHub Copilot guidance and Claude Code guidance but not other protected agent entry points. Copy-ready maintainer wording:

   ```text
   I authorize minimal-preservation TAKE or MERGE edits for this Copilot + Claude Code protected instruction-file bundle: .github/copilot-instructions.md; the concrete .github/instructions/*.instructions.md files for retained modules; and CLAUDE.md. Authorized scope: substitute repository placeholders, remove unadopted-module sections, fix links affected by retained stack selection, preserve required Claude Code platform protocol, and record required local overrides; no broad rewriting is authorized.
   ```

   Record one concrete `template_sync.protected_file_decisions` entry per retained path with the same `TAKE` or `MERGE` fields described above. Excluding `.cursor/rules/repository-instructions.mdc`, `.hermes.md`, `AGENTS.md`, or `GEMINI.md` from this smaller bundle does not authorize deletion. Removal needs separate, explicit authorization. When the change retains the marker, apply the protected-file removal rule, including removal-specific wording, `authorized_scope`, and `reason` for any applicable `REMOVE-LOCAL` record; deferral or protected review requires a separate `DEFER` or `PROTECTED-REVIEW` record with `reason`; a deliberate no-action decision requires a separate `SKIP` record with `reason`.

4. **Defer all protected files**

   Use this bundle when the maintainer wants the non-protected adoption work to proceed but wants protected files reviewed later. Copy-ready maintainer wording:

   ```text
   I do not authorize protected instruction-file edits or removals for this adoption round. Defer all protected-file candidates for explicit later review.
   ```

   Do not create `TAKE`, `MERGE`, or `REMOVE-LOCAL` records from this wording. If template sync support is retained, record each concrete protected candidate with `decision: DEFER` or `decision: PROTECTED-REVIEW` and a substantive `reason` that cites the maintainer deferral.

5. **Path-by-path tailored selection**

   Use this bundle when the maintainer wants broader rewriting for specific protected files. Copy-ready maintainer wording:

   ```text
   For [concrete protected path], I authorize [TAKE or MERGE] in tailored adoption mode. Authorization basis: [maintainer-approved reason this file may be edited]. Authorized scope: [exact permitted rewrite, bounded to this file]. Tailored authorization basis: [maintainer-approved reason minimal-preservation is insufficient]. This authorization applies only to [concrete protected path] and no other protected file.
   ```

   Record one concrete marker entry per path with `adoption_mode: tailored`, `authorization_basis`, `authorized_scope`, and `tailored_authorization_basis`. Any path not named by a tailored authorization remains outside that authorization and needs its own `TAKE`, `MERGE`, `SKIP`, `REMOVE-LOCAL`, `DEFER`, or `PROTECTED-REVIEW` record before action.

### Main Instructions File

**Location:** `.github/copilot-instructions.md`

This file serves as the "constitution" for all Copilot suggestions in your repository. It contains:

- Safety and security rules (non-negotiable)
- Pre-commit discipline requirements
- Language-specific guideline references
- Linting and testing configurations

**Steps:**

1. Copy `.github/copilot-instructions.md` to your `.github/` directory

2. **Customize the "Source of Truth" section** — Point to your project's authoritative documentation:

   ```markdown
   ## Source of Truth

   > **Customize this section** for your project. Point to your authoritative specification or design document. Example:
   >
   > - Read **`docs/spec/requirements.md`** before making changes.
   > - If any instruction here conflicts with the spec, **the spec wins**.
   ```

3. **Update the modular instructions table** — Modify to reflect your project's languages and cross-cutting rules:

   ```markdown
   | Scope | Instruction File | Applies To |
   | --- | --- | --- |
   | Git attributes | `.github/instructions/gitattributes.instructions.md` | `**/.gitattributes` |
   | Markdown/Docs | `.github/instructions/docs.instructions.md` | `**/*.md` |
   | Python | `.github/instructions/python.instructions.md` | `**/*.py` |
   | PowerShell | `.github/instructions/powershell.instructions.md` | `**/*.ps1` |
   ```

4. **Review and modify:**
   - **Pre-commit section** — Update if using different tools or workflows
   - **Testing section** — Update for your test frameworks and locations

5. **Update linting and testing tables** — Modify to reflect your project's languages:
   - **Linting Configurations table** — Remove the PSScriptAnalyzer row if not using PowerShell
   - **Testing Tools table** — Remove rows for languages you're not using (Python row if not using Python, PowerShell row if not using PowerShell)

### Modular Instructions

**Location:** `.github/instructions/`

These files use `applyTo` front matter to automatically apply to matching file patterns:

```yaml
---
applyTo: "**/*.py"
description: "Python coding standards for this repository"
---
```

**Available instruction files:**

| File | Purpose | Recommended For |
| --- | --- | --- |
| `gitattributes.instructions.md` | `.gitattributes` rules for byte-exact text artifacts | All projects |
| `docs.instructions.md` | Markdown/documentation standards | All projects |
| `.github/instructions/javascript.instructions.md` | Node.js repository check scripts and their tests | Projects retaining both Markdown and agent instructions |
| `python.instructions.md` | Python coding standards | Python projects |
| `powershell.instructions.md` | PowerShell coding standards | PowerShell projects |
| `terraform.instructions.md` | Terraform coding standards | Terraform/IaC projects |

**Adoption options:**

1. **Full adoption:** Copy the entire `.github/instructions/` directory
2. **Selective adoption:** Copy only the files relevant to your project's languages

### Merging with Existing Copilot Instructions

If you already have a `.github/copilot-instructions.md` file:

1. **Review both files** — Compare your existing instructions with the template

2. **Merge safety rules** — The template's non-negotiable safety rules are security-focused:
   - No secrets in code or repo
   - Treat all external input as untrusted
   - Allowlisted file access only

   Consider adopting these if not already present.

3. **Merge language guidelines** — Add references to language instruction files

4. **Keep your project-specific guidance** — Preserve any custom rules specific to your project

### Creating Instructions for Other Languages

If your project uses languages not covered by the template (JavaScript, TypeScript, Go, Rust, etc.):

1. Use an existing instruction file as a template

2. Create a new file following the naming pattern: `{language}.instructions.md`

3. Add the `applyTo` front matter:

   ```yaml
   ---
   applyTo: "**/*.ts"
   description: "TypeScript coding standards for this repository"
   ---
   ```

4. Define your project's coding standards for that language

5. Update the language table in `.github/copilot-instructions.md`

### Agent Instruction Files (Multi-Platform Support)

The template includes agent instruction files to support multi-platform AI coding agents:

| File | Target Agent(s) |
| --- | --- |
| `.cursor/rules/repository-instructions.mdc` | Cursor Agent |
| `.hermes.md` | Hermes Agent |
| `CLAUDE.md` | Claude Code, GitHub Copilot coding agent |
| `AGENTS.md` | OpenAI Codex CLI, GitHub Copilot coding agent |
| `GEMINI.md` | Gemini Code Assist, GitHub Copilot coding agent |

These files are thin entry points for their respective AI coding platforms. `.github/copilot-instructions.md` remains canonical, and the root agent files keep only a minimal inline summary of the highest-priority shared rules plus any platform-specific guidance.

**Adoption steps:**

1. **Copy agent files** — Copy the agent files you want from the template repository to your repository root
2. **Update to match your project** — If you customized `.github/copilot-instructions.md`, keep the copied agent files limited to a minimal inline summary of the highest-priority shared rules plus any platform-specific notes you need
3. **Remove unneeded files** — Delete agent files for platforms you do not use

---

## Adopting Markdown Linting

Markdown linting enforces consistent formatting across your documentation. The template uses markdownlint-cli2 with a configuration optimized for auto-fixable rules.

**Required files:**

- `.markdownlint.jsonc` — Linting rules configuration
- `package.json` — npm scripts and dependencies

**Optional files:**

- `.github/workflows/markdownlint.yml` — CI workflow
- `.github/scripts/lint-nested-markdown.js` — Lints markdown in code blocks

### If You Don't Have package.json

If your project doesn't have a `package.json`:

1. Copy `package.json` and its matching `package-lock.json` from the template

2. Update the metadata for your project, either manually or by passing package identity fields such as `package_name`, `package_description`, and `package_author` through the placeholder helper's `--args-file`:

   ```json
   {
     "name": "your-project-name",
     "description": "Your project description",
     "author": "Your Name"
   }
   ```

3. Install dependencies:

   **Windows (PowerShell) / macOS / Linux:**

   ```bash
   npm ci --ignore-scripts
   ```

   When the helper changes `package_name`, it also updates the root `name` fields in `package-lock.json` when that lockfile is present. It updates lockfile version fields only when `package_version` is explicitly supplied.

### If You Already Have package.json

If your project already has a `package.json`:

1. **Merge the scripts section** — Add these scripts:

   ```json
   {
     "scripts": {
       "lint:md": "markdownlint-cli2 \"**/*.md\" \"#node_modules\" \"#.venv\" \"#.pytest_cache\" \"#**/.pytest_cache\"",
       "lint:md:nested": "node .github/scripts/lint-nested-markdown.js"
     }
   }
   ```

2. **Merge devDependencies** — Add the Markdown tooling packages used by the retained scripts. Use the repository's `package.json` as the source of truth for exact current versions so adopted dependency pins do not drift from the template.

   > **Note:** If adopting the nested Markdown linting script, also add its runtime package entries: `markdown-it`, `markdownlint`, and `jsonc-parser`. When retaining `.github/scripts/check-toolchain-eol.js`, add or retain its dependencies from `package.json`, including `glob`.

3. Run `npm install --ignore-scripts` to intentionally update dependencies and the lockfile. Review both files and validate the merged tooling. Subsequent ordinary setup uses `npm ci --ignore-scripts` with that committed lockfile.

### Copying the Configuration

1. Copy `.markdownlint.jsonc` to your repository root

2. Review the rules and adjust for your project's preferences. Key configurable rules:

   | Rule | Default | Purpose |
   | --- | --- | --- |
   | `MD003` | ATX style (`#`) | Heading style |
   | `MD004` | Dashes | Unordered list marker |
   | `MD029` | Ordered (1. 2. 3.) | Ordered list prefix |
   | `MD035` | `---` | Horizontal rule style |

3. **Optional:** Copy `.github/scripts/lint-nested-markdown.js` if you have markdown embedded in code blocks (common in documentation-heavy projects)

   > **Tip:** See [Nested Markdown Linting Configuration](OPTIONAL_CONFIGURATIONS.md#nested-markdown-linting-configuration) for details on using this script.

### Testing Markdown Linting

Run the linter to verify configuration:

**Windows (PowerShell) / macOS / Linux:**

```bash
npm run lint:md
```

If many errors appear, you have three options:

1. **Fix the files** — Run with `--fix` to auto-correct:

   ```bash
   npx markdownlint-cli2 "**/*.md" "#node_modules" "#.venv" "#.pytest_cache" "#**/.pytest_cache" --fix
   ```

2. **Adjust rules** — Modify `.markdownlint.jsonc` to match your project's existing style

3. **Disable specific rules** — Set rules to `false` in the configuration

---

## Adopting Pre-commit Hooks

Run the installation commands below from the repository root after retaining or copying `requirements-pre-commit.txt` with `.pre-commit-config.yaml`. The baseline module owns both files; Python is the tooling runtime even when the Python language module is excluded. The requirement selects the runner version only, not a full transitive lock. If baseline is excluded, these template pre-commit setup steps do not apply.

Pre-commit hooks run automated checks before each commit, catching issues early in the development process.

**Prerequisites:**

- Python installed (3.14 or 3.15)
- pre-commit installed (see installation steps below; pipx installs make `pre-commit` available via PATH, pip installs require module invocation)
- HashiCorp Terraform and TFLint installed if you keep the Terraform hooks

### Local Validation Prerequisites

<!-- template-sync: begin copilot-setup-reference-only -->
When retaining Copilot with GitHub Actions, follow [Copilot validation setup](docs/copilot-setup.md) to prepare the selected tools. The setup workflow activates for Copilot only after it reaches the default branch. A branch check does not prove that integration, and failed setup can still leave the agent running; verify prerequisites and run the retained validation gates.
<!-- template-sync: end copilot-setup-reference-only -->

Before running adopted validation commands:

- When Markdown tooling and the root lockfile are retained, run `npm ci --ignore-scripts` before npm-backed Markdown checks such as `npm run lint:md:nested`. Profiles that omit Markdown do not need Node for these checks.
- Install `pre-commit` in the active Python environment before running `pre-commit run --all-files`, or use the `python -m pre_commit` / `python3 -m pre_commit` form documented below.
- Treat `pre-commit install` as a local developer action. Automation should usually run `pre-commit run --all-files` directly unless the workflow explicitly needs Git hooks installed.
- Keep Python available for Python-based development tooling such as `pre-commit`, `check-jsonschema`, `check-metaschema`, and repo-local hook wrappers, even if you do not adopt Python project CI.

> **Why pipx is recommended:**
>
> When you install Python packages with CLI tools using `pip`, the executables are placed in a `Scripts` folder (Windows) or `bin` folder (macOS/Linux) that may not be in your system PATH. This can cause "command not found" errors.
>
> `pipx` addresses this by installing Python CLI tools in isolated environments and exposing their executables from a single, well-defined binary directory. To make that directory available on the command line, you must run `pipx ensurepath` once (and restart your shell); after that, new tools installed with `pipx` will typically be usable without additional PATH changes. This is the [official recommendation from the pre-commit project](https://pre-commit.com/#install).
>
> If the `pipx` command itself is not yet on your PATH (for example, just after installation on Windows), you can invoke it via the Python module instead, such as `python -m pipx ensurepath` on Windows or `python3 -m pipx ensurepath` on macOS/Linux/FreeBSD for the initial setup.
>
> If you prefer to use `pip`, you can invoke pre-commit as a Python module using `python -m pre_commit` (Windows) or `python3 -m pre_commit` (macOS/Linux/FreeBSD) instead of the `pre-commit` command directly.

**Install pre-commit:**

**Windows (PowerShell):**

**Option 1: Using pipx (recommended):**

```powershell
# First, upgrade pip to the latest version (recommended)
python -m pip install --upgrade pip

# Install pipx
python -m pip install pipx

# Configure PATH (use module invocation in case pipx isn't on PATH yet)
python -m pipx ensurepath
```

Then install pre-commit:

```powershell
# Use module invocation to ensure it works even if pipx isn't on PATH
python -m pipx install --force (Get-Content -Raw requirements-pre-commit.txt).Trim()
```

> **Note:** You need to restart your PowerShell window (or open a new one) before running `pre-commit` directly by name, because PATH changes only apply to new shells. Using `python -m pipx` avoids needing `pipx` on PATH and lets you install packages in the same session, but `pipx run pre-commit` runs from a temporary environment and should not be used for `pre-commit install` (it can create hooks that reference a non-existent interpreter).

**Option 2: Using pip:**

```powershell
# First, upgrade pip to the latest version (recommended)
python -m pip install --upgrade pip

# Then install pre-commit
python -m pip install -r requirements-pre-commit.txt
```

> **Note:** When using pip, the `pre-commit` command may not be recognized because Python's `Scripts` folder is not always added to PATH. Use `python -m pre_commit` instead of `pre-commit` for all commands.

**macOS/Linux/FreeBSD:**

**Option 1: Using pipx (recommended):**

> **Important (PEP 668 systems):** On newer Linux distributions (Ubuntu 23.04+, Fedora 38+) and some macOS configurations, `python3 -m pip install` commands fail with an `externally-managed-environment` error. If you're on one of these systems, **skip the pip commands below** and install pipx via your OS package manager instead:
>
> - Debian / Ubuntu: `sudo apt install pipx && pipx ensurepath`
> - Fedora: `sudo dnf install pipx && pipx ensurepath`
> - macOS (Homebrew): `brew install pipx && pipx ensurepath`
>
> After running `pipx ensurepath`, restart your terminal, then proceed to the "Then install pre-commit" step below.

If pip works on your system:

```bash
# First, upgrade pip to the latest version (recommended)
python3 -m pip install --upgrade pip

# Install pipx
python3 -m pip install pipx

# Configure PATH (use module invocation in case pipx isn't on PATH yet)
python3 -m pipx ensurepath
```

Then install pre-commit:

```bash
# Use module invocation to ensure it works even if pipx isn't on PATH
python3 -m pipx install --force "$(cat requirements-pre-commit.txt)"
```

> **Note:** You need to restart your terminal (or open a new one) before running `pre-commit` directly by name, because PATH changes only apply to new shells. Using `python3 -m pipx` avoids needing `pipx` on PATH and lets you install packages in the same session, but `pipx run pre-commit` runs from a temporary environment and should not be used for `pre-commit install` (it can create hooks that reference a non-existent interpreter).

**Option 2: Using Homebrew to install pipx (macOS only):**

```bash
brew install pipx
pipx ensurepath
# Restart the terminal if pipx is not on PATH, then run from the repository root.
pipx install --force "$(cat requirements-pre-commit.txt)"
```

**Option 3: Using pip:**

> **Important (PEP 668 systems):** On newer Linux distributions (Ubuntu 23.04+, Fedora 38+) and some macOS configurations, `python3 -m pip install` commands fail with an `externally-managed-environment` error. If you're on one of these systems, **do not use pip**—use Option 1 (pipx via OS package manager) instead:
>
> - Debian / Ubuntu: `sudo apt install pipx && pipx ensurepath`
> - Fedora: `sudo dnf install pipx && pipx ensurepath`
> - macOS (Homebrew): `brew install pipx && pipx ensurepath`
>
> After running `pipx ensurepath`, restart your terminal, then run `pipx install --force "$(cat requirements-pre-commit.txt)"`.

If pip works on your system:

```bash
# First, upgrade pip to the latest version (recommended)
python3 -m pip install --upgrade pip

# Then install pre-commit
python3 -m pip install -r requirements-pre-commit.txt
```

> **Note:** When using pip, the `pre-commit` command may not be recognized if Python's `bin` folder is not in your PATH. Use `python3 -m pre_commit` instead of `pre-commit` for all commands.

### If You Don't Have Pre-commit Configured

If your project doesn't have a `.pre-commit-config.yaml`:

1. Copy `.pre-commit-config.yaml` and `requirements-pre-commit.txt` to your repository root

2. If you keep the Terraform hooks, also copy `.github/scripts/terraform_hooks.py`

3. Review the hooks and remove those for languages you don't use:

   ```yaml
   # Remove this section if not using Python
   - repo: https://github.com/psf/black
     rev: '26.12.0'
     hooks:
       - id: black
         args: [--line-length=100]

   # Remove this section if not using Python
   - repo: https://github.com/astral-sh/ruff-pre-commit
     rev: 'v0.17.8'
     hooks:
       - id: ruff-check
         args:
           - --fix
           - --line-length=100
           - --extend-select=E4,E7,E9,F,ISC001
           - --ignore=FLY002
           - --unfixable=ISC001
   ```

4. Install the hooks:

   **If you installed with pipx (Windows):**

   ```powershell
   pre-commit install
   ```

   **If you installed with pipx (including Homebrew-installed pipx) (macOS/Linux/FreeBSD):**

   ```bash
   pre-commit install
   ```

   **If you installed with pip (Windows):**

   ```powershell
   python -m pre_commit install
   ```

   **If you installed with pip (macOS/Linux/FreeBSD):**

   ```bash
   python3 -m pre_commit install
   ```

5. Run all hooks to verify:

   **If you installed with pipx (including Homebrew-installed pipx):**

   ```bash
   pre-commit run --all-files
   ```

   **If you installed with pip (Windows):**

   ```powershell
   python -m pre_commit run --all-files
   ```

   **If you installed with pip (macOS/Linux/FreeBSD):**

   ```bash
   python3 -m pre_commit run --all-files
   ```

### If You Already Have Pre-commit Configured

If your project already uses pre-commit:

1. Compare your `.pre-commit-config.yaml` with the template

2. Consider adding hooks you may be missing:

   **General hooks (recommended for all projects):**
   - `trailing-whitespace`
   - `end-of-file-fixer`
   - `mixed-line-ending` (with `--fix=lf` when `.gitattributes` pins LF; exclude any path that must keep CR bytes)
   - `check-yaml`
   - `check-added-large-files`

   **Python hooks:**
   - `black` (formatting)
   - `ruff` (linting)

   **Markdown hooks:**
   - `markdownlint-cli2`

   **Terraform hooks:**
   - `terraform-fmt`
   - `terraform-validate`
   - `terraform-tflint`

   If you add the Terraform hooks, copy `.github/scripts/terraform_hooks.py` too.

3. Update hook versions if the template has newer ones

4. Run all hooks to verify:

   **If you installed with pipx (including Homebrew-installed pipx) (same command on all platforms/shells):**

   ```bash
   pre-commit run --all-files
   ```

   **If you installed with pip (Windows):**

   ```powershell
   python -m pre_commit run --all-files
   ```

   **If you installed with pip (macOS/Linux/FreeBSD):**

   ```bash
   python3 -m pre_commit run --all-files
   ```

### Customizing Hooks

**Adjust line length for Black/Ruff:**

```yaml
- repo: https://github.com/psf/black
  rev: '26.12.0'
  hooks:
    - id: black
      args: [--line-length=88]  # Change from 100 to 88 (Black's default)
```

**Add hooks for other languages:**

```yaml
# Example: Prettier for JavaScript/TypeScript
- repo: https://github.com/pre-commit/mirrors-prettier
  rev: 'v3.1.0'
  hooks:
    - id: prettier
      types_or: [javascript, typescript, json, yaml]
```

**Handling hook environment issues:**

| Issue | Platform | Solution |
| --- | --- | --- |
| `pre-commit` not recognized | Windows | Use `python -m pre_commit` instead of `pre-commit`, or reinstall using `pipx` |
| `pre-commit` command not found | macOS/Linux | Use `python3 -m pre_commit` instead of `pre-commit`, or reinstall using `pipx` or Homebrew |
| `pip` not recognized | Windows | Use `python -m pip` instead of `pip` |
| `pip` not found | macOS/Linux | Use `python3 -m pip` instead of `pip` |
| `externally-managed-environment` error | Linux/macOS | Install pipx via OS package manager (`sudo apt install pipx`, `sudo dnf install pipx`, or `brew install pipx`) then run `pipx ensurepath` and use `pipx install --force "$(cat requirements-pre-commit.txt)"` (or `python3 -m pipx install --force "$(cat requirements-pre-commit.txt)"`) |
| Python not found | Windows | Reinstall Python and check "Add Python to PATH" |
| Hooks fail to initialize | All | See [Hook initialization troubleshooting](#hook-initialization-troubleshooting) below |

### Hook initialization troubleshooting

If hooks fail to initialize, follow these steps based on your installation method:

**If `pre-commit` is on your PATH:**

Run the following to clear the cache and reinstall hooks:

```bash
pre-commit clean
pre-commit install
```

**If `pre-commit` is NOT on your PATH:**

First, fix your PATH configuration or use module invocation:

- **pipx users:** Run `pipx ensurepath` (or `python -m pipx ensurepath` / `python3 -m pipx ensurepath` if `pipx` is not on your PATH) and restart your terminal, then run the commands above.

  > **Note:** Do not use `pipx run pre-commit install` because it runs from a temporary environment and can create hooks that reference a non-existent interpreter.

- **Homebrew users (macOS):** Ensure your Homebrew `bin` directory (e.g., `/opt/homebrew/bin` or `/usr/local/bin`) is on your PATH, then run the commands above.

- **pip users:** Use module invocation:

  Windows (PowerShell):

  ```powershell
  python -m pre_commit clean
  python -m pre_commit install
  ```

  macOS/Linux:

  ```bash
  python3 -m pre_commit clean
  python3 -m pre_commit install
  ```

---

## Adopting JSON/YAML Toolchain

If you are adopting the template's JSON/YAML support into an existing repository, work through the following steps. Each step is independent — adopt only the pieces you need.

> **Do not duplicate full JSON/YAML policy here.** Follow the retained authoring guides. Link to those files from your own documentation rather than copying their contents.

<!-- template-sync: begin json-reference-only -->
Upstream JSON rules: [`.github/instructions/json.instructions.md`](https://github.com/franklesniak/copilot-repo-template/blob/HEAD/.github/instructions/json.instructions.md).
<!-- template-sync: end json-reference-only -->

<!-- template-sync: begin yaml-reference-only -->
Upstream YAML rules: [`.github/instructions/yaml.instructions.md`](https://github.com/franklesniak/copilot-repo-template/blob/HEAD/.github/instructions/yaml.instructions.md).
<!-- template-sync: end yaml-reference-only -->

### Default Template Behavior

The template already ships JSON and YAML as first-class supported formats:

- `.github/instructions/json.instructions.md` and `.github/instructions/yaml.instructions.md` define the authoring rules.
- `.yamllint.yml` configures the default YAML style policy.
- `.pre-commit-config.yaml` wires `check-json`, `check-yaml`, `yamllint`, `actionlint`, two `check-jsonschema` hook entries (the worked-example `Validate example-config valid examples` hook plus the `validate-dependabot-config` hook that validates `.github/dependabot.yml` against `vendor.dependabot`), and `check-metaschema`.
- `.github/workflows/data-ci.yml` re-runs those data-file hooks as a dedicated CI check.
- `schemas/` contains a removable worked example (`schemas/example-config.schema.json` and `schemas/examples/example-config/`) plus `schemas/README.md`.
- `tests/test_schema_examples.py` verifies valid and invalid schema-example fixtures when the schema example is retained.
- `templates/json/` and `templates/yaml/` provide starter content for downstream repositories to copy and adapt.

### Optional Downstream Adoption

For an existing repository, adopt only the pieces that match your stack:

- Copy the JSON and YAML instruction files when the repository contains those formats.
- Copy `.yamllint.yml` when you want the template's default YAML style policy.
- Add or merge the data-file pre-commit hooks that apply to your files.
- Optionally copy `schemas/` when you want schema-backed contract examples.
- Alternatively, start from `templates/json/` and `templates/yaml/` when you want starter files without copying the template's worked example verbatim.
- Optionally copy `.github/workflows/data-ci.yml` when you want JSON/YAML/Actions validation as its own CI check.
- Optionally copy `tests/test_schema_examples.py` if you adopt schema-example contract testing.
- Optionally adopt the stricter `templates/yaml/yamllint.strict.yml` configuration if your repository wants a stricter YAML policy than the template default.

### Removal and De-scope Paths

If you already copied the JSON/YAML stack into an existing repository and later decide to remove part of it, keep the removals consistent:

- To remove JSON-specific guidance, delete `.github/instructions/json.instructions.md` and `templates/json/`, then remove the `check-json` hook only after confirming no strict `.json` files remain.
- To remove the worked schema example, delete `schemas/example-config.schema.json`, `schemas/examples/example-config/`, and `tests/test_schema_examples.py` if no schema examples remain; also remove the worked-example `check-jsonschema` hook entry (`Validate example-config valid examples`) and the `check-metaschema` hook from `.pre-commit-config.yaml`. Keep any other `check-jsonschema` hook entries that validate non-example files against built-in vendor schemas (for example, the `validate-dependabot-config` entry that validates `.github/dependabot.yml` against `vendor.dependabot`).
- To remove YAML-specific guidance, delete `.github/instructions/yaml.instructions.md`, `templates/yaml/`, and `.yamllint.yml`; remove `check-yaml`, `yamllint`, and `actionlint` from `.pre-commit-config.yaml` only if no YAML files or GitHub Actions workflows remain.
- To remove dedicated data-file CI, delete `.github/workflows/data-ci.yml` or remove only the steps whose hook IDs no longer exist.
- Keeping `.github/workflows/*.yml` while removing YAML validation is contradictory because GitHub Actions workflows are YAML. Flag and resolve that contradiction during adoption rather than leaving workflows without YAML guidance.

### Downstream-only Ecosystem Validators

Validators for ecosystems such as Kubernetes, OpenAPI, Helm, and Ansible are downstream-only choices. Add them only when the repository actually uses that ecosystem; they are not part of the template's default JSON/YAML toolchain.

### 1. Start with the Instruction Files

Copy the JSON and YAML authoring guides into your repository. They are small, self-contained, and apply repository-wide:

- `.github/instructions/json.instructions.md`
- `.github/instructions/yaml.instructions.md`

If your repository already has equivalents, merge the rules rather than overwriting. Pay particular attention to the dialect policy (strict `.json` vs. `.jsonc`, no JSON5 by default) and the schema-validation tier guidance.

### 2. Add `.yamllint.yml`

Copy `.yamllint.yml` to the repository root. It extends `default`, enforces 2-space indentation, sets the line-length warning at 120 characters, and disables `truthy.check-keys` so unquoted GitHub Actions `on:` keys are accepted.

If you already have a yamllint configuration, reconcile its rules with the YAML authoring guide rather than replacing your file wholesale.

If your repository wants a stricter policy, compare the default file with `templates/yaml/yamllint.strict.yml` and adopt the stricter settings intentionally.

### 3. Add or Merge Pre-commit Hooks

Add the following hooks to your `.pre-commit-config.yaml` (or merge them with your existing configuration) so the JSON/YAML toolchain runs locally and in CI:

- `check-json` — **must** be scoped to strict `.json` files only. Use `files: \.json$` so the hook does **not** run against `.jsonc`.
- `check-yaml` — basic YAML syntax check.
- `yamllint` — style and structural checks driven by `.yamllint.yml` (`args: [-c, .yamllint.yml]`).
- `actionlint` — GitHub Actions workflow linting (only needed if your repository contains workflow files; on networks that block Go module downloads, the hook's first-run install can fail — CI is the shared enforcement environment in that case).
- `check-jsonschema` — JSON Schema validation for the worked example and any real schema-backed file families you adopt.
- `check-metaschema` — schema self-validation for project-owned schemas that declare a supported JSON Schema metaschema.

The repository's `.pre-commit-config.yaml` shows the current pinned versions and exact configuration; copy from there rather than retyping.

### 4. Decide Whether `.jsonc` Needs Stricter Tooling

The default pre-commit stack does **not** validate `.jsonc` syntax — `check-json` is intentionally limited to strict `.json`. Inspect the `.jsonc` files in your repository (for example, `.markdownlint.jsonc` or other tool configurations that ship with a `.jsonc` extension) and decide whether they warrant adding **JSONC-aware tooling** (a JSONC-aware parser, linter, or schema validator). If they are small, well-controlled, and consumed by tools that understand JSONC, no extra tooling is required. If `.jsonc` files are load-bearing, adopt JSONC-aware tooling rather than retrofitting `check-json`. The repository's JSON authoring guide reserves JSONC syntax for files that actually use the `.jsonc` extension; `.json` files **MUST** remain strict JSON, so they are out of scope for this step.

### 5. Add `actionlint` for GitHub Actions

If your repository has any GitHub Actions workflow files (`.github/workflows/*.yml`), keep or add the `actionlint` pre-commit hook. It validates workflow syntax, expression usage, and runner labels, and may also run ShellCheck over `run:` blocks when `shellcheck` is available on the contributor's `PATH`. The default pre-commit hook installs only `actionlint` itself, so ShellCheck coverage of `run:` blocks is conditional on a separate local `shellcheck` install.

### 6. Adopt `schemas/` and `check-jsonschema` Gradually

Schemas are opt-in and **should be added gradually**, only for **load-bearing** files (files whose shape is depended on by build, deploy, runtime, release automation, or downstream consumers).

- Copy the `schemas/` directory (including `schemas/README.md`) only if you intend to define real schemas. The template ships `schemas/` with one clearly removable worked example (`example-config.schema.json` plus example data under `schemas/examples/example-config/`) wired into pre-commit and `data-ci.yml`. If you are not adopting schema-backed validation, follow the [downstream removal checklist](https://github.com/franklesniak/copilot-repo-template/blob/HEAD/schemas/README.md#downstream-removal-checklist) in `schemas/README.md` to take the worked example out, or skip copying the directory entirely.
- If you want starter content instead of the active worked example, copy from `templates/json/` and adapt the files into your own `schemas/` directory.
- When you add a real schema, add **one `check-jsonschema` hook per real schema-backed file family**, scoped to the files that family covers (for example, `^config/.*\.json$`). See [`schemas/README.md`](https://github.com/franklesniak/copilot-repo-template/blob/HEAD/schemas/README.md) for an illustrative hook example.
- Do **not** add placeholder hooks for schemas that do not yet exist, and do **not** validate every JSON or YAML file by default. `check-json` and `check-yaml` already cover syntax; `check-jsonschema` is for contract checks against specific file families.

> **No docs should imply that all JSON/YAML files require schemas.** Schemas are reserved for load-bearing contracts; most fixtures, examples, and ad-hoc configs do not need them.

### 7. Avoid Ecosystem Validators Unless You Use Those Ecosystems

Adopt ecosystem-specific validators (Kubernetes manifest validators, OpenAPI validators, Helm validators, Ansible validators, and so on) **only** when the repository actually uses those ecosystems. Generic YAML guidance does not require validators that are irrelevant to your stack, and adding them creates noise without enforcing anything useful.

### Notes on Formatting

- **Prettier is opt-in** and is not part of the default pre-commit toolchain. The default stack does not use Prettier on JSON or YAML, and it does **not** rely on Prettier (or any other tool) to sort JSON keys. The JSON authoring guide preserves intentional grouping and tool-managed key order.
- **JSON5 is not enabled by default.** The JSON authoring guide intentionally omits `.json5`. Do not introduce JSON5 without an explicit, documented project decision.

---

## Adopting CI Workflows

The template includes several GitHub Actions workflows. Adopt only the ones relevant to your project.

### Understanding Workflow Dependencies

Before adopting workflows, understand their requirements:

| Workflow | Dependencies | Prerequisites |
| --- | --- | --- |
| `markdownlint.yml` | Partial: `package.json`, `package-lock.json`; see [Markdown Lint Workflow](#markdown-lint-workflow) | Inspect the retained workflow and npm scripts for other prerequisites and runtime selectors |
| `auto-fix-precommit.yml` | `.pre-commit-config.yaml`, `requirements-pre-commit.txt` | Python |
| `check-placeholders.yml` | None | Template placeholders in files |
| `python-ci.yml` | Python project structure, `pyproject.toml` | Python |
| `powershell-ci.yml` | PowerShell scripts, Pester tests | PowerShell |
| `data-ci.yml` | `.pre-commit-config.yaml`, `requirements-pre-commit.txt`, retained data-hook inputs | Python (for `pre-commit`) |

### Pre-commit-Only CI Without Python Project CI

If your repository removes Python project source but keeps Python-based pre-commit hooks, do not interpret that as removing Python from CI entirely. Use a narrow hygiene workflow that installs Python only to run `pre-commit`, `check-jsonschema`, `check-metaschema`, or other Python-based hooks.

Name and comment the workflow so it is clearly repository hygiene tooling, not Python application validation. For example, a workflow named "Repository Hygiene" can run `actions/setup-python`, install `pre-commit`, and execute `pre-commit run --all-files` without running pytest, mypy, or package installation for Python source.

### Markdown Lint Workflow

**Location:** `.github/workflows/markdownlint.yml`

**Purpose:** The source template's workflow checks outer Markdown, nested code fences, local links, and nested-linter/toolchain regressions. The primary job uses Node.js 24; a separate job runs the complete nested-linter suite at the exact declared minimum, currently Node.js `22.0.0`. See [Changing Node.js Version](OPTIONAL_CONFIGURATIONS.md#changing-nodejs-version) for customization and minimum-job maintenance.

This section applies when the GitHub Actions and Markdown workflow assets are retained.

**Prerequisites for the nested Markdown steps (partial workflow list):**

- Retained Markdown npm scripts and their dependencies in `package.json` and `package-lock.json`
- The nested-linter script and its adjacent regression test
- `.markdownlint.jsonc` when retaining the template's Markdown policy

The nested linter uses defaults if configuration is absent. It also supports `.markdownlint.json` as a fallback.

For other steps' prerequisites, inspect `.github/workflows/markdownlint.yml` and the npm scripts in `package.json`.

**Steps:**

1. Copy `.github/workflows/markdownlint.yml` to your `.github/workflows/` directory
2. The workflow runs automatically on push and pull requests

### Auto-fix Pre-commit Workflow

**Location:** `.github/workflows/auto-fix-precommit.yml`

**Purpose:** Produces an untrusted pre-commit fix preview on `copilot/**` branches. The workflow wrapper uses read-only repository permissions and does not commit or push. Hooks and capture share a runner, so the preview is not independent acceptance evidence.

**Prerequisites:**

- `.pre-commit-config.yaml` configured and `requirements-pre-commit.txt` retained

**Steps:**

1. Copy `.github/workflows/auto-fix-precommit.yml` to your `.github/workflows/` directory
2. Pushes to `copilot/**` match the workflow trigger. The preview has no actor condition, so matching human pushes and Copilot pushes under either observed attribution can receive previews. The branch name does not prove Copilot authorship. When approval is required, a user with repository write access reviews and approves the pending run. Follow the repository's workflow approval settings and preserve the read-only permissions, checkout credential restrictions, and untrusted-artifact controls described in the [workflow security guide](https://github.com/franklesniak/copilot-repo-template/blob/HEAD/docs/workflow-security.md).
3. Review or reproduce the preview locally. Include accepted fixes with the substantive change, then run all required checks before committing. Reproduce untracked outputs separately; do not assume the patch contains them.

> **Note:** This workflow is optional but recommended if you use GitHub Copilot Coding Agent. If you don't use the Copilot Coding Agent, you can skip adopting this workflow. If you've already adopted it but later decide to remove it, see [Auto-fix Pre-commit Workflow Configuration](OPTIONAL_CONFIGURATIONS.md#auto-fix-pre-commit-workflow-configuration) for removal instructions.

### Placeholder Check Workflow

**Location:** `.github/workflows/check-placeholders.yml`

**Purpose:** Verifies that `OWNER/REPO` placeholders have been replaced after copying from the template.

**No configuration required.** The workflow:

- Runs automatically on push, pull request, and manual dispatch
- Is already configured to exclude only the original template repository (`franklesniak/copilot-repo-template`)
- Runs `.github/scripts/replace-template-placeholders.py scan`, so the CI audit uses the same placeholder and URL-shape allowlist as the substitution helper

**Adoption considerations:**

1. **If you copied templates with placeholders:** The workflow will catch any unreplaced placeholders and fail CI until you fix them

2. **If you copy this workflow manually:** Also copy `.github/scripts/replace-template-placeholders.py`, `.github/scripts/fixed_input_spelling.py`, `.github/template-placeholders.json`, and `schemas/template-placeholders.schema.json`. Keep both scripts under `.github/scripts/`; the workflow calls the placeholder helper and its retained runtime files for its hard-fail audit.

3. **After all placeholders are replaced:** Treat the workflow as transitional and choose one valid end state:
   - **Keep the workflow** while `OWNER/REPO`, `@OWNER`, `[security contact email]`, or similar template placeholders are still being replaced, or when future template syncs may add placeholder-bearing files
   - **Remove the workflow** once the repository is initialized and placeholders have been replaced with concrete downstream values

If you remove the workflow, also drop or de-emphasize documentation that implies it still exists, do not reintroduce live `OWNER/REPO` placeholders, and prefer concrete downstream repository URLs in issue templates, PR templates, and community-health docs.

**What the workflow checks:**

- Approved `https://github.com/OWNER/REPO...` URL placeholders in `.github/ISSUE_TEMPLATE/config.yml`, `.github/ISSUE_TEMPLATE/bug_report.yml`, `.github/pull_request_template.md`, `CONTRIBUTING.md`, and `SECURITY.md`
- `OWNER/REPO` in the helper's allowlisted non-URL placeholder contexts
- `@OWNER` in `.github/CODEOWNERS`
- `[security contact email]` and `TODO: Replace` in `SECURITY.md`
- `[INSERT CONTACT METHOD]` in `CODE_OF_CONDUCT.md`
- The template `window.title` value in `.vscode/settings.json`
- Common broad-replacement corruption patterns, such as repository names accidentally injected into `REPORT`, `REPOSITORY`, or `REPOSITORIES`

### Python CI Workflow

**Location:** `.github/workflows/python-ci.yml`

**Purpose:** Runs type checking (mypy) and tests (pytest) for Python code. Aggregate pre-commit enforcement (`pre-commit run --all-files`) lives in `.github/workflows/precommit-ci.yml`, not in this workflow.

**Prerequisites:**

- Python code in `src/` directory (or update the mypy `targets` array)
- Tests in `tests/` directory
- `pyproject.toml` with `[project.optional-dependencies] dev` section containing test dependencies

**Steps:**

1. Copy `.github/workflows/python-ci.yml` to your `.github/workflows/` directory

2. **Update paths if needed:**

   If your Python code is in a different location, update the mypy `targets` array:

   ```yaml
   run: |
     targets=(your_package tests)
     python -m mypy "${targets[@]}"
   ```

3. **Update pytest path if needed:**

   ```yaml
   run: pytest your_tests_directory/ -v --cov --cov-report=term-missing
   ```

**If you have existing Python CI:**

- Compare your workflow with the template
- Consider adding specific checks from the template as additional jobs
- Repository hygiene (formatting, linting, JSON/YAML validation, etc.) is enforced separately by `.github/workflows/precommit-ci.yml`, which runs the full `pre-commit run --all-files` pipeline. Adopt that workflow alongside Python CI rather than chaining a `needs: pre-commit` dependency inside `python-ci.yml`.

#### If You Already Have pyproject.toml

If your Python project already has a `pyproject.toml` file, you'll need to ensure it includes the required configuration for the CI workflow to pass successfully.

**Required Development Dependencies:**

The CI workflow expects certain development dependencies to be installed. Add these to your `pyproject.toml` if not already present:

| Dependency | Minimum Version | Purpose |
| --- | --- | --- |
| `pytest` | `>=8.0.0` | Running tests in the CI workflow |
| `pytest-cov` | `>=4.0` | Generating test coverage reports |
| `mypy` | `>=1.0` | Type checking Python code |
| `ruff` | `>=0.9.0` | Code linting and formatting (installed automatically by pre-commit, but useful for local development) |

**Adding Development Dependencies:**

Add or merge the `[project.optional-dependencies]` section in your existing `pyproject.toml`:

```toml
[project.optional-dependencies]
dev = [
    # Required for CI workflow:
    "pytest>=8.0.0",
    "pytest-cov>=4.0",
    "mypy>=1.0",
    # Include your existing dev dependencies as well
    # "your-existing-dependency>=1.0.0",
]
```

> **Note:** If you already have a `dev` extras section, merge these dependencies with your existing ones.

**Adding mypy Configuration:**

The CI workflow runs mypy for type checking. Add the `[tool.mypy]` section if not present:

```toml
[tool.mypy]
python_version = "3.13"  # Use the lowest Python line your project supports
warn_return_any = true
warn_unused_configs = true
disallow_untyped_defs = false  # Start permissive, tighten later as you add type hints
```

> **Tip:** Start with `disallow_untyped_defs = false` to avoid errors on untyped functions. You can tighten this requirement as your project matures and you add more type annotations.

**Adding pytest Configuration:**

Add the `[tool.pytest.ini_options]` section to configure test discovery:

```toml
[tool.pytest.ini_options]
testpaths = ["tests"]  # Adjust to match your test directory location
python_files = ["test_*.py"]
python_functions = ["test_*"]
```

> **Note:** See [Using the Python Template Files](OPTIONAL_CONFIGURATIONS.md#using-the-python-template-files) for more comprehensive Python configuration options, including Black and Ruff tool settings.

### PowerShell CI Workflow

**Location:** `.github/workflows/powershell-ci.yml`

**Purpose:** Runs PSScriptAnalyzer linting and Pester tests for PowerShell files.

**Prerequisites:**

- PowerShell scripts, modules, or manifests (`.ps1`, `.psm1`, and `.psd1` files)
- Pester tests (`.Tests.ps1` files) for the test job

**Steps:**

1. Copy `.github/workflows/powershell-ci.yml` to your `.github/workflows/` directory

2. Copy `.github/linting/PSScriptAnalyzerSettings.psd1` for consistent linting

3. **Update paths if needed:**

   If your PowerShell files are in different locations, update the find commands in the workflow.

   If your Pester tests use a different directory, set `PESTER_TEST_ROOT` in the `test` job's `env` block to that repository-relative directory. The job uses it to discover and run tests.

### Data CI Workflow

**Location:** `.github/workflows/data-ci.yml`

**Purpose:** Runs the data-file pre-commit hooks (`check-json`, `check-yaml`, `yamllint`, `actionlint`, and the worked-example `check-jsonschema` and `check-metaschema` hooks) as a dedicated check that can be required via branch protection independent of the Python CI job.

**Prerequisites:**

- `.pre-commit-config.yaml` with the data-file hooks configured
- `.yamllint.yml` at the repository root
- For schema validation: `schemas/<name>.schema.json` plus matching `schemas/examples/<name>/{valid,invalid}/` fixtures

**Steps:**

1. Copy `.github/workflows/data-ci.yml` to your `.github/workflows/` directory.
2. Read the top-of-file comment in `.github/workflows/data-ci.yml` for how it differs from `.github/workflows/auto-fix-precommit.yml`: the preview workflow runs on matching `copilot/**` branches and produces untrusted proposed fixes for local review; its wrapper does not commit or push. Data CI enforces retained hooks on pushes and PRs without committing.
3. The workflow runs automatically on push and pull requests; no per-file configuration is required as long as the pre-commit hooks themselves are scoped correctly.

**Caveat — `check-jsonschema` and `check-metaschema` steps run unconditionally.** `data-ci.yml` invokes `pre-commit run check-jsonschema --all-files` and `pre-commit run check-metaschema --all-files` as dedicated steps. If you adopt `data-ci.yml` but do **not** keep both hook IDs configured in `.pre-commit-config.yaml`, those steps will fail with `pre-commit: No hook with id ...`. Two safe paths forward:

1. **Keep schema validation:** retain (or repurpose) the `check-jsonschema` and `check-metaschema` hooks in `.pre-commit-config.yaml`, and provide your own schema(s) and example fixture(s) at `schemas/<name>.schema.json` plus `schemas/examples/<name>/{valid,invalid}/`.
2. **Drop schema validation entirely:** remove the `check-jsonschema` and `check-metaschema` steps from `data-ci.yml` (and the corresponding hooks from `.pre-commit-config.yaml`) so the workflow does not invoke missing hook IDs. See [`schemas/README.md`](https://github.com/franklesniak/copilot-repo-template/blob/HEAD/schemas/README.md) for the canonical removal checklist for the worked example.

`check-json`, `check-yaml`, `yamllint`, and `actionlint` are repository-agnostic and remain useful even without a worked-example schema, so the corresponding `data-ci.yml` steps can be kept regardless of which path above you take.

### Merging with Existing CI

If you already have CI workflows:

1. **Don't blindly overwrite** — Review what your current CI does

2. **Add template checks as additional jobs:**

   ```yaml
   jobs:
     existing-job:
       # Your existing job
       runs-on: ubuntu-latest
       steps: [...]

     # Add this from the template
     pre-commit:
       runs-on: ubuntu-latest
       steps: [...]
   ```

3. **Consider matrix builds** — The template uses matrix builds for cross-platform testing. If not already doing this, consider adopting the pattern:

   ```yaml
   strategy:
     matrix:
       os: [ubuntu-latest, windows-latest, macos-latest]
   ```

---

## Adopting PSScriptAnalyzer Configuration

PSScriptAnalyzer is a static code checker for PowerShell. The template includes a configuration file that enforces OTBS (One True Brace Style) formatting.

### Copying the Configuration

1. Create the directory if it doesn't exist:

   **Windows (PowerShell):**

   ```powershell
   New-Item -ItemType Directory -Path .github\linting -Force
   ```

   **macOS/Linux:**

   ```bash
   mkdir -p .github/linting
   ```

2. Copy `PSScriptAnalyzerSettings.psd1` to `.github/linting/`

### Using the Configuration

**Check PowerShell files:**

```powershell
Invoke-ScriptAnalyzer -Path .\your-script.ps1 -Settings .\.github\linting\PSScriptAnalyzerSettings.psd1
```

**Auto-fix formatting issues:**

```powershell
Invoke-ScriptAnalyzer -Path .\your-script.ps1 -Settings .\.github\linting\PSScriptAnalyzerSettings.psd1 -Fix
```

**Check all PowerShell files in a directory:**

```powershell
$analyzerExtensions = '.ps1', '.psm1', '.psd1'
Get-ChildItem -Path . -Recurse -File |
    Where-Object { $_.Extension -in $analyzerExtensions } |
    ForEach-Object {
        Invoke-ScriptAnalyzer -Path $_.FullName -Settings .\.github\linting\PSScriptAnalyzerSettings.psd1
    }
```

Genuine module manifests are intentionally analyzed as `.psd1` inputs. Keep `.github/linting/PSScriptAnalyzerSettings.psd1` as the `-Settings` source and exclude it from analyzer input through candidate discovery policy.

### Analyzer Debt Triage for Existing Repositories

Existing PowerShell repositories can have pre-existing analyzer findings before this template's PSScriptAnalyzer settings are adopted. Treat the first analyzer run as a debt-discovery step, not as a reason to weaken `.github/linting/PSScriptAnalyzerSettings.psd1`.

Use this workflow when the initial analyzer run reports failures:

1. **Baseline the findings.** Run PSScriptAnalyzer against the adopted PowerShell scope and group findings by rule and file.
2. **Classify each finding.** Assign one accepted decision to every finding group:
   - **Fix now:** Update the script in the adoption branch when the change is low risk, clearly correct, and covered by existing tests or review.
   - **Suppress narrowly with rationale:** Use the smallest suppression scope available, such as the affected command, function, or file. Include a reason that explains why the rule does not apply for that case.
   - **Defer with owner acceptance:** Record the debt in a visible committed note, issue, or narrow code TODO, and identify the accepting owner or review decision. Deferred debt MUST remain visible; do not hide it with broad configuration changes.
3. **Record the triage decision.** Commit a short report with the adoption work or link to an issue that contains the same information.
4. **Re-run validation.** Re-run PSScriptAnalyzer after fixes or suppressions so remaining findings match the recorded deferrals.

Sample triage report:

```markdown
| Rule | File | Count | Decision | Rationale | Follow-up |
| --- | --- | ---: | --- | --- | --- |
| `PSAvoidUsingPositionalParameters` | `scripts/Build.ps1` | 4 | Fix now | Named parameters improve readability and are safe to update in this script. | Included in adoption branch |
| `PSUseApprovedVerbs` | `scripts/LegacyDeploy.ps1` | 1 | Suppress narrowly | The command name is published in an external runbook and will be renamed in a separate change. | Inline suppression with issue link |
| `PSProvideCommentHelp` | `scripts/internal/Migrate.ps1` | 3 | Defer with owner acceptance | Internal migration helpers need usage notes, but the adopting team accepted this as follow-up debt. | Issue #123 or committed TODO |
```

Rule changes to `.github/linting/PSScriptAnalyzerSettings.psd1` SHOULD be rare. Make them only when the repository intentionally changes its PowerShell quality bar, document the reason in the adoption review, and route the change through normal code review. Do not disable or loosen rules merely to make the first adoption run pass.

### Customizing Rules

Review the rules in `PSScriptAnalyzerSettings.psd1` before changing them. Rule edits change the repository's PowerShell quality bar, so prefer fixing findings, using narrow justified suppressions, or recording accepted deferrals before changing the shared settings.

**Key configurable rules:**

| Rule | Default | Purpose |
| --- | --- | --- |
| `PSPlaceOpenBrace` | Same line | OTBS brace placement |
| `PSUseConsistentIndentation` | 4 spaces | Indentation style |
| `PSAvoidUsingPositionalParameters` | Enabled | Enforce named parameters |
| `PSProvideCommentHelp` | Enabled | Require help comments |

**To disable a rule:**

```powershell
PSAvoidUsingPositionalParameters = @{
    Enable = $false
}
```

---

## Validation and Testing

Before completing adoption, apply the [required-file review](docs/finished-adoption-file-review.md) to retained instructions affected by the selected profile.

For first adoption, complete the [maintainer privacy review](#review-intended-public-artifacts-for-private-context) before final validation of affected material.

Before considering adoption complete, verify that all configurations work correctly.

### Verify All Configurations Work

**1. Pre-commit (if adopted):**

```bash
pre-commit run --all-files
```

Expected result: All hooks should pass, or you should understand and have addressed any failures.

**2. First-adoption working-tree check (recommended before the first adoption commit):**

Inspect the planned validation surface first:

```bash
python .template-sync/scripts/run_first_adoption_checks.py --plan-only
```

Then run the planned checks:

```bash
python .template-sync/scripts/run_first_adoption_checks.py --check
```

If mutating hooks or fixers should intentionally update files, run fix mode, inspect the changed-file summary, keep or discard final Git status changes intentionally, then rerun check mode:

```bash
python .template-sync/scripts/run_first_adoption_checks.py --fix
python .template-sync/scripts/run_first_adoption_checks.py --check
```

Expected result: `--plan-only` prints the Git-visible file collection result, explanatory notes, and the deterministic numbered command plan without running validation commands; planned commands printed in this mode are not executed validation-command boundaries, so status changes in plan-only mode cannot receive command-boundary attribution. The normal check run prints the same command plan before the first validation command starts, warns that cold pre-commit hook environment bootstrapping may be slow, then validates tracked plus untracked non-ignored regular files. It differs from `pre-commit run --all-files` because it builds its file list from `git ls-files --cached --others --exclude-standard`, then runs `pre-commit run --files ...` against that list so newly copied adoption files are checked before they are committed. Each planned command reports its group label, index, UTC start and end timestamps, elapsed time, and exit status; the run also reports a deterministic before/after Git changed-file summary, supplements it with command-boundary status transitions observed after executed planned validation commands when transitions occur, reports total elapsed time, and continues through the full plan so multiple failures are reported together. Nonzero planned commands still fail the run. In check mode, when planned commands otherwise pass, a final aggregate Git status change exits with the distinct changed-file code after status-scoped follow-up guidance. In fix mode, final aggregate Git status changes are tolerated only when planned commands otherwise pass. Transient command-boundary status transitions are reported but do not change the exit code by themselves. If a planned command also fails, resolve the validation failure separately from any changed-file keep/revert decision. If the `pre-commit` console script is not on PATH, it uses the equivalent `python -m pre_commit run --files ...` form. When the supporting files are present, it also runs read-only line-ending, path-reference, Markdownlint, and optional PSScriptAnalyzer debt reports before fixers, then runs the placeholder scan, marker validation, and Markdown package scripts such as `npm run lint:md` and `npm run lint:md:links`. In `--fix` mode, the Markdown quality report becomes an explicit Markdown fixer command and reports changed files afterward. Intentional path-reference findings can be suppressed in the downstream-created `.template-sync/first-adoption/quality-suppressions.json` file.

The runner checks `.template-sync/manifest.yml` and `.template-sync/marker.yml`, and the PowerShell quality report checks `.github/workflows/powershell-ci.yml` and `.azuredevops/pipelines/powershell-ci.yml`, through a shared read-only boundary. These five reader call sites permit a Windows directory junction only when its target and the opened file are verifiably inside the repository. Unverifiable identity or containment requires refusal. Unrecognized reparse-point entries remain refused. This data-read allowance does not authorize helper execution: a data read can succeed while a later planning probe refuses the plan. Present ordinary files also require opened-file final-path
verification, implemented for native Windows Python, Linux and macOS. Other Python platforms, including Cygwin,
refuse these reads. Every file needs a nonzero native identity and available final-path proof, so an implemented
platform branch does not guarantee acceptance on every filesystem. Ordinary absence retains each caller's existing result.

On macOS, an alternate repository root spelling can come from `--repo-root` or from the script path you run. If the checked read then refuses containment, check the spelling of the same repository path before retrying. For each component that needs checking, use its parent directory listing only if you are authorized to read that listing. Check those components in order from the filesystem root. Stop if a needed listing is unavailable. Stop if a component name is ambiguous. Stop if you cannot confirm the intended repository. Retry with `--repo-root` set to the same repository path using the names you found. If containment still cannot be verified, stop. Investigate the reported path before proceeding.

If the preceding macOS path-spelling procedure stops, keep the affected first-adoption verification stopped. Verify the intended repository using an independently trusted source. One example is the independently verified repository URL supplied separately by the maintainer. Keep the affected first-adoption verification stopped if you cannot confirm the repository independently of the checkout whose path is in doubt. Confirm the intended repository before consulting the checkout or its adoption records. Consult those records only within your existing read access.

A verified owner channel is an existing route independently confirmed to reach the maintainer responsible for this adoption. An existing adoption exchange can qualify if you verify the recipient against a separately verified maintainer identity record.

The adoption contact is the role approved to coordinate these questions for the intended repository. The contact can use adoption records within their existing access or reach the maintainer.

- **Confirmed repository and undisputed contact approval.** Use either trusted source if it names the approved contact and gives the contact route. One source is the repository's adoption or contributor instructions. The other is the maintainer's record in `_TODO-repo-init.md` or an approved adoption handoff. Ask the approved contact who already has permission to verify containment.
- **Conflicting records.** If trusted records disagree about the repository or which contact is approved, keep the affected first-adoption verification stopped. Use only an independently verified owner channel for clarification.

Keep the affected first-adoption verification stopped until you can confirm the repository and verify containment.

If you cannot confirm the repository, keep the affected first-adoption verification stopped. Report only the unresolved identity through a verified owner channel, if you have one. If the repository is confirmed but no approved contact is reachable, keep ownership of the unresolved question. For that repository, record an **Open Question:** only in an existing independently verified handoff you already may update. Identify yourself in that record as the operator responsible for the stopped verification. Leave edits to the maintainer-owned `_TODO-repo-init.md` to the maintainer. If you have a verified adoption exchange, use it for this verification follow-up after repository confirmation. An existing manual exchange or Prompt 0 exchange can qualify. The [first-adoption preflight checklist](#first-adoption-preflight-checklist) explains where to check for an existing adoption record after repository confirmation. If the repository is confirmed and already uses the new-repo initialization Q&A, follow its [owner questions and authorization process](docs/new-repo/agent-init-prompt.md#owner-questions-and-authorization). If you have no authorized recording or contact route, keep the affected first-adoption verification stopped.

The first-adoption checks include a read-only report for vendored instruction guides. It uses the recorded module selection and shows the expected source and observed working bytes for retained guides. Investigate unexplained drift with the maintainer. Obtain and record the maintainer’s separate fork-policy decision for the exact path before changing a guide with unexplained drift or starting any deliberate fork, including when the retained guide still matches its imported bytes. Before editing, verify that the current task’s protected-file grant covers the exact path, action, and content.

Before a marker exists, pass each selected module with a separate `--retained-module` flag to either command. For a retained PowerShell guide, include `--retained-module template-sync-support --retained-module agent-instructions --retained-module powershell` with the rest of the selection. Template sync support provides the report tooling. The agent-instructions and language modules determine guide selection. An existing marker supplies the selection. Correct a malformed marker before running the report. With no module selection, the report shows that selection is pending.

```bash
python -B .template-sync/scripts/first_adoption_quality_reports.py vendored-guides
python -B .template-sync/scripts/run_first_adoption_checks.py --check --guide-evidence ../reviewed-guide-evidence.json --guide-task adoption-123 --expected-guide-evidence-sha256 "$REVIEWED_GUIDE_EVIDENCE_SHA256"
```

Run the evidence check in PowerShell with its environment variable syntax.

```powershell
python -B .template-sync/scripts/run_first_adoption_checks.py --check --guide-evidence ../reviewed-guide-evidence.json --guide-task adoption-123 --expected-guide-evidence-sha256 "$env:REVIEWED_GUIDE_EVIDENCE_SHA256"
```

Run the report from a trusted installation. To inspect a separate checkout, invoke `first_adoption_quality_reports.py` from that installation and put `--repo-root <checkout>` before `vendored-guides`. The full first-adoption check plan runs the candidate checkout's own tooling. Pass both `--guide-evidence` and `--guide-task` when supplying decision, grant, or action records. Use a JSON file outside the inspected checkout and keep the original owner and reviewer references. To corroborate those records, obtain the expected SHA-256 of the exact evidence file through a separate trusted channel from the reviewer who checked the original decision, current-task grant, and action receipt. For refreshes, that reviewer also verifies the named upstream repository, full revision, source path, and Git blob against the producer. Include any history you rely on in that review. Use the digest from that review as `REVIEWED_GUIDE_EVIDENCE_SHA256`. Computing it from the presented file does not establish corroboration. The report verifies the file digest, local Git objects, scope, and observed effect. Source membership and actor authority come from the reviewer. Without the digest, the report shows local observations and treats the supplied records as uncorroborated. The file has a `task` identifier, the resolved checkout path in `checkout` using forward slashes, and an `actions` array. Each entry identifies the exact `path` and `action` (`remove`, `fork`, `metadata-only`, or `refresh`). Include the records that apply. Use 1–250 printable characters on one line for task and record identifiers, actor names, evidence references, and difference notes. Leave leading and trailing whitespace out of these values.

- **Decision** records have an `id`, `actor`, `reference`, the `status` of the decision, the exact `checkout`, `path`, and `action`, the `prior_import` Git blob, and the selected `policy`. Fork and refresh decisions use `approved` for the selected policy.
- **Grant** records have their own `id`, `actor`, `reference`, `status`, the current `task`, exact `checkout`, `path`, and `action`, the `prior_import` blob, and the authorized `before` and `after` Git-storage blob IDs. An approved removal has a null `after` value.
- **Receipt** records describe the actual effect and include their own `id`, `actor`, `reference`, the current `task`, exact `checkout`, `path`, and `action`, the matching `grant_id` and, for forks and refreshes, `decision_id`, a `before_reference` for the prior worktree observation, and the observed `before` and `after` values. Record a fork's `effective_difference` in the grant, receipt, and origin entry. Record a local difference that a refresh preserves in those same places using `preserved_difference` for the grant and receipt. Use the same exact text in all three places. The report compares the values without trimming or normalizing them.
- **Reviewed source** records for refreshes have an `id`, `actor`, `reference`, `status` of `verified`, exact external `repository`, full `revision`, `source_path`, downstream `destination`, imported `blob`, `imported_version`, and `imported_date`. Set `checkout` to the resolved absolute path of the independently obtained upstream clone outside the inspected checkout. Its `origin` must match the source repository and it must have the reviewed commit locally. The policy and grant identify this exact reviewed record using `reviewed_source_id`.

Keep attributable past fork and refresh records in the optional `history` array, ordered from earliest to latest for each guide. Each entry keeps its original grant and receipt task. For a past refresh, include the receipt's `origin_blob`, the Git blob ID of the origin record captured after the refresh. Keep the origin snapshot, recorded guide result, prior import, and observed pre-refresh guide in the inspected repository's Git object storage. Retain a commit that references the archived bytes or an archive that can restore them after Git pruning. Keep the reviewed upstream checkout at its recorded path with the pinned commit available, or restore it there before rechecking the archive. The report verifies the chain from the original import, compares the latest authorized result with the live candidate, and shows the effective current source. Obtain a separate current-task grant tied to that import for a new protected action.

The report checks the supplied records against the current task, live working path, and origin entry. Use the existing owner decision and protected-file process to obtain and attribute the underlying authority. The report preserves the previous import and distinguishes current candidate evidence, policy selection, permission, and completed action. The ordinary report is available without selecting a refresh or passing evidence.

For a refresh, preserve the prior import and observed pre-refresh guide as Git objects in the inspected checkout. Git already has the stored bytes for committed files. For a working-only candidate, run `git hash-object -w -- .github/instructions/powershell.instructions.md` before replacing it, or use the exact Terraform destination for that guide. Record the returned digest with its observation reference. The report reads the pinned upstream commit and its guide metadata from the selected clone, then compares the current candidate with the new import and a clean replay of any observed local change. If the result matches the new source byte for byte, record `None.` as the resulting origin's deliberate local content difference. A replay conflict leaves the outcome unverified for review. The report runs locally and uses temporary files for the replay.


**3. Structural consistency checks:**

Before finalizing adoption, confirm that retained modules agree about test roots, workflow roots, and command paths:

- Every retained workflow under `.github/workflows/` invokes paths that exist in the downstream repository or have been intentionally updated to the downstream layout.
- Every retained test command points at the retained test root, such as `tests/`, `tests/PowerShell/`, Terraform test directories, or schema example fixtures.
- Every retained package, pre-commit, schema, markdown, YAML, or Terraform validator points at config files that still exist after stack cleanup.
- Every adopted command shown in README, CONTRIBUTING, runbooks, issue templates, PR templates, or onboarding docs matches the retained workflow and test-root layout.
- Every required structural change from the [Required Structural Alignment Catalog](#required-structural-alignment-catalog) is implemented or remapped in the relevant workflow/tool config. When the downstream path intentionally deviates and template sync support is retained, that deviation is additionally recorded as an intentional `.template-sync/marker.yml` local override.

Expected result: no retained workflow, validator, package script, or user-facing command points at a removed test root, deleted workflow root, or unadopted module path. Record any remaining modernization as post-adoption issue drafts rather than bundling it into adoption.

**4. Template sync marker check (if `.template-sync/marker.yml` is adopted):**

```bash
python .template-sync/scripts/validate_marker.py --require-marker
```

Expected result: The helper reports no retained-template inconsistencies. It validates `.template-sync/marker.yml` and `.template-sync/manifest.yml` against the checked-in schemas, reports leftover files from excluded modules, reports missing concrete files for included modules, and lists deferred protected-file candidates without failing solely because they exist.

**5. Instruction contract check (if template sync support and agent instruction files are adopted):**

```bash
python .template-sync/scripts/validate_instruction_contracts.py --mode downstream --require-marker
```

Expected result: The helper checks required headings and phrases only for contracts whose `requires_modules` are retained by `.template-sync/marker.yml`. Missing anchors fail with the exact file and anchor unless a visible `template_sync.instruction_contract_waivers` entry applies, and absent protected files are skipped only when `.template-sync/marker.yml` records an authorized `REMOVE-LOCAL` decision for that path.

**6. Template sync candidate table (when performing a future sync):**

After fetching the template remote and resolving the upstream range head, use the generator to create the first-pass Markdown decision aid:

```bash
python .template-sync/scripts/generate_sync_candidates.py --range-head RANGE_HEAD_SHA
```

For a first-sync delta review where `.template-sync/marker.yml` does not yet set `template_sync.last_reviewed_template_commit`, pass the owner-approved base explicitly:

```bash
python .template-sync/scripts/generate_sync_candidates.py --range-base RANGE_BASE_SHA --range-head RANGE_HEAD_SHA
```

Expected result: The helper validates `.template-sync/marker.yml` and `.template-sync/manifest.yml`, evaluates `RANGE_BASE_SHA..RANGE_HEAD_SHA`, and prints a Markdown table that flags retained/excluded paths, local overrides, deferred protected candidates, protected instruction/governance files, unmapped paths, unknown modules, cross-module mappings, inline-block notes, and renames. It is read-only and does not replace the manual review process in [TEMPLATE_UPDATE_PROCEDURE.md](https://github.com/franklesniak/copilot-repo-template/blob/HEAD/TEMPLATE_UPDATE_PROCEDURE.md).

**7. Markdown linting (if adopted):**

```bash
npm run lint:md
```

Expected result: No errors, or only warnings you've chosen to accept.

**8. Push to feature branch:**

```bash
git add .
git commit -m "feat: adopt template configurations from copilot-repo-template"
git push origin feature/adopt-template-features
```

**9. Verify CI workflows:**

- Navigate to your repository's **Actions** tab
- Check that all adopted workflows run
- Fix any failures before merging

**10. Test issue templates (if adopted):**

- Navigate to **Issues** → **New Issue**
- Verify all templates appear correctly
- Open a test issue with each template to verify form fields work
- Verify links in the template chooser (`config.yml`) work
- Close test issues without saving (or delete after testing)

**11. Test PR template (if adopted):**

- Open a test pull request (can be against your feature branch)
- Verify the template renders correctly with all sections
- Close without merging

### Troubleshooting Common Issues

| Issue | Cause | Solution |
| --- | --- | --- |
| Workflow fails with "file not found" | Different project structure | Update paths in workflow file |
| Pre-commit downloads every time | Environment cache issue | Run `pre-commit clean && pre-commit install` |
| Markdown lint finds many errors | Stricter rules than before | Adjust `.markdownlint.jsonc` or fix files |
| Python CI fails on imports | Different package structure | Update the mypy `targets` array in workflow |
| PSScriptAnalyzer fails | Code does not match the adopted analyzer rules | Run with `-Fix`, apply the analyzer debt triage workflow, or add narrow justified suppressions |
| npm install fails | Node.js version mismatch | Update Node.js to v22+ (see `engines` in package.json) |
| Placeholder check fails | OWNER/REPO not replaced | Search and replace all placeholders |

---

## Cleanup and Documentation

### Files to Review After Adoption

**Files you may want to delete after adoption:**

- If you cloned the template separately, delete the clone directory
- `templates/` directory — Only useful if your project is also a template

**Files you should keep:**

- All configuration files you adopted (`.markdownlint.jsonc`, `.pre-commit-config.yaml`, etc.)
- All workflow files in `.github/workflows/`
- Copilot instructions (`.github/copilot-instructions.md` and `.github/instructions/`)
- `.github/TEMPLATE_DESIGN_DECISIONS.md` — Template design rationale (useful during setup to understand why configurations were made; can be deleted after review if not needed)

### Updating Your Project Documentation

**Update CONTRIBUTING.md:**

If you adopted the template's `CONTRIBUTING.md`, you should:

1. **Remove the "For Template Users" section** — This section (starting with `## For Template Users`) contains meta-instructions about the template itself. Delete it along with the HTML comment above it for non-template projects.

2. **Replace `OWNER/REPO` placeholders** — Update with your actual organization and repository name in clone instructions and issue links.

3. **Add pre-commit setup instructions** (if you adopted pre-commit):

````markdown
## Development Setup

Before making changes, run from the repository root containing the reviewed `requirements-pre-commit.txt`, then install pre-commit hooks:

**Option 1: Using pipx (recommended)**

Windows (PowerShell):

```powershell
python -m pip install pipx
python -m pipx ensurepath
python -m pipx install --force (Get-Content -Raw requirements-pre-commit.txt).Trim()
```

After running the above, restart your terminal, then run:

```powershell
pre-commit install
```

macOS/Linux/FreeBSD:

```bash
python3 -m pip install pipx
# Or use your OS package manager: sudo apt install pipx, brew install pipx, etc.
python3 -m pipx ensurepath
python3 -m pipx install --force "$(cat requirements-pre-commit.txt)"
```

After running the above, restart your terminal, then run:

```bash
pre-commit install
```

**Option 2: Using pip (if you can't use pipx)**

Windows (PowerShell):

```powershell
python -m pip install -r requirements-pre-commit.txt
# Use module invocation (avoids PATH issues):
python -m pre_commit install
```

macOS/Linux/FreeBSD:

```bash
python3 -m pip install -r requirements-pre-commit.txt
# Use module invocation (avoids PATH issues):
python3 -m pre_commit install
```

Pre-commit hooks will automatically run on each commit. You can also run them manually:

**Windows (PowerShell):**

```powershell
pre-commit run --all-files
```

Or if `pre-commit` is not on PATH:

```powershell
python -m pre_commit run --all-files
```

**macOS/Linux/FreeBSD:**

```bash
pre-commit run --all-files
```

Or if `pre-commit` is not on PATH:

```bash
python3 -m pre_commit run --all-files
```
````

See [OPTIONAL_CONFIGURATIONS.md](OPTIONAL_CONFIGURATIONS.md) for additional `CONTRIBUTING.md` customization guidance.

**Update README.md:**

> **Note:** Do NOT copy the template's `README.md` to your existing repository. The template's README is designed for new repositories created from the template and contains template-specific documentation that would not apply to your repository. Your existing README should remain intact.

Instead, update your existing README to document any new development requirements you've adopted:

````markdown
## Development

### Prerequisites

- Node.js 22+ (for markdown linting)
- Python 3.14 or 3.15 (for pre-commit hooks)
- PowerShell (for PSScriptAnalyzer)

### Setup

Install retained Markdown linting tools from the committed root lockfile:

```bash
npm ci --ignore-scripts
```

Install pre-commit hooks:

**Option 1: Using pipx (recommended)**

Windows (PowerShell):

```powershell
python -m pip install pipx
python -m pipx ensurepath
python -m pipx install --force (Get-Content -Raw requirements-pre-commit.txt).Trim()
```

After running the above, restart your terminal, then run:

```powershell
pre-commit install
```

macOS/Linux/FreeBSD:

```bash
python3 -m pip install pipx
# Or use your OS package manager: sudo apt install pipx, brew install pipx, etc.
python3 -m pipx ensurepath
python3 -m pipx install --force "$(cat requirements-pre-commit.txt)"
```

After running the above, restart your terminal, then run:

```bash
pre-commit install
```

**Option 2: Using pip (if you can't use pipx)**

Windows (PowerShell):

```powershell
python -m pip install -r requirements-pre-commit.txt
# Use module invocation (avoids PATH issues):
python -m pre_commit install
```

macOS/Linux/FreeBSD:

```bash
python3 -m pip install -r requirements-pre-commit.txt
# Use module invocation (avoids PATH issues):
python3 -m pre_commit install
```
````

Consider adding sections for:

- Pre-commit hook requirements (if adopted)
- Linting commands (e.g., `npm run lint:md`)
- CI workflow expectations

**Notify your team:**

Consider informing collaborators about:

- New pre-commit requirements
- CI workflow changes
- New issue/PR templates

---

## Migration Notes for Existing Terraform Repos

If you are adopting this template into an existing Terraform repository, follow this step-by-step checklist to ensure a smooth migration:

### Tooling Prerequisites

Install both HashiCorp Terraform (`terraform`) and TFLint (`tflint`) before running the template's local Terraform hooks. The hooks are repo-local Python wrappers, so native Windows PowerShell, Git Bash, WSL/Linux, and macOS all use the same implementation and do not require POSIX shell hook scripts.

**Windows PowerShell:**

- Terraform: download the Windows binary from [HashiCorp's Terraform install guide](https://developer.hashicorp.com/terraform/install), place `terraform.exe` in a stable tools directory, and add that directory to PATH. If your organization uses Chocolatey, `choco install terraform` is also supported.
- TFLint: download the Windows binary from the [TFLint installation guide](https://github.com/terraform-linters/tflint#installation), place `tflint.exe` in a stable tools directory, and add that directory to PATH. If your organization uses Chocolatey, `choco install tflint` is also supported.
- Restart PowerShell and verify with `terraform version` and `tflint --version`.

**macOS:**

```bash
brew tap hashicorp/tap
brew install hashicorp/tap/terraform
brew install tflint
```

**Linux, FreeBSD, and WSL:**

- Install Terraform using the package or binary instructions for your distribution in [HashiCorp's Terraform install guide](https://developer.hashicorp.com/terraform/install).
- Install TFLint using the Linux install script or release binary from the [TFLint installation guide](https://github.com/terraform-linters/tflint#installation).

### Pre-Migration Checklist

- [ ] **Baseline current state:** Run `terraform plan` and save the output. This gives you a baseline to verify no unintended changes occur after migration.
- [ ] **Commit any pending changes:** Ensure your working tree is clean before starting migration.

### Alignment Checklist

- [ ] **Align `versions.tf`:** Ensure your `versions.tf` follows the template's format with explicit `required_version` and `required_providers` blocks:

  ```hcl
  terraform {
    required_version = ">= 1.6.0"

    required_providers {
      aws = {
        source  = "hashicorp/aws"
        version = "~> 5.0"
      }
    }
  }
  ```

- [ ] **Update `.terraform.lock.hcl`:** Regenerate your lock file to include hashes for all platforms used in CI:

  ```bash
  terraform providers lock \
    -platform=linux_amd64 \
    -platform=darwin_amd64 \
    -platform=darwin_arm64
  ```

- [ ] **Commit `.terraform.lock.hcl`:** Ensure the lock file is tracked in version control.

### Formatting and Validation Checklist

- [ ] **Run `terraform fmt -recursive`:** Format all Terraform files to match the template's style.
- [ ] **Run `terraform validate`:** Ensure all configurations are syntactically valid.
- [ ] **Run `tflint`:** Use the template's `.tflint.hcl` configuration to lint your code:

  ```bash
  tflint --init
  tflint --recursive --config "$(pwd)/.tflint.hcl"
  ```

- [ ] **Fix any issues:** Address formatting, validation, and linting errors before proceeding.

### Local Pre-commit Terraform Hooks

After copying `.pre-commit-config.yaml` and `.github/scripts/terraform_hooks.py`, verify the repo-local Terraform hooks:

**Windows PowerShell:**

```powershell
python -m pre_commit run terraform-fmt --all-files
python -m pre_commit run terraform-validate --all-files
python -m pre_commit run terraform-tflint --all-files
```

**Git Bash, WSL/Linux, macOS, and other POSIX-style shells:**

```bash
pre-commit run terraform-fmt --all-files
pre-commit run terraform-validate --all-files
pre-commit run terraform-tflint --all-files
```

These hooks mirror Terraform CI: format checks run from the repository root, validation runs only in directories containing `.tf` or `.tf.json` files, and TFLint receives an absolute path to the repository-root `.tflint.hcl` file.

### Refactoring Checklist

If you need to rename resources or restructure your configuration:

- [ ] **Use `moved` blocks for renames:** Instead of manual state manipulation, use declarative `moved` blocks:

  ```hcl
  moved {
    from = aws_instance.old_name
    to   = aws_instance.new_name
  }
  ```

- [ ] **Use `import` blocks for existing resources:** Bring unmanaged resources into Terraform using `import` blocks (Terraform 1.5+):

  ```hcl
  import {
    to = aws_instance.example
    id = "i-1234567890abcdef0"
  }
  ```

- [ ] **Use `removed` blocks when appropriate:** Remove resources from state without destroying them using `removed` blocks (Terraform 1.7+):

  ```hcl
  removed {
    from = aws_instance.legacy_server

    lifecycle {
      destroy = false  # Remove from state without destroying
    }
  }
  ```

### Documentation Checklist

- [ ] **Document deviations:** If your repository deviates from the template's Terraform standards, document these in the **Scope Exceptions & Deviations from Standards** section of `.github/instructions/terraform.instructions.md`.
- [ ] **Update README:** Document any Terraform-specific setup requirements for your repository.

### Post-Migration Verification

- [ ] **Run `terraform plan`:** Compare against your pre-migration baseline. There should be no unexpected changes.
- [ ] **Run CI workflows:** Verify all GitHub Actions workflows pass.
- [ ] **Test in a non-production environment:** If possible, apply changes to a test environment before production.

---

## Next Steps

After adopting template features, you may want to explore additional customization options:

- **[Optional Configurations](OPTIONAL_CONFIGURATIONS.md)**: Fine-tune your repository with optional settings like enabling GitHub Discussions, adjusting Dependabot frequency, customizing linting rules, and more.

---

## Summary Checklist

Before considering adoption complete, verify:

### Files

- [ ] All copied files have placeholders replaced (OWNER/REPO, @OWNER, `window.title` in `.vscode/settings.json`, etc.)
- [ ] Conflicting configurations have been merged, not overwritten
- [ ] Unused language files have been removed (e.g., PowerShell instructions if not using PowerShell)
- [ ] `.github/TEMPLATE_DESIGN_DECISIONS.md` reviewed (keep for reference or delete after review)
- [ ] Structural convention findings classified as required, strongly recommended, post-adoption follow-up, or intentionally not recommended
- [ ] Required structural changes implemented or remapped, with intentional `.template-sync/marker.yml` local overrides recorded in addition for deliberate downstream deviations

### Functionality

- [ ] Pre-commit runs successfully (`pre-commit run --all-files`)
- [ ] If the runner is retained, make sure the [first-adoption working-tree checks](#verify-all-configurations-work) pass before the first adoption commit, so untracked non-ignored files are checked. If the checks cannot verify the opened-file final path for a present designated input, use a supported Python environment where the required verification is available.
- [ ] Retained test roots, workflow roots, package scripts, and validator config paths are consistent with the adopted structure
- [ ] Template sync marker validation passes (`python .template-sync/scripts/validate_marker.py --require-marker`) if `.template-sync/marker.yml` is adopted
- [ ] Template sync candidate generation is available for future syncs (`python .template-sync/scripts/generate_sync_candidates.py --range-head RANGE_HEAD_SHA`) after fetching and choosing a reviewed range
- [ ] Markdown linting passes (`npm run lint:md`)
- [ ] All CI workflows pass in GitHub Actions
- [ ] Issue templates display correctly in GitHub
- [ ] PR template renders correctly when opening a PR
- [ ] PSScriptAnalyzer runs without unexpected errors (if using PowerShell)

### Documentation

- [ ] CONTRIBUTING.md updated with new development requirements
- [ ] README.md updated if setup steps changed
- [ ] Post-adoption follow-up issues drafted for deferred modernization and cleanup
- [ ] Team notified of new tooling/workflows

---

**Commit all your changes:**

```bash
git add .
git commit -m "feat: adopt template configurations from copilot-repo-template"
git push origin feature/adopt-template-features
```

**Create a pull request:**

1. Navigate to your repository on GitHub
2. Click **Compare & pull request**
3. Review the changes
4. Merge after CI passes

Congratulations! You've successfully adopted features from the copilot-repo-template into your existing repository.

<!-- template-sync: begin github-actions-only -->

## Workflow Security Governance

The `github-actions` module retains a self-contained workflow security contract, validator, schema, and standalone CI gate. Template-sync support also retains the validator and schema as trusted dependencies for future materialization. The manifest owns selection. Before staging, materialization requires a retained contract and checks that it covers every retained manifest-owned workflow in the source inventory. It then validates the reviewed source and renders the retained controls. Baseline selections also retain the always-running pre-commit hook and Data CI invocation. Language-specific requirements disappear with their owning modules.

Authorize `.github/workflow-security-contract.yml` explicitly as a protected policy path before first adoption or replacement. Record permitted local customization and the reviewed update decision. Adopter-created workflows remain outside baseline policy unless the owner explicitly enables `--strict`; synchronization preserves their bytes. Run `python .github/scripts/validate_workflow_security.py` after adoption and updates, and add `--verify-releases` when verifying changed action pins against upstream.

Removing GitHub Actions requires reviewed cleanup of excluded standalone files and replacement of retained shared files with their pruned forms. Materialization never silently deletes those files. Validate the final downstream tree for excluded-module leftovers, including hooks, updater entries, documentation, and policy references. Remove the shared validator and schema only when neither Actions nor template-sync support remains. Dependabot's Actions updater survives only when both GitHub platform automation and Actions are retained; otherwise action updates need manual review.

See the [workflow security guide](https://github.com/franklesniak/copilot-repo-template/blob/HEAD/docs/workflow-security.md) for the baseline/strict boundary, required authorization, exact command fingerprints, intentional failure-aggregation exceptions, and the SHA-pin vulnerability-alert limitation. Copilot prerequisite setup is available when `agent-instructions`, `agent-copilot`, and `github-actions` are selected together. Action-free acquisition remains a future opt-in profile.

<!-- template-sync: end github-actions-only -->

<!-- template-sync: begin instruction-enforcement-reference-only -->

Retain `instruction-enforcement` with `agent-instructions` for portable static checks, even when future template sync and the Python project are omitted. Select baseline or a host CI route and explicitly select retained agent modules. Instructions without enforcement are a policy-only choice. See [static instruction enforcement](docs/instruction-enforcement.md) for mode migration and scoped local declarations.

<!-- template-sync: end instruction-enforcement-reference-only -->
