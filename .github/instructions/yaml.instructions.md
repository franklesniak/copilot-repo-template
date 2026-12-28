---
applyTo: "**/*.yml,**/*.yaml"
description: "YAML authoring standards: explicit, conservative, schema-backed, and safe."
---

<!-- markdownlint-disable MD013 -->

# YAML Writing Style

**Version:** 1.14.20261228.0

## Metadata

- **Status:** Active
- **Owner:** Repository Maintainers
- **Last Updated:** 2026-12-28
- **Scope:** Defines authoring standards for all YAML files in this repository, including GitHub Actions workflows, Azure Pipelines YAML, pre-commit configuration, linter configuration, and any other human-authored YAML configuration. Does not cover JSON files (covered by the companion JSON guide, if present) or generated YAML artifacts that are owned by another tool's serializer.
- **Related:** [Repository Copilot Instructions](../copilot-instructions.md)
<!-- template-sync: begin baseline-reference-only -->
- **Related baseline guidance:** [`.gitattributes` Rules](./gitattributes.instructions.md)
<!-- template-sync: end baseline-reference-only -->
<!-- template-sync: begin json-reference-only -->
- **Related JSON guidance:** [JSON Writing Style](./json.instructions.md)
<!-- template-sync: end json-reference-only -->

## Purpose and Scope

YAML in this repository is the preferred format for **human-authored configuration** that benefits from comments, multi-line strings, and a forgiving syntax for editors (workflow files, pre-commit configs, linter configs, application config files committed to source control). JSON is preferred for **strict machine interchange** and for **generated artifacts** (lock files, schema documents, tool outputs, structured data exchanged between systems).

To keep YAML safe to edit, easy to diff, and portable across parsers, this repository adopts a **conservative, tool-friendly subset** of YAML 1.2. Authors **MUST** prefer explicit, unambiguous constructs over clever or compact YAML features that vary by parser.

> **Note:** This document uses [RFC 2119](https://www.rfc-editor.org/rfc/rfc2119) keywords (**MUST**, **MUST NOT**, **SHOULD**, **SHOULD NOT**, **MAY**) to indicate requirement levels.

## Quick Reference Checklist

Each summary links to its nearest detailed section. Those details retain every condition, exception and requirement level.

Scope tags apply only when their named surface exists. They do not require adopting an absent toolchain, validator or privileged workflow.

Abbreviations: YAML Ain't Markup Language (YAML), JavaScript Object Notation (JSON), continuous integration (CI), and Coordinated Universal Time (UTC).
Other terms: Uniform Resource Locator (URL), long-term support (LTS), command-line interface (CLI), and Hypertext Transfer Protocol Secure (HTTPS).
UTF-8 denotes the 8-bit Unicode Transformation Format.

Scope legend:

- **[All]** Human-authored YAML; serializer-owned generated artifacts are outside this guide.
- **[Actions]** GitHub Actions YAML, with the path and event conditions in the linked rule.
- **[Setup]** In-scope Actions setup inputs and Azure language/runtime installer tasks.
- **[AzurePipelines]** Azure Pipelines surfaces and in-scope installer constructs, wherever stored.
- **[NodeFile]** The optional exact Node.js version-file exception, when selected.
- **[CI]** Caching already selected within retained providers, dependencies and modules.
- **[IssueForms]** GitHub issue-form YAML, including issue-chooser configuration.
- **[Templates]** The retained documented live `OWNER/REPO` substitution convention.
- **[Schemas]** Schema-backed files and the validation tiers described below.
- **[SelfHosted]** Actions jobs that can run on self-hosted runners.
- **[Privileged]** Verification with authority beyond ordinary read-only candidate checks.
- **[Documents]** Governed-document time checks in the linked verification contract.
- **[Preview]** An optional unprivileged preview of proposed fixes.
- **[Validation]** YAML completion checks, using applicable retained tools and configured CI.

### Values and layout (Quick Reference)

- **[All]** Prefer YAML for human-authored configuration and JSON for strict interchange or generated artifacts. → [Purpose and Scope](#purpose-and-scope)
- **[All]** **MUST** prefer explicit, unambiguous constructs over parser-dependent shortcuts. → [Purpose and Scope](#purpose-and-scope)
- **[All]** **SHOULD** target YAML 1.2-compatible values without parser-specific extensions. → [Dialect and Consumer Policy](#dialect-and-consumer-policy)
- **[All]** **MUST** encode YAML as UTF-8 without a byte-order mark. → [Encoding](#encoding)
- **[All]** **MUST** indent each level by two spaces. **MUST NOT** use tabs. → [Formatting Rules](#formatting-rules)
- **[All]** **MUST** default to block mappings and sequences. **MAY** use short, bounded flow values when block layout disrupts readability. → [Formatting Rules](#formatting-rules)
- **[All]** **SHOULD NOT** add separators to single-document files. **MAY** use `---` when consumers require multiple documents or formats mandate a leading separator. → [Formatting Rules](#formatting-rules)
- **[All]** **SHOULD** remove trailing whitespace and end files with one newline. → [Formatting Rules](#formatting-rules)
- **[All]** **MUST** quote intended string scalars resembling booleans, nulls or numeric forms. Quote the whole intended scalar when its leading characters would otherwise be parsed as YAML syntax. → [Quoting Rules](#quoting-rules)
- **[All]** **MUST** quote intended timestamp strings unless the parser's behavior is known and tested for that value. → [Quoting Rules](#quoting-rules)
- **[All]** **MUST** quote string values that match any YAML 1.1 truthy token. → [Dialect and Consumer Policy](#dialect-and-consumer-policy)
- **[All]** **MUST** quote version pins. → [Quoting Rules](#quoting-rules)
- **[All]** Use double quotes for required escapes. Use single quotes for literal regular expressions, Windows paths and backslashes. → [Quoting Rules](#quoting-rules)
- **[All]** **SHOULD** reserve double quotes for needed escapes and prefer single quotes for literal regular expressions and Windows paths. → [Quoting Rules](#quoting-rules)
- **[All]** **MUST** use only lowercase `true` and `false` as booleans. → [Booleans, Nulls, and Numbers](#booleans-nulls-and-numbers)
- **[All]** **MUST** spell null as `null`. **MAY** omit it only when the consumer treats absence and null identically. → [Booleans, Nulls, and Numbers](#booleans-nulls-and-numbers)
- **[All]** **SHOULD** leave actual numbers unquoted. **MUST** quote numeric strings, including identifiers and version pins. → [Booleans, Nulls, and Numbers](#booleans-nulls-and-numbers)
- **[All]** **SHOULD NOT** use advanced YAML constructs unless consumer support is documented and a reviewer confirms necessity. → [Conservative YAML Subset](#conservative-yaml-subset)
- **[All]** This includes anchors, aliases, merge keys, explicit tags, complex flow collections, multiple documents and nonimplicit directives. → [Conservative YAML Subset](#conservative-yaml-subset)
- **[All]** **SHOULD** explain necessary advanced constructs in a brief comment. Security prohibitions still apply. → [Conservative YAML Subset](#conservative-yaml-subset)
- **[All]** **SHOULD** use block scalars for multiline strings. → [Multi-line Strings](#multi-line-strings)
- **[All]** Choose literal or folded form and chomping to match the consumer. Prefer literal `|` for shell scripts. → [Multi-line Strings](#multi-line-strings)

### Names and comments (Quick Reference)

- **[All]** **SHOULD** use lowercase kebab-case filenames. → [Naming Conventions](#naming-conventions)
- **[Actions]** **MUST** use `.yml` for workflows under `.github/workflows/`. → [Naming Conventions](#naming-conventions)
- **[All]** Project-owned files outside workflows **MUST** use one YAML extension consistently. Tool-owned files **MUST** use their required extension. → [Naming Conventions](#naming-conventions)
- **[All]** **SHOULD** explain why configuration values are selected. → [Comments](#comments)
- **[All]** **MUST NOT** describe behavior only in comments. **MUST** expose necessary context in documentation, surrounding configuration or consuming code. → [Comments](#comments)
- **[All]** **SHOULD** name external context documents beside the affected value, not only link back from those documents. → [Comments](#comments)
- **[All]** **SHOULD** identify externally significant values in adjacent comments, or name the document that explains them. → [Comments](#comments)

### Events and runtime selectors (Quick Reference)

- **[Actions]** When using `yamllint`, **SHOULD** disable truthy key checks while retaining value checks. → [GitHub Actions `on:` Key](#github-actions-on-key)
- **[Actions]** **MAY** quote `on:` for stricter linting. **SHOULD NOT** adopt that form unless repository policy requires it. → [GitHub Actions `on:` Key](#github-actions-on-key)
- **[Actions]** When push events use path filters, **MUST** define branch and tag intent explicitly. → [GitHub Actions Push Ref and Path Scope](#github-actions-push-ref-and-path-scope)
- **[Actions]** Tag-enabled workflows **MUST NOT** rely on path filters to select tag events. → [GitHub Actions Push Ref and Path Scope](#github-actions-push-ref-and-path-scope)
- **[Actions]** For branch-only workflows, define branch filters and omit tag filters. → [GitHub Actions Push Ref and Path Scope](#github-actions-push-ref-and-path-scope)
- **[Actions]** For tag execution, define tag filters deliberately and document behavior independently of changed paths. → [GitHub Actions Push Ref and Path Scope](#github-actions-push-ref-and-path-scope)
- **[Actions]** For workflows matching both events, **SHOULD** reserve push for default or long-lived branches and pull requests for review branches. → [GitHub Actions Runs for Both Push and Pull Request Events](#github-actions-runs-for-both-push-and-pull-request-events)
- **[Actions]** **MUST NOT** remove duplicate runs by skipping a required job with job-level `if:`. → [GitHub Actions Runs for Both Push and Pull Request Events](#github-actions-runs-for-both-push-and-pull-request-events)
- **[Actions]** When retaining both events, **SHOULD** include the workflow name in concurrency groups and the pull-request ref for pull-request runs. **SHOULD** cancel only pull-request runs. → [GitHub Actions Runs for Both Push and Pull Request Events](#github-actions-runs-for-both-push-and-pull-request-events)
- **[Actions]** Account for event refs and pending replacement. Separate events or push run identifiers when independent groups are needed. → [GitHub Actions Runs for Both Push and Pull Request Events](#github-actions-runs-for-both-push-and-pull-request-events)
- **[Setup]** Actions setup-version inputs **MUST** use checked-in release-line selectors, including every value supplied through indirection. → [GitHub Actions Setup Version Pins](#github-actions-setup-version-pins)
- **[AzurePipelines]** In-scope installer `version` or `versionSpec` inputs **MUST** select compliant checked-in versions wherever pipelines reside. Legacy `NodeTool@0` with `versionSource: fromFile` **MUST** read a compliant, reviewable release-line selector from a repository file. → [GitHub Actions Setup Version Pins](#github-actions-setup-version-pins)
- **[AzurePipelines]** **MUST NOT** rely on broad task defaults or queue-time-only or external selectors. → [GitHub Actions Setup Version Pins](#github-actions-setup-version-pins)
- **[AzurePipelines]** Top-level selector parameter defaults **MUST** comply. Constrain queue-time alternatives to compliant selectors where practical, or document that static review guarantees only the checked-in default. → [GitHub Actions Setup Version Pins](#github-actions-setup-version-pins)
- **[Setup]** Python and Go **MUST** select at least a major.minor release line. → [GitHub Actions Setup Version Pins](#github-actions-setup-version-pins)
- **[Setup]** Node.js **MAY** select an LTS major or major.minor line. Prefer bare-major spelling, but do not reject equivalent Node X-ranges merely for `.x` spelling. → [GitHub Actions Setup Version Pins](#github-actions-setup-version-pins)
- **[Setup]** For .NET, **MAY** use the most specific documented stable software development kit (SDK) channel, such as major.minor.x, or exact major.minor.patch. `UseDotNet@2` cannot use bare major.minor. → [GitHub Actions Setup Version Pins](#github-actions-setup-version-pins)
- **[Setup]** Other ecosystems **MUST** use documented stable release-line forms. Supported narrower exact pins also qualify. → [GitHub Actions Setup Version Pins](#github-actions-setup-version-pins)
- **[AzurePipelines]** Prefer release lines for hosted cache tasks unless exact pins are required; exact versions may need downloads or be unavailable. → [GitHub Actions Setup Version Pins](#github-actions-setup-version-pins)
- **[SelfHosted]** The workflow or its linked document **MUST** identify each selected setup version's source. If installation is unavailable, images **MUST** provide selected versions before selectors change. → [GitHub Actions Setup Version Pins](#github-actions-setup-version-pins)
- **[AzurePipelines]** Range-style installers **MUST NOT** use bare wildcards, comparator/operator ranges or composite alternatives. → [GitHub Actions Setup Version Pins](#github-actions-setup-version-pins)
- **[Setup]** **MUST NOT** use `latest` or selectors broader than the ecosystem's required granularity. → [GitHub Actions Setup Version Pins](#github-actions-setup-version-pins)
- **[AzurePipelines]** On hosted agents, **SHOULD NOT** enable `checkLatest` unless intentional and documented. Do not add it to unsupported tasks. → [GitHub Actions Setup Version Pins](#github-actions-setup-version-pins)
- **[Setup]** For Azure tasks exposing preview or prerelease toggles, **SHOULD NOT** enable them unless intentionally testing and documenting those versions. → [GitHub Actions Setup Version Pins](#github-actions-setup-version-pins)
- **[Setup]** These selector rules exclude CLI installers, agent images, Java installers, `useGlobalJson`, shell-installed Terraform/TFLint and runtime-currency policy. → [GitHub Actions Setup Version Pins](#github-actions-setup-version-pins)

### Exact Node.js version files (Quick Reference)

- **[NodeFile]** **MAY** replace `node-version` with `node-version-file` only when every linked exception condition holds. → [Exact Node.js version-file exception](#exact-nodejs-version-file-exception)
- **[NodeFile]** The file **MUST** be tracked, repository-relative and read from the reviewed revision. External, generated or untracked sources do not qualify. → [Exact Node.js version-file exception](#exact-nodejs-version-file-exception)
- **[NodeFile]** The pinned action **MUST** document the format. Do not infer support from newer documentation. → [Exact Node.js version-file exception](#exact-nodejs-version-file-exception)
- **[NodeFile]** **MUST** select one exact stable major.minor.patch version, without ranges, wildcards, aliases, channels, prereleases or build metadata. → [Exact Node.js version-file exception](#exact-nodejs-version-file-exception)
- **[NodeFile]** Use only the exact version in `.nvmrc` or `.node-version`. In `.tool-versions`, use one unambiguous `node` or `nodejs` entry with that exact version. → [Exact Node.js version-file exception](#exact-nodejs-version-file-exception)
- **[NodeFile]** For `package.json`, follow `volta.node`, first matching `devEngines.runtime`, `engines.node`, then recursive `volta.extends`. → [Exact Node.js version-file exception](#exact-nodejs-version-file-exception)
- **[NodeFile]** Higher-precedence fields **MUST** be absent or match the canonical version. Multiple Node runtime entries **MUST** agree. → [Exact Node.js version-file exception](#exact-nodejs-version-file-exception)
- **[NodeFile]** Inherited files **MUST** be tracked, reviewed, repository-contained and cycle-free. → [Exact Node.js version-file exception](#exact-nodejs-version-file-exception)
- **[NodeFile]** **MUST NOT** supply `node-version` alongside the version file. → [Exact Node.js version-file exception](#exact-nodejs-version-file-exception)
- **[NodeFile]** Before Node-dependent work, a later step **MUST** read the canonical field and fail unless `process.versions.node` matches exactly. → [Exact Node.js version-file exception](#exact-nodejs-version-file-exception)
- **[NodeFile]** Disable automatic package-manager caching when it would perform dependent work before verification. → [Exact Node.js version-file exception](#exact-nodejs-version-file-exception)
- **[NodeFile]** Maintain exact pins deliberately. Correct invalid sources or verification before dependent work; exact pins do not lock transitive dependencies. → [Exact Node.js version-file exception](#exact-nodejs-version-file-exception)
- **[NodeFile]** A retained inventory scanner **MUST** match the action's parser. Its inventory does not replace provenance, exactness or ordering checks. → [Exact Node.js version-file exception](#exact-nodejs-version-file-exception)
- **[NodeFile]** For `devEngines.runtime`, select the first case-insensitive `node` entry that supplies a version. → [Exact Node.js version-file exception](#exact-nodejs-version-file-exception)

### Caches and workflow comments (Quick Reference)

- **[CI]** Jobs caching the same path with different intended contents **MUST** use distinct keys. → [CI cache keys](#ci-cache-keys)
- **[CI]** Keys **SHOULD** identify every content or compatibility input. Jobs with the same intended contents and compatible restore requirements **MAY** share keys. → [CI cache keys](#ci-cache-keys)
- **[CI]** Check restore prefixes for compatibility and apply security rules to every save and restore within retained providers and modules. → [CI cache keys](#ci-cache-keys)
- **[CI]** Account for cache scope, version and exact-match immutability. Check partial matches against intended contents. → [CI cache keys](#ci-cache-keys)
- **[CI]** Evaluate illustrated pre-commit keys after the same job's checkout and successful pinned Python setup. Enable environment updates exporting `pythonLocation`. Review additional required inputs. → [CI cache keys](#ci-cache-keys)
- **[Actions]** Navigation comments above workflow action references, or elsewhere in YAML documenting action versions, **MUST** use versionless upstream URLs. Specific historical releases are an exception. → [GitHub Actions Documentation Comment URLs](#github-actions-documentation-comment-urls)
- **[Actions]** Navigation comments **SHOULD** point to current upstream information. Prefer `releases/latest` when releases exist. Otherwise, use versionless project documentation or changelogs. → [GitHub Actions Documentation Comment URLs](#github-actions-documentation-comment-urls)
- **[Actions]** Historical links **MUST** state their intent. Navigation rules **MUST NOT** change executable references, action inputs, commit pins, version pins or other intentional executable pins. → [GitHub Actions Documentation Comment URLs](#github-actions-documentation-comment-urls)
- **[Actions]** **MUST NOT** replace metasyntactic upstream owner/repository references with adopter placeholders or repository names. → [GitHub Actions Documentation Comment URLs](#github-actions-documentation-comment-urls)
- **[Actions]** Prefer one supported source for repeated tool versions; cross-file comments do not justify unnecessary duplication. → [GitHub Actions Tool-Version Alignment Comments](#github-actions-tool-version-alignment-comments)
- **[Actions]** Alignment comments **SHOULD** describe membership criteria rather than hardcoded workflow lists. → [GitHub Actions Tool-Version Alignment Comments](#github-actions-tool-version-alignment-comments)
- **[Actions]** Criteria **SHOULD NOT** include the separate setup action version. → [GitHub Actions Tool-Version Alignment Comments](#github-actions-tool-version-alignment-comments)
- **[Actions]** Convenience lists **SHOULD** be marked non-authoritative snapshots. References outside YAML remain advisory. → [GitHub Actions Tool-Version Alignment Comments](#github-actions-tool-version-alignment-comments)

### Defaults and user input (Quick Reference)

- **[Actions]** For optional strings needing the same default on manual and non-dispatch triggers, **SHOULD** derive effective values from one source. Use truthiness fallback only when blank is the only intended default trigger. → [GitHub Actions Input Default Single Source of Truth](#github-actions-input-default-single-source-of-truth)
- **[Actions]** **SHOULD NOT** duplicate unmarked literals in input defaults and environment values. → [GitHub Actions Input Default Single Source of Truth](#github-actions-input-default-single-source-of-truth)
- **[Actions]** Use shared environment values for multiple consumers. Single consumers may use inline defaults. Intentional `vars` defaults may come from repository, organization or environment settings. → [GitHub Actions Input Default Single Source of Truth](#github-actions-input-default-single-source-of-truth)
- **[Actions]** Use expression fallbacks only where both contexts are available. Do not assume every workflow key supports the environment context. → [GitHub Actions Input Default Single Source of Truth](#github-actions-input-default-single-source-of-truth)
- **[Actions]** Map inline-script inputs through step environment variables and quote shell references, rather than interpolating expressions into scripts. → [GitHub Actions Input Default Single Source of Truth](#github-actions-input-default-single-source-of-truth)
- **[Actions]** Treat free-form strings as user input. A shell fallback is step-scoped and **SHOULD** read mapped environment values. → [GitHub Actions Input Default Single Source of Truth](#github-actions-input-default-single-source-of-truth)
- **[Actions]** Without an input default, descriptions **SHOULD** explain fallback. **MAY** retain manual-prefill defaults, but **SHOULD** mark them as aligned duplicates of the single source. → [GitHub Actions Input Default Single Source of Truth](#github-actions-input-default-single-source-of-truth)
- **[Actions]** For Boolean, numeric or meaningful-empty inputs, **MUST** use explicit comparison or type-specific handling instead of truthiness fallback. → [GitHub Actions Input Default Single Source of Truth](#github-actions-input-default-single-source-of-truth)
- **[Actions]** Use `inputs`. **MUST NOT** use string-converting `github.event.inputs` to work around Boolean falsiness. → [GitHub Actions Input Default Single Source of Truth](#github-actions-input-default-single-source-of-truth)
- **[Actions]** Use prior-step or dependent-job outputs where needed. Outputs cannot retroactively supply earlier-evaluated keys. → [GitHub Actions Input Default Single Source of Truth](#github-actions-input-default-single-source-of-truth)

### Issue forms and template URLs (Quick Reference)

- **[IssueForms]** Repository files and non-file targets **MUST** use absolute GitHub URLs in issue-form `value:` Markdown and `config.yml` contact-link URLs. → [Issue-form Markdown Links in `.github/ISSUE_TEMPLATE/*.yml`](#issue-form-markdown-links-in-githubissue_templateyml)
- **[IssueForms]** **MUST NOT** use relative targets. Use `blob/HEAD` for file links rather than a hardcoded default branch. → [Issue-form Markdown Links in `.github/ISSUE_TEMPLATE/*.yml`](#issue-form-markdown-links-in-githubissue_templateyml)
- **[IssueForms]** GitHub Enterprise Server repositories **MUST** use their own host. **MUST** verify each rendered URL's actual host, owner and repository. Earlier angle-bracket URL examples are schematic after substitution. → [Issue-form Markdown Links in `.github/ISSUE_TEMPLATE/*.yml`](#issue-form-markdown-links-in-githubissue_templateyml)
- **[IssueForms]** Contact-link URLs **MUST** use absolute `http://` or `https://` targets. Email contacts **MUST** link to an HTTPS page listing the channel. → [Issue-form Markdown Links in `.github/ISSUE_TEMPLATE/*.yml`](#issue-form-markdown-links-in-githubissue_templateyml)
- **[IssueForms]** Templates shipping live adopter tokens **MUST** document and consistently use a local convention. Placeholder validation remains optional. → [Issue-form Markdown Links in `.github/ISSUE_TEMPLATE/*.yml`](#issue-form-markdown-links-in-githubissue_templateyml)
- **[IssueForms]** Retained Markdown template guidance **SHOULD** restate the link rules in its own scope. → [Issue-form Markdown Links in `.github/ISSUE_TEMPLATE/*.yml`](#issue-form-markdown-links-in-githubissue_templateyml)
- **[Templates]** Live adopter URLs **MUST** use literal `OWNER/REPO`, not angle-bracket or example-organization variants. → [Live template URL placeholders](#live-template-url-placeholders)
- **[Templates]** Replace live tokens with the retained tool or a reviewed equivalent, then verify the final host and rendered URL. → [Live template URL placeholders](#live-template-url-placeholders)
- **[All]** Explicitly labeled schematic or upstream-action notation **MAY** use angle brackets. Do not make schematic examples live adopter tokens or substitute adopter identity into upstream-action references. → [Live template URL placeholders](#live-template-url-placeholders)

### Validation and shared security (Quick Reference)

- **[Schemas]** YAML with published schemas **SHOULD** validate against them. Files covered by wired schema or ecosystem checks **MUST** pass. → [Schema-backed YAML](#schema-backed-yaml)
- **[Schemas]** Without a wired validator, **SHOULD** validate locally before committing and add family-scoped validation when the contract becomes durable. → [Schema-backed YAML](#schema-backed-yaml)
- **[Schemas]** Apply the MUST tier to load-bearing configuration, workflows, retained Azure pipelines, pre-commit and stable-schema consumers requiring structural correctness. → [Schema-backed YAML](#schema-backed-yaml)
- **[Schemas]** Durable fixtures, examples, policy documents, configuration contracts and linter configuration use the SHOULD tier when schemas and convenient validators exist. → [Schema-backed YAML](#schema-backed-yaml)
- **[Schemas]** Optional or experimental configuration formats whose schemas may change use the MAY tier. Existing wired checks remain mandatory. → [Schema-backed YAML](#schema-backed-yaml)
- **[AzurePipelines]** **MUST** pass retained local YAML hooks. **MUST NOT** treat `actionlint` as Azure validation. Use Azure DevOps Services pipeline creation, queued runs or Azure Repos branch-policy build validation. → [Schema-backed YAML](#schema-backed-yaml)
- **[Schemas]** Pre-commit and CI define active validators. Repository schema inventories, worked examples, removal checklists and future candidates **SHOULD** live in schema documentation when present. → [Schema-backed YAML](#schema-backed-yaml)
- **[All]** Ecosystem validators **SHOULD** be adopted only for used ecosystems. Generic guidance **MUST NOT** require irrelevant validators. → [Dialect and Consumer Policy](#dialect-and-consumer-policy)
- **[All]** **MUST NOT** commit secrets. Reference them through the consumer's secret-management mechanism. → [Security](#security)
- **[Actions]** **MUST** declare least-privilege permissions. **SHOULD** start read-only or empty and grant only required scopes. → [Security](#security)
- **[All]** When application code loads YAML, it **MUST** use safe-loading APIs. → [Security](#security)
- **[All]** Python **MUST NOT** omit an explicit safe `Loader=` from `yaml.load`. On untrusted input, **MUST NOT** use full or unsafe loaders. → [Security](#security)
- **[All]** **MUST NOT** include custom or unsafe deserialization tags. Loaders **MUST NOT** honor them. → [Security](#security)
- **[Schemas]** Add family-scoped schema hooks as additional durable contracts are introduced. → [Schema-backed YAML](#schema-backed-yaml)

### Self-hosted runner boundaries (Quick Reference)

- **[SelfHosted]** The workflow or its linked document **MUST** state the runner-boundary items below. The workflow **SHOULD** identify that document beside its runner selector. → [Self-hosted runners](#self-hosted-runners)
- **[SelfHosted]** Document every account or app that can start its own code on the runner, including automated pull requests. → [Self-hosted runners](#self-hosted-runners)
- **[SelfHosted]** Document the repository or organization settings that keep fork code off runners, including relevant visibility and private-fork settings. → [Self-hosted runners](#self-hosted-runners)
- **[SelfHosted]** Distinguish execution approvals from merge checks. Candidate-controlled workflow checks do not enforce their own execution boundary. → [Self-hosted runners](#self-hosted-runners)
- **[SelfHosted]** Document required steps before widening settings, including removal of affected runner registrations. → [Self-hosted runners](#self-hosted-runners)
- **[SelfHosted]** Document each interpreter and tool added to the base operating system, its publisher and release. Verify the publisher's digest or signature before installation. Record publisher, release and digest in the image record. → [Self-hosted runners](#self-hosted-runners)
- **[SelfHosted]** Document where the runner obtains every version selected by setup actions. → [Self-hosted runners](#self-hosted-runners)
- **[SelfHosted]** Document runner-update deadlines, measured from newer-version availability when automatic updates are off. Include pinned-action minimum runner versions and their sources, and where logs show the installed runner version. → [Self-hosted runners](#self-hosted-runners)
- **[SelfHosted]** **MUST NOT** present checks inside the runner job as proof of image tool provenance. → [Self-hosted runners](#self-hosted-runners)
- **[SelfHosted]** Routing additions or widening **MUST** record owner exposure acceptance or an external control, distinguishing assignment limits from step limits. → [Self-hosted runners](#self-hosted-runners)
- **[SelfHosted]** Cite GitHub's runner hardening, runner reference and pull-request event documentation beside those statements. → [Self-hosted runners](#self-hosted-runners)

### Privileged proposed-content verification (Quick Reference)

- **[Privileged]** Persistent proposed-data fetches **MUST NOT** force. Use a destination that rejects non-fast-forward updates. → [Fetching proposed pull request commits](#fetching-proposed-pull-request-commits)
- **[Privileged]** Unexpected non-fast-forward state **MUST** stop the job. Absence of a force flag alone proves no destination guarantee. → [Fetching proposed pull request commits](#fetching-proposed-pull-request-commits)
- **[Privileged]** After fetching, **MUST** compare the fetched value with the full expected event commit before reading candidate contents. → [Fetching proposed pull request commits](#fetching-proposed-pull-request-commits)
- **[Privileged]** For `FETCH_HEAD`-only fetches, omit the destination and use `--refmap=`. The same exact identity comparison applies. → [Fetching proposed pull request commits](#fetching-proposed-pull-request-commits)
- **[Privileged]** The fetch schematic passes event values through environment variables and checks their shapes before constructing a ref. → [Fetching proposed pull request commits](#fetching-proposed-pull-request-commits)
- **[Privileged]** Run executable inputs from pinned and verified trusted revisions or reviewed immutable tool identities. Keep checkout credentials out of persistent workspace state. → [GitHub Actions trust roots for proposed content](#github-actions-trust-roots-for-proposed-content)
- **[Privileged]** **MUST** enumerate all relevant executable and installation inputs, including Git attributes, additions and deletions. → [GitHub Actions trust roots for proposed content](#github-actions-trust-roots-for-proposed-content)
- **[Privileged]** Path filters **MUST** cover the complete inventory and **MUST NOT** be the sole applicability check. → [GitHub Actions trust roots for proposed content](#github-actions-trust-roots-for-proposed-content)
- **[Privileged]** Verify the expected proposed commit before use. Read allowed paths as exact bounded regular Git blobs without checkout filters. → [GitHub Actions trust roots for proposed content](#github-actions-trust-roots-for-proposed-content)
- **[Privileged]** Do not check proposed content out over the trusted workspace. → [GitHub Actions trust roots for proposed content](#github-actions-trust-roots-for-proposed-content)
- **[Privileged]** Fail closed on missing, malformed, ambiguous, oversized, wrongly encoded or indeterminate inputs. Check semantic identity, syntax and shape. → [GitHub Actions trust roots for proposed content](#github-actions-trust-roots-for-proposed-content)
- **[Privileged]** Trusted pushes use their explicit event commit and the same object reader. Compare trust roots when input and trusted revisions differ. → [GitHub Actions trust roots for proposed content](#github-actions-trust-roots-for-proposed-content)
- **[Privileged]** Keep event-range checks independent. → [GitHub Actions trust roots for proposed content](#github-actions-trust-roots-for-proposed-content)
- **[Privileged]** Trusted parser jobs **MUST** establish exact proposed parser identity and runtime dependency closure separately. → [GitHub Actions trust roots for proposed content](#github-actions-trust-roots-for-proposed-content)
- **[Privileged]** Bind declarations, lock-root identity, resolved artifacts, integrity, transitive dependencies and placement. → [GitHub Actions trust roots for proposed content](#github-actions-trust-roots-for-proposed-content)
- **[Privileged]** Reject changed executable roots unless an independently reviewed trusted rule validates them inertly. Deliberate parser or runtime migrations need explicit review. → [GitHub Actions trust roots for proposed content](#github-actions-trust-roots-for-proposed-content)
- **[Privileged]** Install only trusted checkout dependencies. Disabling lifecycle scripts does not make proposed packages safe to import. → [GitHub Actions trust roots for proposed content](#github-actions-trust-roots-for-proposed-content)
- **[Privileged]** Follow pinned action and installer behavior. When using version files, apply every exact Node exception, precedence and inheritance condition. → [GitHub Actions trust roots for proposed content](#github-actions-trust-roots-for-proposed-content)
- **[Privileged]** For unchanged runtimes, compare `engines.node`, `volta.node`, `devEngines.runtime` and `volta.extends` presence and values with trusted counterparts. Compare inherited selectors and paths; preserve reviewed migrations. → [GitHub Actions trust roots for proposed content](#github-actions-trust-roots-for-proposed-content)
- **[Privileged]** When recorded, lock-root runtime metadata must match its manifest value. → [GitHub Actions trust roots for proposed content](#github-actions-trust-roots-for-proposed-content)
- **[Privileged]** Bind or reject alternate lockfiles and package-manager configuration. → [GitHub Actions trust roots for proposed content](#github-actions-trust-roots-for-proposed-content)
- **[Privileged]** Without reviewed `overrides` semantics, require absence in both trusted and proposed manifests. → [GitHub Actions trust roots for proposed content](#github-actions-trust-roots-for-proposed-content)
- **[Privileged]** Require `devEngines` absent or an object on both sides. Compare complete canonical trees and presence, ignoring key order only. → [GitHub Actions trust roots for proposed content](#github-actions-trust-roots-for-proposed-content)
- **[Privileged]** Check `os`, `cpu` and `libc` separately on both manifest and lock-root surfaces. → [GitHub Actions trust roots for proposed content](#github-actions-trust-roots-for-proposed-content)
- **[Privileged]** Present selectors **MUST** be nonempty strings or nonempty arrays of nonempty strings. Compare trusted counterparts, presence and array order. → [GitHub Actions trust roots for proposed content](#github-actions-trust-roots-for-proposed-content)
- **[Privileged]** For lockfiles with npm 11.7.0's observed behavior, compare within each side. Manifest/lock-root `os`/`cpu` presence and values must agree for both trusted and proposed pairs. Compare `libc` per surface against trusted values. Lock-root absence can remain. → [GitHub Actions trust roots for proposed content](#github-actions-trust-roots-for-proposed-content)
- **[Privileged]** Identify the failed selector and surface in diagnostics. → [GitHub Actions trust roots for proposed content](#github-actions-trust-roots-for-proposed-content)
- **[Privileged]** Disable automatic dependency caches unless required and separately reviewed for keys, restore, save and provenance. → [GitHub Actions trust roots for proposed content](#github-actions-trust-roots-for-proposed-content)
- **[Privileged]** Test direct and transitive dependency removal, identity/integrity drift, resolution shadowing, malformed/oversized data and incorrect object modes/types. Cover precedence/configuration additions, selector addition/deletion, direct/inherited selector-value drift, inherited selector-path changes and manifest/lock disagreement. Use independent expectations and a clean baseline. → [GitHub Actions trust roots for proposed content](#github-actions-trust-roots-for-proposed-content)
- **[Privileged]** Accept permitted object-key reordering and unchanged lock-root `libc` absence. Reject selector presence, array-order and malformed-value changes. → [GitHub Actions trust roots for proposed content](#github-actions-trust-roots-for-proposed-content)
- **[Documents]** Capture the trusted UTC clock once. Reject current or parent **Last Updated** dates later than that UTC date. → [GitHub Actions trust roots for proposed content](#github-actions-trust-roots-for-proposed-content)
- **[Documents]** Reject event-range committer timestamps beyond the captured instant plus documented small skew. Apply skew only to timestamps. → [GitHub Actions trust roots for proposed content](#github-actions-trust-roots-for-proposed-content)
- **[Documents]** Check bounds before early returns or inheritance exemptions. Report offending values, applicable revisions and maxima. → [GitHub Actions trust roots for proposed content](#github-actions-trust-roots-for-proposed-content)
- **[Documents]** Derive parents from verified commit objects and the event range from validated event data. Acquire missing required commits from the trusted repository. Verify parent/range identities and completeness before time checks. Refuse missing, ambiguous or indeterminate evidence. → [GitHub Actions trust roots for proposed content](#github-actions-trust-roots-for-proposed-content)
- **[Privileged]** In the schematic, the first two helpers use only trusted Node built-ins and Git before installation. Adapt event scopes and review runner Git provisioning. → [GitHub Actions trust roots for proposed content](#github-actions-trust-roots-for-proposed-content)
- **[Privileged]** Every acquiring helper **MUST** enforce trusted repository/ref policy and reject missing or ambiguous event identities. → [GitHub Actions trust roots for proposed content](#github-actions-trust-roots-for-proposed-content)
- **[Privileged]** Scope private read credentials to acquisition helpers. Keep them out of the workspace and unrelated steps. → [GitHub Actions trust roots for proposed content](#github-actions-trust-roots-for-proposed-content)
- **[Privileged]** Use the schematic only where reviewed policy permits privileged verification. This template's baseline rejects `pull_request_target`. Enabling it requires a separately reviewed policy extension. → [GitHub Actions trust roots for proposed content](#github-actions-trust-roots-for-proposed-content)
- **[Actions]** Read-only proposal jobs may test installation separately. Isolate credentials, caches and outputs from privileged inputs. → [GitHub Actions trust roots for proposed content](#github-actions-trust-roots-for-proposed-content)
- **[Privileged]** **MUST** execute verified trusted-base verifier code and keep proposed files and artifacts bounded and inert. → [Privileged verification of proposed changes](#privileged-verification-of-proposed-changes)
- **[Privileged]** Do not execute proposed scripts, install proposed dependencies or let candidates define their own acceptance oracle. → [Privileged verification of proposed changes](#privileged-verification-of-proposed-changes)
- **[Privileged]** Read-only checkout credentials **MUST NOT** persist into candidate hook execution. → [Privileged verification of proposed changes](#privileged-verification-of-proposed-changes)
- **[Preview]** An unprivileged preview **MAY** run proposed hooks and publish untrusted data within configured output limits. → [Privileged verification of proposed changes](#privileged-verification-of-proposed-changes)
- **[Preview]** The preview wrapper **MUST NOT** commit, push or feed artifacts automatically to privileged code. Same-runner size or provenance checks **MUST NOT** be treated as independent guarantees. Artifacts are untrusted proposals, not acceptance evidence. → [Privileged verification of proposed changes](#privileged-verification-of-proposed-changes)
- **[Privileged]** Preserve explicit security review. Candidate-owned workflows cannot make their future permissions tamper-proof. → [Privileged verification of proposed changes](#privileged-verification-of-proposed-changes)
- **[Privileged]** **MUST** cover relevant events with complete trusted enumeration. Filters or bounded change responses alone **MUST NOT** gate security verification. → [Privileged verification of proposed changes](#privileged-verification-of-proposed-changes)
- **[Privileged]** Fail closed if completeness or the trusted base is unknown. Do not label unobserved or skipped security checks successful. → [Privileged verification of proposed changes](#privileged-verification-of-proposed-changes)
- **[Privileged]** Before parsing or extraction, **MUST** bind each input's exact path, mode, type, blob identity, byte limit and encoding. → [Privileged verification of proposed changes](#privileged-verification-of-proposed-changes)
- **[Privileged]** Require `100644` for data; allow `100755` only for executable roles. Reject `120000` and `160000`; filesystem checks remain separate. → [Privileged verification of proposed changes](#privileged-verification-of-proposed-changes)
- **[Privileged]** Before parser installation, **MUST** verify trusted manifests, lock closure, alternate locks and package-manager configuration. → [Privileged verification of proposed changes](#privileged-verification-of-proposed-changes)
- **[Privileged]** Use only trusted dependency closure and reject unexpected overrides or inputs. Lifecycle suppression does not make proposed imports safe. → [Privileged verification of proposed changes](#privileged-verification-of-proposed-changes)
- **[Privileged]** **MUST** test positive, negative and targeted mutations independently. Removing a security assertion must make the suite fail. → [Privileged verification of proposed changes](#privileged-verification-of-proposed-changes)
- **[Privileged]** Do not derive expectations solely from the production predicate. Record native failures and distinguish missing or skipped checks from passes. → [Privileged verification of proposed changes](#privileged-verification-of-proposed-changes)

### Completion checks (Quick Reference)

- **[Validation]** Before completion, satisfy formatting, quoting, scalar, subset, comment-context and push-filter requirements above. → [Definition of Done for YAML Changes](#definition-of-done-for-yaml-changes)
- **[Validation]** All configured YAML syntax, style, schema and ecosystem checks **MUST** pass for affected files. → [Definition of Done for YAML Changes](#definition-of-done-for-yaml-changes)
- **[Validation]** Without wired validation, **SHOULD** run applicable local checks before committing. For this task, **SHOULD** record unavailable Azure service-backed validation. Applicable Azure DevOps Services routes are pipeline creation, queued runs and Azure Repos branch-policy build validation. → [Definition of Done for YAML Changes](#definition-of-done-for-yaml-changes)
- **[Validation]** When pre-commit is retained, its hooks must pass locally and in configured CI before completion. → [Definition of Done for YAML Changes](#definition-of-done-for-yaml-changes)
- **[Validation]** Commit no secrets and preserve least privilege. Privileged verification requires complete trust-root inventory, bounded objects and passing boundary tests. → [Definition of Done for YAML Changes](#definition-of-done-for-yaml-changes)

## Dialect and Consumer Policy

- Authors **SHOULD** target **YAML 1.2-compatible** values and avoid relying on parser-specific extensions.
- Authors **MUST** avoid the YAML 1.1 *non-lowercase-`true`/`false`* truthy tokens that this guide does not permit as booleans (`y`, `Y`, `yes`, `Yes`, `YES`, `n`, `N`, `no`, `No`, `NO`, `on`, `On`, `ON`, `off`, `Off`, `OFF`, `True`, `TRUE`, `False`, `FALSE`); only lowercase `true` and `false` are allowed as booleans (see "Booleans, Nulls, and Numbers"). Many widely-deployed parsers (including those used by GitHub Actions, `js-yaml` defaults, and some legacy PyYAML configurations) still resolve some or all of these YAML 1.1 tokens as booleans, so any string value that would otherwise match one of them **MUST** be quoted.
- Ecosystem-specific validators (for example, Kubernetes manifest validators, OpenAPI validators, Helm validators, Ansible validators) **SHOULD** be adopted only when the repository actually uses those ecosystems. Generic YAML guidance **MUST NOT** require validators that are irrelevant to the repository's stack. The repository's pre-commit configuration and CI definitions are the authoritative inventory of active YAML validators.

## Encoding

YAML files **MUST** use UTF-8 without a byte-order mark (BOM). This format-level authoring rule applies whether or not the repository retains baseline Git configuration. Git line-ending normalization is a separate concern.

## Formatting Rules

- Indentation **MUST** be exactly **2 spaces** per level. Tabs **MUST NOT** appear in YAML files.
- Block style **MUST** be the default for mappings and sequences. Flow style (`{key: value}`, `[a, b, c]`) **MAY** be used only for short, obviously-bounded inline values where block style would be visually disruptive.
- Document separators (`---`, `...`) **SHOULD NOT** appear in single-document files. Multi-document YAML files **MAY** use `---` separators when the consumer requires multi-document input (for example, Kubernetes manifest bundles) or when the file format mandates a leading `---`.
- Files **SHOULD NOT** contain trailing whitespace and **SHOULD** end with a single newline.
<!-- template-sync: begin baseline-reference-only -->
- Git line-ending normalization and Git-layer whitespace handling are governed by [`.gitattributes` Rules](./gitattributes.instructions.md). The YAML encoding and formatting requirements above still apply.
<!-- template-sync: end baseline-reference-only -->

## Quoting Rules

Authors **MUST** quote any scalar that a YAML 1.2 (or YAML 1.1) parser could resolve as a non-string type when a string is intended. In particular:

- Values that match boolean, null, integer, float, hex, octal, binary, or sexagesimal patterns when a string is intended.
- Values that match RFC 3339 / ISO 8601 timestamp patterns when intended as strings, **unless** the specific parser's behavior is known and tested for that value.
- Values that match any YAML 1.1 truthy token (see "Dialect and Consumer Policy" above) when a string is intended.
- Values that begin with YAML special syntax characters (`&`, `*`, `!`, `|`, `>`, `%`, `@`, the backtick character, `#`, `,`, `[`, `]`, `{`, `}`, `?`, `:` followed by space) where the parser would otherwise interpret them.

Version pins **MUST** be quoted. Common examples:

```yaml
python-version: "3.13"
api-version: "1.0"
node-version: "24"
```

Without quotes, `3.13` is parsed as the float `3.13` (which compares equal to `3.130`), `1.0` is parsed as the float `1.0` (which loses the trailing zero), and `24` is parsed as the integer `24`.

Quote style guidance:

- Use **double quotes** when escape sequences are required (for example, `"line1\nline2"`, `"tab\there"`).
- Use **single quotes** for literal regular expressions, Windows paths, and other strings that contain backslashes intended literally (for example, `'C:\Users\runner'`, `'^v\d+\.\d+\.\d+$'`).
- Use **block scalars** (`|`, `>`, `|-`, `>-`) for multi-line strings instead of long quoted scalars with embedded `\n` sequences.

## Booleans, Nulls, and Numbers

- The only booleans that **MUST** appear in YAML are lowercase `true` and `false`.
- The only null literal that **MUST** appear is lowercase `null`. Authors **MAY** omit a value entirely when the consumer treats absent and null identically; otherwise, write `null` explicitly.
- Authors **MUST NOT** use `yes`, `no`, `on`, `off`, `True`, `False`, `TRUE`, or `FALSE` as booleans.
- Numbers intended as numbers **SHOULD** be written without quotes. Numbers intended as **strings** (version pins, ZIP codes, account IDs, leading-zero identifiers) **MUST** be quoted.

## GitHub Actions `on:` Key

The GitHub Actions workflow trigger key `on:` is a well-known YAML 1.1 truthy hazard. Under YAML 1.1 resolution rules, the unquoted bare key `on` is parsed as the boolean `true`. GitHub Actions itself parses workflows correctly because it does not rely on YAML 1.1 truthy resolution for keys, but **lint tooling** that is YAML 1.1-aware (notably `yamllint`'s `truthy` rule) will flag the `on:` key as a truthy violation by default.

Repositories that lint GitHub Actions workflow YAML with `yamllint` SHOULD configure the `truthy` rule so key names are not treated as booleans. In `yamllint`, that means setting `truthy.check-keys: false`:

```yaml
rules:
  truthy:
    check-keys: false
```

This configuration preserves the idiomatic GitHub Actions `on:` key while still flagging YAML 1.1 truthy hazards in **values**. Authors **MAY** alternatively quote the key as `"on":` to satisfy a stricter `truthy.check-keys: true` configuration, but this form is **non-idiomatic** in the GitHub Actions ecosystem and **SHOULD NOT** be adopted unless a repository policy requires it.

## GitHub Actions Push Ref and Path Scope

When a GitHub Actions `push` event uses `paths` or `paths-ignore`, authors MUST define its branch and tag intent explicitly. GitHub does not evaluate path filters for tag pushes; a tag-enabled workflow MUST NOT rely on those filters to select tag events.

For a branch-only workflow, define `branches` or `branches-ignore` and omit tag filters. GitHub then excludes tag pushes and requires both the branch and path filters to accept each branch push. When tag execution is intended, define `tags` or `tags-ignore` deliberately and document the tag behavior independently of changed paths.

See [GitHub's branch/tag and path filter syntax](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#onpushpull_requestpull_request_targetpathspaths-ignore).

Branch-only example: a matching path change on any branch can run this workflow; tag pushes do not.

```yaml
on:
  push:
    branches:
      - "**"
    paths:
      - "docs/**"
```

Tag-enabled example: matching branch changes run it, and every matching `v*` tag runs it regardless of changed paths.

```yaml
on:
  push:
    branches:
      - "**"
    tags:
      - "v*"
    paths:
      - "docs/**"
```

This rule applies to GitHub Actions push events only. It does not prescribe GitHub trigger syntax for Azure Pipelines or require adding path filters, tag triggers, or a workflow-policy engine. Preserve the separate completeness requirements for privileged verification.

## GitHub Actions Runs for Both Push and Pull Request Events

The two-run case below assumes that the push and pull request each match the workflow's configured event conditions.

When a workflow runs on both `push` and `pull_request`, a push to the head branch of a same-repository pull request starts two runs for one commit. Authors SHOULD limit `push` to the default branch and other long-lived branches that receive commits without a pull request, and SHOULD keep `pull_request` for review branches. Authors MUST NOT remove the duplicate with a job-level `if:` that skips a required job, because GitHub reports a skipped job as successful for a required check. When a workflow keeps both events, it SHOULD declare a workflow-level `concurrency` group that includes the workflow name and, for pull request runs, the pull request ref, and SHOULD set `cancel-in-progress` only for pull request runs.

A push to the head branch of a same-repository pull request can trigger both runs when their event filters match and the pull request has no merge conflicts. For that update, `github.sha` identifies the pushed head commit in the push run and the test merge commit in the pull request run. For a push that advances a branch or creates a tag, `github.ref` is the branch or tag ref. For a `pull_request` run triggered by `opened`, `reopened`, or `synchronize`, it is the pull request merge ref. Grouping by workflow name and `github.ref` puts the head-branch push and pull request runs in separate groups, so both can proceed. If the workflow also handles `closed`, a merged pull request uses the base branch ref and can cancel an in-progress push run on that branch if they share a group and the pull request run enables `cancel-in-progress`. Including `github.event_name` in the group separates those events. By default, a group permits at most one in-progress run and one pending run, and a newly queued run can replace the pending run even when `cancel-in-progress` is `false`. To keep separately triggered push runs independent, the workflow-level group expression can include `github.run_id` for `push` runs only. This removes serialization by that workflow-level group. Giving each pull request run its own group would also prevent later runs from canceling earlier ones for the same pull request through that group.

## GitHub Actions Setup Version Pins

Except for the guarded [exact Node.js version-file exception](#exact-nodejs-version-file-exception) below, GitHub Actions workflow files under `.github/workflows/` that use `setup-*` actions **MUST** pass checked-in release-line selectors to `with.*-version:` inputs such as `python-version`, `node-version`, `go-version`, and `dotnet-version`. Broad floating selectors such as `'3.x'`, `'latest'`, and `'*'` **MUST NOT** be used for these inputs. When a setup action input is fed by indirection, such as a checked-in matrix value, every checked-in value that can feed the selector **MUST** satisfy the same rule.

Repositories that use Azure Pipelines language/runtime/SDK tool-installer tasks **MUST** explicitly provide checked-in selectors for in-scope `version` and `versionSpec` inputs. This Azure Pipelines rule is construct-conditional: it applies wherever Azure Pipelines YAML is stored when the repository uses those tasks, including repository-root `azure-pipelines.yml`, configured custom pipeline paths, and `.azuredevops/` pipeline layouts. It is not limited to one hardcoded directory name.

The Azure Pipelines selector may be provided by a literal task input, a checked-in parameter default, a checked-in parameter `values:` entry, a checked-in variable or matrix value, or a checked-in repository version file such as `.nvmrc` when the task supports reading the selector from a file. Values supplied only at queue time or from external, non-repository sources do not satisfy this rule. For top-level parameters that feed a selector, the checked-in default **MUST** be compliant; if the parameter can be changed at queue time, constrain `values:` to compliant selectors where practical, or document that static YAML review can guarantee only the checked-in default.

In-scope Azure Pipelines tasks include both `version`- and `versionSpec`-named inputs:

- `UseNode@1` `version`.
- `NodeTool@0` `versionSpec`, for legacy pipelines. When `NodeTool@0` uses `versionSource: fromFile`, the referenced repository file, such as `.nvmrc`, **MUST** contain a compliant, reviewable release-line selector.
- `UsePythonVersion@0` `versionSpec`.
- `GoTool@0` `version`.
- `UseDotNet@2` `version` when `useGlobalJson` is not used.

`UseRubyVersion@0`'s documented default selector `>= 2.4` is non-compliant with this explicit-selector rule and determinism rationale. This guide does not define durable compliant Ruby selector forms or Ruby granularity rules.

The required selector granularity follows each ecosystem's release model. These bullets define the coarsest acceptable selector form, not recommended runtime currency:

- Python **MUST** use major.minor selectors, such as `"3.13"`.
- Node.js **MAY** use a major selector for an LTS line, such as `"24"`, or a major.minor selector, such as `"24.17"`.
- .NET **MAY** use the most specific stable SDK channel selector documented by the setup action or tool-installer task, such as major.minor.x (`"10.0.x"`), or an exact major.minor.patch version. For `UseDotNet@2`, bare major.minor such as `"10.0"` is not a valid `version` form.
- Go **MUST** use major.minor selectors, such as `"1.26"`.
- Other ecosystems **MUST** use the most specific stable release-line selector documented by the setup action or tool-installer task.

Selectors narrower than the coarsest acceptable form are also compliant for ecosystems where exact versions are covered by the task or action behavior, because they are at least as deterministic. For Microsoft-hosted Azure Pipelines agents, tool-cache tasks such as `UseNode@1`, `NodeTool@0`, `UsePythonVersion@0`, and `GoTool@0` resolve the newest installed or available version matching the selector, and an exact patch that is not pre-installed may need to be downloaded or may be unavailable. Prefer the release-line granularity above for those tasks unless an exact pin is specifically required. On self-hosted agents, `UsePythonVersion@0` cannot download missing Python versions, so exact Python pins require the desired version to be present in the agent tool cache. `UseDotNet@2` is less dependent on preinstalled hosted-agent contents because it is designed to acquire the requested SDK or runtime from the internet or local cache.

A GitHub Actions setup action on a self-hosted runner can depend on the runner's contents in the same way as `UsePythonVersion@0` on a self-hosted agent. For example, `actions/setup-python` downloads a missing version only when a build exists for the runner's platform and the job can write the folder where the action installs that build. When a checked-in selector, such as a `python-version` matrix value, feeds a job that can run on a self-hosted runner, the workflow or a document that it links MUST state where that runner gets each selected version. When a job on that runner cannot install a missing version, the runner image MUST provide each selected version before the selector changes.

The distinction between allowed and prohibited selectors is granularity per ecosystem, not `.x` spelling by itself. For Node.js selectors whose task or action uses SemVer X-range rules, `"24"`, `"24.x"`, and `"24.*"` all select the Node.js 24 line. Prefer bare-major `"24"` for readability, but do not classify `"24.x"` as prohibited when a Node major selector is allowed. By contrast, `"3.x"` is prohibited for Python because Python selectors must be at least major.minor.

Range-style Azure Pipelines tasks such as `UseNode@1`, `NodeTool@0`, and `UsePythonVersion@0` **MUST NOT** use bare `"*"`, comparator/operator ranges such as `">=18.0.0"`, `">=20 <21"`, `"^20.0.0"`, or `"~20.18.0"`, or composite/OR ranges such as `"20 || 22"`. These expressions are rejected because they are not direct, reviewable release-line selectors for this guide's CI-determinism rule, even when their breadth appears close to an allowed release line. Channel-syntax tasks such as `UseDotNet@2` **MUST NOT** use a selector broader than the required channel granularity; `"10.x"` is task-valid but guide-noncompliant because this guide requires the narrower `"10.0.x"` channel or an exact SDK/runtime version. `GoTool@0` **MUST NOT** use a selector broader than major.minor. `"latest"` **MUST NOT** be used for any in-scope language/runtime/SDK toolchain selector.

For tasks exposing `checkLatest`, such as `UseNode@1` and `NodeTool@0`, `checkLatest: true` **SHOULD NOT** be used on Microsoft-hosted agents unless re-resolution to the newest matching version is intentional and documented. Because the default is already `false`, an explicit `checkLatest: false` is illustrative, not required. `UsePythonVersion@0`, `UseDotNet@2`, and `GoTool@0` do not expose `checkLatest`; do not add that input to those tasks. For tasks exposing prerelease or preview toggles, such as `UsePythonVersion@0` `allowUnstable` and `UseDotNet@2` `includePreviewVersions`, `true` **SHOULD NOT** be used unless the workflow intentionally tests prerelease versions and documents that intent.

This rule protects CI determinism. Broad floating selectors and hidden task defaults couple workflow results to runner-image refreshes, setup action manifests, task defaults, tool-cache contents, and download resolution behavior. A runner, task, or toolchain refresh can then move CI to a different interpreter, runtime, or SDK line and break a previously passing workflow even though the workflow file did not change.

This is a stronger, separate rule from the requirement to quote all version pins. Quoting keeps YAML parsers from coercing version-looking strings to numbers; release-line specificity keeps setup actions and tool-installer tasks from resolving to a different runtime line over time.

Example version numbers in this section reflect supported release lines at authoring time and may be refreshed when they reach end-of-life. The normative rule is the selector form and checked-in provenance, not the specific version number shown.

This section is limited to GitHub Actions setup actions and Azure Pipelines language/runtime/SDK toolchain installers. It does not cover Azure Pipelines CLI installers such as `KubectlInstaller@0`, `HelmInstaller@1`, or `KubeloginInstaller@0`; Azure Pipelines agent image labels such as `vmImage: "ubuntu-latest"`; `JavaToolInstaller@0` or `JavaToolInstaller@1`; `UseDotNet@2` with `useGlobalJson: true`; runtime currency or end-of-life policy for any toolchain; or Terraform and TFLint versions installed through shell commands instead of Azure `Use*` or `*Tool` task selectors.

**Compliant:**

```yaml
- uses: actions/setup-python@ece7cb06caefa5fff74198d8649806c4678c61a1 # v6.3.0
  with:
    python-version: "3.13"

- uses: actions/setup-node@249970729cb0ef3589644e2896645e5dc5ba9c38 # v6.5.0
  with:
    node-version: "24"

- uses: actions/setup-dotnet@67a3573c9a986a3f9c594539f4ab511d57bb3ce9 # v4.3.1
  with:
    dotnet-version: "10.0.x"
```

**Compliant Azure Pipelines:**

```yaml
parameters:
  - name: nodeVersion
    type: string
    default: "24"
    values:
      - "24"
      - "22"
  - name: pythonVersion
    type: string
    default: "3.13"
    values:
      - "3.13"
      - "3.14"

steps:
  - task: UseNode@1
    inputs:
      version: ${{ parameters.nodeVersion }}
      # checkLatest defaults to false; shown for emphasis only.
      checkLatest: false

  - task: UsePythonVersion@0
    inputs:
      versionSpec: ${{ parameters.pythonVersion }}

  - task: UseDotNet@2
    inputs:
      version: "10.0.x"

  - task: GoTool@0
    inputs:
      version: "1.26"
```

**Non-compliant:**

```yaml
- uses: actions/setup-python@ece7cb06caefa5fff74198d8649806c4678c61a1 # v6.3.0
  with:
    python-version: '3.x'

- uses: actions/setup-python@ece7cb06caefa5fff74198d8649806c4678c61a1 # v6.3.0
  with:
    python-version: 'latest'

- uses: actions/setup-dotnet@67a3573c9a986a3f9c594539f4ab511d57bb3ce9 # v4.3.1
  with:
    dotnet-version: '10.x'
```

**Non-compliant Azure Pipelines:**

```yaml
steps:
  - task: UseNode@1
    # Non-compliant: relies on the task's default selector.

  - task: UsePythonVersion@0
    inputs:
      versionSpec: "3.x"
      allowUnstable: true

  - task: UseDotNet@2
    inputs:
      version: "10.x"
      includePreviewVersions: true

  - task: NodeTool@0
    inputs:
      versionSpec: ">=18.0.0"
      checkLatest: true

  - task: UseRubyVersion@0
    # Non-compliant: relies on the task's documented broad default selector.
```

### Exact Node.js version-file exception

A workflow MAY use `actions/setup-node` with `node-version-file` instead of `node-version` only when all conditions below hold. This optional exception does not change the direct release-line default, other setup actions, or Azure Pipelines selector rules.

- The file MUST be tracked, repository-relative, and read from the reviewed revision. External, generated, or untracked version sources do not qualify.
- The referenced action revision MUST document support for the format. The inspected setup-node v7 format set is `.nvmrc`, `.node-version`, `.tool-versions`, and `package.json`. Do not infer support for a later format from newer action documentation.
- The selected value MUST be one exact stable `major.minor.patch` version. Ranges, wildcards, aliases, release channels, prereleases, and build metadata do not qualify.
- For `.nvmrc` and `.node-version`, use only the exact version. For `.tool-versions`, use one unambiguous `node` or `nodejs` entry with that exact version.
- For `package.json`, account for the action's precedence: `volta.node`, then the first `devEngines.runtime` entry with a case-insensitive `node` name and a version, then `engines.node`, then recursive `volta.extends`. Higher-precedence fields MUST be absent or select the same exact version as the declared canonical field. Multiple Node runtime entries MUST agree. Any inherited file MUST also be tracked, reviewed, repository-contained, and cycle-free.
- The setup step MUST NOT also supply `node-version`. The action gives that input priority, which would make the file non-authoritative.
- Before dependency installation, build, lint, test, or other Node-dependent project work, a later step MUST read the same canonical field and compare the installed version with it. The job MUST fail unless `process.versions.node` equals the expected version exactly. Disable optional automatic package-manager caching when it would perform dependent work before this check.

See the [setup-node version-file documentation](https://github.com/actions/setup-node/blob/820762786026740c76f36085b0efc47a31fe5020/docs/advanced-usage.md#node-version-file) and [its selected-field parser](https://github.com/actions/setup-node/blob/820762786026740c76f36085b0efc47a31fe5020/src/util.ts#L11-L73). Exact pins require deliberate patch maintenance; they do not constitute a transitive dependency lock.

Compliant example: this tracked `package.json` declares only `engines.node` as the canonical Node.js field. The version is illustrative, not a runtime-currency recommendation.

```json
{
  "engines": {
    "node": "24.18.0"
  }
}
```

The following step sequence uses Bash for the verification step. It reads the same JSON field, rejects a non-exact value, and stops before `npm ci` on mismatch.

```yaml
- uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
  with:
    persist-credentials: false
- uses: actions/setup-node@820762786026740c76f36085b0efc47a31fe5020 # v7.0.0
  with:
    node-version-file: package.json
    package-manager-cache: false
- name: Verify the exact Node.js runtime
  shell: bash
  run: |
    node <<'NODE'
    const fs = require('node:fs');
    const expected = JSON.parse(fs.readFileSync('package.json', 'utf8')).engines.node;
    if (!/^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$/.test(expected) || process.versions.node !== expected) {
      throw new Error(`Expected Node.js ${expected}; got ${process.versions.node}`);
    }
    NODE
- run: npm ci
```

Non-compliant cases include a file containing `24`, `24.x`, `>=24`, `lts/*`, or `24.18.0-rc.1`; both setup inputs; a check of another field; a missing equality check; or verification after `npm ci`. Correct the source or verification before dependent work.

Instruction contracts and focused example tests protect this guidance. They do not validate every downstream workflow or prove agent compliance. When a repository retains a toolchain inventory scanner, its selected-file parsing MUST agree with the action. The inventory does not replace checks of tracked provenance, exactness, or verification ordering. This rule does not require retaining an optional scanner or its module.

## CI cache keys

When CI jobs cache the same path with different intended contents, they **MUST** use distinct keys. A cache key **SHOULD** identify every input that determines the intended reusable contents or their compatibility. Jobs with the same intended contents and compatible restore requirements **MAY** share a key.

Choose the inputs for the cache being described. They can include the job or purpose, dependency and configuration files, and interpreter or tool identity when those affect what the job can reuse. Check any restore-key prefixes against the same content and compatibility requirements. Apply the existing workflow security and cache access rules to each save and restore, whether the key is shared or distinct. Apply this rule only to caching already selected by the profile, within its retained CI provider, dependencies and modules.

With the inspected `actions/cache` version `6.1.0`, a successful exact-key restore with downloading enabled restores the saved entry available in the matching cache scope and version, and the save step leaves that entry unchanged. An eligible successful job can save a new entry on a miss. Check partial matching and restore-key prefixes for compatibility with the job's intended contents. See [GitHub cache key matching](https://docs.github.com/en/actions/reference/workflows-and-actions/dependency-caching#cache-key-matching) and [the inspected save implementation](https://github.com/actions/cache/blob/55cc8345863c7cc4c66a329aec7e433d2d1c52a9/src/saveImpl.ts#L46-L58).

**Distinct pre-commit caches.** These key fields are partial illustrations; review any other content and compatibility inputs needed by the selected job. The examples below give the full and data-only jobs distinct keys for the same cache path. Evaluate each illustrative key after checkout and successful `actions/setup-python` version `6.3.0` setup in the same job, with environment updates enabled so setup exports `pythonLocation`. Each key includes an explicit job component, the interpreter location and one combined hash of `.pre-commit-config.yaml` and `requirements-pre-commit.txt`. [Pinned setup-python documentation](https://github.com/actions/setup-python/blob/ece7cb06caefa5fff74198d8649806c4678c61a1/docs/advanced-usage.md#environment-variables)

Full pre-commit job

```yaml
key: pre-commit|precommit-ci|${{ env.pythonLocation }}|${{ hashFiles('.pre-commit-config.yaml', 'requirements-pre-commit.txt') }}
```

Data-only job

```yaml
key: pre-commit|data-ci|${{ env.pythonLocation }}|${{ hashFiles('.pre-commit-config.yaml', 'requirements-pre-commit.txt') }}
```

**Noncompliant shared key.** Two jobs reuse the same pre-commit cache key in the same cache scope and version when one job is intended to cache all hook environments and the other only the data hooks. The matching path and dependency hashes leave the distinction between the two intended cache contents unrepresented.

**Compatible shared cache.** Two jobs may share a package-download cache when both are intended to reuse the same downloads and their package inputs and relevant compatibility requirements match.

## GitHub Actions Documentation Comment URLs

Comments of the form `# see: https://github.com/<owner>/<repo>/...` (or equivalent navigation-aid comments) placed above a `uses:` line in any GitHub Actions workflow file under `.github/workflows/` **MUST** use a versionless URL. Prefer `https://github.com/<owner>/<repo>/releases/latest` when the action publishes GitHub Releases; otherwise use another versionless upstream project, documentation, or changelog URL, such as the action's README on the default branch (`https://github.com/<owner>/<repo>#readme`) or the upstream project's documentation site.

These comment URLs **MUST NOT** embed a specific tag, version branch, or version such as `/releases/tag/v6.0.2`, `/tree/v3`, or `/blob/v1.2.3/...`, unless the comment is intentionally documenting a specific historical release.

The authoritative action version is the `uses: <owner>/<repo>@<ref>` line itself and, where applicable, the SHA pin. Documentation URLs in comments are navigation aids and **SHOULD** point readers to current upstream release or project information.

If a comment must reference a specific historical release, for example a changelog note documenting a breaking change, the comment **MUST** state that intent explicitly so it is obvious the URL is intentionally pinned and should not be auto-updated.

This rule applies to all workflow files under `.github/workflows/` and to any other YAML location where `# see:` comments document an action version.

This rule applies only to documentation/navigation comments. It **MUST NOT** affect the `uses:` line itself, action input values, SHA pins, version pins, or any other intentionally pinned executable configuration.

The `<owner>/<repo>` placeholder used throughout this section is **metasyntactic** — it stands for any upstream GitHub Actions repository (for example, `actions/checkout`, `peter-evans/create-pull-request`). It is **not** a template-adopter substitution placeholder for the current repository. Authors **MUST NOT** rewrite metasyntactic `<owner>/<repo>` references in workflow comments to a repository-specific placeholder, and adopters **MUST NOT** substitute their repository name into these metasyntactic references.

Pinned documentation URLs go stale because Dependabot updates `uses:` references but does not rewrite arbitrary adjacent comment text.

**Compliant:**

```yaml
# See: https://github.com/actions/checkout/releases/latest
- uses: actions/checkout@d23441a48e516b6c34aea4fa41551a30e30af803 # v6.1.0
# Documentation: https://github.com/actions/setup-python#readme
- uses: actions/setup-python@ece7cb06caefa5fff74198d8649806c4678c61a1 # v6.3.0
```

**Non-compliant:**

```yaml
# See: https://github.com/actions/checkout/releases/tag/v6.0.2
- uses: actions/checkout@d23441a48e516b6c34aea4fa41551a30e30af803 # v6.1.0
# Documentation: https://github.com/actions/setup-python/tree/v6
- uses: actions/setup-python@ece7cb06caefa5fff74198d8649806c4678c61a1 # v6.3.0
```

<!-- RATIONALE: github-actions-documentation-comment-urls -->

## GitHub Actions Tool-Version Alignment Comments

Prefer a single source of truth for repeated tool-version values where GitHub Actions supports one, such as a workflow-level `env:` value for versions used by multiple steps in one workflow. This guidance covers the residual cross-file case where a GitHub Actions `with:` tool-version input is still pinned in more than one place; it does not endorse duplicating tool versions unnecessarily.

Comments in workflow files under `.github/workflows/` that document where a GitHub Actions `with:` tool-version input is pinned, or state that such a value must be kept in sync across the repository, **SHOULD** describe the membership criterion rather than enumerate a hardcoded list of filenames that nothing keeps in sync. For example, prefer "every `tflint_version:` input passed to `terraform-linters/setup-tflint` under `.github/workflows/`" over a fixed list of workflow filenames.

The criterion **SHOULD NOT** embed the setup action's version (for example, `@v6`), because that action version is a separate Dependabot-managed `uses:` pin and can itself go stale inside comment text. This differs from pinned documentation URLs: tool-version inputs such as `terraform_version` and `tflint_version` are manually maintained CLI/tool versions, so their comment drift comes from unsynchronized manual edits that move, add, or remove pins.

If a concrete file list is included for convenience, it **SHOULD** be marked as a non-authoritative snapshot, for example by prefixing it with "currently," so a stale list does not mislead. This mirrors the repository-wide documentation principle that every list of "things" should be complete or explicitly labeled as partial, and the general YAML comment guidance that comments should explain durable context rather than restate fragile details.

This guidance applies to comments in workflow files under `.github/workflows/` and, advisorily, to comments in any other file that references these workflow pins, such as a script that hardcodes the same tool version. For non-YAML files this is advisory only because this guide's `applyTo` scope is YAML.

**Compliant:**

```yaml
# Keep this tflint_version aligned with every other tflint_version input
# passed to terraform-linters/setup-tflint under .github/workflows/.
- uses: terraform-linters/setup-tflint@1cf010d3c7aef302051ccdb68c14c5dc2efa34ef # v6.3.1
  with:
    tflint_version: "v0.51.1"
```

**Non-compliant:**

```yaml
# This tflint_version must match terraform-ci.yml and auto-fix-precommit.yml.
- uses: terraform-linters/setup-tflint@1cf010d3c7aef302051ccdb68c14c5dc2efa34ef # v6.3.1
  with:
    tflint_version: "v0.51.1"
```

## GitHub Actions Input Default Single Source of Truth

The single-source-of-truth principle above also applies when a GitHub Actions workflow exposes an optional `workflow_dispatch` string input whose blank value should fall back to a default used by non-dispatch triggers. A `workflow_dispatch` input `default:` pre-fills or supplies the manual-dispatch input path; it is not a workflow-wide default for `push`, `pull_request`, `schedule`, or other non-dispatch events.

When an optional `workflow_dispatch` string input needs the same default on manual and non-dispatch triggers, authors **SHOULD** define that default in one place and derive the effective value from the input. They **SHOULD NOT** duplicate an unmarked literal in both the input `default:` and a workflow- or job-level `env:` value that nothing keeps in sync.

Use a workflow- or job-level `env:` value as the single source when more than one step consumes the default. For a single consumer, an inline literal fallback such as `${{ inputs.<name> || 'literal' }}` is acceptable. A `vars` value is also acceptable when the durable source of truth intentionally lives in repository, organization, or environment settings rather than in the workflow file.

Prefer expression fallback only in workflow keys where GitHub's context-availability rules permit both `inputs` and the chosen default context. Step-level `env:` and step `with:` are common safe locations for `${{ inputs.<name> || env.<NAME> }}`. Do not present that expression as valid in every workflow key: for example, the `env` context is not available at `jobs.<job_id>.env`, even though `inputs` is available there.

Do not make direct expression interpolation inside `run:` the preferred shell pattern. For inline scripts, map the expression into a step `env:` variable and reference the quoted shell variable in `run:`. This follows GitHub's intermediate-environment-variable pattern for handling untrusted input and avoids shell word splitting.

Treat free-form manual string inputs conservatively as user-supplied. A shell fallback such as quoted `[ -z "$x" ]` is acceptable only as a shell-step-scoped alternative, and it SHOULD read from mapped step environment variables rather than interpolating `${{ ... }}` directly into the script. The `-z` test checks string length and is portable across ordinary POSIX `sh` and Bash use in the quoted `[ -z "$x" ]` form.

When omitting the input `default:` means blank should use the configured default, the input `description:` **SHOULD** state the fallback behavior, such as "Blank uses the `REPORT_FORMAT` env value." Dropping `default:` may mean the manual-dispatch form no longer pre-fills that field. Authors who intentionally want the manual-dispatch form to show the default **MAY** keep the input `default:`, but they **SHOULD** mark it as an aligned duplicate of the single source, for example: `# Keep this default aligned with env.REPORT_FORMAT; it exists only to prefill the manual-dispatch form.`

The `||` fallback returns the right-hand value whenever the left-hand value is falsy. GitHub documents falsy values as `false`, `0`, `-0`, an empty string (`""` or `''`), and `null`, and the runner implementation returns the first truthy operand value, or the last evaluated operand value when none are truthy. Because of that behavior, the positive recommendation here is limited to optional string inputs where blank is the only fallback trigger. For Boolean inputs, number inputs, and string inputs where an explicit empty string is meaningful, authors **MUST** use explicit comparison or type-specific handling instead.

Use the `inputs` context rather than `github.event.inputs` for this pattern. GitHub documents that `inputs` preserves Boolean values as Booleans while `github.event.inputs` converts them to strings; authors **MUST NOT** use `github.event.inputs` to work around Boolean falsiness. Avoid the `||` fallback pattern for Booleans instead.

When the needed context is not available at a particular workflow key, a prior step can normalize the effective value and expose it through step outputs or job outputs for downstream consumption. Prior-step outputs can feed later steps in the same job, and job outputs can feed dependent jobs through `needs.<job_id>.outputs`, but a step cannot retroactively provide values to same-job keys evaluated before that step runs.

**Compliant:**

```yaml
name: Report

on:
  push:
  workflow_dispatch:
    inputs:
      report_format:
        description: "Optional. Blank uses the REPORT_FORMAT env value."
        required: false
        type: string

permissions: {}

env:
  REPORT_FORMAT: "sarif"

jobs:
  report:
    runs-on: ubuntu-latest
    steps:
      - name: Show effective format
        env:
          EFFECTIVE_REPORT_FORMAT: ${{ inputs.report_format || env.REPORT_FORMAT }}
        run: printf 'Using report format: %s\n' "$EFFECTIVE_REPORT_FORMAT"
```

**Non-compliant:**

```yaml
name: Report

on:
  push:
  workflow_dispatch:
    inputs:
      report_format:
        description: "Report format."
        required: false
        # Non-compliant: an independent, unmarked duplicate of REPORT_FORMAT
        # that nothing keeps in sync, so the two defaults can drift apart.
        default: "sarif"
        type: string

permissions: {}

env:
  REPORT_FORMAT: "sarif"

jobs:
  report:
    runs-on: ubuntu-latest
    steps:
      - name: Show effective format
        env:
          EFFECTIVE_REPORT_FORMAT: ${{ inputs.report_format || env.REPORT_FORMAT }}
        run: printf 'Using report format: %s\n' "$EFFECTIVE_REPORT_FORMAT"
```

The non-compliant example is non-compliant because the two defaults are independent and unmarked, not because an input `default:` is always forbidden; keeping a `default:` is acceptable when it is intentionally retained for manual-dispatch UI prefill and explicitly marked as aligned with the single source.

## Issue-form Markdown Links in `.github/ISSUE_TEMPLATE/*.yml`

GitHub issue forms render their `value:` Markdown blocks at the URL `/{owner}/{repo}/issues/new?...`, **not** at the source-file path. As a result, relative links inside those blocks resolve against the rendering URL and frequently produce 404s. For example, `[SECURITY.md](blob/HEAD/SECURITY.md)` resolves to `/{owner}/{repo}/issues/blob/HEAD/SECURITY.md` (404), and `[Security tab](security)` resolves to `/{owner}/{repo}/issues/security` (404). The same hazard applies to `contact_links` URLs in `.github/ISSUE_TEMPLATE/config.yml`, which GitHub itself rejects when given a relative path.

To make these links robust across non-GitHub.com renderers, GitHub Mobile, email notifications, and copied/quoted content, the following rules apply to all files matching `.github/ISSUE_TEMPLATE/*.yml` (including `config.yml`). The angle-bracket URL shapes in this list are schematic post-substitution examples.

- Markdown links to repo-internal files (for example, `SECURITY.md`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `README.md`) **MUST** use full absolute URLs of the form `https://github.com/<owner>/<repo>/blob/HEAD/<path>` after any template placeholders are substituted.
- Repo-internal references that are not file paths (for example, the GitHub Security tab) **MUST** likewise use absolute URLs, such as `https://github.com/<owner>/<repo>/security`.
- Relative paths such as `../blob/HEAD/<file>`, `blob/HEAD/<file>`, `./<file>`, or bare relative refs such as `(security)` **MUST NOT** be used in issue-form `value:` Markdown blocks or in `contact_links` URLs.
- Use `blob/HEAD` rather than `blob/main` so file URLs work regardless of the repository's default branch name.
- Repositories hosted on GitHub Enterprise Server **MUST** use their own host instead of `github.com` (for example, `https://github.company.com/<owner>/<repo>/blob/HEAD/<path>`).
- Template repositories that intentionally ship unresolved live adopter tokens **MUST** document a repository-local placeholder convention and use it consistently. Placeholder validation is optional. Authors and adopters **MUST** verify that each final rendered URL contains the real host, owner, and repository.

If the repository also keeps Markdown documentation rules for issue templates or pull request templates, those rules SHOULD restate this behavior in their own scope so YAML and Markdown guidance remain independently understandable.

**Template documentation profile.** The literal-token rule in the first paragraph under **Live template URL placeholders** applies to repositories that retain this template's documented `OWNER/REPO` convention.

### Live template URL placeholders

Unresolved live adopter-substitution URLs **MUST** use literal `OWNER/REPO`, for example `https://github.com/OWNER/REPO/blob/HEAD/SECURITY.md`. Authors **MUST NOT** use `<owner>/<repo>`, `<OWNER>/<REPO>`, or `your-org/your-repo` for that live role. Replace the token with the adopter's real owner and repository using the retained template replacement tool or an explicitly reviewed equivalent process, then verify the final host and rendered URL.

Angle-bracket owner/repository notation **MAY** appear in explicitly labeled schematic prose or documentation of upstream action repositories. The URL shapes earlier in this section describe schematic URLs after substitution; they are not live adopter tokens. Do not rewrite those schematic examples as live placeholders or substitute the adopter's repository into an upstream action reference.

## Conservative YAML Subset

To maximize portability across parsers and to keep diffs reviewable, authors **SHOULD NOT** use the following YAML features unless the consumer documents support for them and a reviewer has confirmed the construct is necessary:

- Anchors (`&name`) and aliases (`*name`)
- Merge keys (`<<: *name`)
- Custom or explicit tags (`!!str`, `!CustomTag`, `!!python/object`)
- Flow style for non-trivial mappings or sequences
- Multi-document files with multiple `---` separators
- Directives other than the implicit `%YAML 1.2`

When these features are necessary (for example, a tool's configuration format genuinely requires anchors), the YAML file **SHOULD** include a brief comment explaining why the feature is used.

## Multi-line Strings

For multi-line string values, authors **SHOULD** use YAML block scalars rather than embedding `\n` in quoted strings:

- `|` — literal block scalar; preserves newlines, keeps a single trailing newline.
- `>` — folded block scalar; folds line breaks within paragraphs into spaces, keeps a single trailing newline.
- `|-` — literal block scalar with strip chomping; preserves newlines, removes the trailing newline.
- `>-` — folded block scalar with strip chomping; folds and strips the trailing newline.

Choose the indicator that matches the consumer's expectations. When passing a multi-line string to a shell (for example, a workflow `run:` step), `|` is almost always the correct choice.

## Naming Conventions

- YAML filenames **SHOULD** use **lowercase kebab-case** (for example, `release-please.yml`, `pre-commit-config.yaml`).
- GitHub Actions workflow files in `.github/workflows/` **MUST** use the `.yml` extension. GitHub Actions accepts both `.yml` and `.yaml`, but this repository standardizes on `.yml` for workflows for consistency with the existing tree.
- Project-owned YAML files outside `.github/workflows/` **MUST** pick **one** of `.yml` or `.yaml` and use it consistently within a project. Tool-owned configuration files **MUST** use whatever extension the tool requires (for example, `.pre-commit-config.yaml`).

## Comments

- YAML comments (lines beginning with `#` after optional whitespace) are **allowed and encouraged** for non-obvious configuration choices.
- Comments **SHOULD** explain **why** a value is set the way it is, not **what** the value is. Restating the literal value adds noise without information.
- Comments **MUST NOT** be the only place where behavior is described. If a configuration value's correctness depends on context, that context **MUST** also be captured somewhere a reader will see (in linked documentation, in the surrounding configuration block, or in the consuming code). When that context lives in another document, the YAML file **SHOULD** name that document in a comment next to the value. A link only from the document to the YAML file does not show the context to a reader of the YAML file. A value that keeps an external identity, such as a matrix value that forms a required status check name, **SHOULD** have a comment next to it that names that identity or the document that explains it.

## Schema-backed YAML

YAML files that have a published schema **SHOULD** be validated against that schema. Files covered by schema or ecosystem validators in the repository's pre-commit hooks or CI **MUST** pass those validators. For file families that do not yet have a configured validator, authors **SHOULD** run the appropriate validator locally before committing and SHOULD add a file-family-scoped validator when the contract becomes durable.

Validation tiers:

- **MUST tier**: load-bearing YAML consumed by build, deploy, runtime, release automation, or other automated policy where malformed structure would cause incorrect behavior; GitHub Actions workflows under `.github/workflows/`; Azure Pipelines YAML when the `azure-pipelines` module or an equivalent Azure Pipelines surface is retained; pre-commit configuration; and any YAML file whose schema is published and stable and whose consumer requires structural correctness.
- **SHOULD tier**: durable fixtures, examples, policy documents, configuration contracts, and linter configuration files when a schema is available and a validator is convenient to run.
- **MAY tier**: optional or experimental configuration formats whose schema may change.

Common validator categories:

- **Syntax and style validators** (for example, `check-yaml` and `yamllint`) catch parser errors and repository style drift.
- **Ecosystem validators** (for example, `actionlint` for GitHub Actions workflows) catch consumer-specific structure and behavior errors. `actionlint` is GitHub Actions-specific and **MUST NOT** be treated as validation for Azure Pipelines YAML; validate Azure Pipelines through Azure DevOps Services pipeline creation, queued runs, or Azure Repos branch-policy build validation.
- **Schema validators** (for example, `check-jsonschema`) validate YAML files against project-owned schemas or mature external schemas. Add file-family-scoped hooks for additional schema-backed YAML as durable contracts are introduced.
- **Active hook list.** The repository's pre-commit configuration and CI definitions are the authoritative inventory of active validators. Repository-specific schema inventories, worked examples, removal checklists, and future validation candidates SHOULD live in the repository's schema documentation, if present.

Additional ecosystem-specific validators (for example, `kubeval`/`kubeconform` for Kubernetes, `helm lint` for Helm charts, `ansible-lint` for Ansible) **SHOULD** be adopted **only** when the repository actually uses the ecosystem. Generic YAML guidance **MUST NOT** mandate validators for ecosystems the repository does not use.

## Security

- YAML files **MUST NOT** contain committed secrets (API keys, tokens, passwords, connection strings, private keys). Reference secrets through the consumer's secret-management mechanism (for example, GitHub Actions `secrets.*`, environment variables, external secret stores).
- GitHub Actions workflows **MUST** declare **least-privilege** `permissions:` blocks at the workflow or job level. Workflows **SHOULD** start from `permissions: {}` (or `contents: read`) and grant additional scopes only where required.
- YAML loaded by application code **MUST** use a **safe loader**. In Python, this means `yaml.safe_load` (or `yaml.load(..., Loader=yaml.SafeLoader)`); authors **MUST NOT** call `yaml.load` with `Loader=yaml.FullLoader` or `Loader=yaml.UnsafeLoader` on untrusted input, and **MUST NOT** call `yaml.load` without an explicit safe `Loader=` argument (calling `yaml.load` without `Loader=` raises a warning in modern PyYAML and historically defaulted to the unsafe full loader). Equivalent safe-loading APIs **MUST** be used in other languages.
- Custom or unsafe deserialization tags (for example, `!!python/object`, `!!python/object/apply`, `!ruby/object`) **MUST NOT** appear in YAML files in this repository, and the loaders that read those files **MUST NOT** be configured to honor such tags.

### Self-hosted runners

When a GitHub Actions job can run on a self-hosted runner, the workflow or a document that it links MUST state the items below. The workflow SHOULD name that document in a comment next to the runner selector.

- who can start a run on that runner with their own code, for example each account or app that can push a branch, and automated pull requests such as Dependabot;
- which repository or organization settings keep fork pull request code off that runner, including the relevant repository visibility and the "Run workflows from fork pull requests" setting for private repositories;
- which settings or approvals gate execution and which checks gate only merges. A job, condition, or check in a workflow that a pull request can change does not enforce the execution boundary for that pull request;
- the steps required before widening those settings, including removing affected runner registrations so a pull request-controlled workflow cannot select them;
- for each interpreter and tool that the runner image adds to the base operating system: its publisher and release (a binary of that release or a build from its source), the check of the publisher's digest or signature before installation, and the image record that lists its publisher, release, and digest;
- where the runner gets each version that a setup action selects (see "GitHub Actions Setup Version Pins");
- GitHub's runner software update requirement, including the deadline measured from when a newer runner version becomes available for updates when automatic updates are off, the minimum runner version that the runtime of each pinned action needs and the source that states it, and where a job log shows the runner version.

The document MUST NOT present a check that runs inside a job on that image as proof of the interpreter and tool items. The change that adds or widens self-hosted routing MUST record the repository owner's acceptance of the exposure that these items describe, or name the control outside the workflow files that limits it, such as a runner-owned job-started script that blocks workflow steps after assignment. When it names a control, the document MUST state whether that control limits runner assignment or only workflow steps. Cite GitHub's [hardening guidance for self-hosted runners](https://docs.github.com/en/actions/reference/security/secure-use#hardening-for-self-hosted-runners), [self-hosted runner reference](https://docs.github.com/en/actions/reference/runners/self-hosted-runners), and [pull request event reference](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#pull_request) next to these statements. See also [repository Actions settings](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/enabling-features-for-your-repository/managing-github-actions-settings-for-a-repository) and [runner pre-job scripts](https://docs.github.com/en/actions/how-tos/manage-runners/self-hosted-runners/run-scripts).

### Fetching proposed pull request commits

When a privileged GitHub Actions job fetches proposed pull request data into a persistent local ref, the fetch **MUST NOT** use a leading `+` in the refspec or `--force`. Use a destination that rejects a non-fast-forward update, such as a dedicated, unchecked-out ref under `refs/heads/`. An unexpected non-fast-forward state **MUST** stop the job. Git documents namespace-dependent fetch behavior, so the lack of a force flag alone does not establish this guarantee for an arbitrary ref. See [Git fetch refspec rules](https://git-scm.com/docs/git-fetch).

After fetching, the job **MUST** compare the fetched ref value for equality with the full expected commit from the event before reading candidate object contents. A fetch that writes only `FETCH_HEAD` has no persistent local destination to update. Omit the destination and use `--refmap=` to ignore configured tracking mappings for that case. The same exact comparison still applies before reading candidate data.

This `pull_request_target` example uses a disposable verifier workspace initialized from the verified trusted base. Its `origin` points to the authenticated base repository. It retains the inert-data controls below. The local branch ref can store only a commit, so the comparison uses its value directly. The step passes event values through `env` and checks their shapes before constructing a ref. See the [GitHub Actions secure-use guidance](https://docs.github.com/en/actions/reference/security/secure-use#use-an-intermediate-environment-variable).

```yaml
- name: Fetch and verify the proposed pull request head
  shell: bash
  env:
    PR_NUMBER: ${{ github.event.pull_request.number }}
    PR_HEAD_SHA: ${{ github.event.pull_request.head.sha }}
  run: |
    set -euo pipefail
    [[ "${PR_NUMBER}" =~ ^[1-9][0-9]*$ ]]
    [[ "${PR_HEAD_SHA}" =~ ^([0-9a-f]{40}|[0-9a-f]{64})$ ]]
    destination="refs/heads/verification/pr-${PR_NUMBER}"
    git fetch --no-tags --no-recurse-submodules --refmap= origin \
      "refs/pull/${PR_NUMBER}/head:${destination}"
    fetched_head="$(git rev-parse --verify "${destination}")"
    test "${fetched_head}" = "${PR_HEAD_SHA}"
```

### GitHub Actions trust roots for proposed content

A `pull_request_target` workflow runs in the base repository's context. Its **executable trust root** includes every input that determines which bytes run or how they are loaded. Run the workflow, local actions, helpers, interpreters, package managers, and installed packages from a pinned and verified trusted revision or reviewed immutable tool identity. Treat proposed content as inert data. Keep checkout credentials from persisting in the workspace. Apply the general [privileged verification rules](#privileged-verification-of-proposed-changes), including their Git tree entry mode and object identity checks. [GitHub event behavior](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#pull_request_target) · [GitHub secure-use reference](https://docs.github.com/en/actions/reference/security/secure-use#mitigating-the-risks-of-untrusted-code-checkout)

- **Inventory the inputs.** Include workflow YAML and reusable or local actions, scripts and helpers, runtime and package-manager selectors, manifests, lockfiles and shrinkwrap, package-manager configuration, container build inputs, and Git attribute files that can transform executable or installation inputs. The verifier MUST enumerate relevant changes completely. Any event path filters MUST cover the inventoried paths, including additions and deletions, and MUST NOT be the only applicability check.
- **Read exact objects.** Obtain the proposed PR-head commit as Git objects and verify it against the expected head from trusted event data before use. Do not check it out over the trusted workspace. Read the allowed files by exact tree path as bounded regular Git blobs, without checkout filters. Fail closed when an input is missing, malformed, ambiguous, oversized, wrongly encoded, or indeterminate. Check semantic identity as well as syntax and shape. When the same validator also runs on trusted pushes, pass the event commit explicitly and use the same object reader for governed data. Apply the proposed trust-root comparison when the governed input revision differs from the trusted revision. Keep event-range checks independent.
- **Keep parser installation stable.** If a privileged job uses a trusted parser to validate a proposal, it MUST separately establish that the proposed manifests preserve the exact parser identity and the runtime dependency closure used by that job. Bind direct declarations, lock-root identity, resolved artifact and integrity, transitive dependencies, and dependency placement. Reject changed executable trust roots unless an independently reviewed trusted rule can validate them as inert data. A deliberate parser or runtime migration needs explicit trust-root review. Install only from the trusted checkout. `--ignore-scripts` does not make proposed packages safe to import.
- **Bind installer and setup inputs.** Follow the official behavior of the pinned action and package-manager revisions. Apply the [exact Node.js version-file rules](#exact-nodejs-version-file-exception) when used, including all supported precedence paths and inherited files. For the unchanged-runtime contract, require the proposed `engines.node`, `volta.node`, `devEngines.runtime` and `volta.extends` presence and values to match the trusted manifest. Apply that identity comparison to the relevant selectors and paths in every inherited runtime-selector input. The separately reviewed deliberate-migration route remains as described above. When the lock root records the selected runtime metadata, such as `engines.node`, require it to match the manifest's value. Bind or reject alternate inputs such as `npm-shrinkwrap.json` and `.npmrc`. If the contract has no reviewed semantics for npm root `overrides`, require the field to be absent on both sides. In both trusted and proposed manifests, require `devEngines` to be absent or a JSON object. Compare the proposed field's complete canonical JSON tree and presence with the trusted field, allowing object-key reordering and preserving array order. Check root `os`, `cpu`, and `libc` separately in the trusted and proposed manifests and lock roots. A present selector **MUST** be a nonempty string or a nonempty array of nonempty strings. Compare every proposed selector with its corresponding trusted selector on the same surface, including whether it is absent. Preserve array order in the exact JSON comparison. For lockfiles with the behavior observed in npm 11.7.0, require `os` and `cpu` presence and values to agree within the trusted manifest and lock-root pair and within the proposed pair. The lock root can omit `libc`. Compare the manifest and lock-root `libc` snapshots separately with their corresponding trusted values. Identify the failed selector and surface in diagnostics. Disable automatic dependency caching unless required and separately reviewed for key scope, restore, save, and provenance. [npm manifest reference](https://docs.npmjs.com/cli/v11/configuring-npm/package-json/) · [npm lockfile reference](https://docs.npmjs.com/cli/v11/configuring-npm/package-lock-json/) · [setup-node cache behavior](https://github.com/actions/setup-node/blob/949feb2413d6458794dcd2491c4babbbce0c15c1/README.md#caching-global-packages-data)
- **Test independent failure cases.** Cover direct or transitive dependency removal, identity or integrity drift, resolution shadowing, malformed or oversized data, incorrect object modes or types, precedence and configuration additions, selector addition and deletion, direct or inherited selector-value drift, inherited selector-path changes, and manifest/lock disagreement. Include a clean baseline and use independent expected results. Accept reordered `devEngines` object keys and unchanged lock-root `libc` absence where the installer permits it. Reject changes in selector presence or array order and malformed selectors, including empty strings, empty arrays, and non-string members.

When validating governed documents, capture the trusted UTC clock once. Reject a **Last Updated** date in the current or any parent revision if it exceeds that UTC date. In the event's checked Git history range, reject a commit whose committer timestamp exceeds the captured instant plus the small clock-skew allowance documented by the validator policy. Apply the allowance only to commit timestamps. Check each bound before early returns or inheritance exemptions and report the offending date or timestamp, its revision when applicable, and the maximum.

**Compliant schematic workflow.** The trusted checkout in this example supplies the three `.mjs` helpers and an exact, verified Node version file. `verify-node-runtime.mjs` checks the selected version against the running interpreter and validates the trusted install inputs before npm runs. `validate-proposed-trust-roots.mjs` verifies the event identities, fetches the exact head as objects, checks the bounded trust-root and parser contracts, and stores the proposed files only as Git objects. `validate-content-objects.mjs` reads governed files at the exact input revision as Git objects. It derives parent identities from verified commit objects and the event range from validated event data. It obtains missing required commits from the trusted repository as Git objects. It verifies parent/range identities and completeness before applying the UTC checks. It refuses missing, ambiguous or indeterminate evidence. The example accepts pushes and proposals targeting only protected `main`. Adapt both trusted event scopes to the repository. The first two helpers run before `npm ci` and depend only on trusted Node built-ins and Git. The hosted example assumes the reviewed runner environment supplies Git. Each helper that acquires Git objects **MUST** enforce the trusted repository and ref policy and reject missing or ambiguous event identities. In private repositories, scope any read credential to that helper's acquisition. Keep it out of the workspace and unavailable to unrelated steps.

Use this pattern in repositories whose reviewed workflow policy permits privileged proposed-content verification. In this template, the baseline workflow policy rejects `pull_request_target`. Enabling the schematic requires a separately reviewed policy extension.

```yaml
name: Validate proposed documents

on:
  push:
    branches:
      - main
  pull_request_target:
    branches:
      - main

permissions:
  contents: read

jobs:
  validate:
    runs-on: ubuntu-latest
    permissions:
      contents: read
    steps:
      - name: Check out trusted event revision
        uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          ref: ${{ github.sha }}
          persist-credentials: false
      - name: Set up the trusted Node.js runtime
        uses: actions/setup-node@949feb2413d6458794dcd2491c4babbbce0c15c1 # v7.1.0
        with:
          node-version-file: package.json
          package-manager-cache: false
      - name: Verify the trusted runtime and install inputs
        run: node .github/scripts/verify-node-runtime.mjs
      - name: Verify proposed executable trust roots without checkout
        if: github.event_name == 'pull_request_target'
        env:
          TRUSTED_REVISION: ${{ github.sha }}
          PROPOSED_REVISION: ${{ github.event.pull_request.head.sha }}
          PULL_REQUEST_NUMBER: ${{ github.event.pull_request.number }}
        run: node .github/scripts/validate-proposed-trust-roots.mjs
      - name: Install trusted parser dependencies
        run: npm ci --ignore-scripts --no-audit --no-fund
      - name: Validate pushed document objects
        if: github.event_name == 'push'
        env:
          INPUT_REVISION: ${{ github.sha }}
        run: node .github/scripts/validate-content-objects.mjs
      - name: Validate proposed document objects
        if: github.event_name == 'pull_request_target'
        env:
          INPUT_REVISION: ${{ github.event.pull_request.head.sha }}
        run: node .github/scripts/validate-content-objects.mjs
```

**Non-compliant workflow patterns.** Checking out the proposed head in the privileged job crosses the execution boundary. Replacing trusted manifests with proposed ones and running `npm ci` crosses it even with lifecycle scripts disabled. Validating documents with a base parser alone fails to verify that the proposed dependency graph preserves it. Covering only `package-lock.json` leaves alternate lock and project configuration inputs outside the check. An ordinary read-only `pull_request` job can test the proposed installation for defense in depth. Isolate its credentials and keep its caches and outputs outside privileged workflow inputs.

### Privileged verification of proposed changes

When a workflow uses privileged events or credentials to validate proposed policy, instructions, configuration, or artifacts, it MUST execute verifier code from a verified trusted base. Proposed files and supporting artifacts MUST remain bounded inert data. Do not check out and execute proposed scripts, install proposed dependencies, or let the candidate define its own acceptance oracle in that privileged context. This rule does not require adding a privileged workflow to a repository that has none.

Privileged context includes repository write authority, deployment or signing secrets, elevated base-context events, or other authority beyond ordinary read-only candidate CI. Read-only checkout credentials MUST NOT persist into candidate hook execution. An unprivileged fix preview MAY run proposed hooks and publish untrusted proposed data with configured output limits for local review. Its workflow wrapper MUST NOT commit, push, or feed its artifacts automatically to privileged code. Capture size and provenance checks on the same runner MUST NOT be treated as independent guarantees against candidate hooks. Such artifacts are untrusted proposals, not acceptance evidence. A candidate-owned workflow cannot make later changes to its own permissions tamper-proof; preserve the explicit security review boundary.

Such a verifier MUST cover every relevant event and determine applicability from a complete trusted change enumeration. Platform path filters and bounded changed-file responses alone MUST NOT gate security verification: a relevant file outside the returned window can otherwise escape the check. Fail closed when completeness or the trusted base cannot be established; do not label an unobserved or skipped security gate successful.

Before extraction or parsing, the verifier MUST bind each allowed input to its exact Git tree path, entry mode, object type, blob identity, byte limit, and accepted encoding. For ordinary data require mode `100644`; permit `100755` only for an explicitly executable role. Reject symbolic-link mode `120000` and gitlink mode `160000`. A Git blob type alone does not reject a symlink. Filesystem permissions and symlink checks are separate controls and do not establish the Git tree entry mode.

When a trusted verifier needs parser dependencies, it MUST verify the trusted package manifest and lockfile closure, including alternate lockfiles such as `npm-shrinkwrap.json` and relevant package-manager configuration such as `.npmrc`, before installation. Disabling lifecycle scripts does not make a proposed dependency safe: importing it can execute code. Use only the trusted dependency closure; reject unexpected overrides or inputs.

Security validation MUST include positive, negative, and targeted mutation cases with independent expected outcomes. A mutation that removes a security assertion must make the suite fail. Do not derive the expected answer only from the same production predicate being tested. Record native command failures and distinguish a missing or skipped check from a pass.

## Definition of Done for YAML Changes

A YAML change is "done" when **all** of the following are true:

- The file follows the formatting rules above (2-space indentation, no tabs, block style by default, no trailing whitespace, single trailing newline).
- All scalars that need quoting per "Quoting Rules" are quoted; all version pins are quoted.
- All booleans are lowercase `true` / `false`; no `yes`/`no`/`on`/`off` as boolean values.
- The conservative subset is respected (no anchors, aliases, merge keys, custom tags, multi-document files, or flow style except where necessary and justified).
- Comments explain **why**, not **what**; behavior is not documented only in comments.
- Each GitHub Actions `push` trigger with a path filter defines its branch and tag intent explicitly. Any restrictions on tag pushes use ref filters.
- The repository's configured YAML syntax and style validators pass.
- Any schema or ecosystem validator wired into pre-commit or CI passes for the affected files (for example, `actionlint` for GitHub Actions workflow files, `check-jsonschema` for schema-backed YAML covered by an active hook). When no such validator is wired up for the file family being changed, authors **SHOULD** run the applicable validator locally before committing. For Azure Pipelines YAML, service-backed validation through Azure DevOps Services pipeline creation, queued runs, or Azure Repos branch-policy build validation should be recorded when it cannot be performed in the current task.
- When pre-commit is retained, its hooks pass locally (`pre-commit run --all-files`) and in the repository's configured CI.
- No secrets are committed; GitHub Actions workflows declare least-privilege `permissions:`.
- Privileged GitHub Actions verification inventories executable trust roots, validates proposed inputs as bounded Git objects, and has passing positive, negative, and targeted mutation tests for that boundary.
