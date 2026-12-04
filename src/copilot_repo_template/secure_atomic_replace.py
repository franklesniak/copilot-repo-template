"""Linux reference for publishing a file beneath an independently verified root."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import secrets
import stat
import sys
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path


class UnsupportedPublication(RuntimeError):
    """The host or filesystem cannot verify the reference publication contract."""


class UntrustedPublicationDirectory(RuntimeError):
    """The directory does not meet the required ownership and write boundary."""


class UnexpectedFileMetadata(RuntimeError):
    """The destination or staged file failed the expected metadata checks."""


class PublicationUncertain(RuntimeError):
    """Publication, persistence, or private cleanup requires reconciliation."""

    def __init__(self, staging_name: str, *, publication_may_have_occurred: bool = True) -> None:
        self.staging_name = staging_name
        self.publication_may_have_occurred = publication_may_have_occurred
        message = (
            "Publication outcome or cleanup could not be verified"
            if publication_may_have_occurred
            else "Private staging cleanup could not be verified"
        )
        super().__init__(f"{message}: {staging_name}")


@dataclass(frozen=True)
class FileMetadata:
    """Independently supplied ownership, permission bits, and expected attributes."""

    uid: int
    gid: int
    mode: int
    attributes: tuple[tuple[str, bytes], ...] = ()


class RecoveryStatus(StrEnum):
    """Outcome of a recorded publication or synchronized absence of its stage."""

    NO_STAGE = "no-stage"
    UNPUBLISHED = "unpublished"
    PUBLISHED = "published"


_STAGE_PREFIX = ".atomic-publication-"
_RECEIPT = "receipt.json"
_PAYLOAD = "payload"
_RECEIPT_LIMIT = 4096


@dataclass(frozen=True)
class _Receipt:
    filesystem: int
    parent_inode: int
    stage_inode: int
    target: str
    original: tuple[int, int] | None
    payload_inode: int
    size: int
    digest: str


def _directory_open_flags() -> int:
    if sys.platform != "linux" or os.open not in os.supports_dir_fd:
        raise UnsupportedPublication("Publication requires native Linux directory-relative opens.")
    directory = int(getattr(os, "O_DIRECTORY", 0))
    no_follow = int(getattr(os, "O_NOFOLLOW", 0))
    if not directory or not no_follow:
        raise UnsupportedPublication("The no-follow directory-open flags are unavailable.")
    return os.O_RDONLY | directory | no_follow


def _relative_components(target: str) -> list[str]:
    components = target.split("/")
    if any(component in {"", ".", ".."} or "\x00" in component for component in components):
        raise ValueError("The target must use nonempty relative POSIX path components.")
    return components


def _descriptor_mount(fd: int) -> int:
    try:
        lines = Path(f"/proc/self/fdinfo/{fd}").read_text(encoding="ascii").splitlines()
        for line in lines:
            field, _, value = line.partition(":")
            if field == "mnt_id":
                return int(value)
    except (OSError, UnicodeError, ValueError) as exc:
        raise UnsupportedPublication("Unable to verify the directory descriptor mount.") from exc
    raise UnsupportedPublication("The directory descriptor does not report a mount identity.")


def _verify_ext4(mount: int) -> None:
    try:
        lines = Path("/proc/self/mountinfo").read_text(encoding="utf-8", errors="surrogateescape")
    except OSError as exc:
        raise UnsupportedPublication("Unable to verify the local filesystem type.") from exc
    for line in lines.splitlines():
        fields, separator, details = line.partition(" - ")
        if separator and fields.partition(" ")[0] == str(mount):
            if details.partition(" ")[0] == "ext4":
                return
            break
    raise UnsupportedPublication("Reference publication requires a verified ext4 mount.")


def _verify_owned_directory(fd: int) -> None:
    effective_uid = getattr(os, "geteuid", None)
    if effective_uid is None:
        raise UnsupportedPublication("The effective user identity could not be established.")
    metadata = os.fstat(fd)
    if not stat.S_ISDIR(metadata.st_mode):
        raise UntrustedPublicationDirectory("A trusted directory descriptor is required.")
    if metadata.st_uid != effective_uid() or metadata.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise UntrustedPublicationDirectory(
            "Publication directories must belong to the effective user and exclude group and other writers."
        )


def _close_preserving(fd: int, first_error: BaseException) -> None:
    try:
        os.close(fd)
    except OSError as close_error:
        first_error.add_note(f"Closing descriptor {fd} also failed: {close_error}")


@contextmanager
def _owned_descriptor(fd: int) -> Iterator[int]:
    try:
        yield fd
    except BaseException as exc:
        _close_preserving(fd, exc)
        raise
    else:
        os.close(fd)


@contextmanager
def _open_local_parent(root_fd: int, target: str) -> Iterator[tuple[int, str]]:
    """Hold the target parent on the verified root's ext4 mount.

    The caller establishes the root's provenance and trusts processes sharing
    the effective UID, cooperating writers, and administrators of the mount
    namespace. The checked directory modes enforce the boundary against other
    identities. A path component must never be resolved through a symlink.
    """
    flags = _directory_open_flags()
    components = _relative_components(target)
    if root_fd < 0:
        raise UntrustedPublicationDirectory("An open root directory descriptor is required.")
    # Re-open the supplied directory by descriptor so that a valid O_PATH
    # root produces a usable directory descriptor for the later sync.
    directory = os.open(".", flags, dir_fd=root_fd)
    try:
        _verify_owned_directory(directory)
        mount = _descriptor_mount(directory)
        _verify_ext4(mount)

        for component in components[:-1]:
            previous = directory
            directory = os.open(component, flags, dir_fd=previous)
            os.close(previous)
            _verify_owned_directory(directory)
            if _descriptor_mount(directory) != mount:
                raise UnsupportedPublication("Publication cannot cross a mount boundary.")

        yield directory, components[-1]
    except BaseException as exc:
        _close_preserving(directory, exc)
        raise
    else:
        os.close(directory)


def _identity(metadata: os.stat_result) -> tuple[int, int]:
    return metadata.st_dev, metadata.st_ino


def _stamp(metadata: os.stat_result) -> tuple[int, int, int]:
    return metadata.st_dev, metadata.st_ino, metadata.st_ctime_ns


def _receipt_filesystem_id(directory: int) -> int:
    """Read the filesystem token after ext4 and the directory have been verified."""
    statvfs = getattr(os, "fstatvfs", None)
    if statvfs is None:
        raise UnsupportedPublication("Descriptor filesystem identity is unavailable.")
    try:
        token = getattr(statvfs(directory), "f_fsid", None)
    except OSError as error:
        raise UnsupportedPublication("Descriptor filesystem identity could not be read.") from error
    if type(token) is not int or token == 0:
        raise UnsupportedPublication("A nonzero descriptor filesystem identity is required.")
    return token


def _find_entry(directory: int, name: str) -> os.stat_result | None:
    try:
        return os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return None


def _verify_entry(directory: int, name: str, opened: os.stat_result) -> None:
    current = os.stat(name, dir_fd=directory, follow_symlinks=False)
    if _identity(current) != _identity(opened):
        raise UnexpectedFileMetadata("A verified publication entry changed identity.")
    if stat.S_ISREG(opened.st_mode) and (
        current.st_ctime_ns != opened.st_ctime_ns or current.st_nlink != opened.st_nlink
    ):
        raise UnexpectedFileMetadata("A verified file changed before publication.")


def _read_metadata(fd: int, required: tuple[tuple[str, bytes], ...] = ()) -> FileMetadata:
    list_attributes = getattr(os, "listxattr", None)
    read_attribute = getattr(os, "getxattr", None)
    if list_attributes is None or read_attribute is None:
        raise UnsupportedPublication("Descriptor extended-attribute inspection is unavailable.")
    current = os.fstat(fd)
    required_names = {name for name, _ in required}
    names = set(list_attributes(fd)) | required_names
    attributes = []
    for name in sorted(names):
        try:
            attributes.append((name, read_attribute(fd, name)))
        except OSError as error:
            if (
                error.errno is not None
                and error.errno == getattr(errno, "ENODATA", None)
                and name in required_names
            ):
                raise UnexpectedFileMetadata(
                    f"The required file attribute is unavailable: {name}."
                ) from error
            raise
    return FileMetadata(
        current.st_uid, current.st_gid, stat.S_IMODE(current.st_mode), tuple(attributes)
    )


def _inspection_flags() -> int:
    no_follow = int(getattr(os, "O_NOFOLLOW", 0))
    nonblocking = int(getattr(os, "O_NONBLOCK", 0))
    if not no_follow or not nonblocking:
        raise UnsupportedPublication("Nonblocking, no-follow file inspection is unavailable.")
    return os.O_RDONLY | no_follow | nonblocking


@contextmanager
def _expected_destination(
    directory: int, name: str, expected: FileMetadata
) -> Iterator[os.stat_result]:
    before = os.stat(name, dir_fd=directory, follow_symlinks=False)
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
        raise UnexpectedFileMetadata("The destination must be a regular file with one link.")

    with _owned_descriptor(os.open(name, _inspection_flags(), dir_fd=directory)) as fd:
        opened = os.fstat(fd)
        if (
            _stamp(opened) != _stamp(before)
            or not stat.S_ISREG(opened.st_mode)
            or opened.st_nlink != 1
            or _descriptor_mount(fd) != _descriptor_mount(directory)
        ):
            raise UnexpectedFileMetadata("The opened destination differs from the verified entry.")
        expected_attributes = tuple(sorted(expected.attributes))
        if _read_metadata(fd, expected_attributes) != FileMetadata(
            expected.uid, expected.gid, expected.mode, expected_attributes
        ):
            raise UnexpectedFileMetadata("The destination does not match the expected metadata.")
        _verify_entry(directory, name, opened)
        yield opened


def _apply_metadata(fd: int, expected: FileMetadata) -> None:
    change_owner = getattr(os, "fchown", None)
    change_mode = getattr(os, "fchmod", None)
    write_attribute = getattr(os, "setxattr", None)
    remove_attribute = getattr(os, "removexattr", None)
    if (
        change_owner is None
        or change_mode is None
        or write_attribute is None
        or remove_attribute is None
    ):
        raise UnsupportedPublication("Descriptor metadata restoration is unavailable.")

    current = _read_metadata(fd)
    if (current.uid, current.gid) != (expected.uid, expected.gid):
        change_owner(fd, expected.uid, expected.gid)
    # Mode and privilege bits precede ACL restoration, which can affect mode bits.
    mode = expected.mode & ~(stat.S_ISUID | stat.S_ISGID)
    change_mode(fd, mode)
    attributes = dict(expected.attributes)
    attributes.pop("security.capability", None)
    present = dict(_read_metadata(fd).attributes)
    for name in present.keys() - attributes.keys():
        remove_attribute(fd, name)
    for name, value in sorted(attributes.items()):
        if present.get(name) != value:
            write_attribute(fd, name, value)
    required = tuple(sorted(attributes.items()))
    if _read_metadata(fd, required) != FileMetadata(expected.uid, expected.gid, mode, required):
        raise UnexpectedFileMetadata("The staged file did not retain the required metadata.")


def _write_all(fd: int, data: bytes) -> None:
    remaining = memoryview(data)
    while remaining:
        count = os.write(fd, remaining)
        if count <= 0 or count > len(remaining):
            raise OSError("Staged write did not advance by a valid byte count.")
        remaining = remaining[count:]


def _persist_receipt(
    parent: int,
    stage: int,
    receipt: _Receipt,
    no_follow: int,
    artifacts: dict[str, tuple[int, int]],
) -> None:
    data = json.dumps(
        {
            "version": 2,
            "filesystem": receipt.filesystem,
            "parent_inode": receipt.parent_inode,
            "stage_inode": receipt.stage_inode,
            "target": receipt.target,
            "original": receipt.original,
            "payload_inode": receipt.payload_inode,
            "size": receipt.size,
            "digest": receipt.digest,
        },
        ensure_ascii=True,
    ).encode("ascii")
    if len(data) > _RECEIPT_LIMIT:
        raise UnexpectedFileMetadata("The transaction receipt exceeds the supported size.")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | no_follow
    with _owned_descriptor(os.open(_RECEIPT, flags, 0o600, dir_fd=stage)) as fd:
        artifacts[_RECEIPT] = _identity(os.fstat(fd))
        _verify_receipt_file(fd, os.fstat(stage).st_uid)
        _write_all(fd, data)
        os.fsync(fd)
    os.fsync(stage)
    os.fsync(parent)


def _verify_receipt_file(fd: int, owner: int) -> os.stat_result:
    current = os.fstat(fd)
    metadata = _read_metadata(fd)
    if (
        not stat.S_ISREG(current.st_mode)
        or current.st_nlink != 1
        or current.st_size > _RECEIPT_LIMIT
        or metadata.uid != owner
        or metadata.mode != 0o600
        or any(name != "security.selinux" for name, _ in metadata.attributes)
    ):
        raise UnexpectedFileMetadata("The transaction receipt is not a private regular file.")
    return current


def _receipt_numbers(value: object, count: int) -> tuple[int, ...]:
    if (
        not isinstance(value, list)
        or len(value) != count
        or any(type(part) is not int or part < 0 for part in value)
    ):
        raise UnexpectedFileMetadata("The transaction receipt has an invalid identity.")
    return tuple(value)


def _unique_receipt_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate transaction receipt fields.")
    return fields


def _parse_receipt(data: bytes) -> _Receipt:
    try:
        raw = json.loads(data, object_pairs_hook=_unique_receipt_fields)
    except (ValueError, RecursionError) as exc:
        raise UnexpectedFileMetadata("The transaction receipt could not be decoded.") from exc
    if (
        not isinstance(raw, dict)
        or set(raw)
        != {
            "version",
            "filesystem",
            "parent_inode",
            "stage_inode",
            "target",
            "original",
            "payload_inode",
            "size",
            "digest",
        }
        or type(raw["version"]) is not int
        or raw["version"] != 2
        or type(raw["filesystem"]) is not int
        or raw["filesystem"] == 0
        or any(
            type(raw[key]) is not int or raw[key] <= 0
            for key in ("parent_inode", "stage_inode", "payload_inode")
        )
        or not isinstance(raw["target"], str)
        or type(raw["size"]) is not int
        or raw["size"] < 0
        or not isinstance(raw["digest"], str)
        or not re.fullmatch(r"[0-9a-f]{64}", raw["digest"])
    ):
        raise UnexpectedFileMetadata("The transaction receipt has an invalid format.")
    prior = None if raw["original"] is None else _receipt_numbers(raw["original"], 2)
    if prior is not None and prior[0] <= 0:
        raise UnexpectedFileMetadata("The transaction receipt has an invalid original inode.")
    return _Receipt(
        raw["filesystem"],
        raw["parent_inode"],
        raw["stage_inode"],
        raw["target"],
        None if prior is None else (prior[0], prior[1]),
        raw["payload_inode"],
        raw["size"],
        raw["digest"],
    )


def _read_receipt(stage: int) -> tuple[_Receipt, os.stat_result]:
    entry = os.stat(_RECEIPT, dir_fd=stage, follow_symlinks=False)
    if not stat.S_ISREG(entry.st_mode):
        raise UnexpectedFileMetadata("The transaction receipt is not a regular file.")
    with _owned_descriptor(os.open(_RECEIPT, _inspection_flags(), dir_fd=stage)) as fd:
        before = _verify_receipt_file(fd, os.fstat(stage).st_uid)
        if _stamp(before) != _stamp(entry) or _descriptor_mount(fd) != _descriptor_mount(stage):
            raise UnexpectedFileMetadata("The opened receipt differs from the verified entry.")
        data = bytearray()
        while len(data) <= _RECEIPT_LIMIT:
            chunk = os.read(fd, _RECEIPT_LIMIT + 1 - len(data))
            if not chunk:
                break
            data.extend(chunk)
        if len(data) != before.st_size or _stamp(os.fstat(fd)) != _stamp(before):
            raise UnexpectedFileMetadata("The transaction receipt changed while being read.")
        _verify_entry(stage, _RECEIPT, before)
        return _parse_receipt(bytes(data)), before


def _prepare_file(
    stage: int,
    data: bytes,
    expected: FileMetadata | None,
    operands: ExitStack,
    *,
    parent: int,
    name: str,
    original: os.stat_result | None,
    filesystem: int,
    artifacts: dict[str, tuple[int, int]],
) -> os.stat_result:
    no_follow = int(getattr(os, "O_NOFOLLOW", 0))
    path_only = int(getattr(os, "O_PATH", 0))
    if not no_follow or not path_only:
        raise UnsupportedPublication("A no-follow staged-file identity descriptor is required.")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | no_follow
    with _owned_descriptor(os.open(_PAYLOAD, flags, 0o600, dir_fd=stage)) as fd:
        before = os.fstat(fd)
        artifacts[_PAYLOAD] = _identity(before)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            raise UnexpectedFileMetadata("A private single-link regular staged file is required.")
        admitted = _read_metadata(fd)
        if admitted.mode != 0o600 or any(
            name != "security.selinux" for name, _ in admitted.attributes
        ):
            raise UnexpectedFileMetadata("The empty staged file must have owner-only access.")
        if expected is None and admitted.attributes:
            raise UnsupportedPublication(
                "Creation under automatic security labeling is unsupported."
            )
        _persist_receipt(
            parent,
            stage,
            _Receipt(
                filesystem,
                os.fstat(parent).st_ino,
                os.fstat(stage).st_ino,
                name,
                None if original is None else (original.st_ino, original.st_ctime_ns),
                before.st_ino,
                len(data),
                hashlib.sha256(data).hexdigest(),
            ),
            no_follow,
            artifacts,
        )
        _write_all(fd, data)
        if expected is not None:
            _apply_metadata(fd, expected)
        os.fsync(fd)
        identity_fd = operands.enter_context(
            _owned_descriptor(os.open(_PAYLOAD, path_only | no_follow, dir_fd=stage))
        )
        prepared = os.fstat(identity_fd)
        if (
            _identity(prepared) != _identity(before)
            or not stat.S_ISREG(prepared.st_mode)
            or prepared.st_nlink != 1
        ):
            raise UnexpectedFileMetadata("The staged file changed during preparation.")
        return prepared


def _clean_stage(
    parent: int,
    stage_name: str,
    stage: int,
    opened: os.stat_result,
    artifacts: dict[str, tuple[int, int]],
) -> None:
    _verify_stage(parent, stage_name, stage, opened)
    entries = set(os.listdir(stage))
    if entries - artifacts.keys():
        raise UnexpectedFileMetadata("The private stage contains unrecorded entries.")
    for name in entries:
        observed = os.stat(name, dir_fd=stage, follow_symlinks=False)
        if not stat.S_ISREG(observed.st_mode) or _identity(observed) != artifacts[name]:
            raise UnexpectedFileMetadata("A private artifact changed identity before cleanup.")
    if _PAYLOAD in entries:
        os.unlink(_PAYLOAD, dir_fd=stage)
    os.fsync(stage)
    if _RECEIPT in entries:
        os.unlink(_RECEIPT, dir_fd=stage)
    os.fsync(stage)
    os.rmdir(stage_name, dir_fd=parent)
    os.fsync(parent)


def _verify_stage(
    parent: int, stage_name: str, stage: int, observed: os.stat_result
) -> os.stat_result:
    opened = os.fstat(stage)
    if _identity(opened) != _identity(observed):
        raise UntrustedPublicationDirectory("The private staging entry changed identity.")
    _verify_owned_directory(stage)
    metadata = _read_metadata(stage)
    if (
        metadata.mode != 0o700
        or any(attribute != "security.selinux" for attribute, _ in metadata.attributes)
        or _descriptor_mount(stage) != _descriptor_mount(parent)
    ):
        raise UntrustedPublicationDirectory("Staging must be private on the destination mount.")
    _verify_entry(parent, stage_name, opened)
    return opened


def publish_file(
    root_fd: int, target: str, content: bytes, *, expected: FileMetadata | None = None
) -> None:
    """Publish bytes beneath a verified root on ext4.

    Pass independently known metadata to replace a single-link regular file.
    Omit it to create a private file with exclusive publication. The caller
    establishes trusted root provenance, metadata authority, and serialization
    with every writer to the namespace and original inode, including writers
    able to change metadata or link count through another handle. The process
    must be able to verify all applicable security metadata.

    Replacement requires the original metadata, including any privilege
    attributes. The new file omits set-ID bits and file capabilities.

    A confirmed failure before publication leaves the final entry unchanged.
    PublicationUncertain gives the staging name when the publication outcome
    or cleanup needs reconciliation. Its cause retains the initiating error.
    The exception's publication flag describes the outcome observed in this call.
    Subsequent recovery classifies the stage and destination independently.
    If cleanup after a prepublication failure raises a KeyboardInterrupt or
    another BaseException outside Exception, the interruption retains its
    original type. Its cause is the initiating error and its own exception
    notes identify the staging name.
    An interruption while verifying the commit outcome also retains the
    staging name and requires reconciliation before cleanup.
    An interruption during stage allocation records the candidate name for
    inspection without removing an entry whose ownership has not been verified.
    """
    published_staging: str | None = None
    cleanup_staging: str | None = None
    try:
        with _open_local_parent(root_fd, target) as (parent, name), ExitStack() as operands:
            if expected is None and _find_entry(parent, name) is not None:
                raise FileExistsError(
                    errno.EEXIST, "The publication destination already exists.", name
                )
            original = (
                None
                if expected is None
                else operands.enter_context(_expected_destination(parent, name, expected))
            )
            filesystem = _receipt_filesystem_id(parent)
            staging_name = _STAGE_PREFIX + secrets.token_hex(16)
            cleanup_staging = staging_name
            try:
                os.mkdir(staging_name, 0o700, dir_fd=parent)
            except FileExistsError:
                cleanup_staging = None
                raise
            except OSError as allocation_error:
                try:
                    if _find_entry(parent, staging_name) is None:
                        cleanup_staging = None
                except BaseException as inspection_error:
                    if not isinstance(inspection_error, Exception):
                        raise inspection_error from allocation_error
                    allocation_error.add_note(
                        f"Unable to verify staging absence: {type(inspection_error).__name__}."
                    )
                raise
            created = None
            stage = None
            stage_verified = False
            artifacts: dict[str, tuple[int, int]] = {}
            commit_operands: tuple[int, os.stat_result, os.stat_result] | None = None
            try:
                created = os.stat(staging_name, dir_fd=parent, follow_symlinks=False)
                stage = operands.enter_context(
                    _owned_descriptor(os.open(staging_name, _directory_open_flags(), dir_fd=parent))
                )
                opened = _verify_stage(parent, staging_name, stage, created)
                stage_verified = True

                prepared = _prepare_file(
                    stage,
                    content,
                    expected,
                    operands,
                    parent=parent,
                    name=name,
                    original=original,
                    filesystem=filesystem,
                    artifacts=artifacts,
                )
                _verify_entry(parent, staging_name, opened)
                _verify_entry(stage, _PAYLOAD, prepared)
                if original is not None:
                    _verify_entry(parent, name, original)
                commit_operands = (stage, opened, prepared)
                if original is None:
                    os.link(
                        _PAYLOAD, name, src_dir_fd=stage, dst_dir_fd=parent, follow_symlinks=False
                    )
                else:
                    os.replace(_PAYLOAD, name, src_dir_fd=stage, dst_dir_fd=parent)
                published_staging = staging_name
                os.fsync(parent)
                _clean_stage(parent, staging_name, stage, opened, artifacts)
            except BaseException as exc:
                if commit_operands is not None and published_staging is None:
                    published_staging = staging_name
                    stage_fd, stage_info, payload_info = commit_operands
                    try:
                        _verify_entry(parent, staging_name, stage_info)
                        _verify_entry(stage_fd, _PAYLOAD, payload_info)
                        if original is not None:
                            _verify_entry(parent, name, original)
                    except (OSError, RuntimeError) as verification_error:
                        exc.add_note(f"Unable to verify the commit boundary: {verification_error}")
                    else:
                        published_staging = None
                if published_staging is None:
                    cleanup_staging = staging_name
                    try:
                        if created is None:
                            raise UnexpectedFileMetadata(
                                "Unable to verify private staging before cleanup."
                            )
                        if stage is not None and stage_verified:
                            _clean_stage(parent, staging_name, stage, created, artifacts)
                        else:
                            if stage is not None and _identity(os.fstat(stage)) != _identity(
                                created
                            ):
                                raise UnexpectedFileMetadata(
                                    "The unverified staging operand changed identity."
                                )
                            _verify_entry(parent, staging_name, created)
                            os.rmdir(staging_name, dir_fd=parent)
                            os.fsync(parent)
                    except BaseException as cleanup_error:
                        if not isinstance(cleanup_error, Exception):
                            raise cleanup_error from exc
                        exc.add_note(
                            f"Staging cleanup requires attention: {staging_name}: "
                            f"{type(cleanup_error).__name__}: {cleanup_error}"
                        )
                    else:
                        cleanup_staging = None
                raise
    except BaseException as exc:
        reconciliation_stage = published_staging or cleanup_staging
        if reconciliation_stage is not None:
            if isinstance(exc, Exception):
                raise PublicationUncertain(
                    reconciliation_stage,
                    publication_may_have_occurred=published_staging is not None,
                ) from exc
            if published_staging is not None:
                exc.add_note(f"Reconcile the publication before cleanup: {published_staging}")
            else:
                exc.add_note(f"Reconcile the private stage before cleanup: {reconciliation_stage}")
        raise


def _verify_published_payload(
    parent: int, name: str, observed: os.stat_result, receipt: _Receipt
) -> None:
    if not stat.S_ISREG(observed.st_mode) or observed.st_size != receipt.size:
        raise UnexpectedFileMetadata("The published file does not match the recorded size or type.")
    with _owned_descriptor(os.open(name, _inspection_flags(), dir_fd=parent)) as fd:
        before = os.fstat(fd)
        if (
            _stamp(before) != _stamp(observed)
            or not stat.S_ISREG(before.st_mode)
            or _descriptor_mount(fd) != _descriptor_mount(parent)
        ):
            raise UnexpectedFileMetadata("The published operand changed during verification.")
        digest = hashlib.sha256()
        remaining = receipt.size
        while remaining:
            chunk = os.read(fd, min(remaining, 65536))
            if not chunk:
                raise UnexpectedFileMetadata(
                    "The published operand ended before its recorded size."
                )
            digest.update(chunk)
            remaining -= len(chunk)
        if os.read(fd, 1) or digest.hexdigest() != receipt.digest:
            raise UnexpectedFileMetadata("The published content does not match the receipt.")
        _verify_entry(parent, name, before)
        os.fsync(fd)


def recover_staging(root_fd: int, target: str, staging_name: str) -> RecoveryStatus:
    """Reconcile one private staging directory under exclusive recovery ownership.

    The caller supplies the independently verified root, the same destination,
    and the recorded or observed stage name on the original filesystem.
    Maintain publication trust and writer exclusion until recovery returns.
    The ext4 UUID-derived token checks consistency across device renumbering.
    A matching token can also occur on a clone. The caller verifies the
    original filesystem and root independently. A changed token or ambiguous
    stage requires separate inspection before any cleanup. If the transaction
    receipt inside the supplied stage is missing or cannot be verified,
    recovery raises before deleting any stage entries.
    NO_STAGE confirms synchronized stage absence. For that result or an
    unverifiable stage, determine the destination outcome independently.
    PUBLISHED verifies recorded identity, content, and link count. Recovery
    leaves the target and its current security metadata untouched.
    """
    if not re.fullmatch(re.escape(_STAGE_PREFIX) + r"[0-9a-f]{32}", staging_name):
        raise ValueError("The name is not a supported publication staging name.")
    with _open_local_parent(root_fd, target) as (parent, name):
        observed = _find_entry(parent, staging_name)
        if observed is None:
            os.fsync(parent)
            return RecoveryStatus.NO_STAGE
        with _owned_descriptor(
            os.open(staging_name, _directory_open_flags(), dir_fd=parent)
        ) as stage:
            opened = _verify_stage(parent, staging_name, stage, observed)
            if set(os.listdir(stage)) - {_PAYLOAD, _RECEIPT}:
                raise UnexpectedFileMetadata("The private stage contains unrecorded entries.")
            try:
                receipt, receipt_info = _read_receipt(stage)
            except FileNotFoundError as exc:
                raise UnexpectedFileMetadata(
                    "The private stage has no transaction receipt."
                ) from exc
            parent_info = os.fstat(parent)
            if (
                receipt.filesystem != _receipt_filesystem_id(parent)
                or receipt.parent_inode != parent_info.st_ino
                or receipt.stage_inode != opened.st_ino
                or opened.st_dev != parent_info.st_dev
                or receipt_info.st_dev != parent_info.st_dev
                or receipt.target != name
            ):
                raise UnexpectedFileMetadata("The receipt does not belong to this destination.")

            staged = _find_entry(stage, _PAYLOAD)
            if staged is not None and (
                not stat.S_ISREG(staged.st_mode)
                or staged.st_dev != parent_info.st_dev
                or staged.st_ino != receipt.payload_inode
            ):
                raise UnexpectedFileMetadata(
                    "The remaining private payload differs from the receipt."
                )
            current = _find_entry(parent, name)
            if current is not None and current.st_dev != parent_info.st_dev:
                raise UnexpectedFileMetadata("The destination is on a different filesystem.")
            if current is not None and current.st_ino == receipt.payload_inode:
                links = 1 if staged is None else 2
                if current.st_nlink != links or (staged is not None and staged.st_nlink != links):
                    raise UnexpectedFileMetadata("The published operand has unverified aliases.")
                _verify_published_payload(parent, name, current, receipt)
                os.fsync(parent)
                result = RecoveryStatus.PUBLISHED
            else:
                if current is not None and (
                    not stat.S_ISREG(current.st_mode) or current.st_nlink != 1
                ):
                    raise UnexpectedFileMetadata(
                        "The original operand has unverified type or links."
                    )
                original = None if current is None else (current.st_ino, current.st_ctime_ns)
                if original != receipt.original or (staged is not None and staged.st_nlink != 1):
                    raise UnexpectedFileMetadata(
                        "The transaction publication outcome is ambiguous."
                    )
                result = RecoveryStatus.UNPUBLISHED
            artifacts = {_RECEIPT: _identity(receipt_info)}
            if staged is not None:
                artifacts[_PAYLOAD] = _identity(staged)
            _clean_stage(parent, staging_name, stage, opened, artifacts)
            return result
