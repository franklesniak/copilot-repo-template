<!--
Template users: if OPTIONAL_CONFIGURATIONS.md is retained, see its PR-template
customization guidance. Delete this comment once the PR template is tailored
for your needs.

LINK STYLE: Markdown links to repo-internal files in this template MUST use
absolute `https://github.com/<OWNER>/<REPO>/blob/HEAD/<path>` URLs (with the
angle-bracket placeholders replaced by your actual values). Relative forms
(e.g., `../blob/HEAD/<file>`) are unreliable across non-GitHub.com
renderers, GitHub Mobile, and email notifications. If the Documentation Writing
Style guide is retained at `.github/instructions/docs.instructions.md`, its
"Issue and PR templates" section explains this absolute-URL rule.

CUSTOMIZE: Replace `OWNER/REPO` below with your actual org/repo.
The `github-templates` module retains this template independently of `baseline`
and `github-actions`. Keeping this template alone does not configure a
continuous integration (CI) check. The shipped GitHub Actions placeholder
workflow, `.github/workflows/check-placeholders.yml`, requires both `baseline`
and `github-actions`; retaining that workflow is an optional adoption step.
When retained and enabled for an adopter, its default scan fails on unresolved
declared placeholders, including matching text in this comment. Other entry
points can also invoke the placeholder helper. If you omit that workflow or
remove it after setup, you must verify substitutions manually; do not assume
another check is configured.
GitHub Enterprise Server (GHES) users: Replace `github.com` with your GHES host
(e.g., `github.company.com`). The placeholder scan does not verify this host
substitution.

KNOWN LIMITATION (template repo only): The contributing-guidelines link
below contains the literal `OWNER/REPO` placeholder in its URL rather than
substituted values, so it resolves to a non-existent target on `github.com`
when rendered on PRs against the template repository
(`franklesniak/copilot-repo-template`). The `OWNER/REPO` placeholder on
the checklist link is intentionally not substituted in the template repo —
that substitution is the responsibility of downstream adopters cloning
this template. The reason the unsubstituted placeholder is allowed to
persist here (rather than being rejected by CI) is that
the shipped placeholder workflow skips its job in the template repo itself
(`if: github.repository != 'franklesniak/copilot-repo-template'`). This is a
workflow condition, not a scanner exemption. Adopters who retain and enable
that workflow get its substitution check. Adopters without it must verify
substitutions manually. Downstream adopters are the primary audience for the
absolute link; template contributors can navigate to `CONTRIBUTING.md` in the
file tree. A successful placeholder scan alone does not establish that a link
target exists.

The illustrative URL above uses schematic `<OWNER>/<REPO>` notation. It is
not the literal `OWNER/REPO` token used for live adopter substitution, such as
the contributing-guidelines link below. Do not use schematic notation as a
different live substitution convention.

When the helper is present, its unresolved-token scan checks tokens on paths
declared in the placeholder manifest, `.github/template-placeholders.json`.
That manifest declares this template for GitHub URL and plain `OWNER/REPO`
tokens. Matching text can occur in comments as well as rendered content;
comments and plain-token prose are not exemptions. Replacing only the live
checklist URL can therefore leave unresolved findings in this comment.

A separate pass checks for possible corruption from broad replacement when
the helper receives a repository value. The shipped GitHub workflow supplies
`--repository` for this pass. It checks safely discovered repository text
files beyond the unresolved-token paths for common damaged word patterns,
such as altered REPORT or REPOSITORY text; it does not detect every possible
replacement error. This pass is distinct from unresolved-token matching.

File-wide replacement also rewrites plain `OWNER/REPO` references here.
Delete this entire opening comment after tailoring, rather than leaving
placeholder-bearing instructions in comments. If GETTING_STARTED_NEW_REPO.md
is retained, its Initial Placeholder Replacement and Delete Template Comment
steps give the corresponding adoption guidance. These guides, the manifest,
helper and workflow need not be present merely because this template remains.
-->

## Description

<!-- Provide a brief description of the changes in this PR -->

## Type of Change

<!-- Check all that apply -->

- [ ] Bug fix (non-breaking change which fixes an issue)
- [ ] New feature (non-breaking change which adds functionality)
- [ ] Breaking change (fix or feature that would cause existing functionality to not work as expected)
- [ ] Documentation update
- [ ] Dependencies update
- [ ] Configuration/tooling change

## Checklist

<!-- Review and check all items before submitting -->

### General

- [ ] I have read the [contributing guidelines](https://github.com/OWNER/REPO/blob/HEAD/CONTRIBUTING.md)
- [ ] My code follows the coding standards in `.github/instructions/`
- [ ] My changes follow `.github/copilot-instructions.md` and any applicable `.github/instructions/*`
- [ ] No secrets, real PII, or production credentials appear in any committed file
- [ ] I have performed a self-review of my own code
- [ ] I have commented my code where necessary, particularly in hard-to-understand areas
- [ ] I have made corresponding changes to the documentation
- [ ] My changes generate no new warnings
- [ ] I have added or updated tests where appropriate
- [ ] New and existing tests pass locally (where applicable)

<!-- template-sync: begin baseline-reference-only -->
### Pre-commit Verification (if configured)

- [ ] If this repository uses pre-commit, I ran `pre-commit run --all-files` and all checks pass
- [ ] If pre-commit made auto-fixes, I reviewed and committed them
<!-- template-sync: end baseline-reference-only -->

<!-- template-sync: begin python-reference-only -->
### Python-Specific (if applicable)

- [ ] Minimum Python version complies with the bugfix support policy (see [Python Developer's Guide - Versions](https://devguide.python.org/versions/))
- [ ] I have not defaulted to or required unsupported Python versions
- [ ] Type hints are included for public APIs (if using type checking)
- [ ] Tests have been added/updated for Python changes
- [ ] `pytest` passes locally
- [ ] `mypy` type checking passes (if applicable)

<!-- template-sync: end python-reference-only -->
<!-- template-sync: begin powershell-reference-only -->
### PowerShell-Specific (if applicable)

- [ ] PSScriptAnalyzer passes locally (`Invoke-ScriptAnalyzer -Path . -Settings .github/linting/PSScriptAnalyzerSettings.psd1`)
- [ ] Pester tests pass locally (`Invoke-Pester -Path tests/ -Output Detailed`)
- [ ] PowerShell formatting follows repository standards (OTBS, consistent line endings)

<!-- template-sync: end powershell-reference-only -->
<!-- template-sync: begin baseline-reference-only -->
### Data-File-Specific (if applicable)

- [ ] Retained data-file checks pass locally through `pre-commit run --all-files` or the matching targeted pre-commit hooks
- [ ] No secrets, real PII, or production credentials appear in any committed data file or fixture

<!-- template-sync: end baseline-reference-only -->
<!-- template-sync: begin schema-reference-only -->
### Schema-Specific (if applicable)

- [ ] If a schema under `schemas/` was modified, the matching `schemas/examples/<schema-name>/{valid,invalid}/` fixtures were updated in the same commit
- [ ] If a schema under `schemas/` was modified, `pytest tests/test_schema_examples.py -v` still passes
- [ ] If a `check-jsonschema` hook was added, removed, or renamed, related validation documentation was reviewed and updated where needed; any updates to protected instruction files (e.g., `.github/copilot-instructions.md`) were coordinated with maintainers per the protected-instruction-files rule

<!-- template-sync: end schema-reference-only -->
<!-- template-sync: begin github-actions-reference-only -->
### GitHub Actions-Specific (if applicable)

- [ ] If a GitHub Actions workflow was modified, `actionlint` passes (run via `pre-commit run actionlint --all-files`)

<!-- template-sync: end github-actions-reference-only -->

## Additional Notes

<!-- Add any additional information that reviewers should know -->

## Related Issues

<!-- Link any related issues using #issue_number -->

Closes #
