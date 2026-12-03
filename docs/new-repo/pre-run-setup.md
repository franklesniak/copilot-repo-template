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

## Set up the new repository

1. **Plan the adoption.** Recommend a short specification for agent-assisted initialization or a nontrivial structure or policy. Use it to tailor this checklist and the [initialization prompt](agent-init-prompt.md). Use `docs/spec/` as the default specification location. A simple manual adoption may proceed without one. Keep the supplied specification read-only throughout initialization, including on resume.
2. **Create the repository.** The maintainer creates the new repository from this template and verifies its host and identity. For a settled **Repository Metadata** section, set the description and topics from the specification. Ask for missing or conflicting values before setting them. The maintainer owns repository identity, metadata, and host settings.
3. **Place and commit the inputs.** In the new repository, place the optional specification and prepare the maintainer-owned `_TODO-repo-init.md` with settled answers and pending manual work. Use the manual setup below or authorize the separate bootstrap action to seed the missing checklist. Commit the supplied inputs in the new repository before handing off the tailored prompt there.
4. **Choose the adoption route.** For manual adoption, use the manual sequence below. For agent assistance, give the tailored prompt to an agent operating in the verified new repository. Do not launch it in the template origin. Its first response must inspect and report, then stop, even if all answers are supplied.

## Prepare first-adoption state

For manual setup, the maintainer follows these steps.

1. Inspect the new repository for its current identity, branch, license, retained modules, and live placeholders. Inspect retained package and community files and reuse recorded answers.
2. Create and update the maintainer-owned `_TODO-repo-init.md`. Record settled values and evidence, confirmed deferrals, and unresolved decisions. When a needed contact, policy, or setting is unresolved, ask before finalizing that file. Leave excluded files and didactic examples alone.
3. Record the retained module and applicable marker choices separately from the checklist. An absent first-adoption marker is expected until an authorized action creates it. Preserve an existing marker and the selected journal.
4. Apply confirmed values to retained files within the granted scope. Keep existing template wording and structure unless the maintainer authorizes tailoring. Validate the resulting files and links before committing first-adoption changes.

The [first-adoption preflight checklist](../../GETTING_STARTED_NEW_REPO.md#first-adoption-preflight-checklist) gives the full durable-state reference.

Where the bootstrap is retained, the maintainer or a separately authorized bootstrap action can run `.template-sync/scripts/bootstrap_first_adoption.py`. Its default is read-only and proposes the initial checklist, adoption difficulty log, optional draft marker, and checks. Review that proposal before deciding whether to write.

- Use `--write` for an authorized bootstrap write, including seeding the missing checklist. To seed only the checklist, leave off the draft-marker opt-in.
- Use `--update-existing-todo-state` with `--write` only for a separately selected update of the bootstrap-owned structured block in an existing checklist. The bootstrap preserves free-form checklist notes.
- Use `--write-draft-marker` with `--write` only when the maintainer separately selects creation of a missing draft marker. The bootstrap preserves any existing marker.

## Check the handoff

The first agent response must distinguish settled facts, missing facts, decisions and permissions, and maintainer actions. During that response the repository files and index remain unchanged. The agent must leave a missing checklist, journal, or marker absent, and must not install dependencies or start initialization. Later initialization depends on the decisions and grants for the agreed scope.

Review one prefilled block of at most three distinct decision or authorization requests using the [prompt's owner question form](agent-init-prompt.md#owner-questions-and-authorization). Edit the recommended answers as needed and return attributable answers or explicit dispositions. A partial reply leaves other active items pending. For an authorization-only item, consider the exact grant for the selected action. The agent keeps later items queued and reuses verified answers on resume.

Review the [Repository Metadata handoff](agent-init-prompt.md#repository-metadata-handoff). Settle any missing or conflicting values before the agent proposes the checklist item. The proposed item must quote the full description and every topic verbatim and cite the specification path and heading. Confirm the same meaning across host metadata, README wording, package metadata, and module-manifest metadata where retained. The maintainer applies the item and makes host changes.

Only the maintainer or a separately authorized bootstrap action can seed the checklist. The initializing agent must never create, edit, rewrite, or reformat it, including after seeding or when work resumes. The agent must not use bootstrap as a write proxy. It records authorized observations only in the selected adoption journal after preflight. The default is `_ADOPTION-DIFFICULTIES.md`. Preserve an existing custom journal and its path. Agent assistance supplies no permission to change protected files, upstream sources, or public host settings.
