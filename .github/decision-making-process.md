<!-- markdownlint-disable MD013 -->
# Shared decision-making process

## Metadata

- **Status:** Active
- **Owner:** Repository Maintainers
- **Last Updated:** 2026-12-08
- **Scope:** Evaluation, selection, independent scrutiny, and implementation of material findings.
- **Related:** [Repository instructions](copilot-instructions.md), [Configured stakeholder needs](decision-making-stakeholders.md)

Apply this process under [Shared Review Governance](copilot-instructions.md#shared-review-governance). Use [Owner decisions and authorization requests](copilot-instructions.md#owner-decisions-and-authorization-requests) for the canonical owner-decision rule and [Protected authority and deferral](copilot-instructions.md#protected-authority-and-deferral) for authority. Follow the retained platform's processing and communication rules.

## P01 Understand and validate

Begin each material finding with a plain summary of at most 250 words. Define unfamiliar terms. State what is wrong or undecided and give a concrete example. Split independent concerns before evaluation so each can get its own decision and evidence.

Check actual requirements, implementation and evidence. Distinguish observations, inferences and unknowns. Reproduce behavior when practical within authority. For a proposed refutation, apply P02, record the evidence and apply the P03 low-count check to the actual eligible remedies. With zero eligible remedies, record why scoring is inapplicable and send the refutation and exhaustion evidence through P08 before final disposition. Preserve canonical PR inventory, reply and closure duties. Apply the same evaluation discipline to material non-review findings. Reuse a decision for mechanical non-review implementation only under the canonical unchanged-input rule.

## P02 Read the configured needs

Agents MUST read the complete [configured stakeholder needs](decision-making-stakeholders.md) before listing options. Read the scope, all rows and the relevant checks and research locations. Record affected stakeholders and needs, material exclusions, and relevant perspectives missing from the list. Tie each retained option and rubric criterion to those needs. A durable roster edit requires its own grant.

Agents MUST verify the roster's live structure before listing options. Require the headings `## Scope`, `## How to use this list`, `## Stakeholders`, and `## Checks and research sources`. Require at least one live table in the Stakeholders section. Each live table in that section, including lower-level groups, needs at least one data row and the exact `ID`, `Stakeholder`, and `What they need` headers. Reject malformed tables, duplicate required headers, empty required cells, and repeated IDs within or across tables. Ignore fenced tables and tables outside the section. Allow extra columns and groups, local row order, and valid Unicode.

If the list is absent, unreadable or structurally unusable, name the problem and stop that evaluation before options. Follow the canonical recovery and authority rules. When the owner must supply the intended roster or confirm a specific bounded proposal, request that missing input as a required research handoff. Apply the applicable ordinary-request and batch rules. Explain why evaluation cannot yet supply options or scores. Resume after verifying the validity of the supplied or explicitly confirmed roster. A durable protected roster edit requires its own explicit authorization. Continue independent validation and authorized work.

## P03 Finish the options

Complete the search for materially distinct reasonable options and useful combinations before defining a rubric. Identify which stakeholder needs each option serves. Seek primary evidence that can resolve material facts. Record the exact option or bounded change, its revision, and unresolved factual questions.

Explain why a considered alternative is equivalent, impossible, unsafe, or otherwise ineligible. Include keeping current behavior when it can resolve the validated concern within its constraints. Record the actual numbers considered, collapsed as equivalent, ineligible, and eligible. Count an eligible substantive remedy when it resolves the finding or delivers an expressly permitted final outcome. Record wait, permission, and unresolved deferral separately from remedies.

When zero or one eligible substantive remedy remains, add a separate exhaustion finding with the search performed, meaningful exclusions, and why the result is complete. A proven refutation can have zero remedies. The independent reviewer MUST counter-search and explicitly verify this low-count finding. Continue beyond any example count when another meaningful alternative exists.

## P04 Define a fresh base rubric

Use at least four distinct finding-specific criteria. Add criteria when affected needs require them. Before scoring, define each criterion and its scope, stakeholder IDs, weight and rationale, and anchors at 1, 3 and 5 on a 1–5 scale. Document material departures from an anchor. Keep criteria and weights fixed in the base evaluation.

Give correctness, data integrity, security, accessibility, legitimate usability, compatibility and maintainability more influence than effort, churn and narrow scope unless the evidence makes one of those the material concern. Check aggregate influence as well as individual weights. Identify duplicated or split consequences and handle them without double-counting. Classify owner time according to its actual effect on this decision. Keep hard constraints and owner-only values explicit. Distinguish measured inputs and judgment scores.

## P05 Calculate and show scores

Record every retained option in the complete score table before selection. Score each eligible option using the documented anchors. Show its criterion scores, weights, checked weighted total and rationale for material differences. Record the disqualifying constraint when an option is ineligible. Separate a technically eligible remedy awaiting permission from authority to implement it.

Agents MUST compute weighted totals with a script. Check the mapping of option IDs to current versions, criterion IDs to weights and anchors, and each score to its evidence. Check for missing, extra, duplicated or stale inputs. Keep the script or reproducible invocation, inputs, row products, totals and native outcomes in the existing decision record. Record a missing or failed calculation as incomplete. Judgment scores express an evaluation.

## P06 Test stability without changing the base

Record the base margin and the criteria responsible for it. Test the following variations separately from the base scores and weights.

1. Change each eligible option's score on each criterion by one point in each valid direction within the scale. Change one cell at a time. Count the cases and show each tie or change of leader.
2. Triple the identified lower-weight effort, churn and narrow-scope criteria together. Record non-applicability when no such criteria were used.
3. Halve the highest weight. When multiple criteria tie for highest weight, test each one separately.
4. For every relied-on unconfirmed fact, state a plausible contrary case and recompute its affected scores. Test relevant coupled uncertainties when isolated tests would mislead. Record the evidence, changed inputs and limits.
5. If an owner's value could decide the outcome, record credible bounds, prior preferences and practical anchors before calculating the witness. Apply the canonical referral conditions.

Show the actual inputs, totals, ties and changed leaders, and keep the full case record reproducible. Use the same normalization method throughout each comparison. Identify an initial tie explicitly. Treat scenario assumptions as such. New material evidence can justify a recorded revision restricted to the affected analysis. An option or rubric change requires rechecking the scores, scenarios and affected review.

## P07 Handle blocked research safely

Identify the blocked source, access outcome, needed fact and effect on the decision. Check existing authorized records first. Use a permitted controlled browser for a bounded attempt when it could obtain the fact. Stop at a challenge or sign-in wall. Handle credentials and downloads only under the applicable authority.

When an authorized worker could help, prepare a copyable handoff for the unresolved fact. Default to a single named report. For needed screenshots or tests, specify the permitted outputs and scratch location and obtain any missing authority. Cleanup stays within that worker's authorized artifacts. Ask numbered questions tied to facts and exact test inputs where relevant. Request primary or secondary source labels, URLs, access dates, locations, short permissible quotations, environment, native results and unverifiable points. Preserve meaningful Unicode. Use a fence longer than every contained fence.

An unresolved decisive fact keeps its dependent decision and implementation pending. Use the canonical fact referral only when its conditions hold. Continue independent work. If evidence supports a safe authorized choice across plausible cases, proceed with the limitation recorded. A handoff can then be optional confirmation. Inspect returned work, spot-check decisive evidence and revise the affected analysis. Keep the worker's interpretation separate from primary proof.

## P08 Review independently, then select

Before final selection or closure of each substantive PR finding, obtain a relatively independent hostile review. This includes proposed refutations, reused dispositions and claimed shortcuts. Check the applicable canonical material-decision and owner-request review duties for other work. A command-only review trigger supplies request evidence. Several findings can share a review assignment while each retains its own analysis, attributable audit and disposition.

Give a separate reviewer a bounded assignment, exact finding and input identities, applicable instructions, allowed access, decisive sources, complete analysis, and acceptance checks. Prefer a problem-first counter-search before sharing the provisional recommendation when the runtime supports it. Record shared-context and access limits. Use the reviewer's actual evidence and judgment to establish independence.

Require the reviewer to challenge these aspects of each applicable finding.

- Validation and the order of roster, options, rubric, scores, sensitivity and selection.
- Considered needs, missing perspectives, all reasonable materially distinct options and useful combinations, and the independent exhaustion finding when zero or one remedy remains.
- Criteria, anchors, weights, aggregate influence, eligibility, evidence, scores, exact input mapping, arithmetic and all material sensitivity results.
- Proposed remedy or disposition, actual authority, and the need and basis for any owner question. For reuse, check the current text, follow-ups, inputs and evidence. For refutation, check evidence and completeness.

Check criticisms against evidence. Repair each material issue or record an evidence-backed refutation. When needs or options change, finish the affected option search before updating the rubric and recomputing scores and scenarios. Record what changed and why. Have the independent reviewer verify the repairs before selection. Reuse valid evidence for unchanged inputs. If the required reviewer is unavailable, state the missing capability, affected incomplete action and release condition. Continue independent authorized work.

Use primary evidence or focused tests to resolve technical uncertainty. Apply the [canonical owner-decision rule](copilot-instructions.md#owner-decisions-and-authorization-requests) before final selection or use of a technical tiebreak. Select the best-supported eligible remedy within verified delegation. If equally safe and correct options remain and the choice is delegated, choose the simpler reversible option. Apply the separate [permission rules](copilot-instructions.md#protected-authority-and-deferral). For an ordinary owner packet, require an independent check of the exact input for necessity, clarity without prior context, fidelity, completeness and agreement with the applicable analysis, including options, rubric, scores and sensitivity when required by that request. Verify any material repairs before display. One reviewer can cover both stages. Record actual participation and dispositions.

Write the selection and recommendation using the [local selected-action writing rule](copilot-instructions.md#selected-action-writing-rule). Include affected files, conditions, effects, tradeoffs, sources, test environment, exact commands, native results and limits. Distinguish planned checks and observed outcomes.

## P09 Implement, verify and assess prevention within authority

Record the complete evaluation before editing. Use the existing task record for non-review work and the retained native venue for a PR finding whenever posting is authorized. Record any owner's actual answer, scope and resulting action. Investigate a distinct material concern as a separate finding. Keep protected-content, placement, publication and merge authority separate.

Implement work already within authority. Check resulting artifacts, preserve failures, run the required validation, and inspect the outgoing changes. Follow the canonical bounded same-root-cause search, prevention and closure rules. Read the full applicable guide before assessing prevention. Identify local implementation, protected local tailoring and reusable upstream improvement according to their actual owner. Reuse existing tracking when it covers the work. Record new proposals and file or update tracker items only with the applicable authority.

The independent audit and packet check supplement the retained review pair, CI and actual owner approvals. Preserve task-specific evidence, prior decisions, reply routes, native identities and platform recovery.
