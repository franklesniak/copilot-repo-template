<!-- markdownlint-disable MD013 -->
# Maintainer Checklist Before First Adoption

- **Status:** Active
- **Owner:** Repository Maintainers
- **Last Updated:** 2026-12-09
- **Scope:** Maintainer planning, repository creation, setup, and handoff for first adoption.
- **Related:** [Agent initialization prompt](agent-init-prompt.md) and [canonical specification guidance](../../OPTIONAL_CONFIGURATIONS.md#customizing-canonical-source-of-truth).

## Tailor this checklist

Replace each double-braced placeholder with verified values or record that the input is missing, conflicting, or not applicable. Record the intended initialization work and explicit exclusions. Record the applicable grants separately. Keep fixed contract paths. Omit credentials and private access details. Keep this checklist available when setting up the new repository or handing it to an agent.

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

## Set up the new repository

1. **Plan the adoption.** Recommend a short specification for agent-assisted initialization or a nontrivial structure or policy. Use it to tailor this checklist and the [initialization prompt](agent-init-prompt.md). Use `docs/spec/` as the default specification location. A simple manual adoption may proceed without one. Keep the supplied specification read-only throughout initialization, including on resume.
2. **Create the repository.** The maintainer creates the new repository from this template and verifies its host and identity. Supply that verified destination in the handoff and separately from any adoption record on resume. For a settled **Repository Metadata** section, set the description and topics from the specification. Ask for missing or conflicting values before setting them. The maintainer owns repository identity, metadata, and host settings.
3. **Prepare the first-adoption state.** Place the optional specification in the new repository. Decide whether to prepare the checklist manually or to use the retained bootstrap. Keep the operator and the authorized writes explicit.

   - **Manual setup.** Inspect the new repository for its current identity, branch, license, retained modules, and live placeholders. Inspect retained package and community files and reuse recorded answers. The maintainer prepares `_TODO-repo-init.md` with settled values and evidence, confirmed deferrals, and unresolved decisions. Ask about missing contacts or policy before finalizing the checklist. Leave excluded files and didactic examples alone.
   - **CLI bootstrap.** The maintainer or a separately authorized setup operator can run `.template-sync/scripts/bootstrap_first_adoption.py` where retained. Its default is read-only and proposes the checklist, adoption difficulty log, optional draft marker, and checks. For a custom journal, pass its repository-relative path with `--journal-path` in both the preview and the approved write invocation. Verify the path in the preview before approving writes. If you stop at the preview and the checklist is missing, use the manual preparation. Name the separately supplied report or its offline reference in the prompt’s prior bootstrap proposal field. Keep the full report outside the table. Use a labeled section in the same handoff or an attachment. If you need to reach a separately authorized setup operator, use the maintainer who recorded the bootstrap authorization as the contact.
     - Use `--write` when every file it would create is covered by the recorded authorization. It creates the checklist and selected journal if they are missing and preserves an existing journal. When the checklist alone is authorized, bootstrap can seed it if the selected journal already exists. If both are missing, use manual setup for checklist-only authority. A missing draft marker stays absent unless separately selected.
     - Use `--update-existing-todo-state` with `--write` only for a separately selected update of the bootstrap-owned structured block in an existing checklist. The bootstrap preserves free-form checklist notes.
     - Use `--write-draft-marker` with `--write` only when the maintainer separately selects creation of a missing draft marker. The bootstrap preserves any existing marker.

   Keep settled module choices, their evidence, deferrals and outstanding choices in the maintainer’s checklist. Track marker decisions and outstanding grants in the maintainer-held handoff record. An absent first-adoption marker is expected. Preserve any existing marker and selected journal.

4. **Commit the supplied inputs.** Commit the supplied specification and maintainer-owned checklist in the new repository before handoff. Before making either file public, including in the handoff commit, the maintainer reviews those exact files for the intended audience. Keep private source details in the maintainer-held record. Include the settled inputs, confirmed deferrals, and pending decisions and manual work that are suitable for the intended audience. Record the handoff revision and the paths and Git status of any other prepared files, including the journal or marker. The first report preserves both committed and uncommitted starting state.
5. **Start manual adoption or hand off to an agent.** For manual adoption, apply confirmed values to retained files within the granted scope. Keep existing template wording and structure unless the maintainer authorizes tailoring. Validate the files and links before committing adoption changes. For agent assistance, give the tailored prompt to an agent operating in the verified new repository. For a filled file handoff, use a separate maintainer-owned copy outside the managed paths listed in `.template-sync/manifest.yml`, where retained. Record its path and whether it is committed or untracked. Give the agent its repository-relative path and the verified destination identity separately from the file. Ask the agent to verify the checkout before opening the copy. Keep the shipped prompt unfilled. Alternatively, name the unfilled shipped prompt and supply one completed Adoption inputs table separately. The setup checklist’s table is for planning. Start the agent in the verified new repository. Its first response must inspect and report, then stop, even if all answers are supplied.

## Check the handoff

The first agent response must distinguish settled facts, missing facts, and pending decisions and permissions. Its inventory records who owns each action and its current disposition. During that response the repository files and index remain unchanged. The agent must leave a missing checklist, journal, or marker absent, and must not install dependencies or start initialization. Later initialization depends on the decisions and grants for the agreed scope.

If the report contains a prefilled block, review its at most three distinct requests using the [prompt's owner question form](agent-init-prompt.md#owner-questions-and-authorization). If a required check prevents display, use the reported pending status to identify the affected work and what would release it. When a block is displayed, edit the recommended answers as needed and return attributable answers or explicit dispositions. A partial reply leaves other active items pending. For an authorization-only item, respond to the exact grant for the selected action. Keep the whole question inventory, attributable answers, grants and explicit dispositions in a durable maintainer-held record outside the repository. For the active batch, retain the exact request and any applicable review evidence there or record references that the receiving agent can retrieve and verify offline. Approval of the wording alone does not grant the action. Use the original answer or approval source to verify each result. Reuse an existing durable task record when it holds those details. Supply the current record in the handoff record field when work resumes. Preserve unanswered items and put any verified custom journal in the journal path field.

Record resolved manual GitHub settings and maintainer policy decisions in committed adoption state. Use the maintainer’s checklist, an applicable marker, or the adoption note named by the procedure. The agent needs that verified record before it starts work that depends on the decision. Put only information suitable for the repository’s audience in the committed record. Keep private evidence and grants in the maintainer-held handoff record.

Review the [Repository Metadata handoff](agent-init-prompt.md#repository-metadata-handoff). Settle any missing or conflicting values before the agent proposes the checklist item. The maintainer owns any needed specification correction. The proposed item must quote the full description and every topic verbatim and cite the specification path and heading. Confirm the same meaning across host metadata, README wording, package metadata, and module-manifest metadata where retained. The maintainer applies the item and makes host changes.

Only the maintainer or a separately authorized setup operator using bootstrap can seed the checklist. The initializing agent must never create, edit, rewrite, or reformat it, including after seeding or when work resumes. The initializing agent never uses bootstrap write flags. The maintainer or a separately authorized setup operator owns those writes. After preflight, the agent records authorized observations only in the selected adoption journal. Before the first entry in a missing journal, verify that existing authority covers its creation at the selected path. Otherwise, have the maintainer create it or grant that creation. The default is `_ADOPTION-DIFFICULTIES.md`. Preserve an existing custom journal and its path. Agent assistance supplies no permission to change protected files, upstream sources, or public host settings.
