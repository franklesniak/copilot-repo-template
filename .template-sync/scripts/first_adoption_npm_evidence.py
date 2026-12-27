"""Parse captured npm evidence for first-adoption reports."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from datetime import date
from typing import cast
from urllib.parse import urlsplit

_SEVERITIES = ("info", "low", "moderate", "high", "critical")
_COUNT_KEYS = (*_SEVERITIES, "total")
_PACKAGE_NAME = re.compile(r"(?:@[A-Za-z0-9_][A-Za-z0-9_.-]*/)?[A-Za-z0-9_][A-Za-z0-9_.-]*")
_WORKSPACE_PART = re.compile(r"[A-Za-z0-9_.-]+")
_GHSA_ID_PATTERN = r"GHSA-[a-z0-9]{4}-[a-z0-9]{4}-[a-z0-9]{4}"
_GHSA_ID = re.compile(_GHSA_ID_PATTERN)
_GHSA_PATH = re.compile(rf"/advisories/({_GHSA_ID_PATTERN})")
_NPM_SOURCE_ID = re.compile(r"[1-9][0-9]{0,15}")
_DEPENDENCY_KINDS = {"prod", "dev", "optional", "peer"}
_EXPECTATION_FIELDS = {"manifest_sha256", "lock_sha256", "dependency_scope", "expected_moderate"}
_EXPECTED_MODERATE_FIELDS = {"package", "locations", "advisory_ids"}
_SHA256 = re.compile(r"[0-9a-f]{64}")
_ADVISORY_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
_CVE_RECORD_QUERY = re.compile(r"id=CVE-[0-9]{4}-[0-9]{4,}")
_DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_SOURCE_PATH = re.compile(r"(?:[A-Za-z0-9._~!$&'()*+,;=:@/-]|%[0-9A-Fa-f]{2})*")
_OBSERVATION_FIELDS = {"observed_date", "package", "version", "location", "severity", "source_url"}
_MAINTENANCE_EVIDENCE_FIELDS = {"manifest_sha256", "lock_sha256", "notes"}
_MAINTENANCE_NOTE_FIELDS = {
    "package",
    "version",
    "location",
    "chain",
    "item_sha256",
    "observed_date",
    "source_url",
    "observation",
}
_MAX_MAINTENANCE_NOTES = 512
_LOCK_VERSION = re.compile(
    r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
    r"(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
)
# Later dependency groups take precedence for a name, matching npm's edge order.
_INSTALLED_DEPENDENCY_GROUPS = ("peerDependencies", "dependencies", "optionalDependencies")
_ROOT_DEPENDENCY_GROUPS = (*_INSTALLED_DEPENDENCY_GROUPS, "devDependencies")
_MAX_LOCK_CHAIN_STEPS = 50_000
_MAX_LOCK_CHAIN_COMPONENTS = 200_000
_MAX_NPM_SOURCE_ID = (1 << 53) - 1  # npm serializes numbers using JavaScript Number.


@dataclass(frozen=True)
class NpmAuditFinding:
    """One affected package with its reported severity and validated evidence."""

    package: str
    severity: str
    locations: tuple[str, ...]
    advisory_ids: tuple[str, ...]


@dataclass(frozen=True)
class NpmAuditReport:
    """Per-package findings and the reconciled npm severity counts."""

    counts: tuple[tuple[str, int], ...]
    findings: tuple[NpmAuditFinding, ...]


@dataclass(frozen=True)
class NpmModerateExpectation:
    """The expected locations and advisory IDs for one moderate audit finding."""

    package: str
    locations: tuple[str, ...]
    advisory_ids: tuple[str, ...]


@dataclass(frozen=True)
class NpmAuditExpectation:
    """Documented moderate findings for an exact manifest, lockfile, and dependency scope."""

    manifest_sha256: str
    lock_sha256: str
    dependency_scope: tuple[str, ...]
    expected_moderate: tuple[NpmModerateExpectation, ...]


@dataclass(frozen=True)
class NpmOwningChain:
    """Pair a canonical package chain with the root dependency declarations that reach it."""

    packages: tuple[str, ...]
    root_dependencies: tuple[str, ...]


@dataclass(frozen=True)
class NpmLockInstance:
    """One locked install location and its logical dependency paths from the root."""

    package: str
    version: str
    location: str
    owning_chains: tuple[NpmOwningChain, ...]
    deprecated: bool

    @property
    def chains(self) -> tuple[tuple[str, ...], ...]:
        """Preserve the canonical package chains used by existing reports and checklist items."""
        return tuple(chain.packages for chain in self.owning_chains)

    def dependency_path(self, chain: tuple[str, ...]) -> NpmDependencyPath:
        """Identify this instance along the selected owning chain."""

        return NpmDependencyPath(self.package, self.version, self.location, chain)


@dataclass(frozen=True)
class NpmLockInventory:
    """Keep reported instances and the verified graph's required audit scope."""

    instances: tuple[NpmLockInstance, ...]
    dependency_kinds: frozenset[str]


@dataclass(frozen=True)
class NpmAdvisoryObservation:
    """One supplied advisory observation for an exact npm install instance."""

    observed_date: date
    package: str
    version: str
    location: str
    severity: str
    advisory_id: str | None
    source_url: str
    patched_version_listing: str | None = None


@dataclass(frozen=True)
class NpmAdvisoryEvidence:
    """Dated observations bound to a supplied npm manifest and lockfile identity."""

    manifest_sha256: str
    lock_sha256: str
    observations: tuple[NpmAdvisoryObservation, ...]


@dataclass(frozen=True)
class NpmDependencyPath:
    """One installed package and one of its verified dependency chains."""

    package: str
    version: str
    location: str
    chain: tuple[str, ...]


@dataclass(frozen=True)
class NpmMaintenanceNote:
    """An attributed maintenance observation for one exact preview item."""

    path: NpmDependencyPath
    item_sha256: str
    observed_date: date
    source_url: str
    observation: str


@dataclass(frozen=True)
class NpmMaintenanceEvidence:
    """A set of optional preview notes for a specific npm input pair."""

    manifest_sha256: str
    lock_sha256: str
    notes: tuple[NpmMaintenanceNote, ...]


def _is_package_name(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) <= 214
        and _PACKAGE_NAME.fullmatch(value) is not None
        and not value.startswith("_")
        and value.lower() not in {"node_modules", "favicon.ico"}
    )


def _is_install_location(location: str) -> bool:
    parts = location.split("/")
    if "node_modules" not in parts:
        return False
    first_install = parts.index("node_modules")
    if any(
        part in {".", ".."} or _WORKSPACE_PART.fullmatch(part) is None
        for part in parts[:first_install]
    ):
        return False

    index = first_install
    while index + 1 < len(parts) and parts[index] == "node_modules":
        package_start = index + 1
        package_end = package_start + (2 if parts[package_start].startswith("@") else 1)
        package = "/".join(parts[package_start:package_end])
        if not _is_package_name(package):
            return False
        index = package_end
    return index == len(parts)


def _is_audit_advisory_id(value: str) -> bool:
    return _GHSA_ID.fullmatch(value) is not None or (
        _NPM_SOURCE_ID.fullmatch(value) is not None and int(value) <= _MAX_NPM_SOURCE_ID
    )


def _parse_moderate_expectation(value: object) -> NpmModerateExpectation | None:
    if not isinstance(value, dict):
        return None
    record = cast(dict[str, object], value)
    if record.keys() != _EXPECTED_MODERATE_FIELDS:
        return None
    package = record["package"]
    raw_locations = record["locations"]
    raw_advisory_ids = record["advisory_ids"]
    if (
        not isinstance(package, str)
        or not _is_package_name(package)
        or not isinstance(raw_locations, list)
        or not raw_locations
        or not isinstance(raw_advisory_ids, list)
    ):
        return None

    locations: set[str] = set()
    for location in cast(list[object], raw_locations):
        if (
            not isinstance(location, str)
            or not _is_install_location(location)
            or location in locations
        ):
            return None
        locations.add(location)

    advisory_ids: set[str] = set()
    for advisory_id in cast(list[object], raw_advisory_ids):
        if (
            not isinstance(advisory_id, str)
            or not _is_audit_advisory_id(advisory_id)
            or advisory_id in advisory_ids
        ):
            return None
        advisory_ids.add(advisory_id)
    return NpmModerateExpectation(package, tuple(sorted(locations)), tuple(sorted(advisory_ids)))


def parse_npm_audit_expectation(payload: object) -> NpmAuditExpectation | None:
    """Validate decoded JSON and return its canonical expectation or None for invalid data.

    An empty list of expected findings documents zero moderate findings. A supported
    metavulnerability row can have no advisory IDs, so an empty ID list is valid.
    """
    if not isinstance(payload, dict):
        return None
    expectation = cast(dict[str, object], payload)
    if expectation.keys() != _EXPECTATION_FIELDS:
        return None
    manifest_sha256 = expectation["manifest_sha256"]
    lock_sha256 = expectation["lock_sha256"]
    raw_scope = expectation["dependency_scope"]
    raw_findings = expectation["expected_moderate"]
    if (
        not isinstance(manifest_sha256, str)
        or _SHA256.fullmatch(manifest_sha256) is None
        or not isinstance(lock_sha256, str)
        or _SHA256.fullmatch(lock_sha256) is None
        or not isinstance(raw_scope, list)
        or not raw_scope
        or not isinstance(raw_findings, list)
    ):
        return None

    scope: set[str] = set()
    for kind in cast(list[object], raw_scope):
        if not isinstance(kind, str) or kind not in _DEPENDENCY_KINDS or kind in scope:
            return None
        scope.add(kind)

    # An npm audit v2 report has at most one row per package.
    findings: dict[str, NpmModerateExpectation] = {}
    for value in cast(list[object], raw_findings):
        finding = _parse_moderate_expectation(value)
        if finding is None or finding.package in findings:
            return None
        findings[finding.package] = finding

    return NpmAuditExpectation(
        manifest_sha256,
        lock_sha256,
        tuple(sorted(scope)),
        tuple(findings[package] for package in sorted(findings)),
    )


def _is_evidence_source_url(value: str) -> bool:
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
    except ValueError:
        return False
    if (
        parsed.scheme != "https"
        or parsed.geturl() != value
        or host is None
        or not parsed.netloc.isascii()
        or parsed.netloc.lower() != host
        or len(host) > 253
        or any(_DNS_LABEL.fullmatch(label) is None for label in host.split("."))
        or _SOURCE_PATH.fullmatch(parsed.path) is None
        or parsed.fragment
    ):
        return False
    # CVE Record uses a query parameter for its record identifier.
    return not parsed.query or (
        host in {"cve.org", "www.cve.org"}
        and parsed.path == "/CVERecord"
        and _CVE_RECORD_QUERY.fullmatch(parsed.query) is not None
    )


def _parse_advisory_observation(value: object) -> NpmAdvisoryObservation | None:
    if not isinstance(value, dict):
        return None
    record = cast(dict[str, object], value)
    if record.keys() - {"advisory_id", "patched_version_listing"} != _OBSERVATION_FIELDS:
        return None
    raw_date = record["observed_date"]
    package = record["package"]
    version = record["version"]
    location = record["location"]
    severity = record["severity"]
    advisory_id = record.get("advisory_id")
    source_url = record["source_url"]
    patched_version_listing = record.get("patched_version_listing")
    if (
        not isinstance(raw_date, str)
        or not isinstance(package, str)
        or not _is_package_name(package)
        or not isinstance(version, str)
        or len(version) > 256
        or _LOCK_VERSION.fullmatch(version) is None
        or not isinstance(location, str)
        or not _is_install_location(location)
        or not isinstance(severity, str)
        or severity not in _SEVERITIES
        or (
            advisory_id is not None
            and (not isinstance(advisory_id, str) or _ADVISORY_ID.fullmatch(advisory_id) is None)
        )
        or not isinstance(source_url, str)
        or not _is_evidence_source_url(source_url)
        or patched_version_listing not in (None, "listed", "none-listed")
    ):
        return None
    try:
        observed_date = date.fromisoformat(raw_date)
    except ValueError:
        return None
    if observed_date.isoformat() != raw_date:
        return None
    return NpmAdvisoryObservation(
        observed_date,
        package,
        version,
        location,
        severity,
        advisory_id,
        source_url,
        cast(str | None, patched_version_listing),
    )


def parse_npm_advisory_evidence(payload: object) -> NpmAdvisoryEvidence | None:
    """Validate supplied JSON evidence without verifying its source references."""
    if not isinstance(payload, dict):
        return None
    evidence = cast(dict[str, object], payload)
    manifest_sha256 = evidence.get("manifest_sha256")
    lock_sha256 = evidence.get("lock_sha256")
    raw_observations = evidence.get("observations")
    if (
        not isinstance(manifest_sha256, str)
        or _SHA256.fullmatch(manifest_sha256) is None
        or not isinstance(lock_sha256, str)
        or _SHA256.fullmatch(lock_sha256) is None
        or not isinstance(raw_observations, list)
    ):
        return None

    observations: list[NpmAdvisoryObservation] = []
    identities: set[tuple[date, str, str, str, str | None]] = set()
    for value in cast(list[object], raw_observations):
        observation = _parse_advisory_observation(value)
        if observation is None:
            return None
        identity = (
            observation.observed_date,
            observation.package,
            observation.version,
            observation.location,
            observation.advisory_id,
        )
        if identity in identities:
            return None
        identities.add(identity)
        observations.append(observation)
    return NpmAdvisoryEvidence(manifest_sha256, lock_sha256, tuple(observations))


def _parse_maintenance_note(value: object, *, today: date) -> NpmMaintenanceNote | None:
    if not isinstance(value, dict):
        return None
    record = cast(dict[str, object], value)
    if record.keys() != _MAINTENANCE_NOTE_FIELDS:
        return None
    package = record["package"]
    version = record["version"]
    location = record["location"]
    chain = record["chain"]
    item_sha256 = record["item_sha256"]
    raw_date = record["observed_date"]
    source_url = record["source_url"]
    observation = record["observation"]
    if (
        not isinstance(package, str)
        or not _is_package_name(package)
        or not isinstance(version, str)
        or len(version) > 256
        or _LOCK_VERSION.fullmatch(version) is None
        or not isinstance(location, str)
        or len(location) > 4096
        or not _is_install_location(location)
        or not isinstance(chain, list)
        or not 1 <= len(chain) <= 128
        or not all(_is_package_name(part) for part in cast(list[object], chain))
        or chain[-1] != package
        or not isinstance(item_sha256, str)
        or _SHA256.fullmatch(item_sha256) is None
        or not isinstance(raw_date, str)
        or len(raw_date) != 10
        or not isinstance(source_url, str)
        or len(source_url) > 2048
        or not _is_evidence_source_url(source_url)
        or not isinstance(observation, str)
        or not 1 <= len(observation) <= 1000
        or not observation.isprintable()
        or observation != observation.strip()
    ):
        return None
    try:
        observed_date = date.fromisoformat(raw_date)
    except ValueError:
        return None
    if observed_date > today or observed_date.isoformat() != raw_date:
        return None
    return NpmMaintenanceNote(
        NpmDependencyPath(package, version, location, tuple(cast(list[str], chain))),
        item_sha256,
        observed_date,
        source_url,
        observation,
    )


def parse_npm_maintenance_evidence(
    payload: object, *, today: date
) -> NpmMaintenanceEvidence | None:
    """Parse bounded maintenance notes from a decoded JSON object.

    Args:
        payload: Object with manifest_sha256, lock_sha256 and notes. Each note
            supplies package, version, location, chain, item_sha256,
            observed_date, source_url and observation.
        today: Latest permitted observation date.

    Returns:
        The input identities and notes in input order, or None for invalid
        fields, duplicate paths or item digests, or more than 512 notes.
        Versions allow up to 256 characters, locations up to 4096, chains
        1 to 128 package names, and HTTPS source URLs up to 2048 characters.
        Observations allow 1 to 1000 printable characters without outer
        whitespace. Each canonical chain ends with the note's package name.

    A valid but stale item digest can be counted as unmatched after parsing.
    Parsing performs no I/O and does not verify digests against current inputs,
    verify claims or authorize an action.
    """

    if not isinstance(payload, dict):
        return None
    evidence = cast(dict[str, object], payload)
    if evidence.keys() != _MAINTENANCE_EVIDENCE_FIELDS:
        return None
    manifest_sha256 = evidence["manifest_sha256"]
    lock_sha256 = evidence["lock_sha256"]
    raw_notes = evidence["notes"]
    if (
        not isinstance(manifest_sha256, str)
        or _SHA256.fullmatch(manifest_sha256) is None
        or not isinstance(lock_sha256, str)
        or _SHA256.fullmatch(lock_sha256) is None
        or not isinstance(raw_notes, list)
        or len(raw_notes) > _MAX_MAINTENANCE_NOTES
    ):
        return None
    notes: dict[NpmDependencyPath, NpmMaintenanceNote] = {}
    item_digests: set[str] = set()
    for raw_note in cast(list[object], raw_notes):
        note = _parse_maintenance_note(raw_note, today=today)
        if note is None or note.path in notes or note.item_sha256 in item_digests:
            return None
        notes[note.path] = note
        item_digests.add(note.item_sha256)
    return NpmMaintenanceEvidence(manifest_sha256, lock_sha256, tuple(notes.values()))


def _parse_ghsa_id(url: object) -> str | None:
    if not isinstance(url, str):
        return None
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    if parsed.scheme != "https" or parsed.hostname != "github.com" or parsed.geturl() != url:
        return None
    if parsed.netloc != "github.com" or parsed.query or parsed.fragment:
        return None
    match = _GHSA_PATH.fullmatch(parsed.path)
    return match.group(1) if match else None


def _parse_advisory_ids(raw_via: object, package: str) -> tuple[str, ...] | None:
    if not isinstance(raw_via, list) or not raw_via:
        return None
    advisory_ids: set[str] = set()
    for cause in cast(list[object], raw_via):
        # npm uses package names for metavulnerabilities. Their direct advisory IDs
        # cannot be inferred from the referencing entry.
        if _is_package_name(cause):
            continue
        if not isinstance(cause, dict):
            return None
        advisory = cast(dict[str, object], cause)
        source = advisory.get("source")
        if "source" in advisory:
            if (
                not isinstance(source, int)
                or isinstance(source, bool)
                or not 0 < source <= _MAX_NPM_SOURCE_ID
            ):
                return None
            advisory_ids.add(str(source))
        ghsa_id = _parse_ghsa_id(advisory.get("url"))
        if ghsa_id is not None:
            advisory_ids.add(ghsa_id)
        if source is None and ghsa_id is None:
            severity = advisory.get("severity")
            version_range = advisory.get("range")
            if (
                advisory.get("name") != package
                or advisory.get("dependency") != package
                or severity not in _SEVERITIES
                or not isinstance(version_range, str)
                or not version_range
            ):
                return None
    return tuple(sorted(advisory_ids))


def _parse_finding(package: str, raw_finding: object) -> NpmAuditFinding | None:
    if not isinstance(raw_finding, dict):
        return None
    finding = cast(dict[str, object], raw_finding)
    severity = finding.get("severity")
    raw_locations = finding.get("nodes")
    if (
        finding.get("name") != package
        or not isinstance(severity, str)
        or severity not in _SEVERITIES
        or not isinstance(raw_locations, list)
        or not raw_locations
    ):
        return None

    locations: set[str] = set()
    for location in cast(list[object], raw_locations):
        if not isinstance(location, str) or not _is_install_location(location):
            return None
        locations.add(location)
    advisory_ids = _parse_advisory_ids(finding.get("via"), package)
    if advisory_ids is None:
        return None
    return NpmAuditFinding(package, severity, tuple(sorted(locations)), advisory_ids)


def parse_npm_audit_payload(payload: object) -> NpmAuditReport | None:
    """Return a complete npm audit v2 report or None for unusable evidence.

    The input is the decoded JSON value. The caller retains command status and
    scope separately. Counts describe package entries, which may each cover
    multiple install locations and advisories.
    """
    if not isinstance(payload, dict):
        return None
    report = cast(dict[str, object], payload)
    version = report.get("auditReportVersion")
    metadata = report.get("metadata")
    raw_findings = report.get("vulnerabilities")
    if (
        "error" in report
        or not isinstance(version, int)
        or version != 2
        or not isinstance(metadata, dict)
        or not isinstance(raw_findings, dict)
    ):
        return None
    raw_counts = cast(dict[str, object], metadata).get("vulnerabilities")
    if not isinstance(raw_counts, dict) or raw_counts.keys() != set(_COUNT_KEYS):
        return None

    counts: dict[str, int] = {}
    for key in _COUNT_KEYS:
        count = cast(dict[str, object], raw_counts)[key]
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            return None
        counts[key] = count
    if counts["total"] != len(raw_findings):
        return None

    findings: list[NpmAuditFinding] = []
    for package, raw_finding in cast(dict[object, object], raw_findings).items():
        if not isinstance(package, str) or not _is_package_name(package):
            return None
        finding = _parse_finding(package, raw_finding)
        if finding is None:
            return None
        findings.append(finding)
    observed_counts = Counter(finding.severity for finding in findings)
    if any(counts[severity] != observed_counts[severity] for severity in _SEVERITIES):
        return None

    return NpmAuditReport(
        tuple(counts.items()), tuple(sorted(findings, key=lambda finding: finding.package))
    )


def _parse_lock_dependency_groups(
    package: dict[str, object], groups: tuple[str, ...]
) -> dict[str, dict[str, str]] | None:
    dependencies: dict[str, dict[str, str]] = {}
    for group in groups:
        raw_dependencies = package.get(group, {})
        if not isinstance(raw_dependencies, dict):
            return None
        parsed: dict[str, str] = {}
        for name, spec in cast(dict[object, object], raw_dependencies).items():
            if not isinstance(name, str) or not _is_package_name(name) or not isinstance(spec, str):
                return None
            parsed[name] = spec
        dependencies[group] = parsed
    return dependencies


def _parse_optional_peers(package: dict[str, object]) -> set[str] | None:
    raw_metadata = package.get("peerDependenciesMeta", {})
    if not isinstance(raw_metadata, dict):
        return None
    optional_peers: set[str] = set()
    for name, metadata in cast(dict[object, object], raw_metadata).items():
        if (
            not isinstance(name, str)
            or not _is_package_name(name)
            or not isinstance(metadata, dict)
        ):
            return None
        optional = cast(dict[str, object], metadata).get("optional", False)
        if not isinstance(optional, bool):
            return None
        if optional:
            optional_peers.add(name)
    return optional_peers


def _parse_locked_instance(location: str, entry: dict[str, object]) -> NpmLockInstance | None:
    install_name = location.rpartition("/node_modules/")[2].removeprefix("node_modules/")
    name = entry.get("name", install_name)
    version = entry.get("version")
    if (
        entry.get("link", False) is not False
        or not isinstance(name, str)
        or not _is_package_name(name)
        or not isinstance(version, str)
        or len(version) > 256
        or _LOCK_VERSION.fullmatch(version) is None
        or ("deprecated" in entry and not isinstance(entry["deprecated"], str))
    ):
        return None
    return NpmLockInstance(name, version, location, (), "deprecated" in entry)


def _resolve_lock_location(
    owner: str, name: str, instances: dict[str, NpmLockInstance]
) -> str | None:
    while owner:
        nested = f"{owner}/node_modules/{name}"
        if nested in instances:
            return nested
        owner = owner.rpartition("/node_modules/")[0]
    hoisted = f"node_modules/{name}"
    return hoisted if hoisted in instances else None


def _resolve_lock_edges(
    owner: str,
    dependencies: dict[str, dict[str, str]],
    optional_peers: set[str],
    instances: dict[str, NpmLockInstance],
) -> dict[str, str] | None:
    declarations: dict[str, tuple[str, str]] = {}
    for group, entries in dependencies.items():
        for name, spec in entries.items():
            declarations[name] = (group, spec)

    locations: dict[str, str] = {}
    for name, (group, spec) in declarations.items():
        expected_name = name
        if spec.startswith("npm:"):
            alias = spec.removeprefix("npm:")
            version_start = alias.find("@", 1)
            expected_name = alias[:version_start] if version_start != -1 else alias
            if not _is_package_name(expected_name):
                return None
        location = _resolve_lock_location(owner, name, instances)
        is_peer = group == "peerDependencies"
        if location is None:
            if group == "optionalDependencies" or (is_peer and name in optional_peers):
                continue
            return None
        if owner and is_peer and location == f"{owner}/node_modules/{name}":
            # A peer installed as the dependent's child is invalid in npm's tree.
            return None
        if instances[location].package != expected_name:
            return None
        locations[location] = group
    return locations


def _required_dependency_kinds(edges: dict[str, dict[str, str]]) -> frozenset[str]:
    """Collect direct dependency kinds and optional and peer paths from the root."""

    kinds_by_group = {
        "dependencies": "prod",
        "devDependencies": "dev",
        "optionalDependencies": "optional",
        "peerDependencies": "peer",
    }
    root_edges = edges[""]
    kinds = {kinds_by_group[group] for group in root_edges.values()}
    seen: set[str] = set()
    pending = list(root_edges)
    while pending:
        owner = pending.pop()
        if owner in seen:
            continue
        seen.add(owner)
        for location, group in edges[owner].items():
            if group in {"optionalDependencies", "peerDependencies"}:
                kinds.add(kinds_by_group[group])
            pending.append(location)
    return frozenset(kinds)


def _collect_lock_chains(
    edges: dict[str, tuple[str, ...]],
    instances: dict[str, NpmLockInstance],
    selected: set[str],
) -> dict[str, dict[tuple[str, ...], set[str]]] | None:
    owners: dict[str, set[str]] = {}
    for owner, dependencies in edges.items():
        for dependency in dependencies:
            owners.setdefault(dependency, set()).add(owner)
    # Prune branches that cannot lead to any selected location before enumerating paths.
    relevant = set(selected)
    pending = list(selected)
    while pending:
        for owner in owners.get(pending.pop(), set()) - relevant:
            relevant.add(owner)
            pending.append(owner)
    relevant_edges = {
        owner: tuple(location for location in edges[owner] if location in relevant)
        for owner in relevant
    }
    chains: dict[str, dict[tuple[str, ...], set[str]]] = {location: {} for location in selected}

    path = [""]
    names: list[str] = []
    visited = {""}
    stack = [iter(relevant_edges.get("", ()))]
    steps = 0
    chain_components = 0
    while stack:
        location = next(stack[-1], None)
        if location is None:
            stack.pop()
            visited.remove(path.pop())
            if names:
                names.pop()
            continue
        steps += 1
        if steps > _MAX_LOCK_CHAIN_STEPS:
            return None
        if location in visited:
            continue
        path.append(location)
        names.append(instances[location].package)
        visited.add(location)
        if location in chains:
            chain_components += len(names)
            if chain_components > _MAX_LOCK_CHAIN_COMPONENTS:
                return None
            # Root edges resolve by the declared name, including npm aliases.
            root_dependency = path[1].removeprefix("node_modules/")
            chains[location].setdefault(tuple(names), set()).add(root_dependency)
        stack.append(iter(relevant_edges[location]))
    return chains


def parse_npm_lock_inventory(
    lock_payload: object, manifest_payload: object, *, focus_packages: frozenset[str]
) -> NpmLockInventory | None:
    """Resolve npm v3 lock paths and identify the declared roots that reach them.

    Args:
        lock_payload: Decoded npm v3 lockfile with supported package locations.
        manifest_payload: Decoded manifest whose root declarations match the lock.
        focus_packages: Canonical package names to retain alongside deprecated installs.

    Returns:
        The retained installations and declared dependency kinds, or None for
        incompatible declarations, unsupported workspaces or links, malformed
        metadata, or an exceeded chain budget. Each owning chain contains
        canonical package names from the root dependency to the installed
        package and the sorted, distinct declaration names that reach it.
        An empty chain collection identifies an unverified route from the root.

    For example, lint-alias can be a declared root for a chain starting with
    example-cli. Multiple aliases can reach the same canonical chain.
    Resolution performs no I/O and checks neither version ranges nor OS filters.
    """
    if not isinstance(lock_payload, dict) or not isinstance(manifest_payload, dict):
        return None
    lock = cast(dict[str, object], lock_payload)
    manifest = cast(dict[str, object], manifest_payload)
    lock_version = lock.get("lockfileVersion")
    raw_packages = lock.get("packages")
    if not isinstance(lock_version, int) or lock_version != 3 or not isinstance(raw_packages, dict):
        return None
    packages = cast(dict[object, object], raw_packages)
    raw_root = packages.get("")
    if not isinstance(raw_root, dict):
        return None
    root = cast(dict[str, object], raw_root)
    if "workspaces" in root or "workspaces" in manifest or root.get("link", False) is not False:
        return None
    root_dependencies = _parse_lock_dependency_groups(root, _ROOT_DEPENDENCY_GROUPS)
    root_optional_peers = _parse_optional_peers(root)
    if (
        root_dependencies is None
        or root_dependencies != _parse_lock_dependency_groups(manifest, _ROOT_DEPENDENCY_GROUPS)
        or root_optional_peers is None
        or root_optional_peers != _parse_optional_peers(manifest)
    ):
        return None

    instances: dict[str, NpmLockInstance] = {}
    entries: dict[str, dict[str, object]] = {}
    for location, raw_entry in packages.items():
        if location == "":
            continue
        if (
            not isinstance(location, str)
            or not location.startswith("node_modules/")
            or not _is_install_location(location)
            or not isinstance(raw_entry, dict)
        ):
            return None
        entry = cast(dict[str, object], raw_entry)
        instance = _parse_locked_instance(location, entry)
        if instance is None:
            return None
        instances[location] = instance
        entries[location] = entry

    root_edges = _resolve_lock_edges("", root_dependencies, root_optional_peers, instances)
    if root_edges is None:
        return None
    edges = {"": root_edges}
    for location, entry in entries.items():
        dependencies = _parse_lock_dependency_groups(entry, _INSTALLED_DEPENDENCY_GROUPS)
        optional_peers = _parse_optional_peers(entry)
        if dependencies is None or optional_peers is None:
            return None
        destinations = _resolve_lock_edges(location, dependencies, optional_peers, instances)
        if destinations is None:
            return None
        edges[location] = destinations

    selected = {
        location
        for location, instance in instances.items()
        if instance.package in focus_packages or instance.deprecated
    }
    chains = _collect_lock_chains(
        {owner: tuple(destinations) for owner, destinations in edges.items()},
        instances,
        selected,
    )
    if chains is None:
        return None
    focused_instances = tuple(
        NpmLockInstance(
            instance.package,
            instance.version,
            instance.location,
            tuple(
                NpmOwningChain(packages, tuple(sorted(root_dependencies)))
                for packages, root_dependencies in sorted(chains[instance.location].items())
            ),
            instance.deprecated,
        )
        for instance in sorted(
            (instances[location] for location in selected),
            key=lambda instance: (instance.package, instance.location),
        )
    )
    return NpmLockInventory(focused_instances, _required_dependency_kinds(edges))
