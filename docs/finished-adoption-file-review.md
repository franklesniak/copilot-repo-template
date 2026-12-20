<!-- markdownlint-disable MD013 -->
# Review required files in a finished adoption

- **Status:** Active
- **Owner:** Repository Maintainers
- **Last Updated:** 2026-12-20
- **Scope:** Review of repository files that retained template instructions require in an affected first-adoption or sync profile. Applies before declaring that profile complete.
- **Related:** [Issue #1156](https://github.com/franklesniak/copilot-repo-template/issues/1156)

## Select and identify the result

Use the independently identified immutable revision of the finished downstream repository, or the exact authorized fixture used to represent it. Record its identity and complete supported module selection, including prerequisites. Identify the downstream result separately from the upstream template source revision and, when a marker is retained, its reviewed upstream commit. Use the specific fixture or result for every observation in one case.

Review retained template text that tells readers or tools to use a repository file. This includes operative prose, configuration, comments, forms, setup scripts, and hooks, including retained module blocks. For each active instruction, record its source path and span, the exact required file, the instruction's applicability condition, the matching mapping in the retained manifest or the manifest at the identified upstream source revision, or another guaranteed provider, and the known owner of the instruction or remediation. Record the target owner separately when it differs or when the owner is unknown.

## Verify availability and applicability

Independently observe the target's safe file state under the finished repository's root. A retained mapping establishes ownership or expected delivery. A Git index entry establishes recorded state. Neither substitutes for actual presence. Distinguish a missing file from a path whose safety, accessibility, identity, applicability, or ownership cannot be established. Do not follow an unsafe path to obtain evidence.

| Observation in the selected profile | Review result |
| --- | --- |
| A mapped required file is present as a safe, usable file in the finished result. | Record the provider and independent file observation. |
| An active instruction requires a mapped file, and the path is absent from the working tree. | Report the missing mapped file even when the index lists it. |
| An active instruction presents a file as guaranteed, and no provider guarantees it in this profile. | Report the missing provider even if an adopter has independently supplied the file. |
| The instruction truthfully applies only when the adopter supplies a file, and the observed path and owner support that condition. | Keep the conditional reference. Review any separate instruction that still presents the file as required. |
| The path is unsafe or unavailable, or its owner or applicability remains uncertain. | Record the reason and route the unresolved fact or action for manual review. Preserve any separate finding the evidence already establishes. |

Preserve accurate inactive conditions, historical upstream links, descriptive mentions, and ordinary adopter-owned tests that introduce no retained template requirement. A module-specific test or cross-module helper needs its applicable condition and retained provider verified like any other active dependency. For a workflow reference, verify both its exact workflow mapping and the complete applicable condition of the matching source block. Observe the retained workflow and any required target independently in the same finished profile. When an instruction's condition includes a profile that omits a required workflow or step prerequisite, report the inaccurate condition and identify the lost provider or target it causes.

## Dispose of findings

For a confirmed finding, identify the governing requirement, missing or inconsistent evidence, and known owner. When a source assigns responsibility differently from independently established ownership, record the discrepancy for manual review. Use an actually retained provider or revise the instruction to state its true applicability. Identify protected text for manual review and obtain specific authorization before editing it. Apply the changed file's applicable Version and Last Updated rules to an authorized edit. Propose automatic edits only for known-owned, non-protected references.

Choose an existing verified check during a review when it proves the same fact, and record its applicable input and scope.

When validating this written rule or a material change to it, record expected fixture classifications before applying the rule. Verify them against the independent fixture evidence. For each relevant check, show a passing counterpart and a negative case that catches removal of that check.
