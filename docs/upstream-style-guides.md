<!-- markdownlint-disable MD013 -->

# Upstream Style Guide Origins

The retained language instruction files are reviewed, vendored snapshots of generated upstream consumer guides. The template does not run the upstream generators. Reading and applying the retained guidance requires no live upstream fetch or source-repository write access. The immutable links below record origin; they grant no authority to change any repository.

Template maintainers refresh these snapshots. Downstream owners normally review later changes through their existing selective template-update process, preserving local ownership, overrides, and explicit protected-file decisions. A direct upstream refresh is a separate owner-chosen action. This origin record does not replace `.template-sync/marker.yml` ownership or decision records when sync support is retained. Each source blob identifies the imported upstream content, not any later locally customized destination bytes; record deliberate local differences alongside the affected entry.

From the candidate repository root, use the commands in the section for the retained language. The first command compares the working files in their Git storage representation. The second checks the stored origin and guide bytes at `HEAD`. To inspect another commit, replace `HEAD` with that commit’s SHA.

After specific approval for a local metadata-only edit, pass `--metadata-only` to check that restoring just the recorded source Version and Last Updated values reproduces the complete imported blob. Keep those values stable until the next upstream refresh. Record the document-level fields approved for the local change and any deliberate body customization alongside the entry. Read the current local values from the candidate header. The result describes the candidate's relationship to the recorded import. Protected-file authorization and ownership decisions follow the repository's existing process.

<!-- template-sync: begin powershell-reference-only -->

## PowerShell

```sh
python .github/scripts/verify_vendored_style_guide.py powershell
python .github/scripts/verify_vendored_style_guide.py powershell --revision HEAD
```

- **Source repository:** [franklesniak/PSStyleGuide](https://github.com/franklesniak/PSStyleGuide).
- **Source commit:** `986a78cfad02abe9698ee258735d8451abeb9249`.
- **Imported consumer path:** [`powershell.instructions.md`](https://github.com/franklesniak/PSStyleGuide/blob/986a78cfad02abe9698ee258735d8451abeb9249/powershell.instructions.md).
- **Imported consumer Git blob:** `534762988c0634d34c01059c9acb310e14c24371`.
- **Imported Version:** `2.23.20260726.0`.
- **Imported Last Updated:** `2026-07-26`.
- **Generated status:** Upstream generates the consumer from normative `STYLE_GUIDE.md`; see its [source-ownership instructions](https://github.com/franklesniak/PSStyleGuide/blob/986a78cfad02abe9698ee258735d8451abeb9249/AGENTS.md).
- **Destination:** [`.github/instructions/powershell.instructions.md`](../.github/instructions/powershell.instructions.md).
- **Deliberate local content differences:** None at import. The destination is a protected vendored snapshot, not a locally generated file.

<!-- template-sync: end powershell-reference-only -->

<!-- template-sync: begin terraform-reference-only -->

## Terraform

```sh
python .github/scripts/verify_vendored_style_guide.py terraform
python .github/scripts/verify_vendored_style_guide.py terraform --revision HEAD
```

- **Source repository:** [franklesniak/TerraformStyleGuide](https://github.com/franklesniak/TerraformStyleGuide).
- **Source commit:** `757059637ad94854c31d64eca35436a0c36c9a1c`.
- **Imported consumer path:** [`terraform.instructions.md`](https://github.com/franklesniak/TerraformStyleGuide/blob/757059637ad94854c31d64eca35436a0c36c9a1c/terraform.instructions.md).
- **Imported consumer Git blob:** `df24a7ec737ee085e8880d55a0e7fc7cfaaf8489`.
- **Imported Version:** `2.8.20261122.0`.
- **Imported Last Updated:** `2026-11-22`.
- **Generated status:** Upstream generates the consumer from normative `STYLE_GUIDE.md`; see its [source-ownership instructions](https://github.com/franklesniak/TerraformStyleGuide/blob/757059637ad94854c31d64eca35436a0c36c9a1c/AGENTS.md).
- **Destination:** [`.github/instructions/terraform.instructions.md`](../.github/instructions/terraform.instructions.md).
- **Deliberate local content differences:** None at import. The destination is a protected vendored snapshot, not a locally generated file.

<!-- template-sync: end terraform-reference-only -->
