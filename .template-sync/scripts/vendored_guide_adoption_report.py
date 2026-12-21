"""Observe vendored guides during first adoption without changing candidate files."""

from __future__ import annotations

import hashlib
import importlib.util
import stat
import sys
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType
from typing import Literal

from vendored_guide_adoption_evidence import (
    Action,
    GuideAction,
    GuideEvidence,
    applicable_grant,
    attributed,
    blob_value,
    matches_observed_action,
    scoped_decision,
    selected_policy,
    text_value,
)

VERIFIER_PATH = ".github/scripts/verify_vendored_style_guide.py"
MAX_GUIDE_BYTES = 1024 * 1024
NO_LOCAL_DIFFERENCE = {
    None,
    "None.",
    "None at import. The destination is a protected vendored snapshot, not a locally generated file.",
}


@dataclass(frozen=True)
class ImportedGuide:
    """A reviewed origin bound to its exact retained destination."""

    module: str
    repository: str
    revision: str
    source_path: str
    imported_blob: str
    imported_version: str
    imported_date: str

    @property
    def destination(self) -> str:
        """Return the exact protected destination for this guide."""
        return f".github/instructions/{self.module}.instructions.md"

    def record_identity(self) -> tuple[str, ...]:
        """Return all components that the candidate origin must reproduce."""
        return (
            self.repository,
            self.revision,
            self.source_path,
            self.destination,
            self.imported_blob,
            self.imported_version,
            self.imported_date,
        )

    def matches_legacy_origin(self, identity: tuple[object, ...] | None) -> bool:
        """Match the required pin fields and any optional metadata that was recorded."""
        expected = self.record_identity()
        if identity is None or len(identity) != len(expected) or identity[:-2] != expected[:-2]:
            return False
        return all(
            actual is None or actual == pinned
            for actual, pinned in zip(identity[-2:], expected[-2:], strict=True)
        )


# An independent review confirmed this archived pin against upstream Git objects.
# At runtime, the report checks this prior import against the candidate's local evidence.
PRIOR_POWERSHELL_IMPORT = ImportedGuide(
    "powershell",
    "franklesniak/PSStyleGuide",
    "986a78cfad02abe9698ee258735d8451abeb9249",
    "powershell.instructions.md",
    "534762988c0634d34c01059c9acb310e14c24371",
    "2.23.20260726.0",
    "2026-07-26",
)

PREVIOUS_POWERSHELL_IMPORT = ImportedGuide(
    "powershell",
    "franklesniak/PSStyleGuide",
    "c2299be7a84c42b1217b84f2a326cad910a87cc5",
    "powershell.instructions.md",
    "ced1d71e702b7d41a906a7afb16fecf673ffdba9",
    "2.28.20261127.0",
    "2026-11-27",
)

PRIOR_TERRAFORM_IMPORT = ImportedGuide(
    "terraform",
    "franklesniak/TerraformStyleGuide",
    "71202772d69689ffc0336bd3532e711b27e633bf",
    "terraform.instructions.md",
    "e81f68e38b49eebdb9669eb406c918f64f0e35fd",
    "2.6.20260726.0",
    "2026-07-26",
)

IMPORTED_GUIDES = (
    ImportedGuide(
        "powershell",
        "franklesniak/PSStyleGuide",
        "b4c20703956eab5ebb335767fb22005dd08fd4ed",
        "powershell.instructions.md",
        "fa120ff47fdfd92064bbfe23f04511c6d4ae3fef",
        "2.30.20261128.0",
        "2026-11-28",
    ),
    ImportedGuide(
        "terraform",
        "franklesniak/TerraformStyleGuide",
        "757059637ad94854c31d64eca35436a0c36c9a1c",
        "terraform.instructions.md",
        "df24a7ec737ee085e8880d55a0e7fc7cfaaf8489",
        "2.8.20261122.0",
        "2026-11-22",
    ),
)

Presence = Literal["present", "absent", "unsafe or unreadable"]
Selection = Literal["retained", "excluded", "pending"]
OriginTrust = Literal["verified", "legacy-match", "unavailable", "mismatch"]


@dataclass(frozen=True)
class GuideObservation:
    """Module choice, origin evidence, and observed local bytes stay independent."""

    guide: ImportedGuide
    selection: Selection
    presence: Presence
    observed: str | None = None
    representation: str | None = None
    origin_trust: OriginTrust = "unavailable"
    origin_evidence: str | None = None
    protected_decision: str | None = None
    candidate_evidence: str | None = None
    recorded_origin: tuple[object, ...] | None = None
    metadata_only: bool | None = None
    local_difference: str | None = None
    difference_evidence: str | None = None
    original_guide: ImportedGuide | None = None
    history_problem: str | None = None

    @property
    def disposition(self) -> str:
        """Describe evidence present in this scan without inferring granted authority."""
        if self.selection == "excluded":
            if self.presence == "absent":
                return "Excluded, destination absent, no removal established"
            if self.protected_decision == "SKIP":
                return "Excluded, recorded decision to keep the local destination"
            if self.protected_decision == "REMOVE-LOCAL":
                return "Excluded, removal decision recorded, applied removal unverified"
            return "Excluded, protected removal needs decision or applied-action evidence"
        if self.selection == "pending":
            return "Module selection pending"
        if self.origin_trust not in {"verified", "legacy-match"}:
            return "Retained, origin unverified"
        if self.presence != "present" or self.representation != "Git storage blob":
            return "Retained, candidate unverified"
        if self.observed == self.guide.imported_blob:
            if self.local_difference not in NO_LOCAL_DIFFERENCE:
                return (
                    "Retained bytes match the import, but the recorded local difference disagrees"
                )
            return "Verified unchanged retention"
        return "Unexplained drift, exact-path fork decision needed before further edits"


def load_installed_verifier() -> ModuleType | None:
    """Load the verifier alongside this trusted installation of the report."""
    installed_root = Path(__file__).resolve().parents[2]
    path = installed_root / VERIFIER_PATH
    if path.resolve() != path or not path.is_file():
        return None
    name = "_adoption_vendored_style_guide_verifier"
    module = sys.modules.get(name)
    if module is None:
        spec = importlib.util.spec_from_file_location(name, path)
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return module


def recorded_decision(marker: Mapping[str, object], destination: str) -> str | None:
    """Read a unique exact-path option as evidence from the existing decision inventory."""
    raw = marker.get("protected_file_decisions")
    if not isinstance(raw, list):
        return None
    matches = [
        item.get("decision")
        for item in raw
        if isinstance(item, dict) and item.get("path") == destination
    ]
    choices = {"TAKE", "MERGE", "SKIP", "REMOVE-LOCAL", "DEFER", "PROTECTED-REVIEW"}
    if len(matches) == 1 and isinstance(matches[0], str) and matches[0] in choices:
        return matches[0]
    return None


def raw_observation(path: Path) -> tuple[Presence, str | None]:
    """Retain an exact byte digest when a Git storage representation is unavailable."""
    try:
        if path.resolve() != path:
            return "unsafe or unreadable", None
        if not stat.S_ISREG(path.lstat().st_mode):
            return "unsafe or unreadable", None
        with path.open("rb") as stream:
            content = stream.read(MAX_GUIDE_BYTES + 1)
    except FileNotFoundError:
        return "absent", None
    except OSError:
        return "unsafe or unreadable", None
    if len(content) > MAX_GUIDE_BYTES:
        return "unsafe or unreadable", None
    return "present", hashlib.sha256(content).hexdigest()


def observe_guides(
    root: Path,
    modules: Collection[str] | None,
    marker: Mapping[str, object],
    evidence: GuideEvidence | None = None,
    histories: Mapping[str, GuideHistory] | None = None,
) -> tuple[GuideObservation, ...]:
    """Report both recognized destinations while keeping the candidate repository read-only."""
    root = root.resolve()
    verifier = load_installed_verifier()
    metadata_paths = (
        {action.path for action in evidence.actions if action.action == "metadata-only"}
        if evidence is not None
        else set()
    )
    report: list[GuideObservation] = []
    for current_import in IMPORTED_GUIDES:
        history = histories.get(current_import.destination) if histories is not None else None
        guide = history.guide if history is not None else current_import
        original_guide = history.original_guide if history is not None else current_import
        history_problem = history.problem if history is not None else None
        decision = recorded_decision(marker, guide.destination)
        requirements = {"agent-instructions", guide.module}
        selection: Selection = "pending"
        if modules is not None:
            selection = "retained" if requirements.issubset(modules) else "excluded"
        presence, observed = raw_observation(root / guide.destination)
        storage = "raw SHA-256" if observed is not None else None
        trust: OriginTrust = "unavailable"
        origin_evidence = "Origin or Git storage verifier unavailable."
        candidate_evidence = None
        identity = None
        metadata_only = None
        local_difference = None
        difference_evidence = None
        if verifier is not None and selection != "excluded":
            try:
                git = verifier.GitCandidates(root)
                identity, local_difference = read_origin_fields(
                    verifier, git.working(verifier.ORIGIN_PATH), guide.module
                )
                expected = guide.record_identity()
                has_refresh = history is not None and history.last_snapshot is not None
                if identity == expected:
                    trust = "verified"
                    if has_refresh:
                        origin_evidence = (
                            "Local Git objects match the supplied archived refresh source record."
                        )
                    else:
                        origin_evidence = "Matches the source pin built into this report."
                elif not has_refresh and guide.matches_legacy_origin(identity):
                    trust = "legacy-match"
                    origin_evidence = (
                        "Matches the required fields of the built-in source pin. "
                        "The origin omits optional imported metadata."
                    )
                elif identity[:-2] == expected[:-2]:
                    trust = "mismatch"
                    origin_evidence = " ".join(
                        (
                            f"{label} is missing."
                            if actual is None
                            else f"{label} differs from the reviewed pin."
                        )
                        for label, actual, pinned in zip(
                            ("Imported version", "Imported last-updated date"),
                            identity[-2:],
                            expected[-2:],
                            strict=True,
                        )
                        if actual != pinned
                    )
                else:
                    trust = "mismatch"
                    origin_evidence = (
                        "Candidate origin differs from the reviewed pin. "
                        f"Recorded {identity[0]}@{identity[1]}:{identity[2]} "
                        f"with blob {identity[4]}."
                    )
            except (OSError, verifier.ProvenanceError) as error:
                origin_evidence = str(error)
            if history_problem is not None:
                trust, origin_evidence = "unavailable", history_problem
            if presence == "present":
                try:
                    candidate = verifier.GitCandidates(root).working(guide.destination)
                    observed, storage = verifier.upstream_blob_id(candidate), "Git storage blob"
                    if trust in {"verified", "legacy-match"} and observed != guide.imported_blob:
                        try:
                            imported = verifier.GitCandidates(root).blob(guide.imported_blob)
                            difference_evidence = describe_content_delta(imported, candidate)
                        except OSError, verifier.ProvenanceError:
                            difference_evidence = (
                                "Imported blob bytes unavailable in local Git storage."
                            )
                    if trust == "verified" and guide.destination in metadata_paths:
                        metadata_only = (
                            verifier.compare(
                                candidate,
                                guide,
                                verify_metadata_only=True,
                            ).status
                            == "metadata-only"
                        )
                except (OSError, verifier.ProvenanceError) as error:
                    candidate_evidence = str(error)
        report.append(
            GuideObservation(
                guide,
                selection,
                presence,
                observed,
                storage,
                trust,
                origin_evidence,
                decision,
                candidate_evidence,
                identity,
                metadata_only,
                local_difference,
                difference_evidence,
                original_guide,
                history_problem,
            )
        )
    return tuple(report)


def read_origin_fields(
    verifier: ModuleType, content: bytes, module: str
) -> tuple[tuple[object, ...], str | None]:
    """Read the durable source identity and recorded local change in Git storage bytes."""
    entry = verifier.read_origin(content, module, include_local_difference=True)
    local_difference: str | None = entry.local_difference
    return (
        (
            entry.repository,
            entry.revision,
            entry.source_path,
            entry.destination,
            entry.imported_blob,
            entry.imported_version,
            entry.imported_date,
        ),
        local_difference,
    )


def describe_content_delta(original: bytes, candidate: bytes) -> str:
    """Locate the first stored-byte change without exposing local file contents."""
    first = next(
        (offset for offset, (left, right) in enumerate(zip(original, candidate)) if left != right),
        min(len(original), len(candidate)),
    )
    original_lines = original.count(b"\n", 0, first) + 1
    return (
        f"Git storage bytes first differ at offset {first}, line {original_lines}. "
        f"Imported length {len(original)}, working length {len(candidate)}."
    )


@dataclass(frozen=True)
class ActionObservation:
    """Report policy, permission and observed result separately."""

    action: Action
    policy: str
    permission: str
    result: str
    verified: bool
    effective_guide: ImportedGuide | None = None
    historical: bool = False


@dataclass(frozen=True)
class GuideHistory:
    """The independently verified import through an ordered history for one path."""

    guide: ImportedGuide
    original_guide: ImportedGuide
    refreshes: tuple[ActionObservation, ...]
    forks: tuple[tuple[GuideAction, ImportedGuide], ...]
    problem: str | None = None
    last_snapshot: GuideObservation | None = None


def guide_histories(evidence: GuideEvidence) -> dict[str, GuideHistory]:
    """Check the corroborated refresh chain without making its grants current."""
    histories: dict[str, GuideHistory] = {}
    if not evidence.corroborated:
        return histories
    for current_import in IMPORTED_GUIDES:
        guide = original_guide = current_import
        refreshes: list[ActionObservation] = []
        forks: list[tuple[GuideAction, ImportedGuide]] = []
        problem = None
        last_snapshot = None
        for action in evidence.history:
            if action.path != guide.destination:
                continue
            prior = guide
            if last_snapshot is None:
                for archived_import in (
                    PRIOR_POWERSHELL_IMPORT,
                    PREVIOUS_POWERSHELL_IMPORT,
                    PRIOR_TERRAFORM_IMPORT,
                ):
                    if (
                        action.path == archived_import.destination
                        and action.grant.get("prior_import") == archived_import.imported_blob
                    ):
                        # Only scoped historical checks can accept this starting point.
                        prior = archived_import
                        break
            if action.action == "fork":
                forks.append((action, prior))
            elif action.action == "refresh":
                snapshot, report = verify_historical_refresh(evidence, action, prior)
                if snapshot is None:
                    problem = f"Historical refresh chain unverified. {report}"
                    break
                if last_snapshot is None:
                    original_guide = prior
                task = action.grant["task"]
                refreshes.append(
                    ActionObservation(
                        "refresh",
                        f"{action.decision['policy']} ({action.decision['actor']}, "
                        f"{action.decision['reference']})",
                        f"Historical grant for task {task}.",
                        f"Verified historical refresh. {report}",
                        False,
                        historical=True,
                    )
                )
                guide = snapshot.guide
                last_snapshot = snapshot
        histories[guide.destination] = GuideHistory(
            guide, original_guide, tuple(refreshes), tuple(forks), problem, last_snapshot
        )
    return histories


def verify_historical_refresh(
    evidence: GuideEvidence, action: GuideAction, guide: ImportedGuide
) -> tuple[GuideObservation | None, str]:
    """Check an archived result and origin against the previous validated import."""
    task = text_value(action.grant.get("task"))
    receipt_blob = blob_value(action.receipt.get("after"))
    origin_blob = blob_value(action.receipt.get("origin_blob"))
    if task is None or task == evidence.task or receipt_blob is None or origin_blob is None:
        return None, "A prior task and captured result and origin blobs are required."
    past = GuideEvidence(task, evidence.checkout, ())
    if (
        selected_policy(action, evidence.checkout, guide.imported_blob) is None
        or not applicable_grant(action, past, guide.imported_blob)
        or not matches_observed_action(action, past, receipt_blob)
    ):
        return None, "The archived refresh lacks the exact prior policy, grant or receipt."
    verifier = load_installed_verifier()
    if verifier is None:
        return None, "The Git storage verifier is unavailable."
    try:
        git = verifier.GitCandidates(Path(evidence.checkout))
        origin = git.blob(origin_blob)
        if (
            verifier.upstream_blob_id(origin) != origin_blob
            or verifier.upstream_blob_id(git.blob(receipt_blob)) != receipt_blob
        ):
            return None, "An archived origin or guide fails its recorded Git blob identity."
        identity, difference = read_origin_fields(verifier, origin, guide.module)
    except OSError, verifier.ProvenanceError:
        return None, "The archived origin or result is unavailable in local Git storage."
    snapshot = GuideObservation(
        guide,
        "retained",
        "present",
        observed=receipt_blob,
        representation="Git storage blob",
        recorded_origin=identity,
        local_difference=difference,
    )
    reviewed, report = verify_refresh(past, action, snapshot)
    if reviewed is None:
        return None, report
    return replace(snapshot, guide=reviewed), report.removeprefix("Verified authorized refresh, ")


def action_observations(
    evidence: GuideEvidence,
    observations: tuple[GuideObservation, ...],
    histories: Mapping[str, GuideHistory],
) -> dict[str, list[ActionObservation]]:
    """Assess recorded decisions against the live exact-path observations."""
    by_path = {item.guide.destination: item for item in observations}
    result: dict[str, list[ActionObservation]] = {}
    for action in evidence.actions:
        observed = by_path[action.path]
        report = assess_action(evidence, action, observed)
        result.setdefault(action.path, []).append(report)
    for path, history in histories.items():
        archived = list(history.refreshes)
        current = by_path[path]
        snapshot = history.last_snapshot
        if snapshot is not None and (
            current.selection == "retained"
            and current.origin_trust == "verified"
            and current.representation == "Git storage blob"
            and current.observed == snapshot.observed
            and current.local_difference == snapshot.local_difference
        ):
            last = archived[-1]
            archived[-1] = replace(
                last,
                verified=True,
                result=last.result + " The archived outcome matches the live guide.",
            )
        if archived:
            result.setdefault(path, []).extend(archived)
        for action, fork_import in history.forks:
            historical = historical_fork(
                evidence, action, current, fork_import, has_refresh=snapshot is not None
            )
            if historical is not None:
                result.setdefault(path, []).append(historical)
    return result


def historical_fork(
    active: GuideEvidence,
    action: GuideAction,
    observed: GuideObservation,
    fork_import: ImportedGuide,
    *,
    has_refresh: bool,
) -> ActionObservation | None:
    """Preserve an independently supplied prior fork without granting current authority."""
    task = text_value(action.grant.get("task"))
    installed_blob = blob_value(action.receipt.get("after"))
    original = fork_import.imported_blob
    policy = selected_policy(action, active.checkout, original)
    if action.action != "fork" or task is None or task == active.task or policy is None:
        return None
    historical = GuideEvidence(task, active.checkout, ())
    difference = text_value(action.receipt.get("effective_difference"))
    if (
        installed_blob is None
        or installed_blob == original
        or difference in NO_LOCAL_DIFFERENCE
        or difference != action.grant.get("effective_difference")
        or not applicable_grant(action, historical, original)
        or not matches_observed_action(action, historical, installed_blob)
    ):
        return None
    matching_origin = observed.guide == fork_import and (
        observed.origin_trust == "verified"
        or (not has_refresh and observed.origin_trust == "legacy-match")
    )
    if not has_refresh and fork_import in (
        PRIOR_POWERSHELL_IMPORT,
        PREVIOUS_POWERSHELL_IMPORT,
        PRIOR_TERRAFORM_IMPORT,
    ):
        # This match describes the archived fork only. The current import is separate.
        matching_origin = observed.history_problem is None and fork_import.matches_legacy_origin(
            observed.recorded_origin
        )
    same_live_result = (
        observed.selection == "retained"
        and matching_origin
        and observed.representation == "Git storage blob"
        and observed.observed == installed_blob
        and observed.local_difference == difference
    )
    effect = (
        "Historical deliberate fork matches the current candidate."
        if same_live_result
        else "Historical deliberate fork recorded; current effect differs or is unverified."
    )
    return ActionObservation(
        action.action,
        f"{policy} ({action.decision['actor']}, {action.decision['reference']})",
        f"Historical grant for task {task}.",
        f"{effect} Import at fork {original}, recorded result {installed_blob}. "
        f"Recorded difference: {difference} ({action.receipt['actor']}, {action.receipt['reference']}).",
        same_live_result,
        historical=True,
    )


def assess_action(
    evidence: GuideEvidence,
    action: GuideAction,
    observed: GuideObservation,
) -> ActionObservation:
    """Bind a reported effect to independently supplied records and current bytes."""
    guide = observed.guide
    expected_selection = "excluded" if action.action == "remove" else "retained"
    policy_required = action.action in {"fork", "refresh"}
    if scoped_decision(action, evidence.checkout, guide.imported_blob, "declined"):
        return ActionObservation(
            action.action,
            f"Recorded decline by {action.decision['actor']} ({action.decision['reference']})",
            "The supplied decision does not grant permission.",
            (
                f"Declined protected {action.action}."
                if evidence.corroborated
                else "Decline uncorroborated. No expected evidence digest was supplied."
            ),
            False,
        )
    selected = selected_policy(action, evidence.checkout, guide.imported_blob)
    policy = selected or (
        "Exact-path decision pending" if policy_required else "No separate policy required"
    )
    if selected is not None:
        policy = f"{selected} ({action.decision['actor']}, {action.decision['reference']})"
    permission = "Current-task protected grant unverified"
    grant = applicable_grant(action, evidence, guide.imported_blob)
    if grant:
        permission = f"Recorded grant ({action.grant['actor']}, {action.grant['reference']})"

    report = "No applied action verified."
    verified = False
    effective_guide = None
    if observed.selection != expected_selection:
        report = f"Action requires the {expected_selection} module selection."
    elif observed.history_problem is not None:
        permission = "Current-task protected grant unverified"
        report = observed.history_problem
    elif not evidence.corroborated:
        report = "No expected evidence digest was supplied for the action records."
    elif (selected is not None or not policy_required) and grant:
        if action.action == "refresh":
            effective_guide, report = verify_refresh(evidence, action, observed)
            verified = effective_guide is not None
        else:
            verified, report = verify_action_result(evidence, action, observed)
    return ActionObservation(action.action, policy, permission, report, verified, effective_guide)


def verify_action_result(
    evidence: GuideEvidence,
    action: GuideAction,
    observed: GuideObservation,
) -> tuple[bool, str]:
    """Verify live results and source-sensitive action requirements."""
    if action.action == "remove":
        if observed.presence == "absent" and matches_observed_action(action, evidence, None):
            return True, (
                "Verified authorized removal, "
                f"before {action.receipt['before']}, after absent "
                f"({action.receipt['actor']}, {action.receipt['reference']})."
            )
        return False, "Protected removal planned or effect unverified."

    if observed.representation != "Git storage blob":
        return False, "Live candidate Git blob unverified."
    if observed.origin_trust != "verified":
        return False, "Original imported source unverified."
    if action.action == "metadata-only":
        if observed.metadata_only is not True:
            return (
                False,
                "Metadata-only reconstruction did not reproduce the complete imported blob.",
            )
        if action.grant.get("after") != observed.observed:
            return False, "The current reconstructed candidate is outside the recorded grant."
        if not matches_observed_action(action, evidence, observed.observed):
            return False, "Metadata-only candidate lacks a matching action receipt."
        return True, "Verified authorized metadata-only divergence. Apply ordinary metadata rules."
    if not matches_observed_action(action, evidence, observed.observed):
        return (
            False,
            "Exact-path fork policy recorded. Applied effect unverified on the live candidate.",
        )
    difference = text_value(action.receipt.get("effective_difference"))
    if difference in NO_LOCAL_DIFFERENCE:
        return False, "The deliberate fork receipt must record a valid effective difference."
    if observed.observed == observed.guide.imported_blob:
        return False, "The live guide matches the import. No deliberate fork effect is verified."
    if (
        difference != action.grant.get("effective_difference")
        or difference != observed.local_difference
    ):
        return False, "The effective difference must match the grant, receipt, and origin entry."
    return True, (
        f"Verified deliberate fork, imported {observed.guide.imported_blob}, "
        f"before {action.receipt['before']}, after {observed.observed} "
        f"({action.receipt['actor']}, {action.receipt['reference']}). "
        f"Recorded difference: {difference}"
    )


def verify_refresh(
    evidence: GuideEvidence,
    action: GuideAction,
    observed: GuideObservation,
) -> tuple[ImportedGuide | None, str]:
    """Require an independent new pin, the current origin record and the live result."""
    if observed.representation != "Git storage blob":
        return None, "Candidate Git blob unverified."
    source = action.reviewed_source
    guide = observed.guide
    next_import = blob_value(source.get("blob"))
    commit = blob_value(source.get("revision"))
    source_id = source.get("id")
    if (
        not attributed(source)
        or source.get("status") != "verified"
        or source.get("repository") != guide.repository
        or source.get("source_path") != guide.source_path
        or source.get("destination") != guide.destination
        or commit is None
        or commit == guide.revision
        or next_import is None
        or action.grant.get("reviewed_source_id") != source_id
        or action.decision.get("reviewed_source_id") != source_id
    ):
        return (
            None,
            "Refresh source is missing an independently verified exact repository, revision, path or blob.",
        )
    version_value = text_value(source.get("imported_version"))
    date_value = text_value(source.get("imported_date"))
    if version_value is None or date_value is None:
        return None, "Refresh source is missing reviewed imported metadata."
    selected_guide = replace(
        guide,
        revision=commit,
        imported_blob=next_import,
        imported_version=version_value,
        imported_date=date_value,
    )
    if observed.recorded_origin != selected_guide.record_identity():
        return None, "The working origin record does not match the exact reviewed refresh source."
    if not matches_observed_action(action, evidence, observed.observed):
        return None, "The live candidate does not establish the authorized refresh effect."
    verifier = load_installed_verifier()
    if verifier is None:
        return None, "The Git storage verifier is unavailable."
    candidate_root = Path(evidence.checkout)
    try:
        new_bytes = read_refresh_source(verifier, candidate_root, guide, source, commit)
        if verifier.upstream_blob_id(new_bytes) != next_import:
            return None, "The reviewed revision does not contain the recorded imported Git blob."
        version, date = verifier.header_fields(new_bytes.split(b"\n"))
        if (version[1].decode("ascii"), date[1].decode("ascii")) != (version_value, date_value):
            return None, "The selected Git blob does not contain the recorded imported metadata."
    except OSError, ValueError:
        return (
            None,
            "The exact source commit and guide bytes could not be verified in the selected upstream checkout.",
        )

    prior_blob = blob_value(action.receipt.get("before"))
    assert prior_blob is not None  # The scoped grant and receipt have already agreed.
    try:
        candidate_git = verifier.GitCandidates(candidate_root)
        before = candidate_git.blob(prior_blob)
        if verifier.upstream_blob_id(before) != prior_blob:
            return None, "The captured pre-refresh bytes do not match the recorded Git blob."
        original = candidate_git.blob(guide.imported_blob)
        if verifier.upstream_blob_id(original) != guide.imported_blob:
            return None, "The prior import bytes do not match the recorded Git blob."
    except OSError, verifier.ProvenanceError:
        return (
            None,
            "The original or captured pre-refresh guide bytes are unavailable in local Git storage.",
        )

    old_difference = text_value(action.receipt.get("preserved_difference"))
    if before != original:
        if old_difference in NO_LOCAL_DIFFERENCE:
            return (
                None,
                "A refresh that preserves a local change needs a valid preserved difference in the receipt.",
            )
        if action.grant.get("preserved_difference") != old_difference:
            return None, "The preserved difference must match the grant and receipt."
        try:
            expected = replay_local_difference(candidate_git.git, original, before, new_bytes)
        except OSError, verifier.ProvenanceError:
            return (
                None,
                "The local change could not be replayed cleanly. A refresh resolution needs review.",
            )
    else:
        if any(
            record.get("preserved_difference") is not None
            for record in (action.grant, action.receipt)
        ):
            return None, "The pre-refresh candidate had no local change to preserve."
        expected = new_bytes
    if expected == new_bytes:
        if observed.local_difference not in NO_LOCAL_DIFFERENCE:
            return (
                None,
                "The working origin records a local difference absent from the refreshed source.",
            )
    elif observed.local_difference != old_difference:
        return (
            None,
            "The working origin does not describe the verified preserved local difference.",
        )
    if verifier.upstream_blob_id(expected) != observed.observed:
        return (
            None,
            "The live candidate differs from the verified source with the prior local change replayed.",
        )
    return selected_guide, (
        f"Verified authorized refresh, prior import {guide.imported_blob}, "
        f"reviewed source {guide.repository}@{commit}:{guide.source_path} blob {next_import}, "
        f"before {action.receipt['before']}, after {observed.observed} "
        f"({action.receipt['actor']}, {action.receipt['reference']})."
    )


def read_refresh_source(
    verifier: ModuleType,
    candidate_root: Path,
    guide: ImportedGuide,
    source: Mapping[str, object],
    commit: str,
) -> bytes:
    """Read the expected Git object from the selected local checkout."""
    selected = source.get("checkout")
    if not isinstance(selected, str):
        raise verifier.ProvenanceError("The reviewed source checkout is missing.")
    checkout = Path(selected)
    if (
        not checkout.is_absolute()
        or checkout.resolve(strict=True) != checkout
        or checkout.is_relative_to(candidate_root)
    ):
        raise verifier.ProvenanceError("The source checkout must be outside the candidate.")
    git = verifier.GitCandidates(checkout, committed_paths={guide.source_path})
    remote = git.git("config", "--local", "--get-all", "remote.origin.url").splitlines()
    expected = {
        f"https://github.com/{guide.repository}".lower().encode("ascii"),
        f"https://github.com/{guide.repository}.git".lower().encode("ascii"),
        f"git@github.com:{guide.repository}.git".lower().encode("ascii"),
        f"ssh://git@github.com/{guide.repository}.git".lower().encode("ascii"),
    }
    if len(remote) != 1 or remote[0].lower() not in expected or git.commit(commit) != commit:
        raise verifier.ProvenanceError(
            "Local Git origin configuration or commit differs from the source record."
        )
    result: bytes = git.committed(guide.source_path, commit)
    return result


def replay_local_difference(
    git: Callable[..., bytes], original: bytes, before: bytes, new: bytes
) -> bytes:
    """Replay the observed local change against the new source in temporary files."""
    with TemporaryDirectory(prefix="adoption-guide-refresh-") as folder:
        files = [Path(folder) / name for name in ("local", "original", "upstream")]
        for path, content in zip(files, (before, original, new), strict=True):
            path.write_bytes(content)
        result = git("merge-file", "--stdout", "--", *(str(path) for path in files))
    return result
