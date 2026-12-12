<!-- markdownlint-disable MD013 -->

# Copilot Validation Setup

The [Copilot setup workflow](../.github/workflows/copilot-setup-steps.yml) prepares the validation tools selected during adoption. Retain `agent-instructions`, `agent-copilot`, and `github-actions` to receive this workflow and guide. Azure-only profiles and profiles without Copilot omit both files. A mixed GitHub/Azure profile can retain them for its GitHub sessions.

## Selected prerequisites

- `github-actions`: Python and the parser/schema dependencies used by the retained Workflow Security validator. The instruction enforcement module uses the same dependencies when selected.
<!-- template-sync: begin baseline-reference-only -->
- `baseline`: Python runtime and the exact runner in `requirements-pre-commit.txt`; the installer verifies the command's reported version. Hooks provision their own environments when run.
<!-- template-sync: end baseline-reference-only -->
<!-- template-sync: begin python-reference-only -->
- `python`: Python runtime and the project's `.[dev]` dependencies.
<!-- template-sync: end python-reference-only -->
<!-- template-sync: begin markdown-reference-only -->
- `markdown`: The same Node.js release line as Markdown CI and root lockfile dependencies using `npm ci --ignore-scripts`.
<!-- template-sync: end markdown-reference-only -->
<!-- template-sync: begin terraform-reference-only -->
- `terraform`: Terraform and TFLint using the tool selectors already maintained in the Terraform CI setup inputs.
<!-- template-sync: end terraform-reference-only -->
<!-- template-sync: begin powershell-reference-only -->
- `powershell`: The setup step reuses any available PSScriptAnalyzer version, using the same availability check as PowerShell CI. It installs the analyzer only when absent. It requests Pester 6.2.0 from the official HTTPS PowerShell Gallery on every applicable run. A fresh PowerShell process imports the CurrentUser package identified by the Gallery installation record and checks the module that provides Pester commands. Every later PowerShell process that invokes Pester must explicitly import and verify 6.2.0. The setup allows the side-by-side publisher transition on Windows only when the Microsoft-signed inbox Pester 3.4.0 is the sole available Pester installation. Verification requires PowerShell 7.4 or later, or Windows PowerShell 5.1 with .NET Framework 4.6.2 or later. Windows PowerShell 5.1 hosts using the inbox PowerShellGet 1.0.0.1 need an available NuGet provider for noninteractive Gallery installs. Each required installation has its own five-attempt limit with waits of 5, 10, 20, and 40 seconds after failures.
<!-- template-sync: end powershell-reference-only -->

Removing a module removes its setup steps during materialization. For example, retaining baseline and Markdown without the Python project still installs pre-commit and the root Node packages; it does not install a Python project. Retaining only shared instructions and Copilot with GitHub Actions installs the workflow validator's Python prerequisites without unrelated language tools. The workflow does not introduce a second package tree or hook manager.

## Activation and validation

GitHub requires this file on the repository's default branch to activate it for Copilot. It recognizes the single job named `copilot-setup-steps`; this template uses supported job permissions, runner, steps, and a 30-minute timeout. Ordinary pull-request checks and manual dispatch help test setup, but a passing branch check does not prove Copilot integration on the default branch. See [GitHub's environment setup documentation](https://docs.github.com/en/copilot/how-tos/copilot-on-github/customize-copilot/customize-cloud-agent/customize-the-agent-environment).

A failed setup step stops later setup steps, but Copilot may still start with the partially prepared environment. Inspect the session logs and verify retained tools before claiming validation. A successful setup establishes tool availability. Use the retained CI checks for suite results and merge requirements. Verify default-branch activation separately. Setup has read-only repository permissions, does not persist checkout credentials, and does not suppress installation failures.

## Updating or removing setup

Review tool installation changes together with the workflow's entry in the [workflow security contract](../.github/workflow-security-contract.yml). When the repository keeps `.template-sync/marker.yml`, a change to that entry also updates the contract's marker record, as [Updates and removal](workflow-security.md#updates-and-removal) describes. Existing package and tool pin sources continue to govern updates; action identities remain full SHAs with release annotations. Setup does not make transitive Python or PowerShell dependencies fully locked.

When removing Copilot or GitHub Actions, materialize the new selection and review its cleanup report. The materializer preserves existing files until reviewed removal; it does not silently delete them. Remove the excluded setup workflow and this guide, and authorize the corresponding protected workflow-contract update. When the repository retains `.template-sync/marker.yml` after the change, make the applicable marker record updates in the same change. Apply the protected-file rule to the workflow contract when cleanup changes or removes it. Follow the local Template Sync Marker Records subsection when available. Otherwise, use the [upstream subsection](https://github.com/franklesniak/copilot-repo-template/blob/HEAD/.github/copilot-instructions.md#template-sync-marker-records). If the marker after the change has a `last_reviewed_template_commit` that contains the subsection, replace `HEAD` in the link with that commit. Replace retained setup references with their pruned versions. Repeat materialization and downstream validation to check that no excluded references remain. Unrelated adopter workflows retain their local ownership.
