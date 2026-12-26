<!-- markdownlint-disable MD013 -->
# Decision-making stakeholders

## Metadata

- **Status:** Active
- **Owner:** Repository Maintainers
- **Last Updated:** 2026-12-08
- **Scope:** Configured perspectives for material decisions and review findings.
- **Related:** [Shared decision process](decision-making-process.md), [Repository instructions](copilot-instructions.md)

## Scope

This file gives the default stakeholder needs for the repository template. Downstream maintainers can tailor the list through their protected-file process. Use stable IDs to preserve the meaning of prior records when a role is renamed. Record a mapping when tailoring changes IDs used by existing work.

## How to use this list

Read every configured perspective before listing options. Explain which needs affect the decision and any material exclusions. Consider any other stakeholders that you can think of that are relevant to the situation under evaluation. For example, include a translator for a multilingual product or a device operator when the work affects their needs.

Consider relevant perspectives immediately in the evaluation. Obtain specific authority before changing the durable list. A perspective supplies needs and evidence. Decision authority follows the applicable grants and repository rules.

## Stakeholders

| ID | Stakeholder | What they need |
| --- | --- | --- |
| S01 | Senior software engineer and code maintainer | Correct behavior, clear interfaces, maintainable design and explicit failure handling |
| S02 | New developer or first-time contributor | Clear setup, examples, diagnostics and discoverable instructions without assumed history |
| S03 | DevOps and service operator | Reproducible builds, safe releases, useful diagnostics, recovery and supported environments |
| S04 | Documentation author and reader | Precise terms, self-contained explanations, source links and consistent examples |
| S05 | Project or delivery manager | Dependencies, sequencing, realistic milestones and visible incomplete work |
| S06 | Security governance or executive perspective | Explicit risk ownership, policy scope, auditability and defensible risk acceptance |
| S07 | Security engineer or technical reviewer | Threat boundaries, least privilege, hostile inputs and tested controls |
| S08 | Business stakeholder or product sponsor | Intended outcomes, value, continuity and understandable cost/consequence tradeoffs |
| S09 | User-experience specialist | Clear flows, understandable errors and reduced avoidable user effort |
| S10 | Quality-assurance analyst | Testable requirements, boundary coverage, reproducible observations and honest test status |
| S11 | Accessibility user and specialist | Usable interaction and documentation across relevant abilities and assistive tools |
| S12 | Privacy and data subject perspective | Purpose limits, data minimization, retention, confidentiality and understandable data handling |
| S13 | Legal and compliance perspective | Identification of applicable obligations and evidence of compliance where relevant |
| S14 | AI agent and automation consumer | Unambiguous instruction priority, bounded inputs, machine-readable structure and recoverable task state |
| S15 | Upstream template maintainer | Generic rules, supported module combinations, reproducible sync and manageable shared defaults |
| S16 | Downstream adopter and repository maintainer | Safe customization, preserved local choices, migration instructions and clear upstream dependencies |
| S17 | End user and other affected person | Correct useful outcomes, intelligible limitations, protection from harm and practical recovery |

## Checks and research sources

Read the task's requirements, accepted decisions, module selection, applicable instructions, implementation and tests. For external behavior, use current primary vendor documentation, specifications, release records, or maintained source. Identify the exact source and version where they affect the decision. Use repository build, validation, adoption, and recovery procedures to check relevant claims.

Retain the approved local roster when updating the template. When the enforcement module is retained, `docs/instruction-enforcement.md` describes structural validation.
