"""Validate the scope of supplied first-adoption decision and action records."""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

Action = Literal["remove", "fork", "metadata-only", "refresh"]
ACTIONS = {"remove", "fork", "metadata-only", "refresh"}
GIT_BLOB = re.compile(r"[0-9a-f]{40}")
SHA256 = re.compile(r"[0-9a-f]{64}")
MAX_EVIDENCE_BYTES = 64 * 1024
EVIDENCE_READ_ERROR = "Unable to read the selected vendored guide evidence."


class GuideEvidenceError(ValueError):
    """An evidence file cannot be interpreted safely."""


@dataclass(frozen=True)
class GuideAction:
    """Records for one contemplated or completed protected action."""

    path: str
    action: Action
    decision: Mapping[str, object]
    grant: Mapping[str, object]
    receipt: Mapping[str, object]
    reviewed_source: Mapping[str, object]


@dataclass(frozen=True)
class GuideEvidence:
    """Evidence deliberately supplied by the adopter for this checkout and task."""

    task: str
    checkout: str
    actions: tuple[GuideAction, ...]
    history: tuple[GuideAction, ...] = ()
    corroborated: bool = False


def mapping(value: object, label: str) -> Mapping[str, object]:
    """Require an object when a record is supplied."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise GuideEvidenceError(f"Expected an object for {label}.")
    return cast(Mapping[str, object], value)


def unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Reject ambiguous repeated evidence fields."""
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise GuideEvidenceError("A vendored guide evidence field is repeated.")
        result[key] = value
    return result


def load_evidence(
    path: Path,
    root: Path,
    task: str,
    guide_paths: Collection[str],
    *,
    expected_sha256: str | None = None,
) -> GuideEvidence:
    """Load bounded records and verify their bytes against an external digest when supplied."""
    expected = expected_sha256.lower() if expected_sha256 is not None else None
    if expected is not None and not SHA256.fullmatch(expected):
        raise GuideEvidenceError("Expected a 64-digit SHA-256 evidence digest.")
    lexical = Path(os.path.abspath(path))
    if lexical.is_relative_to(root.resolve()):
        raise GuideEvidenceError(
            "Select an independent evidence file outside the inspected checkout."
        )
    try:
        if lexical.resolve() != lexical or not lexical.is_file():
            raise GuideEvidenceError("Expected an ordinary evidence file at the selected path.")
        with lexical.open("rb") as stream:
            content = stream.read(MAX_EVIDENCE_BYTES + 1)
        if len(content) > MAX_EVIDENCE_BYTES:
            raise GuideEvidenceError("The vendored guide evidence exceeds its byte limit.")
        if expected is not None and hashlib.sha256(content).hexdigest() != expected:
            raise GuideEvidenceError("The evidence bytes differ from the supplied SHA-256.")
    except (OSError, UnicodeError, RecursionError) as error:
        raise GuideEvidenceError(EVIDENCE_READ_ERROR) from error
    try:
        decoded = json.loads(content, object_pairs_hook=unique_object)
    except GuideEvidenceError:
        raise
    except (ValueError, RecursionError) as error:
        raise GuideEvidenceError(EVIDENCE_READ_ERROR) from error
    document = mapping(decoded, "vendored guide evidence")
    checkout = root.resolve().as_posix()
    if not text_value(task) or document.get("task") != task or document.get("checkout") != checkout:
        raise GuideEvidenceError(
            "Vendored guide evidence does not match the current task and checkout."
        )
    return GuideEvidence(
        task,
        checkout,
        parse_actions(document.get("actions"), guide_paths),
        parse_actions(document.get("history", []), guide_paths, historical=True),
        corroborated=expected is not None,
    )


def parse_actions(
    entries: object,
    guide_paths: Collection[str],
    *,
    historical: bool = False,
) -> tuple[GuideAction, ...]:
    """Parse exact action paths and preserve multiple independently scoped past records."""
    if not isinstance(entries, list):
        raise GuideEvidenceError("Vendored guide evidence actions and history must be arrays.")
    actions = []
    used = set()
    for entry in entries:
        item = mapping(entry, "guide action")
        target, raw_action = item.get("path"), item.get("action")
        if (
            not isinstance(target, str)
            or target not in guide_paths
            or not isinstance(raw_action, str)
            or raw_action not in ACTIONS
        ):
            raise GuideEvidenceError(
                "Guide action must name an exact supported destination and action."
            )
        grant = mapping(item.get("grant"), "grant")
        receipt = mapping(item.get("receipt"), "action receipt")
        identity = (
            target,
            raw_action,
            text_value(grant.get("task")) if historical else None,
            text_value(receipt.get("id")) if historical else None,
        )
        if identity in used:
            raise GuideEvidenceError("A guide action is repeated for the same destination.")
        used.add(identity)
        actions.append(
            GuideAction(
                target,
                cast(Action, raw_action),
                mapping(item.get("decision"), "decision"),
                grant,
                receipt,
                mapping(item.get("reviewed_source"), "reviewed source"),
            )
        )
    return tuple(actions)


def text_value(value: object) -> str | None:
    """Accept a bounded printable label for attribution or a record identifier."""
    if (
        isinstance(value, str)
        and 0 < len(value) <= 250
        and value.strip() == value
        and value.isprintable()
    ):
        return value
    return None


def blob_value(value: object) -> str | None:
    """Return a complete Git SHA-1 blob ID."""
    if isinstance(value, str) and GIT_BLOB.fullmatch(value):
        return value
    return None


def attributed(record: Mapping[str, object]) -> bool:
    """Require a recorded actor, evidence reference and stable record identifier."""
    return all(text_value(record.get(field)) for field in ("actor", "reference", "id"))


def matches_scope(record: Mapping[str, object], action: GuideAction, task: GuideEvidence) -> bool:
    """Compare the current task, checkout, exact path and requested action."""
    return (
        record.get("task") == task.task
        and record.get("checkout") == task.checkout
        and record.get("path") == action.path
        and record.get("action") == action.action
    )


def scoped_decision(
    action: GuideAction,
    checkout: str,
    prior_import: str,
    status: str,
) -> bool:
    """Match an independently recorded owner decision to its exact source and path."""
    decision = action.decision
    return (
        attributed(decision)
        and decision.get("status") == status
        and decision.get("checkout") == checkout
        and decision.get("path") == action.path
        and decision.get("action") == action.action
        and decision.get("prior_import") == prior_import
    )


def selected_policy(action: GuideAction, checkout: str, prior_import: str) -> str | None:
    """Read a separate exact-path owner decision for a fork or refresh."""
    if scoped_decision(action, checkout, prior_import, "approved"):
        return text_value(action.decision.get("policy"))
    return None


def applicable_grant(action: GuideAction, task: GuideEvidence, prior_import: str) -> bool:
    """Require a current-task grant covering the actual content transition."""
    grant = action.grant
    if (
        not attributed(grant)
        or grant.get("status") != "approved"
        or not matches_scope(grant, action, task)
        or grant.get("prior_import") != prior_import
        or blob_value(grant.get("before")) is None
    ):
        return False
    if action.action == "remove":
        return "after" in grant and grant["after"] is None
    return blob_value(grant.get("after")) is not None and (
        action.action == "refresh" or grant["after"] != grant["before"]
    )


def matches_observed_action(
    action: GuideAction,
    task: GuideEvidence,
    observed_blob: str | None,
) -> bool:
    """Match an attributed receipt to the scoped grant and current observation."""
    receipt, grant = action.receipt, action.grant
    return (
        attributed(receipt)
        and matches_scope(receipt, action, task)
        and receipt.get("grant_id") == grant.get("id")
        and (
            action.action not in {"fork", "refresh"}
            or (
                receipt.get("decision_id") == action.decision.get("id")
                and receipt.get("decision_id") != receipt.get("grant_id")
            )
        )
        and text_value(receipt.get("before_reference")) is not None
        and receipt.get("before") == grant.get("before")
        and "after" in receipt
        and receipt["after"] == grant.get("after") == observed_blob
    )
