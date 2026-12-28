---
applyTo: "**/*.js,**/*.mjs,**/*.cjs"
description: "Standards for Node.js repository check scripts and their tests."
---

<!-- markdownlint-disable MD013 -->

# JavaScript Writing Style

**Version:** 1.0.20261201.0

## Metadata

- **Status:** Active
- **Owner:** Repository Maintainers
- **Last Updated:** 2026-12-01
- **Scope:** These rules apply to Node.js scripts that check repository files and report a result, and to the tests of those scripts.

See [Shared Review Governance](../copilot-instructions.md#shared-review-governance) for the existing failure-truth test rule.

## Text parsing

When a script parses or rewrites text, its tests MUST exercise through the same call path as a real run each distinct input form that can change the script's result. Include forms distinguished by its own rules (such as sentence ends, abbreviations, number placeholders and web addresses) and relevant forms accepted by a tool whose behavior it follows (such as markdown-it, markdownlint, a YAML parser or Git). Group equivalent inputs by behavior. Consider LF, CRLF and lone CR, closing quotations or parentheses after a full stop, punctuation after a web address, nested block quotes and an escaped backslash at the end of a line where relevant.

**`node:test` example**

Invoke the checker on equivalent LF, CRLF and lone-CR fixtures containing a known violation and assert the expected finding in each.

## Exact matching

A script MUST recognize words and abbreviations as whole tokens with boundaries on both sides according to the documented token syntax. It MUST read fields and markers only in the documented location and accept a value only when the entire value matches the documented form. A list of known-bad values MAY supplement that check. A valid substring is insufficient.

**`node:test` example**

Through the checker, distinguish the abbreviation `al.` from the suffix in `manual.`, ignore marker text in a fenced example when only a header marker is valid, and reject a placeholder sentence containing an otherwise valid decision-link fragment.

## Git paths

A script that consumes Git path lists MUST request NUL-terminated paths with `-z` and split on NUL. When local checks must predict CI, they MUST cover the files CI selects plus in-scope untracked files Git does not ignore. A non-Git enumerator MUST honor Git's ignore semantics for untracked candidates while retaining in-scope tracked files. To decide whether the exact spelling of a path belongs to the tracked input set, the script MUST compare names from the relevant Git source (index for proposed/staged membership, tree for a specified revision), without case folding, using a NUL-capable listing for that source. Filesystem existence cannot establish this membership. When a check also requires working-tree contents, the script MUST separately read the selected input and handle failure under rule 4.

**`node:test` example**

Use a temporary Git repo, exercising an untracked nonignored file, an ignored file retained on disk after index removal, a reference with different letter case from the indexed name, and an in-scope filename containing a space. Where the platform permits it, a filename with a newline distinguishes NUL records from line splitting.

## Fail closed

The script MUST stop with a nonzero exit code and a message identifying the affected input or check when required input is missing, empty, partial, malformed or unreadable, when an optional input exists but cannot be read or parsed, when a named input would be skipped, or when a requested check cannot run. Such input MUST NOT count as approval or success. A run that did not finish, or covered only some files or checks, MUST NOT write stored state such as a baseline.

**`node:test` example**

Run with a malformed existing optional config and assert diagnostic, nonzero status and unchanged stored state. Run an otherwise valid subset and assert that the stored full baseline stays byte-identical. A deliberate valid subset need not fail solely because it is a subset.

## Documented checks

When documentation says a script checks a rule, a test MUST fail if the script stops checking that rule.

**`node:test` example**

Invoke the documented command on a fixture violating only the claimed nested Markdown line-break rule and assert the diagnostic or failure attributable to that rule. Disabling the relevant check must make the test fail. This illustrates a prospective claim and does not assert that the shipped checker enforces it.

## One-way limits

When a stored limit may only decrease, its tests MUST exercise attempts to add an entry, raise an existing value, or set a value above what the checker measures. For versioned state they MUST also exercise lowering a version in one change and raising it again in a later change to evade the limit.

**`node:test` example**

Start from a known baseline, test each applicable operation against an independently specified ceiling and verify no sequence can authorize an increase. An already excessive value can remain unchanged numerically and still exceed what the checker measures.
