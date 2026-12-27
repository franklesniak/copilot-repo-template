<!-- markdownlint-disable MD013 -->
# Static Instruction Enforcement

## Metadata

- **Status:** Active
- **Owner:** Repository Maintainers
- **Last Updated:** 2026-12-27
- **Scope:** Optional static instruction checks, applicability, local declarations, and migration.
- **Related:** [Repository instructions](../.github/copilot-instructions.md)

Select `agent-instructions` and `instruction-enforcement` to retain the checker, protected local profile and reviewed catalog. Select each desired agent module explicitly: `agent-copilot`, `agent-codex`, `agent-claude`, `agent-cursor`, `agent-gemini`, or `agent-hermes`. The language modules independently control their instruction contracts. Selecting only `agent-instructions` retains shared guidance; omitting enforcement is an explicit **policy-only** choice without the standalone validation runtime.

The [owner request contract](../.github/copilot-instructions.md#owner-decisions-and-authorization-requests) applies wherever the shared instructions are retained. With enforcement selected, marker and standalone modes check the approved clauses, sections, and retained platform references. Use actual decision and review records to verify plausible evidence, authority, and the answers an owner supplied.

| Selected modules | Execution route |
| --- | --- |
| Instructions, enforcement, baseline | `pre-commit run validate-instruction-profile --all-files` |
| Instructions, enforcement, GitHub Actions | Dedicated Instruction Contracts workflow |
| Instructions, enforcement, Azure Pipelines | Dedicated instruction-contracts pipeline, registered through Azure DevOps Services |
| Instructions, enforcement, both hosts | Both dedicated routes |
| Instructions, enforcement, no baseline or host | Invalid; select a runner or choose policy-only |
| Enforcement without instructions | Invalid |

The optional Python **project** module is never required. Baseline reuses pre-commit's Python environment; each dedicated host route installs Python, PyYAML and jsonschema. GitHub is the default host, and Azure is optional additive support. Azure YAML parsing locally does not establish service-backed pipeline or branch-policy validation.

For GitHub branch protection or rulesets, select the **Instruction Contracts** job check after it has run successfully. Its job name distinguishes it from **Workflow Security**. Existing rulesets that required the previous `validate` check need an owner to select the intended named checks; updating workflow files does not update repository settings.

## Explicit modes

Run `python .github/scripts/validate_instruction_profile.py` after installing its declared PyYAML and jsonschema dependencies. Missing, malformed or contradictory applicability data fails with a nonzero exit. Filesystem errors while resolving the default or explicitly supplied repository root also fail with a concise diagnostic that omits the exception's filename fields.

The direct profile command reports missing startup `yaml` (from PyYAML) with a one-line error. Other failures while importing `yaml` retain their original exceptions and tracebacks with caller and dependency context notes. Startup library imports remain unchanged. Required schema validation loads `jsonschema` and its used `referencing` companions together, then checks support for the `registry` keyword before validating a schema. A failed required import or unavailable feature raises the caller's domain error, which command boundaries report as one error line. The original import failure remains available to programmatic callers as the cause, with its notes and traceback. Diagnostics distinguish a missing import from a failed load. If the requirement is already installed, inspect the active environment for a broken or shadowed dependency.

The one-line required-dependency diagnostics give the version and recovery guidance. When Python reports its executable path, the error includes an installation command for that interpreter and names the shell. Commands labelled `PowerShell (FullLanguage)` require that language mode; a restricted session can reject them. If the path is unavailable, select a verified absolute Python path for the same environment. Relaunch validation with that path to obtain a complete command, or pass the quoted argument suffix to that interpreter. For an externally managed interpreter, create a virtual environment. Use that environment's Python for installation and validation. Pre-commit hook environments are separate.

The shared loaders reject repeated explicit YAML mapping keys and JSON object names before schema validation, including nested mappings and objects. For example, two `modules` keys fail instead of silently retaining the second selection. Supported safe YAML aliases and merge overrides remain valid: an explicit key may override a value inherited from a merge. The same parsers check YAML and JSON argument files supplied to the materializer before adoption.

The temporary merge compatibility layer supports PyYAML 6.0.4 and 6.0.5. A mapping may inherit from other mappings through an acyclic chain of merge keys; the first source retains precedence even when sources share an aliased key node. The readers reject malformed original merge sources and report a marked YAML error for a recursive merge dependency anywhere in the composed document. Ordinary aliases and quoted literal `<<` keys keep their meaning. Ambient 6.0.3 uses its existing loader. With an unverified PyYAML version, use explicit mappings or the declared runtime. Adopting 6.0.5 retains this layer; [issue #961](https://github.com/franklesniak/copilot-repo-template/issues/961) tracks its separate retirement.

Repository-owned YAML readers limit colon-separated base-60 integers to 1000 places before numeric construction, matching the limit in [PyYAML 6.0.5](https://github.com/yaml/pyyaml/releases/tag/6.0.5). This covers shared strict, profile and permissive readers, standalone placeholder loading, workflow policy parsing, optional hook inspection and generated-marker validation. The integer bound preserves the installed constructor's other scalar branches and each caller's error handling. When retained, generated-marker validation and optional hook inspection also use the temporary merge policy described above; hook inspection returns `False` for a marked YAML refusal. The constructor registrations are loader-local and leave global PyYAML behavior unchanged. The two independent standalone copies have a parity check against shared support.

The placeholder example validator can also suggest a pre-commit hook when jsonschema is missing. Its optional check accepts duplicate keys and uses a local copy of the bounded merge code on PyYAML 6.0.4 and 6.0.5. This keeps the check available without the instruction checker. Tests compare the copy with the shared code. The installed pre-commit command can resolve merges differently. If it skips the hook or reads different settings, use the installation command for the interpreter that reported the error.

Repository dependency declarations select PyYAML 6.0.5. The local integer guard remains for supported ambient 6.0.3/6.0.4 readers until equivalent upstream coverage is separately qualified for removal. Those older distributions remain affected outside the guarded readers; a local constructor does not harden unrelated third-party loading. [Issue #1213](https://github.com/franklesniak/copilot-repo-template/issues/1213) records the guard boundary, [#951](https://github.com/franklesniak/copilot-repo-template/issues/951) owns dependency adoption and [#961](https://github.com/franklesniak/copilot-repo-template/issues/961) owns later merge-layer retirement.

Instruction profile and catalog schemas permit fragment references within the supplied schema, such as `#/$defs/module`, and reject nonfragment `$ref` and `$dynamicRef` declarations even in unused schema branches. Schema resolution performs no file or network retrieval. Reference-looking keys inside annotation data remain data. An unresolved local fragment fails with a schema-resolution diagnostic rather than an uncaught traceback.

Protected-guide section and reference obligations share one `(path, key)` identity space. A catalog cannot reuse that pair across obligation types, even when their target modules differ or neither obligation currently fails. The same key on different source paths remains valid. This prevents one marker waiver from silently covering two different obligations; standalone exceptions retain their distinct section and reference anchors.

- **Marker mode:** `.github/instruction-profile.yml` contains `version: 1`, `mode: marker` and an explicit `context`: `upstream-template` in the source template, or `downstream` after adoption. The downstream context requires its marker; absence never falls back to upstream applicability. The marker-aware adapter remains authoritative for retained modules, protected decisions, local ownership and waivers. The upstream template validates every catalog obligation; a downstream marker uses its explicit selection.
- **Standalone mode:** the protected profile contains `version: 1`, `mode: standalone`, explicit `modules` and `exceptions` lists. It reads the protected `.github/instruction-contracts.yml` catalog and its standalone schema. Its validation engine and bounded helpers live under `.github/scripts/`; the standalone check runs after sync-support files have been physically removed.

Do not activate both modes. Standalone checks the marker path's spelling and refuses linked input components before checking for a conflicting marker. When the selected root has its own Git index, the spelling check queries that index first. Standalone never reads or requires the marker, and removing all support files does not prevent validation. The marker adapter rejects a standalone profile, and a standalone profile cannot select sync support. When changing modes, use reviewed materialization and resolve protected-file decisions before applying the resulting candidate.

Relative-link checks recognize multiline labels and titles, including reference definitions whose destination starts on the next line. An escaped exclamation mark before a link does not turn it into an image: `\![Guide](target.md)` checks the link, while `![Image](target.md)` remains an image. They preserve the opening line number and do not combine fragments across fenced examples or blank lines. This is bounded target extraction for static checks, not a complete Markdown renderer.

Relative links in indented code blocks are literal examples. Code indentation is measured within quote and list containers; indentation that continues an open paragraph remains live. Tabs use structural column stops without changing the reported destination. For embedded Markdown in YAML, structural YAML indentation keeps its existing live-link behavior.

An empty list marker, such as a lone `-`, retains its continuation margin without causing an index error. A following blank line ends that empty item while preserving established outer containers. Subsequent indentation is measured against those remaining containers. A single-dash setext underline after paragraph text forms a heading without adding a list margin; links in the heading remain checked, while following indented code remains literal.

Raw HTML blocks, including comments, contain literal examples rather than Markdown links. Inline HTML tokens also keep their contents literal, such as a link-shaped string inside a tag attribute; ordinary text between inline tags remains live. HTML inside a link label does not supply label brackets. Fences inside raw HTML do not hide links after that HTML block ends. Destinations and titles retain their own syntax and original spelling. Embedded YAML keeps its existing fence context rather than treating the entire file as a Markdown document.

Matched code spans inside an inline link label do not supply label brackets. For example, ``[a `]`](target.md)`` still checks `target.md`; the bracket inside code does not end the label. Link-shaped text wholly inside a code span is literal and produces no target. Unmatched backticks remain literal. Destinations, titles and reference-definition labels retain their own syntax, so a backtick in those components does not hide a later link.

When an ordinary link label contains another live link, the inner link wins: `[outer [Guide](inner.md)](outer.md)` checks `inner.md`, while the outer destination is literal text. Image descriptions remain non-anchor text, including links inside their descriptions; an image inside a real link does not hide that enclosing link. Recognized full, collapsed and shortcut reference links also affect enclosing link activity. Genuine reference-definition destinations remain part of the target inventory even when unused, without adding duplicate targets at each reference use. Definition-shaped text cannot interrupt an open paragraph. For example, `[Guide]` immediately followed by `[Guide]: target.md` on the next line, without a blank line, supplies no definition target. Real inline links in that paragraph remain checked.

Before comparing a destination with a catalog path, the checker decodes Markdown punctuation escapes and valid character references in one pass. For example, `target\.md` and `target&#46;md` both compare as `target.md`. Replacements are not decoded again, and ordinary URL percent decoding follows afterward. Reports and exception anchors keep the exact original destination spelling; equivalent rendered paths do not share an exception automatically.

## Claude import reports

The validator reads each applicable cataloged `CLAUDE.md` as strict UTF-8 and checks its active import references without opening the referenced files. The inclusive 1 MiB input limit counts bytes before decoding. A larger file fails validation before parsing.

The legacy pass retains its findings and their original target spelling. A second pass models the Markdown traversal measured in Claude Code 2.1.268. Marked 15.0.6 with GFM disabled matched the selected loader on the tested inputs. The historical comparison used Marked 15.0.3.

The second pass adds findings only on lines with no legacy report. Recheck a line after fixing its legacy findings to see any remaining loader-only targets. Reports give one-based original source lines without columns. CRLF advances one line and a bare CR does not advance the reported line. Recognized frontmatter is removed from the second pass's view while preserving the original LF count. The legacy pass still reads those original rows. Corrected legacy parsing and the additional loader pass can surface findings in files that previously passed validation.

The validator gives the second pass up to 64 nested levels and 16,777,216 weighted work units per file across block and inline traversal. These allowances apply independently of the input byte limit. Charges measure UTF-16 source units, indexed spans, or operations, depending on the traversal step. Document structure affects the work spent within the same file size. A file within the byte limit can still exhaust the parser allowance during inline work. At either Markdown parsing limit the validator gives an advisory warning with the affected path and the limit reason. The fallback then looks for import candidates on each original LF-delimited row. It applies the same target and exact-command filter as the second pass without interpreting Markdown structure or removing frontmatter. The fallback can report references inside literal examples and can miss loader-only candidates that depend on Markdown token boundaries.

## Raw HTML in checked instruction files

Both marker and standalone validation check the original Markdown in each
present, applicable instruction-contract file. This includes files that require
only headings or phrases. The check uses the pinned cmark-gfm authoring grammar
and runs in both phrase modes without importing the optional renderer.

Markdown formatting, ordinary less-than text, escaped markup, and literal code
examples remain available. Qualifying HTML comments may contain editorial or
template markers. Other raw HTML and malformed HTML comments produce an error
with the original file, physical line, one-based character column, and a short
preview. Use ordinary Markdown for visible formatting or place illustrative
HTML in a code span or fenced code block. Repair a malformed comment before
rechecking the file.

An anchor waiver or a standalone exception cannot clear an authoring finding.
A rendered phrase hit cannot clear it either. The report preserves the
independent heading, phrase and section outcomes.

The authoring check excludes a complete leading metadata block. It gives the closing three hyphens priority and accepts a closing three-dot line when the hyphen closure is absent. The rendered fallback excludes the same block and preserves the original body coordinates. The structural path keeps its existing reader and phrase results.

This template update adds the file-wide authoring check in both phrase modes. An existing file can pass its required anchors and still produce an authoring finding. Run the validator after the upgrade with the retained profile and its matching marker context. The validator rejects contradictory profile and marker selections.

## Optional rendered phrases

The repository selects required-phrase matching in the protected `.github/instruction-profile.yml` for both marker and standalone profiles. Omission selects `structural`. To opt in, add this top-level field to your existing version 1 profile.

```yaml
required_phrase_mode: rendered
```

The field accepts the exact strings `structural` and `rendered`. Upgrade the profile schema, validators, and runner setup together before adding the field. Older readers reject even an explicit `structural` value because their schema does not declare the field. Materialization preserves an existing explicit local selection through migration.

Rendered mode first checks the optional runtime. Each applicable phrase that passes the structural check remains satisfied. For other phrases, the checker compares the exact literal in the eligible original source and rendered text of the same content unit. For example, `[garden notes](garden.md)` can satisfy `garden notes` in rendered mode. A matching phrase found only in a link title fails. Required-heading and required-section checks still use their own inputs. Ambiguous source positions and unavailable prerequisites produce explicit validation errors.

The renderer checks the HTML byte size before parsing. The validator counts HTML nodes before construction and checks the retained tree again before matching phrases. The construction allowance includes three internal nodes for the pinned fragment parser. Exceeding either node limit produces a rendered-evidence error.

### Install the optional runtime

Use CPython 3.14 for the rendered route. Install the existing validator dependencies and these pinned packages in the interpreter that runs validation. The checker verifies cmarkgfm 2025.10.22, its loaded native cmark-gfm 0.29.0.gfm.13, and html5lib 1.1.

```text
python -m pip install cmarkgfm==2025.10.22 html5lib==1.1
python .github/scripts/validate_instruction_profile.py
```

Pre-commit isolates its hook environments. In `.pre-commit-config.yaml`, set `language_version: python3.14` on the existing `validate-instruction-profile` hook and append `cmarkgfm==2025.10.22` and `html5lib==1.1` to its `additional_dependencies`. Apply the same additions to the retained `validate-instruction-contracts-upstream` and `validate-instruction-contracts-downstream` hooks when sync support is present. Use the configured hook after updating those entries.

```text
pre-commit run validate-instruction-profile --all-files
```

The dedicated GitHub Actions and Azure Pipelines routes read the validated profile on CPython 3.14. They install the two additional packages for `rendered` and then run the same validator. The data checks and aggregate pre-commit gate use the repository's hook configuration. Keep the Azure Data CI Python version at 3.14 when enabling rendered hooks there. Install the same pins in the interpreter used for direct downstream validation or migration when it reads a rendered profile.

### Verify the reference comparisons

Template maintainers can run the designated comparison suite from the upstream checkout on CPython 3.14 with pytest, the normal validation dependencies, and the two pinned reference packages installed.

```text
python -m tests.instruction_rendered_reference --evidence ../rendered-reference-evidence.json
```

The suite checks the test definitions, actual collection, and each required test's setup, call, teardown, and recorded evidence. It fails if a required case is missing or skipped. Evidence includes the checked revision and file digests, parser identities, executed command, platform, and outcomes. The dependency-free tests run separately from this command.

The evidence records the Git commit, committed tree, whether the checkout was dirty, and which standard streams were attached to a terminal. The recorder observes registered contexts that reach its helper. Pre-registration and unobserved lookups are outside its evidence. A cached lookup records cache state at the time of access. The child controls record their own reached attempts with child process identities. The parent records the invocation and observed exit and output. Preserve this attribution when comparing runs, and keep platform or hosted coverage pending until observed.

## Local exceptions and migration

Retained instructions use the [shared decision process](../.github/decision-making-process.md) and [configured stakeholder needs](../.github/decision-making-stakeholders.md). Both enforcement modes check the roster's required headings and live tables. The table rule covers the Stakeholders section and its lower-level groups. Each live table needs data and exact `ID`, `Stakeholder`, and `What they need` headers. Required cells need values and IDs must be unique across groups. Adopters can add local groups, rows, and columns.

An explicit roster `SKIP` selects the existing valid file. The materializer checks this selection before writing in marker, standalone, and policy-only adoption. When enforcement is selected, the effective catalog for that mode must retain the roster checks. Review the actual selection when carrying forward a local catalog. Policy-only operation keeps the decision and reading rules without an installed enforcement profile or checker.

Each standalone exception names one exact `path`, one exact reported `anchor`, the file's `content_sha256`, a `reason`, and an `authorization_basis` declaration. The content digest is SHA-256 over strict UTF-8 text with CRLF/CR normalized to LF. `file:absent` uses the literal digest `absent`. Paths cannot name directories or traversal. An unrelated content edit invalidates the declaration; one exception cannot excuse another file or anchor. Active Claude imports and tracked local memory remain failures and cannot be excepted.

Every applied exception is reported. A schema-valid declaration is auditable local data, **not independent proof of owner authorization**. Owner approval remains an external repository process. Candidate-owned static checks cannot establish human permission, arbitrary natural-language compliance, future agent behavior, or resistance to an attacker editing the checker and its catalog together.

Initial materialization renders the explicit selected profile. Removing sync support translates relevant anchor/removal declarations to exact local exceptions and scopes stale-section waivers to observed content. It preserves source decisions as migration evidence without treating their historical authority as a new grant. Review the protected profile candidate and any reported failure before removing the old support paths. Reintroducing sync with local declarations requires explicitly translating them back to reviewed marker decisions first; the tool refuses an implicit loss of declarations.

Before changing downstream files, materialization checks that the selected enforcement profile, runtime and mode-specific schemas and catalog are regular files. `SKIP` therefore requires existing local files. A skipped profile must match the requested mode. Standalone mode requires the same module set; marker mode requires `downstream` context. These checks reject missing inputs and conflicting applicability before target writes. Review the preserved profile or requested selection before retrying. Valid local bytes and declarations remain owner-controlled; these checks do not validate every preserved runtime file's contents.

Standalone migration uses the catalog selected for installation, including a locally preserved catalog. When retaining a local catalog or explicitly skipping a standalone profile, materialization checks catalog obligations against the selected guide content and effective profile exceptions before changing downstream files. A skipped profile supplies its own exceptions; it cannot borrow declarations from a discarded profile candidate, even when taking the catalog. An effective profile in another mode requires review before migration proceeds. Compatible local catalogs and skipped profiles remain unchanged. Incompatible combinations fail before installation, using the tool's reviewed schemas. Catalog semantic errors produce controlled failure diagnostics rather than uncaught tracebacks.

An explicit applicable `REMOVE-LOCAL` decision records a removal; materialization does not delete the local file. Standalone migration requires that removal to be completed before treating the selected content as absent. If the target file remains, migration fails before changing downstream files. When the target is already absent, a matching original `file:absent` declaration keeps its digest and rationale; other content-bound declarations cannot be renewed to excuse the removal. No stale-section or reference exception is generated for the absent file.

Newly migrated waivers follow the file selection: protected files use their explicit protected decisions, and other files use the most specific matching local override. `TAKE` uses the staged candidate when present, and `SKIP` uses the preserved local content. Section or reference waivers produce exceptions only for failures in that selected content. An applicable direct instruction waiver must also match a current failure for either selection. If its anchor no longer fails, migration rejects the conflicting waiver before writing the profile. Review or remove that waiver explicitly before retrying.

Existing standalone exceptions retain their original content hashes; changing the selected content does not silently renew them. Migration rejects an applicable retained exception before writing the profile when its original hash or failure anchor does not match the selected content. For example, `TAKE` of a changed guide requires review of its old exception even when the same anchor still fails. Review or remove the incompatible declaration explicitly, then rerun materialization. Declarations for excluded module scopes still retire into the recorded source decisions.

Repeated materialization preserves identical content and surfaces changed protected local profiles through ordinary protected-file reconciliation. Later module removal uses the same reviewed cleanup: remove the owned runtime, schemas, hooks, host routes and references together. When the repository retains `.template-sync/marker.yml` after the change, make the applicable marker record updates in the same change. Apply the protected-file rule to each protected file that the cleanup changes or removes. Follow the local Template Sync Marker Records subsection when available. Otherwise, use the [upstream subsection](https://github.com/franklesniak/copilot-repo-template/blob/HEAD/.github/copilot-instructions.md#template-sync-marker-records). If the marker after the change has a `last_reviewed_template_commit` that contains the subsection, replace `HEAD` in the link with that commit. A legacy selection that predates per-agent modules must explicitly select the agents to retain before cleanup; no agent deletion should be inferred from the new taxonomy.

The standalone catalog is seeded from the reviewed template obligations. Template maintainers update that seed with the marker catalog and test their equality. Downstream owners control their retained protected profile/catalog; weakening that catalog is a governance change requiring explicit authorization.
