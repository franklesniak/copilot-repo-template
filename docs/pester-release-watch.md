<!-- markdownlint-disable MD013 -->

# Pester Release Watch Runbook

## Metadata

- **Status:** Active
- **Owner:** Repository Maintainers
- **Last Updated:** 2026-12-12
- **Scope:** Operate the source repository's Pester release watcher and review later changes to the pinned release.
- **Related:** [Workflow security](workflow-security.md), [Testing Tools](../.github/copilot-instructions.md#testing-tools), [Upstream style guide origins](upstream-style-guides.md).

## Schedule and results

The [Pester release watch](../.github/workflows/pester-update.yml) checks `franklesniak/copilot-repo-template` on `main` each Monday at 14:37 UTC. It reads the ordinary GitHub PowerShell CI pin from the exact run commit and compares it numerically with the newest stable Pester version reported by the official PowerShell Gallery. The scheduled job can open one issue per observed newer version. A manual run from `main` in the Actions tab performs the comparison (read-only) with no inputs. A run on a different repository or branch shows skipped jobs.

For example, with a pin of `6.9.0` and a Gallery result of `6.10.0`, the summary reports a newer release. A scheduled run looks for a notice for `6.10.0` and creates one if it finds none. With `6.9.0` or an older stable release in the Gallery, the comparison completes with no newer stable release. A malformed pin or a prerelease returned by the stable metadata lookup fails the comparison and skips the issue job. Each executed job writes a timestamped summary.

The writer checks all pages of open and closed issues for an exact per-version marker in an issue authored by the GitHub Actions bot. A closed issue still suppresses another notice. A deleted, transferred, or edited notice can cease matching and be recreated. Deduplication depends on GitHub returning a complete, current list. The writer fails if it cannot verify pagination within its bounds. GitHub concurrency keeps one writer running and one pending at most. A newer scheduled writer can replace a pending one, and each comparison reports the newest stable version it observes. The watcher does not try to catch up on every intermediate release. [GitHub concurrency controls](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency).

## Diagnose a missed or failed run

1. Open the [watcher's run history](https://github.com/franklesniak/copilot-repo-template/actions/workflows/pester-update.yml). Record the run URL, event, commit, and the failing job's summary. Check whether `main` is still the default branch and whether both jobs skipped. A rename or default branch change requires a reviewed update to the literal workflow boundaries and its attestation.
2. If the last scheduled run is missing, check whether the workflow is disabled. GitHub can delay scheduled runs and automatically disables scheduled workflows in public repositories after 60 days of inactivity. A maintainer can use the standard **Enable workflow** control in Actions. [Schedule behavior](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule), [re-enable a workflow](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/disable-and-enable-workflows).
3. If the comparison failed on the pin, open `.github/workflows/powershell-ci.yml` at the run commit. The watcher expects exactly one six-space-indented line of the form `PESTER_VERSION: '6.9.0'`, where `6.9.0` is an example. Verify that it is `jobs.test.env.PESTER_VERSION`. Review any intentional format change alongside the watcher parser and its regression tests.
4. If the comparison failed on metadata, check the hosted runner's PowerShell and PSResourceGet version and recheck the feed using a read-only session. Expect the official `https://www.powershellgallery.com/api/v2` registration and one stable `Pester` result from `PSGallery`. Investigate a provider outage or tool-image change before proposing a workflow change.

   ```powershell
   Get-PSResourceRepository -Name PSGallery -ErrorAction Stop
   Find-PSResource -Name Pester -Repository PSGallery -ErrorAction Stop
   ```

5. If the issue job reports an ambiguous create response, search the [open and closed issues](https://github.com/franklesniak/copilot-repo-template/issues?q=is%3Aissue) for the version and inspect the bot-authored issue before rerunning. A rerun checks all pages again before attempting a create. For an issue-list failure, investigate the HTTP status, pagination, and the repository's existing workflow permission policy. The workflow reports a sanitized diagnostic.
6. After addressing the cause, run a read-only dispatch on `main` to verify comparison behavior. For a scheduled write failure with a still-eligible release, use the normal scheduled-run rerun or observe the next scheduled run. Escalate recurring failures to the repository maintainers with the run and issue links, the commit, and the observed status.

GitHub sends scheduled-run notifications to the workflow creator initially, then to whoever last changed its cron or re-enabled it. After merge, record the first read-only dispatch, first scheduled run, notification account, and run links in the watcher PR. Coordinate with Frank if GitHub routes failure notifications elsewhere. When the Gallery next offers a higher stable version, record the real scheduled issue creation, a subsequent existing-issue result, and the owner notification. A read-only dispatch verifies comparison behavior. The write is verified when a real release qualifies. [GitHub workflow notifications](https://docs.github.com/en/actions/concepts/workflows-and-actions/notifications-for-workflow-runs).

## Review a Pester update

Use the notice's linked package, release notes, pin, and same-commit runbook as a starting point. Review the latest supported release before deciding what to adopt. Check engine and .NET requirements, install and import behavior, security, test discovery, and failure behavior. Record support decisions and evidence in a dedicated update PR.

1. Update `jobs.test.env.PESTER_VERSION` and its purpose comment in [GitHub PowerShell CI](../.github/workflows/powershell-ci.yml). Update the exact version in the `pester` job script in [Azure PowerShell CI](../.azuredevops/pipelines/powershell-ci.yml). Keep both pins aligned with the canonical [Testing Tools](../.github/copilot-instructions.md#testing-tools) PowerShell entry.
2. Obtain specific owner authorization before changing the protected canonical entry or the [workflow security contract](../.github/workflow-security-contract.yml). Update the entry's metadata and the contract's GitHub job environment as applicable. Recalculate fingerprints from normalized bodies only for Install/Run steps whose commands actually changed, and review their semantics.
3. Coordinate the [PSStyleGuide](https://github.com/franklesniak/PSStyleGuide) testing section, examples, and applicable rationale in `STYLE_GUIDE.md` and `STYLE_GUIDE_RATIONALE.md`. Use its `.github/workflows/Generate-StyleGuideArtifacts.ps1` generator for `copilot-instructions.md`, `powershell.instructions.md`, `STYLE_GUIDE_CHAT.md`, and `STYLE_GUIDE_FULL.md`. Rerun generation and check that it produces no further changes. Link the upstream issue or PR. With specific owner authorization, import the accepted immutable `powershell.instructions.md` artifact into `.github/instructions/powershell.instructions.md`. Record its source commit, path, and Git blob in [the provenance record](upstream-style-guides.md), preserving any authorized local differences. Check that test selection and ownership policies still hold. Reconcile [template issue #920](https://github.com/franklesniak/copilot-repo-template/issues/920) if it still applies. The template and style-guide notices cover their respective repositories.
4. Audit `.github/workflows/copilot-setup-steps.yml` and `docs/copilot-setup.md` when retained. Coordinate with [template issue #952](https://github.com/franklesniak/copilot-repo-template/issues/952) as applicable. From the source repository root, run the issue's exact-pin audit with the actual old pin, or replace `OLD_PESTER_VERSION` in the first command. It searches tracked files in the checkout. To reproduce the run snapshot, insert the commit SHA from the notice's linked CI pin before `--`. Use the second command to find older or generic Pester guidance, including the CI inventory tables in both Terraform guides, setup references, and runnable examples. Classify each match as an update candidate, historical record, or independently pinned scope.

   ```bash
   git grep -n -F -e 'OLD_PESTER_VERSION' -- .github .azuredevops tests templates docs '*.md'
   git grep -n -i -e Pester -- README.md CONTRIBUTING.md GETTING_STARTED_NEW_REPO.md OPTIONAL_CONFIGURATIONS.md docs/terraform docs/copilot-setup.md .github/workflows/copilot-setup-steps.yml templates/powershell tests
   ```

5. Verify cold and repeat Gallery installs, exact module and receipt paths, and the loaded assembly path from fresh processes. Check coexistence with inbox Pester where present, rejection of mismatches and prereleases, test discovery, and propagated failures. Use the GitHub Linux, Windows, and macOS jobs, an actual materialized Azure PowerShell service run, and Windows PowerShell 5.1 if it remains supported. Check the chosen release's .NET requirements on each applicable host.
6. Run the pinned pre-commit hooks and strict workflow security check from the source repository root. Run the relevant workflow and test suites. Link their results and request Frank's normal PR review. The automated notice grants no protected-file edit or merge approval.

   ```bash
   pre-commit run --all-files
   python .github/scripts/validate_workflow_security.py --strict --source-maintenance
   ```

## Maintain the watcher

The source-only workflow and this runbook stay outside template module relationships. The GitHub-hosted comparison has empty permissions and the writer uses only `issues: write` on canonical scheduled runs. Keep the surrounding workflow-security verification read-only. Any change to the workflow's LF-normalized bytes requires review and a matching change to the protected full-file SHA-256 attestation. Changes to this runbook can be reviewed independently.

The design adapts [PSStyleGuide PR #267](https://github.com/franklesniak/PSStyleGuide/pull/267), specifically [the upstream workflow at commit `c2299be`](https://github.com/franklesniak/PSStyleGuide/blob/c2299be7a84c42b1217b84f2a326cad910a87cc5/.github/workflows/pester-update.yml). The [upstream MIT license notice](https://github.com/franklesniak/PSStyleGuide/blob/c2299be7a84c42b1217b84f2a326cad910a87cc5/LICENSE) is preserved in the [repository license](../LICENSE).
