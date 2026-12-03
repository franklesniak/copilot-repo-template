<!-- markdownlint-disable MD013 -->
# Maintainer Checklist Before First Adoption

- **Status:** Active
- **Owner:** Repository Maintainers
- **Last Updated:** 2026-12-03
- **Scope:** Maintainer planning, repository creation, setup, and handoff for first adoption.
- **Related:** [Agent initialization prompt](agent-init-prompt.md) and [canonical specification guidance](../../OPTIONAL_CONFIGURATIONS.md#customizing-canonical-source-of-truth).

## Tailor this checklist

Replace each double-braced placeholder with verified values or record that the input is missing, conflicting, or not applicable. Keep fixed contract paths. Omit credentials and private access details. Keep this checklist available when setting up the new repository or handing it to an agent.

| Input | Maintainer value |
| --- | --- |
| Project summary | `{{PROJECT_SUMMARY}}` |
| New repository host | `{{HOST}}` |
| New repository identity | `{{REPOSITORY_IDENTITY}}` |
| Specification and location, if supplied | `{{SPEC_PATH}}` |
| Desired project structure | `{{STRUCTURE_DECISIONS}}` |
| Retained and excluded modules | `{{MODULE_DECISIONS}}` |
| License selection | `{{LICENSE}}` |
| Settled repository description and topics | `{{REPOSITORY_METADATA}}` |
| Confirmed substitution values and policy inputs | `{{SUBSTITUTION_INPUTS}}` |
| Protected-file decisions and applicable grants | `{{PROTECTED_FILE_DECISIONS}}` |
| Marker decisions and other recorded adoption state | `{{ADOPTION_STATE}}` |
| Selected adoption journal path, if customized | `{{JOURNAL_PATH}}` |
| Maintainer-retained question and grant record, on resume | `{{HANDOFF_RECORD}}` |
| Prior read-only bootstrap proposal, if supplied | `{{BOOTSTRAP_PROPOSAL}}` |

## Set up the new repository

1. **Plan the adoption.** Recommend a short specification for agent-assisted initialization or a nontrivial structure or policy. Use it to tailor this checklist and the [initialization prompt](agent-init-prompt.md). Use `docs/spec/` as the default specification location. A simple manual adoption may proceed without one. Keep the supplied specification read-only throughout initialization, including on resume.
2. **Create the repository.** The maintainer creates the new repository from this template and verifies its host and identity. For a settled **Repository Metadata** section, set the description and topics from the specification. Ask for missing or conflicting values before setting them. The maintainer owns repository identity, metadata, and host settings.
3. **Prepare the first-adoption state.** Place the optional specification in the new repository. Decide whether to prepare the checklist manually or to use the retained bootstrap. Keep the operator and the authorized writes explicit.

   - **Manual setup.** Inspect the new repository for its current identity, branch, license, retained modules, and live placeholders. Inspect retained package and community files and reuse recorded answers. The maintainer prepares `_TODO-repo-init.md` with settled values and evidence, confirmed deferrals, and unresolved decisions. Ask about missing contacts or policy before finalizing the checklist. Leave excluded files and didactic examples alone.
   - **CLI bootstrap.** The maintainer or a separately authorized setup operator can run `.template-sync/scripts/bootstrap_first_adoption.py` where retained. Its default is read-only and proposes the checklist, adoption difficulty log, optional draft marker, and checks. Review the proposal before approving writes. Supply it in the prompt's prior bootstrap proposal field when using agent assistance.
     - Use `--write` only when creation of both a missing checklist and a missing selected journal is authorized. Omitting the draft-marker opt-in leaves a missing marker absent. For checklist-only creation, use manual setup.
     - Use `--update-existing-todo-state` with `--write` only for a separately selected update of the bootstrap-owned structured block in an existing checklist. The bootstrap preserves free-form checklist notes.
     - Use `--write-draft-marker` with `--write` only when the maintainer separately selects creation of a missing draft marker. The bootstrap preserves any existing marker.

   Retain verified module and marker choices in the applicable adoption record. An absent first-adoption marker is expected. Record pending choices in the handoff and preserve any existing marker and selected journal. See the [first-adoption preflight checklist](../../GETTING_STARTED_NEW_REPO.md#first-adoption-preflight-checklist) for the durable state.

4. **Commit the supplied inputs.** Commit the supplied specification and maintainer-owned checklist in the new repository before handoff. Include the settled inputs and pending manual work.
5. **Start manual adoption or hand off to an agent.** For manual adoption, apply confirmed values to retained files within the granted scope. Keep existing template wording and structure unless the maintainer authorizes tailoring. Validate the files and links before committing adoption changes. For agent assistance, give the tailored prompt to an agent operating in the verified new repository. Launch it there. Its first response must inspect and report, then stop, even if all answers are supplied.

## Check the handoff

The first agent response must distinguish settled facts, missing facts, decisions and permissions, and maintainer actions. During that response the repository files and index remain unchanged. The agent must leave a missing checklist, journal, or marker absent, and must not install dependencies or start initialization. Later initialization depends on the decisions and grants for the agreed scope.

Review one prefilled block of at most three distinct decision or authorization requests using the [prompt's owner question form](agent-init-prompt.md#owner-questions-and-authorization). Edit the recommended answers as needed and return attributable answers or explicit dispositions. A partial reply leaves other active items pending. For an authorization-only item, respond to the exact grant for the selected action. Retain the whole question inventory and the attributable answers, grants and explicit dispositions in a durable handoff record outside the repository. Supply the current record as `{{HANDOFF_RECORD}}` when work resumes. Preserve unanswered items and include the verified custom journal as `{{JOURNAL_PATH}}` when one was selected.

Review the [Repository Metadata handoff](agent-init-prompt.md#repository-metadata-handoff). Settle any missing or conflicting values before the agent proposes the checklist item. The proposed item must quote the full description and every topic verbatim and cite the specification path and heading. Confirm the same meaning across host metadata, README wording, package metadata, and module-manifest metadata where retained. The maintainer applies the item and makes host changes.

Only the maintainer or a separately authorized setup operator using bootstrap can seed the checklist. The initializing agent must never create, edit, rewrite, or reformat it, including after seeding or when work resumes. Keep bootstrap write flags with the maintainer or authorized setup operator. After preflight, the agent records authorized observations only in the selected adoption journal. If that journal is missing, have the maintainer create it or authorize the agent to create that exact journal before the first entry. The default is `_ADOPTION-DIFFICULTIES.md`. Preserve an existing custom journal and its path. Agent assistance supplies no permission to change protected files, upstream sources, or public host settings.
