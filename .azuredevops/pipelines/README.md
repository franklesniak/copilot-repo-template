# Azure Pipelines CI

This optional module provides Azure Pipelines YAML for repositories hosted in
Azure DevOps Services with Azure Repos Git. GitHub Actions remains the
template's primary and default CI host; these files are additive for downstream
repositories that select the `azure-pipelines` module.

## Pipeline Files

| File | Purpose | Module requirements |
| --- | --- | --- |
| `precommit.yml` | Aggregate `pre-commit run --all-files` gate | `baseline`, `azure-pipelines` |
| `check-placeholders.yml` | Post-adoption placeholder scan | `baseline`, `azure-pipelines` |
| `markdownlint.yml` | Markdown lint, nested Markdown lint, and link checks | `markdown`, `azure-pipelines` |
| `powershell-ci.yml` | PSScriptAnalyzer and Pester checks | `powershell`, `azure-pipelines` |
| `python-ci.yml` | mypy and pytest checks | `python`, `azure-pipelines` |
| `terraform-ci.yml` | Terraform fmt, validate, TFLint, and test checks | `terraform`, `azure-pipelines` |
| `data-ci.yml` | JSON, YAML, schema, template-sync, and (when `github-platform` is retained) Dependabot configuration validation hooks | `baseline`, `azure-pipelines` |
| `instruction-contracts.yml` | Static instruction-contract validation | `agent-instructions`, `instruction-enforcement`, `azure-pipelines` |

The aggregate and data pipelines install the exact runner from the baseline-owned `requirements-pre-commit.txt` and verify the command's version. The Python tooling runtime is required; the Python language module is optional. A data module selected without baseline retains its content but has no template-managed pre-commit configuration or data pipeline.

## Terraform installer

This section applies when both the Azure Pipelines and Terraform modules are
retained. The dedicated Terraform pipeline includes `templates/install-terraform.yml`.
The aggregate pre-commit pipeline also includes it when the baseline is retained.
The shared step verifies the pinned HashiCorp Linux AMD64 archive before extracting
Terraform or changing the job PATH. A later step verifies that the PATH resolves
Terraform to the verified executable.

When upgrading Terraform, verify the signed checksum manifest for the intended
release using the
[HashiCorp release verification procedure](https://www.hashicorp.com/en/trust/security#release-archive-checksum-verification).
Use the digest for the Linux AMD64 ZIP and update the version and digest together
in the shared step template. Queue each retained Azure Terraform pipeline to
verify installation and the later Terraform commands. The pipelines download the release ZIP and
compare it with the checked-in digest.

## Pull Request Validation

For Azure Repos Git, configure pull request validation with an Azure Repos
branch policy build validation rule that points at the desired pipeline. Do not depend on YAML `pr` triggers for Azure Repos pull requests; Azure Pipelines
documents YAML PR triggers as a GitHub and Bitbucket Cloud feature, while Azure
Repos PR validation is driven by branch policies.

Recommended branch policy setup:

1. Create each required pipeline from its entry YAML file in the table. Reusable files under `.azuredevops/pipelines/templates/` are included as steps.
2. In Azure Repos branch policies for the protected branch, add build validation
   policies for the checks you want to require.
3. Mark the aggregate `precommit.yml` pipeline required when pre-commit remains
   part of the adopted repository.
4. Mark stack-specific pipelines required only when their matching modules are
   retained downstream.

## Validation Boundary

Local YAML tools such as `check-yaml` and `yamllint` verify syntax and style for
these files. Azure Pipelines service-schema validation is service-backed: create
or update the pipeline in Azure DevOps, then use a queued pipeline run or branch
policy build validation to verify Azure DevOps task availability and runtime
schema behavior.

## References

- [YAML `pr` trigger schema](https://learn.microsoft.com/azure/devops/pipelines/yaml-schema/pr?view=azure-pipelines)
- [Azure Repos build validation branch policy](https://learn.microsoft.com/azure/devops/repos/git/branch-policies?view=azure-devops#build-validation)
- [Azure Repos Git pull request triggers](https://learn.microsoft.com/azure/devops/pipelines/repos/azure-repos-git?view=azure-devops#pr-triggers)
