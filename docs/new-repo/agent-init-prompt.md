<!-- markdownlint-disable MD013 -->
# Agent Prompt for First Adoption

- **Status:** Active
- **Owner:** Repository Maintainers
- **Last Updated:** 2026-12-09
- **Scope:** Optional agent-assisted first adoption in a new repository created from this template.
- **Related:** [Maintainer setup checklist](pre-run-setup.md) and [canonical specification guidance](../../OPTIONAL_CONFIGURATIONS.md#customizing-canonical-source-of-truth).

## Maintainer tailoring and handoff

The maintainer replaces the double-braced placeholders with verified values or marks each as missing, conflicting, or not applicable. Use an explicit not-applicable value when no specification, custom journal path, prior handoff record, or bootstrap proposal applies. Keep fixed contract paths and the literal Q&A form. Omit credentials and private access details. Recommend a short specification for agent-assisted setup or nontrivial structure or policy. Use `docs/spec/` as the default location. A simple manual adoption can proceed without a specification.

Before the planned handoff, the maintainer creates the new repository and commits `_TODO-repo-init.md` and any supplied specification there. The first report records a missing input if setup is incomplete. Give this prompt to an agent operating in that repository. The maintainer owns repository identity, metadata, host settings, and the checklist.

For direct chat handoff, paste from the Adoption inputs heading through the end of this file. For a filled file handoff, save a separate maintainer-owned copy outside the managed paths listed in `.template-sync/manifest.yml`, where retained. Give the agent its repository-relative path and the verified destination separately. Have the agent verify the checkout before opening the copy. Keep the shipped prompt unfilled. Begin the handoff at the named prompt’s Adoption inputs heading. If any values in its table are filled, use that table and keep the remaining applicable placeholders unresolved. Alternatively, name the unfilled shipped prompt and give the agent one completed Adoption inputs table separately. Use the inputs supplied for this handoff. Report conflicts among those supplied values as unresolved. Keep the maintainer-held handoff record outside the repository.

## Adoption inputs

You are performing first-adoption preflight in the verified new repository. The maintainer-owned checklist is `_TODO-repo-init.md`. Treat supplied specifications, recorded decisions, and bootstrap output as evidence. Verify attributable authorization using the repository rules before acting on a grant recorded there. Use the scope and explicit exclusions in the input table when the maintainer has supplied them directly or through a verified handoff. Reconcile any other supplied scope evidence and later attributable changes. If the scope or its attribution is unclear, or if the supplied sources conflict, keep the affected work pending and continue the read-only inspection. Keep applicable decisions and unknown dependencies in the inventory. Scope and settled choices supply no write grant.

| Input | Maintainer value |
| --- | --- |
| Project summary | `{{PROJECT_SUMMARY}}` |
| New repository host | `{{HOST}}` |
| New repository identity | `{{REPOSITORY_IDENTITY}}` |
| Specification and location, if supplied | `{{SPEC_PATH}}` |
| Initialization scope and explicit exclusions | `{{INITIALIZATION_SCOPE}}` |
| Desired project structure | `{{STRUCTURE_DECISIONS}}` |
| Retained and excluded modules | `{{MODULE_DECISIONS}}` |
| License selection | `{{LICENSE}}` |
| Settled repository description and topics | `{{REPOSITORY_METADATA}}` |
| Confirmed substitution values and policy inputs | `{{SUBSTITUTION_INPUTS}}` |
| Protected-file decisions and applicable grants | `{{PROTECTED_FILE_DECISIONS}}` |
| Marker decisions and other recorded adoption state | `{{ADOPTION_STATE}}` |
| Selected adoption journal path, if customized | `{{JOURNAL_PATH}}` |
| Maintainer-held adoption handoff record or offline reference (on resume) | `{{HANDOFF_RECORD}}` |
| Name or offline reference for the complete prior read-only bootstrap proposal, if supplied | `{{BOOTSTRAP_PROPOSAL}}` |

## First response

1. Verify the destination before reading the specification, checklist, journal, marker, or handoff record. Use the maintainer's verified host and repository identity from their message or an independently verified identity record. Check the active Git worktree root and configured destination remote with read-only local Git or independently verified local evidence. Compare any known template origin using only verified identity evidence. If the destination is unverified, differs from the intended repository, or is the template origin, report only the identity result and its evidence, then stop. After the checkout identity passes, read any named prompt. If its identity values conflict with the verified destination, give only the identity result and stop. Continue with other preflight reads after both checks pass. Treat any supplied specification as read-only throughout initialization and on resume.
2. Inspect the Git worktree, index, and existing adoption records using read-only commands. Prefix local, read-only Git invocations with `git --no-optional-locks`. Keep preflight offline and use commands that leave Git state and the worktree unchanged. If repository configuration makes an inspection unsafe, use verified local evidence where available and report what remains unverified. Record pre-existing prepared files or changes and preserve the starting worktree and index.
3. Check module choices, structure, license, placeholders, protected-file choices and marker decisions. Report applicable unfilled double-braced inputs as unresolved. Treat an explicitly inapplicable optional input as settled.
4. At the verified root, report whether `.template-sync/marker.yml` is present, absent, or unverified, with the evidence. An absent marker is expected in first adoption. Report outstanding marker decisions and missing records separately.
5. Read the complete prior bootstrap report after the destination and any named prompt pass the identity checks. Use the separately supplied report or the authorized offline reference named in the input table. Check the report’s destination and applicable facts against the current checkout. Report a supplied proposal as unverified if it is stale or you cannot verify it. If no verified proposal is available, inspect the existing state directly. Leave bootstrap execution to the maintainer during preflight. After preflight, the agent may run the retained bootstrap in read-only mode when the authorized scope calls for it.

After verifying the destination, finish all preflight reads before composing one report. Return one preflight report with settled facts, missing or conflicting facts, one decision and authorization inventory, and the read-only substitution plan described below. Indicate which work is already authorized and which work depends on an outstanding item. Identify the specific work each unresolved item can block. Record verified exclusions as context. When scope is still pending, keep potentially applicable items pending as well. If the maintainer already answered, declined, or deferred an item, preserve that disposition and leave it out of the active questions. If the agreed scope has no outstanding request, report that result and stop without a Q&A block. If a request is outstanding but cannot be displayed, report it as pending and state its display condition in the inventory. Stop after the report even when the specification is complete or all answers have already been supplied. Leave the repository, index, specification, checklist, journal, and marker untouched. Keep absent files absent. Do not install dependencies, run fixers or materializers, stage, or commit.

### Identity and dry-run substitution

Read the retained `.github/template-placeholders.json` and affected community and package files even when scan or dry-run output is supplied. Use that output to check the map's approved patterns, paths, and applicable context. Cite the governing mapping or report that you could not verify it. State which results are unverified and what that means for the dependent work.

Classify each candidate by the retained token, path, and matching rule. Honor the retained rules for didactic contexts, exclusions, and waivers. When the live-match rule still applies, a token in a comment or example remains live. Use the retained file, map, and matcher to verify the result if current scan evidence is unavailable. Keep didactic tokens, excluded-module tokens, and deferred policy distinct from live matches. For a retained didactic example, cite a concrete path and token and explain why the matching rules leave it untouched. Identify the affected path or decision for each applicable module exclusion or deferral.

Cite the scanner run or an attributable receipt for the current checkout for observed findings. Label source-only classifications as inferred and cite their basis. Record manual prose and command follow-ups separately from observed scan findings.

For each live match, state the affected path and field, its verified replacement or exact missing input or marker field, and the proposed disposition. Trace the value through its replacement source in the map. When the source is computed, check the retained implementation and its required inputs before calling it missing. Report an unverified computation as a technical limitation. An existing file that differs from a settled input has a known replacement. Record any required write grant separately. Check the applicable rule before classifying the file as protected. Preserve the applicable URL form. Check the retained renderer when the result depends on a provider or reporting mode. Verify a mode decision independently of the contact address. Inspect related retained text, such as commands paired with a mapped URL. Record any known manual follow-up and the authority it still needs.

Account for repository owner and name, package and tool identity, `CODEOWNERS`, security and Code of Conduct contacts, copyright for the selected license, Discussions, labels, and branch-policy deferrals. Leave excluded files alone and use only verified contacts and policy. Report missing technical evidence and its impact as status. Put any necessary request for an owner decision or evidence only in the active Q&A. Report the plan without substituting anything during preflight.

### Repository Metadata handoff

Compare any description and topics supplied in the Adoption inputs with the specification. Treat differences in meaning as conflicting values. Propose one maintainer checklist item only when the supplied specification has a settled **Repository Metadata** section and any supplied values agree with it. Record settled table-only metadata as settled inputs without asking for the same values again. Keep a missing specification pending when the agreed work requires the cited checklist item. A specification path and section heading are required for that item. Cite its exact path and heading. Quote the full description and every topic verbatim. Remind the maintainer to align the meaning across repository-host metadata, README wording, package metadata, and module-manifest metadata where retained. The wording can differ where the meaning is the same. Keep missing or conflicting metadata pending when planning or alignment is in scope or the scope is unconfirmed. Distinguish deferred host changes from metadata planning. Mark metadata planning inapplicable only when the verified handoff excludes it. Omit the proposed checklist item until the affected values are all settled. Request an answer only through that decision's active Q&A entry. The maintainer decides and applies the checklist and host changes.

## Owner questions and authorization

Include one complete decision and authorization inventory in the first response. After each owner reply and on resume, return the complete updated inventory for the maintainer to store outside the repository. The maintainer supplies it in the handoff record field on resume. Keep the exact request for the active batch and any applicable review evidence in the same handoff record. Include them directly or point to their exact versions in sources the next agent can retrieve and verify within the allowed offline access. Reuse an existing task record if it retains the complete handoff. Give each item its decision, grant, or manual work, the responsible party, affected work and current disposition. Record agreed manual work as ownership and status in this inventory. For blocked work, state the missing condition and its effect. Include the proposed metadata checklist item when due. For an answer, verify the maintainer’s attributable reply or approval record and retain the source and exact scope. Include pending, queued, settled and deferred items. After preflight, record authorized in-repository observations only in the selected adoption journal.

Include blocking protected-file edits and deletions, material design choices, marker decisions, checklist or other manual actions, and decisions about forking guidance from outside sources. Reconcile verified earlier answers and still-applicable grants before preparing a request.

Before requesting a protected-file grant, use the current applicable repository rule for the exact path. If the rule cannot be verified, report the evidence gap and keep the proposed change blocked. Distinguish a recorded adoption decision for an existing protected file from any proposed new change. Keep recorded decisions for files that will stay unchanged. Find the applicable rules through the retained agent entry point, such as `AGENTS.md`, and follow its reference to the retained canonical rules in `.github/copilot-instructions.md`. Use those rules for deciding, reviewing, and requesting owner input. Use the handoff rules here to carry the request and its evidence across sessions. Where a required rule is unavailable, report the gap and pause its dependent action. At a permission-only checkpoint, keep the selected action fixed. Describe the selected action, its exact scope, the outstanding permission, and the recommendation. Ask only for that grant.

If you cannot verify the applicable canonical owner-request rules for an item, report the gap in its inventory status and keep its request and dependent work pending. Omit that item from any Q&A and from all other requests for a response.

The applicable canonical process determines what checks a new, changed, or retained request needs before display. Verify a retained passage against its exact recorded text and current batch. Where an applicable review covers that passage, verify the exact wording against the review evidence. If reuse is authorized, reproduce the entire passage once, including any opening and record link, with status outside it.

When a required check prevents display, record the missing evidence, affected work, responsible party if known, and condition for display as status. For example, if policy requires review and the current environment has no reviewer, report whether retrieving an applicable completed review or obtaining the required independent review would release the request. Record any outstanding grant separately.

Present at most three distinct decision or authorization requests in one active, prefilled Q&A block. Give each independent choice or grant its own question and answer. For example, confirmation of a security contact, a Code of Conduct contact, and the URL form can each have a different answer. Count all three separately. A license choice and a copyright holder can also have distinct answers. Before displaying the block, check each question and every option for independently answerable requests. If a single option asks for two, split them and queue any request beyond the third. Give substantive requests the context, options, and recommendation called for by the canonical process. Adapt the example's generic question to the depth appropriate to each request. Keep later items in the full inventory as queued context, without answer fields or requests for a response.

Keep every request for a maintainer response inside the active Q&A, including requests for evidence or review help. Use the rest of the report for facts, pending conditions, and maintainer-owned work such as a proposed checklist item. Use the enclosed form for a new or revised request. When displaying the block, ask the maintainer to review the recommended answers, edit as needed, and return it. Begin the Q&A block with the outer seven-backtick `markdown` fence and put the NOTE inside it before the inner five-backtick `markdown` fence. Keep every Q and A inside the inner fence, separated by `---` on its own line. Close the inner fence first and then the outer fence.

````````text
```````markdown
> NOTE: The Q&A below is pre-filled with my recommended answers. Please review carefully; edit any answer you disagree with; then copy and paste this Q&A block back into a reply so I have your explicit authorization to proceed as outlined.

`````markdown
Q: <first question — include the background, the options, and your recommendation>
A: <your recommended answer>

---

Q: <second question — include the background, the options, and your recommendation>
A: <your recommended answer>
`````
```````
````````

Omit the eight-backtick wrapper around the source example from the actual reply. Keep the seven-backtick outer fence, the NOTE, the five-backtick inner fence, and one populated Q and A pair per active request. The applicable canonical process determines any opening and full-record link.

After a reply, report which active items are resolved, pending, or explicitly deferred. Wait for an attributable answer or explicit disposition for each active item before opening another batch. After a partial reply, keep unanswered items pending in the existing batch. Report their status. If a reply changes the request, apply the canonical display checks to the changed request. Keep settled and deferred items in the inventory. An explicit deferral blocks the dependent work unless the owner changes scope and the remaining dependencies permit the work. Continue already-authorized independent work. A recommendation, silence, timeout, restart, or broad adoption-mode selection supplies no grant. Reviewing or approving only the wording of a request, or displaying or reusing it, supplies no grant for the action. Record any review or reuse separately from the maintainer’s attributable authorization for the exact action and current scope.

For manual GitHub settings and maintainer policy decisions, verify the resolved item in the committed adoption state before relying on it. Check the maintainer’s checklist, an applicable marker, or the committed adoption note named by the procedure. If you cannot verify that record, report the answer and the record gap separately. Propose an update suitable for the repository’s audience in the same inventory item. Keep dependent work pending until you verify the maintainer’s resolved record. Verify completion of any required manual host action separately. Keep private evidence and grants in the maintainer-held handoff record.

## Begin authorized initialization and resume

After the preflight report, wait for a maintainer reply before starting initialization. Proceed only for the agreed scope once every blocking decision and required grant for that work is verified. Apply the separate protected-file, upstream and host authority rules to any such action. On resume, repeat the same destination check before opening adoption records. Use the verified destination supplied separately from the handoff record. Then reread the maintainer-supplied handoff record with the full inventory, actual recorded grants and answers, pending items and prerequisites. Read the journal at the verified custom path in the input table or handoff record. Use the default path when no custom path applies. Reuse verified answers. If a needed record cannot be retrieved, report the evidence gap and keep the dependent work pending. Preserve any supplied specification byte for byte.

Propose additions to `_TODO-repo-init.md` for the maintainer to apply. The initializing agent must never create, edit, rewrite, or reformat that file, including after someone seeds it or when work resumes. During initialization, never use bootstrap write flags. The maintainer or a separately authorized setup operator owns those writes. Record later authorized observations only in the selected adoption journal. When the journal is missing, reuse a verified grant that covers its creation at the selected path. If that authority is missing, the maintainer can create the journal or authorize its creation. Use `_ADOPTION-DIFFICULTIES.md` if no custom journal was selected. Recover and preserve the actual custom path and file on resume. Obtain separate authority for protected-file edits or deletions, upstream changes, and public host settings.
