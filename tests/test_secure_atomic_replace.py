"""Checks for the secure atomic file-publication reference."""

from __future__ import annotations

import errno
import os
import stat
import struct
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from copilot_repo_template import secure_atomic_replace as publication

requires_linux = pytest.mark.skipif(sys.platform != "linux", reason="Linux descriptor semantics")


def test_unsupported_host_refuses_before_using_root_descriptor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(publication, "sys", SimpleNamespace(platform="win32"))
    with pytest.raises(publication.UnsupportedPublication, match="native Linux"):
        publication.publish_file(-1, "file.txt", b"example")
    with pytest.raises(publication.UnsupportedPublication, match="native Linux"):
        publication.recover_staging(-1, "file.txt", ".atomic-publication-" + "0" * 32)


@requires_linux
@pytest.mark.parametrize("target", ["/file.txt", "../file.txt", "inner//file.txt", "inner/."])
def test_invalid_paths_are_rejected_before_root_descriptor_access(target: str) -> None:
    with (
        pytest.raises(ValueError, match="relative POSIX"),
        publication._open_local_parent(-1, target),
    ):
        pytest.fail("An invalid name was admitted.")


@requires_linux
def test_process_working_directory_does_not_qualify_as_a_root_descriptor() -> None:
    with (
        pytest.raises(publication.UntrustedPublicationDirectory, match="open root directory"),
        publication._open_local_parent(-100, "file.txt"),
    ):
        pytest.fail("The working-directory sentinel was admitted.")


@pytest.fixture
def verified_test_root(tmp_path: Path) -> Iterator[int]:
    descriptor = os.open(tmp_path, publication._directory_open_flags())
    try:
        publication._verify_ext4(publication._descriptor_mount(descriptor))
        yield descriptor
    except publication.UnsupportedPublication as exc:
        pytest.skip(str(exc))
    finally:
        os.close(descriptor)


@requires_linux
def test_parent_is_held_on_local_mount(tmp_path: Path, verified_test_root: int) -> None:
    parent = tmp_path / "nested"
    parent.mkdir(mode=0o700)
    with publication._open_local_parent(verified_test_root, "nested/leaf.txt") as (
        descriptor,
        leaf,
    ):
        assert leaf == "leaf.txt"
        assert os.fstat(descriptor).st_ino == parent.stat().st_ino
        assert not list(parent.iterdir())
    assert os.fstat(verified_test_root).st_ino == tmp_path.stat().st_ino


@requires_linux
def test_path_only_root_yields_a_directory_that_can_be_synced(
    verified_test_root: int,
) -> None:
    path_only = int(getattr(os, "O_PATH", 0))
    if not path_only:
        pytest.skip("Linux O_PATH is unavailable")
    root = os.open(".", path_only, dir_fd=verified_test_root)
    try:
        with publication._open_local_parent(root, "leaf.txt") as (directory, _):
            assert os.fstat(directory).st_ino == os.fstat(root).st_ino
            os.fsync(directory)
    finally:
        os.close(root)


@requires_linux
def test_symlink_component_is_refused(tmp_path: Path, verified_test_root: int) -> None:
    benign = tmp_path / "benign"
    benign.mkdir(mode=0o700)
    (tmp_path / "linked").symlink_to(benign, target_is_directory=True)
    with pytest.raises(OSError), publication._open_local_parent(verified_test_root, "linked/leaf"):
        pytest.fail("A symlink was followed during descriptor descent.")
    assert not list(benign.iterdir())


@requires_linux
def test_parent_with_group_writers_is_refused(tmp_path: Path, verified_test_root: int) -> None:
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o770)
    with (
        pytest.raises(publication.UntrustedPublicationDirectory, match="exclude group"),
        publication._open_local_parent(verified_test_root, "shared/leaf"),
    ):
        pytest.fail("A group-writable directory was admitted.")
    assert not list(shared.iterdir())


@requires_linux
def test_repeated_parent_refusal_closes_opened_descriptors(
    tmp_path: Path, verified_test_root: int
) -> None:
    (tmp_path / "inner").mkdir()
    proc_descriptors = Path("/proc/self/fd")
    original = {path.name for path in proc_descriptors.iterdir()}
    for _ in range(16):
        with (
            pytest.raises(FileNotFoundError),
            publication._open_local_parent(verified_test_root, "inner/missing/leaf"),
        ):
            pytest.fail("A missing parent was admitted.")
    assert {path.name for path in proc_descriptors.iterdir()} == original


@requires_linux
def test_local_tmpfs_is_refused_by_the_ext4_profile() -> None:
    shared_memory = Path("/dev/shm")
    if not shared_memory.is_dir():
        pytest.skip("A private temporary directory on /dev/shm is unavailable")
    with tempfile.TemporaryDirectory(dir=shared_memory) as directory:
        root = os.open(directory, publication._directory_open_flags())
        try:
            mount = publication._descriptor_mount(root)
            entries = (
                Path("/proc/self/mountinfo")
                .read_text(encoding="utf-8", errors="surrogateescape")
                .splitlines()
            )
            current = next((line for line in entries if line.startswith(f"{mount} ")), "")
            if current.partition(" - ")[2].partition(" ")[0] != "tmpfs":
                pytest.skip("/dev/shm is not backed by tmpfs on this host")
            with pytest.raises(publication.UnsupportedPublication, match="verified ext4"):
                publication.publish_file(root, "report.txt", b"example")
            assert not list(Path(directory).iterdir())
        finally:
            os.close(root)


@requires_linux
def test_zfs_acl_passthrough_profile_refuses_before_staging(
    tmp_path: Path, verified_test_root: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    mount = publication._descriptor_mount(verified_test_root)
    report = f"{mount} 1 0:11 / /fixture rw - zfs tank/fixture rw,aclinherit=passthrough\n"

    def path(name: str) -> Any:
        if name == "/proc/self/mountinfo":
            return SimpleNamespace(read_text=lambda **_options: report)
        return Path(name)

    def blocked_mkdir(*_args: object, **_kwargs: object) -> None:
        pytest.fail("Publication tried to allocate staging on an unsupported profile.")

    monkeypatch.setattr(publication, "Path", path)
    monkeypatch.setattr(publication, "os", _OsView(mkdir=blocked_mkdir))
    with pytest.raises(publication.UnsupportedPublication, match="verified ext4"):
        publication.publish_file(verified_test_root, "report.txt", b"example")
    assert not list(tmp_path.iterdir())


class _OsView:
    """Apply a fault or observer to this module without changing pytest's os calls."""

    def __init__(self, **overrides: Any) -> None:
        self.overrides = overrides

    def __getattr__(self, name: str) -> Any:
        return self.overrides[name] if name in self.overrides else getattr(os, name)


def _metadata_for(path: Path) -> publication.FileMetadata:
    current = path.stat()
    return publication.FileMetadata(current.st_uid, current.st_gid, stat.S_IMODE(current.st_mode))


def _descriptor_path(fd: int) -> Path:
    return Path(f"/proc/self/fd/{fd}").readlink()


def _named_acl(owner_mode: int, reader: int, reader_mode: int) -> bytes:
    """Encode a single named-user ACL using Linux's POSIX ACL xattr layout."""
    undefined = 0xFFFFFFFF
    entries = (
        (0x01, owner_mode, undefined),
        (0x02, reader_mode, reader),
        (0x04, 0, undefined),
        (0x10, reader_mode, undefined),
        (0x20, 0, undefined),
    )
    return struct.pack("<I", 2) + b"".join(struct.pack("<HHI", *entry) for entry in entries)


def _set_test_acl(path: Path, attribute: str, data: bytes) -> bytes:
    change = getattr(os, "setxattr", None)
    read = getattr(os, "getxattr", None)
    if change is None or read is None:
        pytest.skip("Linux xattr calls are unavailable")
    try:
        change(path, attribute, data)
    except OSError as exc:
        if exc.errno in {errno.EOPNOTSUPP, errno.ENOSYS}:
            pytest.skip("The ext4 test mount does not support POSIX ACL attributes")
        raise
    result = read(path, attribute)
    assert isinstance(result, bytes)
    return result


@requires_linux
def test_inherited_default_acl_refuses_staging_before_any_write(
    tmp_path: Path, verified_test_root: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = tmp_path.stat().st_uid
    attribute = "system.posix_acl_default"
    installed = _set_test_acl(tmp_path, attribute, _named_acl(7, owner + 1, 5))

    def blocked_write(_fd: int, _data: memoryview) -> int:
        pytest.fail("Publication tried to write through a staging ACL.")

    monkeypatch.setattr(publication, "os", _OsView(write=blocked_write))
    with pytest.raises(publication.UntrustedPublicationDirectory, match="Staging must be private"):
        publication.publish_file(verified_test_root, "report.txt", b"example")
    read = getattr(os, "getxattr", None)
    assert read is not None and read(tmp_path, attribute) == installed
    assert not list(tmp_path.iterdir())


@requires_linux
def test_replacement_preserves_native_named_posix_acl(
    tmp_path: Path, verified_test_root: int
) -> None:
    target = tmp_path / "report.txt"
    target.write_bytes(b"original")
    attribute = "system.posix_acl_access"
    acl = _set_test_acl(target, attribute, _named_acl(6, target.stat().st_uid + 1, 4))
    original = target.stat()
    expected = publication.FileMetadata(
        original.st_uid, original.st_gid, stat.S_IMODE(original.st_mode), ((attribute, acl),)
    )
    publication.publish_file(verified_test_root, target.name, b"updated", expected=expected)
    read = getattr(os, "getxattr", None)
    assert read is not None and read(target, attribute) == acl
    assert stat.S_IMODE(target.stat().st_mode) == expected.mode == 0o640
    assert target.read_bytes() == b"updated"
    assert list(tmp_path.iterdir()) == [target]


@requires_linux
def test_replacement_restores_a_native_supplementary_group(
    tmp_path: Path, verified_test_root: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    groups = getattr(os, "getgroups", None)
    chown = getattr(os, "chown", None)
    fchown = getattr(os, "fchown", None)
    if groups is None or chown is None or fchown is None:
        pytest.skip("Linux group and ownership calls are unavailable")
    available = set(groups()) - {tmp_path.stat().st_gid}
    if not available:
        pytest.skip("The native user has no different supplementary group")
    target = tmp_path / "report.txt"
    target.write_bytes(b"original")
    group = min(available)
    chown(target, -1, group)
    expected = _metadata_for(target)
    applied: list[tuple[int, int, int]] = []

    def change_owner(fd: int, uid: int, gid: int) -> None:
        assert _descriptor_path(fd).name == "payload"
        applied.append((os.fstat(fd).st_gid, uid, gid))
        fchown(fd, uid, gid)

    monkeypatch.setattr(publication, "os", _OsView(fchown=change_owner))
    publication.publish_file(verified_test_root, target.name, b"updated", expected=expected)
    assert applied == [(tmp_path.stat().st_gid, expected.uid, group)]
    assert (target.stat().st_uid, target.stat().st_gid) == (expected.uid, group)
    assert target.read_bytes() == b"updated"


@requires_linux
@pytest.mark.parametrize("mismatch", [None, "uid", "gid"])
def test_ownership_adapter_requires_both_uid_and_gid_readback(
    tmp_path: Path, verified_test_root: int, monkeypatch: pytest.MonkeyPatch, mismatch: str | None
) -> None:
    target = tmp_path / "report.txt"
    target.write_bytes(b"original")
    starting = _metadata_for(target)
    expected = publication.FileMetadata(starting.uid + 1, starting.gid + 1, starting.mode)
    assigned: list[tuple[int, int]] = []
    read_metadata = publication._read_metadata

    def observe(fd: int, required: tuple[tuple[str, bytes], ...] = ()) -> publication.FileMetadata:
        actual = read_metadata(fd, required)
        operand = _descriptor_path(fd)
        if operand == target:
            return expected
        if operand.name == "payload" and assigned:
            uid, gid = assigned[-1]
            return publication.FileMetadata(
                actual.uid if mismatch == "uid" else uid,
                actual.gid if mismatch == "gid" else gid,
                actual.mode,
                actual.attributes,
            )
        return actual

    def assign(fd: int, uid: int, gid: int) -> None:
        assert _descriptor_path(fd).name == "payload"
        assigned.append((uid, gid))

    # Test UID and GID readback independently at the descriptor boundary.
    # The native group test provides syscall evidence without elevation.
    monkeypatch.setattr(publication, "os", _OsView(fchown=assign))
    monkeypatch.setattr(publication, "_read_metadata", observe)
    if mismatch is None:
        publication.publish_file(verified_test_root, target.name, b"updated", expected=expected)
        assert target.read_bytes() == b"updated"
    else:
        with pytest.raises(publication.UnexpectedFileMetadata, match="required metadata"):
            publication.publish_file(verified_test_root, target.name, b"updated", expected=expected)
        assert target.read_bytes() == b"original"
    assert assigned == [(expected.uid, expected.gid)]
    assert list(tmp_path.iterdir()) == [target]


@requires_linux
@pytest.mark.parametrize("retain_label", [True, False])
def test_security_metadata_requires_label_readback_and_omits_capability(
    tmp_path: Path, verified_test_root: int, monkeypatch: pytest.MonkeyPatch, retain_label: bool
) -> None:
    target = tmp_path / "report.txt"
    target.write_bytes(b"original")
    original = target.stat()
    label = "security.selinux"
    capability = "security.capability"
    attributes = ((capability, b"fixture capability marker"), (label, b"trusted label marker"))
    expected = publication.FileMetadata(
        original.st_uid, original.st_gid, stat.S_IMODE(original.st_mode), attributes
    )
    metadata = {original.st_ino: dict(attributes)}
    written: list[tuple[str, bytes]] = []

    # Exercise the descriptor adapter without installing labels or capabilities
    # on the test host. These byte markers carry no Linux security semantics.
    def list_attributes(fd: int) -> list[str]:
        return list(metadata.get(os.fstat(fd).st_ino, {}))

    def get_attribute(fd: int, name: str) -> bytes:
        return metadata[os.fstat(fd).st_ino][name]

    def set_attribute(fd: int, name: str, value: bytes) -> None:
        assert _descriptor_path(fd).name == "payload"
        written.append((name, value))
        metadata.setdefault(os.fstat(fd).st_ino, {})[name] = (
            value if retain_label else b"incorrect label marker"
        )

    monkeypatch.setattr(
        publication,
        "os",
        _OsView(listxattr=list_attributes, getxattr=get_attribute, setxattr=set_attribute),
    )
    if retain_label:
        publication.publish_file(verified_test_root, target.name, b"updated", expected=expected)
        assert target.read_bytes() == b"updated"
        assert metadata[target.stat().st_ino] == {label: b"trusted label marker"}
    else:
        with pytest.raises(publication.UnexpectedFileMetadata, match="required metadata"):
            publication.publish_file(verified_test_root, target.name, b"updated", expected=expected)
        assert target.read_bytes() == b"original"
        assert target.stat().st_ino == original.st_ino
    assert written == [(label, b"trusted label marker")]
    assert list(tmp_path.iterdir()) == [target]


@requires_linux
def test_create_refuses_unknown_automatic_label_before_record_or_content_write(
    tmp_path: Path, verified_test_root: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    label = "security.selinux"

    def list_attributes(fd: int) -> list[str]:
        return [label] if _descriptor_path(fd).name == "payload" else []

    def get_attribute(fd: int, name: str) -> bytes:
        assert _descriptor_path(fd).name == "payload" and name == label
        return b"test label marker"

    def blocked_write(_fd: int, _data: memoryview) -> int:
        pytest.fail("The unverified label policy allowed a write.")

    monkeypatch.setattr(
        publication,
        "os",
        _OsView(listxattr=list_attributes, getxattr=get_attribute, write=blocked_write),
    )
    with pytest.raises(publication.UnsupportedPublication, match="automatic security labeling"):
        publication.publish_file(verified_test_root, "report.txt", b"example")
    assert not list(tmp_path.iterdir())


@requires_linux
def test_create_is_private_complete_and_exclusive(tmp_path: Path, verified_test_root: int) -> None:
    target = tmp_path / "report.txt"
    publication.publish_file(verified_test_root, target.name, b"complete")
    with pytest.raises(FileExistsError):
        publication.publish_file(verified_test_root, target.name, b"different")
    assert target.read_bytes() == b"complete"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert target.stat().st_nlink == 1
    assert list(tmp_path.iterdir()) == [target]


@requires_linux
@pytest.mark.parametrize("entry_type", ["regular-file", "dangling-symlink"])
def test_existing_create_destination_refuses_before_staging(
    tmp_path: Path, verified_test_root: int, monkeypatch: pytest.MonkeyPatch, entry_type: str
) -> None:
    target = tmp_path / "report.txt"
    if entry_type == "regular-file":
        target.write_bytes(b"prior")
    else:
        target.symlink_to("absent-fixture.txt")
    original = target.lstat()

    def blocked_mkdir(*_args: object, **_kwargs: object) -> None:
        pytest.fail("Publication staged data for an existing create destination.")

    monkeypatch.setattr(publication, "os", _OsView(mkdir=blocked_mkdir))
    with pytest.raises(FileExistsError) as error:
        publication.publish_file(verified_test_root, target.name, b"updated")
    assert error.value.errno == errno.EEXIST
    assert target.lstat().st_ino == original.st_ino
    assert list(tmp_path.iterdir()) == [target]
    if entry_type == "regular-file":
        assert target.read_bytes() == b"prior"
    else:
        assert target.readlink() == Path("absent-fixture.txt")


@requires_linux
def test_create_retains_atomic_no_clobber_at_publication(
    tmp_path: Path, verified_test_root: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "report.txt"
    attempted: list[str] = []

    def link(_source: str, destination: str, **_options: Any) -> None:
        attempted.append(destination)
        raise FileExistsError(errno.EEXIST, "Fixture no-clobber failure", destination)

    monkeypatch.setattr(publication, "os", _OsView(link=link))
    with pytest.raises(FileExistsError) as error:
        publication.publish_file(verified_test_root, target.name, b"updated")
    assert error.value.errno == errno.EEXIST
    assert attempted == [target.name]
    assert not list(tmp_path.iterdir())


@requires_linux
def test_replacement_verifies_metadata_and_drops_set_id_bits(
    tmp_path: Path, verified_test_root: int
) -> None:
    target = tmp_path / "report.txt"
    target.write_bytes(b"original")
    target.chmod(0o6640)
    set_attribute = getattr(os, "setxattr", None)
    read_attribute = getattr(os, "getxattr", None)
    if set_attribute is None or read_attribute is None:
        pytest.skip("Linux xattr calls are unavailable")
    set_attribute(target, "user.reference_note", b"verified")
    original = target.stat()
    expected = publication.FileMetadata(
        original.st_uid,
        original.st_gid,
        stat.S_IMODE(original.st_mode),
        (("user.reference_note", b"verified"),),
    )
    assert expected.mode & (stat.S_ISUID | stat.S_ISGID)
    publication.publish_file(verified_test_root, target.name, b"updated", expected=expected)
    current = target.stat()
    assert target.read_bytes() == b"updated"
    assert current.st_ino != original.st_ino
    assert (current.st_uid, current.st_gid) == (original.st_uid, original.st_gid)
    assert stat.S_IMODE(current.st_mode) == 0o640
    assert read_attribute(target, "user.reference_note") == b"verified"
    assert list(tmp_path.iterdir()) == [target]


@requires_linux
def test_mismatched_expected_metadata_leaves_only_original(
    tmp_path: Path, verified_test_root: int
) -> None:
    target = tmp_path / "report.txt"
    target.write_bytes(b"original")
    target.chmod(0o640)
    current = target.stat()
    expected = publication.FileMetadata(current.st_uid, current.st_gid, 0o600)
    with pytest.raises(publication.UnexpectedFileMetadata, match="expected metadata"):
        publication.publish_file(verified_test_root, target.name, b"updated", expected=expected)
    assert target.read_bytes() == b"original"
    assert target.stat().st_ino == current.st_ino
    assert list(tmp_path.iterdir()) == [target]


@requires_linux
def test_missing_required_attribute_reports_metadata_mismatch(
    tmp_path: Path,
    verified_test_root: int,
) -> None:
    target = tmp_path / "report.txt"
    target.write_bytes(b"original")
    initial = _metadata_for(target)
    expected = publication.FileMetadata(
        initial.uid, initial.gid, initial.mode, (("user.expected_reference_attribute", b"value"),)
    )
    with pytest.raises(
        publication.UnexpectedFileMetadata, match="required file attribute"
    ) as error:
        publication.publish_file(verified_test_root, target.name, b"updated", expected=expected)
    assert isinstance(error.value.__cause__, OSError)
    assert error.value.__cause__.errno == errno.ENODATA
    assert list(tmp_path.iterdir()) == [target]
    assert target.read_bytes() == b"original"


@requires_linux
def test_replacement_holds_original_and_staged_inodes_until_commit(
    tmp_path: Path, verified_test_root: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "report.txt"
    target.write_bytes(b"original")
    expected = _metadata_for(target)
    original = target.stat()
    checked = False

    def replace(source: str, destination: str, *, src_dir_fd: int, dst_dir_fd: int) -> None:
        nonlocal checked
        staged = os.stat(source, dir_fd=src_dir_fd, follow_symlinks=False)
        required = {(original.st_dev, original.st_ino), (staged.st_dev, staged.st_ino)}
        for entry in Path("/proc/self/fd").iterdir():
            try:
                current = os.fstat(int(entry.name))
            except OSError:
                continue
            required.discard((current.st_dev, current.st_ino))
        checked = not required
        assert checked
        os.replace(source, destination, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)

    monkeypatch.setattr(publication, "os", _OsView(replace=replace))
    publication.publish_file(verified_test_root, target.name, b"updated", expected=expected)
    assert checked
    assert target.read_bytes() == b"updated"


@requires_linux
def test_fifo_is_rejected_without_attempting_to_open_it(
    tmp_path: Path, verified_test_root: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "events"
    make_fifo = getattr(os, "mkfifo", None)
    if make_fifo is None:
        pytest.skip("Linux FIFO creation is unavailable")
    make_fifo(target)

    def guarded_open(path: str, flags: int, mode: int = 0o777, *, dir_fd: int) -> int:
        assert path != target.name
        return os.open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(
        publication,
        "os",
        _OsView(open=guarded_open, supports_dir_fd={*os.supports_dir_fd, guarded_open}),
    )
    with pytest.raises(publication.UnexpectedFileMetadata, match="regular file"):
        publication.publish_file(
            verified_test_root, target.name, b"updated", expected=_metadata_for(target)
        )
    assert stat.S_ISFIFO(target.stat().st_mode)
    assert list(tmp_path.iterdir()) == [target]


@requires_linux
def test_validation_open_requires_nonblocking_and_no_follow_flags(
    tmp_path: Path, verified_test_root: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "report.txt"
    target.write_bytes(b"original")
    expected = _metadata_for(target)
    no_follow = int(getattr(os, "O_NOFOLLOW", 0))
    nonblocking = int(getattr(os, "O_NONBLOCK", 0))
    assert no_follow and nonblocking
    inspected = []

    def observed_open(path: str, flags: int, mode: int = 0o777, *, dir_fd: int) -> int:
        if path == target.name:
            assert flags & no_follow and flags & nonblocking
            inspected.append(path)
        return os.open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(
        publication,
        "os",
        _OsView(open=observed_open, supports_dir_fd={*os.supports_dir_fd, observed_open}),
    )
    publication.publish_file(verified_test_root, target.name, b"updated", expected=expected)
    assert inspected == [target.name]
    assert target.read_bytes() == b"updated"


@requires_linux
def test_existing_hard_link_is_refused_without_changing_either_alias(
    tmp_path: Path, verified_test_root: int
) -> None:
    target = tmp_path / "report.txt"
    alias = tmp_path / "other.txt"
    target.write_bytes(b"original")
    os.link(target, alias)
    with pytest.raises(publication.UnexpectedFileMetadata, match="one link"):
        publication.publish_file(
            verified_test_root, target.name, b"updated", expected=_metadata_for(target)
        )
    assert target.read_bytes() == alias.read_bytes() == b"original"
    assert target.stat().st_ino == alias.stat().st_ino
    assert set(tmp_path.iterdir()) == {target, alias}


@requires_linux
@pytest.mark.parametrize(
    "boundary",
    [
        "initial-validation",
        "metadata-capture",
        "final-destination",
        "final-link-count",
        "staging-directory",
        "staged-payload",
    ],
)
def test_inconsistent_identity_observation_refuses_publication(
    tmp_path: Path, verified_test_root: int, monkeypatch: pytest.MonkeyPatch, boundary: str
) -> None:
    target = tmp_path / "report.txt"
    target.write_bytes(b"original")
    expected = _metadata_for(target)
    original_inode = target.stat().st_ino
    observed_metadata = False
    synced_payload = False
    changed = False
    read_metadata = publication._read_metadata

    def altered(info: os.stat_result) -> os.stat_result:
        nonlocal changed
        changed = True
        return cast(
            os.stat_result,
            SimpleNamespace(
                st_dev=info.st_dev,
                st_ino=info.st_ino if boundary == "final-link-count" else info.st_ino + 1,
                st_mode=info.st_mode,
                st_nlink=info.st_nlink + (boundary == "final-link-count"),
                st_ctime_ns=info.st_ctime_ns,
            ),
        )

    def observe_descriptor(fd: int) -> os.stat_result:
        info = os.fstat(fd)
        operand = _descriptor_path(fd)
        if (boundary == "initial-validation" and operand == target) or (
            boundary == "staging-directory" and operand.name.startswith(".atomic-publication-")
        ):
            return altered(info)
        return info

    def observe_entry(path: str, *, dir_fd: int, follow_symlinks: bool) -> os.stat_result:
        info = os.stat(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks)
        if path == target.name and (
            (boundary == "metadata-capture" and observed_metadata)
            or (boundary in {"final-destination", "final-link-count"} and synced_payload)
        ):
            return altered(info)
        if path == "payload" and boundary == "staged-payload" and synced_payload:
            return altered(info)
        return info

    def capture_metadata(
        fd: int, required: tuple[tuple[str, bytes], ...] = ()
    ) -> publication.FileMetadata:
        nonlocal observed_metadata
        metadata = read_metadata(fd, required)
        if _descriptor_path(fd) == target:
            observed_metadata = True
        return metadata

    def sync(fd: int) -> None:
        nonlocal synced_payload
        os.fsync(fd)
        if _descriptor_path(fd).name == "payload":
            synced_payload = True

    def blocked_replace(*_args: object, **_kwargs: object) -> None:
        pytest.fail("Publication accepted an inconsistent operand observation.")

    monkeypatch.setattr(
        publication,
        "os",
        _OsView(fstat=observe_descriptor, stat=observe_entry, fsync=sync, replace=blocked_replace),
    )
    monkeypatch.setattr(publication, "_read_metadata", capture_metadata)
    original_errors = (
        publication.UnexpectedFileMetadata,
        publication.UntrustedPublicationDirectory,
    )
    with pytest.raises((*original_errors, publication.PublicationUncertain)) as error:
        publication.publish_file(verified_test_root, target.name, b"updated", expected=expected)
    assert changed
    assert target.read_bytes() == b"original"
    assert target.stat().st_ino == original_inode
    stages = list(tmp_path.glob(".atomic-publication-*"))
    if boundary in {"staging-directory", "staged-payload"}:
        assert isinstance(error.value, publication.PublicationUncertain)
        assert isinstance(error.value.__cause__, original_errors)
        assert error.value.publication_may_have_occurred is False
        assert stages == [tmp_path / error.value.staging_name]
        entries = {entry.name for entry in stages[0].iterdir()}
        assert entries == (
            set() if boundary == "staging-directory" else {"payload", "receipt.json"}
        )
    else:
        assert isinstance(error.value, original_errors)
        assert not stages


@requires_linux
def test_short_writes_complete_in_private_before_publication(
    tmp_path: Path, verified_test_root: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "report.txt"
    lengths: list[int] = []
    synced: list[Path] = []

    def sync(fd: int) -> None:
        os.fsync(fd)
        synced.append(_descriptor_path(fd))

    def short_write(fd: int, data: memoryview) -> int:
        operand = _descriptor_path(fd)
        if operand.name != "payload":
            return os.write(fd, data)
        assert not target.exists()
        assert stat.S_IMODE(os.fstat(fd).st_mode) == 0o600
        stage = operand.parent
        assert synced == [stage / "receipt.json", stage, tmp_path]
        lengths.append(len(data))
        return os.write(fd, data[:2])

    monkeypatch.setattr(publication, "os", _OsView(write=short_write, fsync=sync))
    publication.publish_file(verified_test_root, target.name, b"complete")
    assert lengths == [8, 6, 4, 2]
    assert target.read_bytes() == b"complete"
    assert list(tmp_path.iterdir()) == [target]


@requires_linux
@pytest.mark.parametrize("failing_step", ["write", "file-sync", "file-close"])
def test_prepublication_io_failure_preserves_original_and_cleans_stage(
    tmp_path: Path, verified_test_root: int, monkeypatch: pytest.MonkeyPatch, failing_step: str
) -> None:
    target = tmp_path / "report.txt"
    target.write_bytes(b"original")
    expected = _metadata_for(target)
    staged_fd: int | None = None
    write_calls = 0

    def write(fd: int, data: memoryview) -> int:
        nonlocal staged_fd, write_calls
        if _descriptor_path(fd).name != "payload":
            return os.write(fd, data)
        staged_fd = fd
        write_calls += 1
        if failing_step == "write":
            if write_calls == 1:
                return os.write(fd, data[:1])
            raise OSError(errno.ENOSPC, "staging has no space")
        return os.write(fd, data)

    def sync(fd: int) -> None:
        if failing_step == "file-sync" and fd == staged_fd:
            raise OSError(errno.EIO, "staged sync failed")
        os.fsync(fd)

    def close(fd: int) -> None:
        os.close(fd)
        if failing_step == "file-close" and fd == staged_fd:
            raise OSError(errno.EIO, "staged close failed")

    monkeypatch.setattr(publication, "os", _OsView(write=write, fsync=sync, close=close))
    with pytest.raises(OSError, match="staging|staged"):
        publication.publish_file(verified_test_root, target.name, b"updated", expected=expected)
    assert target.read_bytes() == b"original"
    assert list(tmp_path.iterdir()) == [target]


@requires_linux
def test_repeated_staged_write_failures_do_not_leak_artifacts_or_descriptors(
    tmp_path: Path, verified_test_root: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "report.txt"
    target.write_bytes(b"original")
    expected = _metadata_for(target)
    descriptors = Path("/proc/self/fd")
    before = {path.name for path in descriptors.iterdir()}

    def write(fd: int, data: memoryview) -> int:
        if _descriptor_path(fd).name == "payload":
            raise OSError(errno.ENOSPC, "staging has no space")
        return os.write(fd, data)

    monkeypatch.setattr(publication, "os", _OsView(write=write))
    for _ in range(16):
        with pytest.raises(OSError, match="staging has no space"):
            publication.publish_file(verified_test_root, target.name, b"updated", expected=expected)
        assert target.read_bytes() == b"original"
        assert list(tmp_path.iterdir()) == [target]
        assert {path.name for path in descriptors.iterdir()} == before


@requires_linux
@pytest.mark.parametrize("directory_to_fail", ["destination", "staging"])
def test_postpublication_sync_failure_reports_uncertain_durability(
    tmp_path: Path,
    verified_test_root: int,
    monkeypatch: pytest.MonkeyPatch,
    directory_to_fail: str,
) -> None:
    target = tmp_path / "report.txt"
    target.write_bytes(b"original")
    expected = _metadata_for(target)
    destination_inode = tmp_path.stat().st_ino

    def sync(fd: int) -> None:
        info = os.fstat(fd)
        if stat.S_ISDIR(info.st_mode):
            role = "destination" if info.st_ino == destination_inode else "staging"
            if role == directory_to_fail and target.read_bytes() == b"updated":
                raise OSError(errno.EIO, f"{role} sync failed")
        os.fsync(fd)

    monkeypatch.setattr(publication, "os", _OsView(fsync=sync))
    with pytest.raises(publication.PublicationUncertain) as error:
        publication.publish_file(verified_test_root, target.name, b"updated", expected=expected)
    assert isinstance(error.value.__cause__, OSError)
    assert target.read_bytes() == b"updated"
    assert (tmp_path / error.value.staging_name).is_dir()


@requires_linux
@pytest.mark.parametrize("descriptor_to_fail", ["original", "parent"])
def test_postpublication_close_failure_reports_uncertain_durability(
    tmp_path: Path,
    verified_test_root: int,
    monkeypatch: pytest.MonkeyPatch,
    descriptor_to_fail: str,
) -> None:
    target = tmp_path / "report.txt"
    target.write_bytes(b"original")
    expected = _metadata_for(target)
    failing_inode = (
        target.stat().st_ino if descriptor_to_fail == "original" else tmp_path.stat().st_ino
    )

    def close(fd: int) -> None:
        inode = os.fstat(fd).st_ino
        os.close(fd)
        if inode == failing_inode:
            assert target.read_bytes() == b"updated"
            raise OSError(errno.EIO, f"{descriptor_to_fail} close failed")

    monkeypatch.setattr(publication, "os", _OsView(close=close))
    with pytest.raises(publication.PublicationUncertain) as error:
        publication.publish_file(verified_test_root, target.name, b"updated", expected=expected)
    assert isinstance(error.value.__cause__, OSError)
    assert f"{descriptor_to_fail} close failed" in str(error.value.__cause__)
    assert target.read_bytes() == b"updated"


@requires_linux
def test_teardown_keeps_first_postpublication_error(
    tmp_path: Path, verified_test_root: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "report.txt"
    target.write_bytes(b"original")
    expected = _metadata_for(target)
    parent_inode = tmp_path.stat().st_ino

    def sync(fd: int) -> None:
        if os.fstat(fd).st_ino == parent_inode and target.read_bytes() == b"updated":
            raise OSError(errno.EIO, "first error from parent sync")
        os.fsync(fd)

    def close(fd: int) -> None:
        inode = os.fstat(fd).st_ino
        os.close(fd)
        if inode == parent_inode:
            raise OSError(errno.EIO, "secondary error from parent close")

    monkeypatch.setattr(publication, "os", _OsView(close=close, fsync=sync))
    with pytest.raises(publication.PublicationUncertain) as error:
        publication.publish_file(verified_test_root, target.name, b"updated", expected=expected)
    cause = error.value.__cause__
    assert isinstance(cause, OSError)
    assert "first error from parent sync" in str(cause)
    assert any("secondary error from parent close" in note for note in cause.__notes__)
    assert target.read_bytes() == b"updated"


def _leave_published_stage(
    target: Path,
    root: int,
    monkeypatch: pytest.MonkeyPatch,
    expected: publication.FileMetadata | None,
) -> Path:
    parent_inode = target.parent.stat().st_ino

    def sync(fd: int) -> None:
        info = os.fstat(fd)
        if (
            info.st_ino == parent_inode
            and stat.S_ISDIR(info.st_mode)
            and target.is_file()
            and target.read_bytes() == b"complete"
        ):
            raise OSError(errno.EIO, "final directory sync failed")
        os.fsync(fd)

    with monkeypatch.context() as context:
        context.setattr(publication, "os", _OsView(fsync=sync))
        with pytest.raises(publication.PublicationUncertain) as error:
            publication.publish_file(root, target.name, b"complete", expected=expected)
    assert error.value.publication_may_have_occurred is True
    return target.parent / error.value.staging_name


def _with_renumbered_device(info: os.stat_result) -> os.stat_result:
    return cast(
        os.stat_result,
        SimpleNamespace(
            st_dev=info.st_dev + 1,
            st_ino=info.st_ino,
            st_uid=info.st_uid,
            st_gid=info.st_gid,
            st_mode=info.st_mode,
            st_size=info.st_size,
            st_nlink=info.st_nlink,
            st_ctime_ns=info.st_ctime_ns,
        ),
    )


def _renumbered_device() -> _OsView:
    def fstat(fd: int) -> os.stat_result:
        return _with_renumbered_device(os.fstat(fd))

    def stat_entry(path: str, *, dir_fd: int, follow_symlinks: bool) -> os.stat_result:
        return _with_renumbered_device(
            os.stat(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks)
        )

    return _OsView(fstat=fstat, stat=stat_entry)


@requires_linux
@pytest.mark.parametrize("replacing", [False, True])
@pytest.mark.parametrize("renumbered", [False, True])
def test_recovery_cleans_published_stage_and_keeps_the_payload(
    tmp_path: Path,
    verified_test_root: int,
    monkeypatch: pytest.MonkeyPatch,
    replacing: bool,
    renumbered: bool,
) -> None:
    target = tmp_path / "report.txt"
    expected = None
    if replacing:
        target.write_bytes(b"original")
        expected = _metadata_for(target)
    stage = _leave_published_stage(target, verified_test_root, monkeypatch, expected)
    assert (stage / "receipt.json").is_file()
    assert (stage / "payload").exists() is not replacing
    assert target.read_bytes() == b"complete"
    if renumbered:
        monkeypatch.setattr(publication, "os", _renumbered_device())
    assert (
        publication.recover_staging(verified_test_root, target.name, stage.name)
        is publication.RecoveryStatus.PUBLISHED
    )
    assert not stage.exists()
    assert target.stat().st_nlink == 1
    assert target.read_bytes() == b"complete"
    assert (
        publication.recover_staging(verified_test_root, target.name, stage.name)
        is publication.RecoveryStatus.NO_STAGE
    )


@requires_linux
@pytest.mark.parametrize("renumbered", [False, True])
def test_recovery_discards_only_recorded_unpublished_partial_bytes(
    tmp_path: Path, verified_test_root: int, monkeypatch: pytest.MonkeyPatch, renumbered: bool
) -> None:
    target = tmp_path / "report.txt"
    target.write_bytes(b"original")
    expected = _metadata_for(target)
    calls = 0

    def write(fd: int, data: memoryview) -> int:
        nonlocal calls
        if _descriptor_path(fd).name != "payload":
            return os.write(fd, data)
        calls += 1
        if calls == 1:
            return os.write(fd, data[:1])
        raise OSError(errno.ENOSPC, "partial staged write")

    def cleanup_unavailable(*_arguments: object) -> None:
        raise OSError(errno.EIO, "staging cleanup unavailable")

    with monkeypatch.context() as context:
        context.setattr(publication, "os", _OsView(write=write))
        context.setattr(publication, "_clean_stage", cleanup_unavailable)
        with pytest.raises(publication.PublicationUncertain) as error:
            publication.publish_file(
                verified_test_root, target.name, b"complete", expected=expected
            )
    assert error.value.publication_may_have_occurred is False
    assert isinstance(error.value.__cause__, OSError)
    assert error.value.__cause__.errno == errno.ENOSPC
    stage = tmp_path / error.value.staging_name
    assert (stage / "receipt.json").is_file()
    assert (stage / "payload").read_bytes() == b"c"
    assert target.read_bytes() == b"original"
    if renumbered:
        monkeypatch.setattr(publication, "os", _renumbered_device())
    assert (
        publication.recover_staging(verified_test_root, target.name, stage.name)
        is publication.RecoveryStatus.UNPUBLISHED
    )
    assert target.read_bytes() == b"original"
    assert list(tmp_path.iterdir()) == [target]


@requires_linux
def test_stage_allocation_interruption_retains_pending_name(
    tmp_path: Path, verified_test_root: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    interruption = KeyboardInterrupt()

    def interrupt_after_mkdir(path: str, mode: int, *, dir_fd: int) -> None:
        os.mkdir(path, mode, dir_fd=dir_fd)
        raise interruption

    monkeypatch.setattr(publication, "os", _OsView(mkdir=interrupt_after_mkdir))
    with pytest.raises(KeyboardInterrupt) as caught:
        publication.publish_file(verified_test_root, "report.txt", b"complete")

    (stage,) = tmp_path.iterdir()
    assert caught.value is interruption
    assert caught.value.__notes__ == [f"Reconcile the private stage before cleanup: {stage.name}"]
    assert stage.is_dir()
    assert not list(stage.iterdir())


@requires_linux
def test_stage_allocation_collision_preserves_existing_directory(
    tmp_path: Path, verified_test_root: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = "a" * 32
    stage = tmp_path / f".atomic-publication-{token}"
    stage.mkdir(mode=0o700)
    sentinel = stage / "local.txt"
    sentinel.write_bytes(b"retain")
    monkeypatch.setattr(publication, "secrets", SimpleNamespace(token_hex=lambda _count: token))

    with pytest.raises(FileExistsError):
        publication.publish_file(verified_test_root, "report.txt", b"complete")

    assert list(tmp_path.iterdir()) == [stage]
    assert list(stage.iterdir()) == [sentinel]
    assert sentinel.read_bytes() == b"retain"


@requires_linux
@pytest.mark.parametrize("readback", ["absent", "present", "denied", "interrupted"])
def test_stage_allocation_error_distinguishes_verified_absence(
    tmp_path: Path, verified_test_root: int, monkeypatch: pytest.MonkeyPatch, readback: str
) -> None:
    allocation_error = OSError(errno.ENOSPC, "fixture allocation stopped")
    interruption = KeyboardInterrupt()
    staging_name: str | None = None

    def allocate(path: str, mode: int, *, dir_fd: int) -> None:
        nonlocal staging_name
        staging_name = path
        if readback == "present":
            os.mkdir(path, mode, dir_fd=dir_fd)
        raise allocation_error

    def inspect_entry(path: str, **kwargs: Any) -> os.stat_result:
        if path == staging_name:
            if readback == "denied":
                raise PermissionError(errno.EACCES, "fixture readback unavailable")
            if readback == "interrupted":
                raise interruption
        return os.stat(path, **kwargs)

    monkeypatch.setattr(publication, "os", _OsView(mkdir=allocate, stat=inspect_entry))
    if readback == "absent":
        with pytest.raises(OSError) as absent:
            publication.publish_file(verified_test_root, "report.txt", b"complete")
        assert absent.value is allocation_error
        assert not list(tmp_path.iterdir())
    elif readback == "interrupted":
        with pytest.raises(KeyboardInterrupt) as interrupted:
            publication.publish_file(verified_test_root, "report.txt", b"complete")
        assert interrupted.value is interruption
        assert interruption.__cause__ is allocation_error
        assert interruption.__notes__ == [
            f"Reconcile the private stage before cleanup: {staging_name}"
        ]
    else:
        with pytest.raises(publication.PublicationUncertain) as result:
            publication.publish_file(verified_test_root, "report.txt", b"complete")
        assert result.value.__cause__ is allocation_error
        assert result.value.publication_may_have_occurred is False
        assert result.value.staging_name == staging_name
        assert staging_name is not None
        assert (tmp_path / staging_name).is_dir() == (readback == "present")
        if readback == "denied":
            assert allocation_error.__notes__ == [
                "Unable to verify staging absence: PermissionError."
            ]
    assert not (tmp_path / "report.txt").exists()


@requires_linux
@pytest.mark.parametrize("cleanup_interrupted", [False, True])
def test_prepublication_cleanup_retains_stage_name_and_initiating_error(
    tmp_path: Path,
    verified_test_root: int,
    monkeypatch: pytest.MonkeyPatch,
    cleanup_interrupted: bool,
) -> None:
    def write(fd: int, data: memoryview) -> int:
        if _descriptor_path(fd).name == "payload":
            raise OSError(errno.ENOSPC, "initial payload write error")
        return os.write(fd, data)

    def cleanup(*_args: object) -> None:
        if cleanup_interrupted:
            raise KeyboardInterrupt
        raise ValueError("cleanup could not finish")

    monkeypatch.setattr(publication, "os", _OsView(write=write))
    monkeypatch.setattr(publication, "_clean_stage", cleanup)
    expected = KeyboardInterrupt if cleanup_interrupted else publication.PublicationUncertain
    with pytest.raises(expected) as result:
        publication.publish_file(verified_test_root, "report.txt", b"complete")

    (stage,) = tmp_path.iterdir()
    assert isinstance(result.value.__cause__, OSError)
    assert result.value.__cause__.errno == errno.ENOSPC
    if isinstance(result.value, publication.PublicationUncertain):
        assert result.value.publication_may_have_occurred is False
        assert result.value.staging_name == stage.name
        assert "Private staging cleanup" in str(result.value)
    else:
        assert any(stage.name in note for note in result.value.__notes__)


@requires_linux
@pytest.mark.parametrize("stage_removed", [False, True])
@pytest.mark.parametrize("cleanup_interrupted", [False, True])
def test_recovery_after_interrupted_prepublication_cleanup(
    tmp_path: Path,
    verified_test_root: int,
    monkeypatch: pytest.MonkeyPatch,
    stage_removed: bool,
    cleanup_interrupted: bool,
) -> None:
    stage_name: str | None = None

    def write(fd: int, data: memoryview) -> int:
        nonlocal stage_name
        path = _descriptor_path(fd)
        if path.name == "payload":
            stage_name = path.parent.name
            raise OSError(errno.ENOSPC, "initial payload write error")
        return os.write(fd, data)

    def sync(fd: int) -> None:
        path = _descriptor_path(fd)
        if stage_name is not None and (
            (stage_removed and path == tmp_path and not list(tmp_path.iterdir()))
            or (not stage_removed and path.parent == tmp_path and not (path / "payload").exists())
        ):
            if cleanup_interrupted:
                raise KeyboardInterrupt
            raise OSError(errno.EIO, "cleanup synchronization failed")
        os.fsync(fd)

    expected_error = KeyboardInterrupt if cleanup_interrupted else publication.PublicationUncertain
    with monkeypatch.context() as context:
        context.setattr(publication, "os", _OsView(write=write, fsync=sync))
        with pytest.raises(expected_error) as result:
            publication.publish_file(verified_test_root, "report.txt", b"complete")
    assert stage_name is not None
    cause = result.value.__cause__
    assert isinstance(cause, OSError)
    assert cause.errno == errno.ENOSPC
    if isinstance(result.value, publication.PublicationUncertain):
        assert result.value.publication_may_have_occurred is False
        assert result.value.staging_name == stage_name
        diagnostic = f"Staging cleanup requires attention: {stage_name}: OSError: "
        assert any(
            note.startswith(diagnostic) and note.endswith("cleanup synchronization failed")
            for note in getattr(cause, "__notes__", [])
        )
    else:
        assert f"Reconcile the private stage before cleanup: {stage_name}" in getattr(
            result.value, "__notes__", []
        )
    stage = tmp_path / stage_name
    target = tmp_path / "report.txt"
    assert not target.exists()
    if stage_removed:
        assert not stage.exists()
        expected = publication.RecoveryStatus.NO_STAGE
    else:
        assert {path.name for path in stage.iterdir()} == {"receipt.json"}
        expected = publication.RecoveryStatus.UNPUBLISHED
    assert publication.recover_staging(verified_test_root, target.name, stage.name) is expected
    assert not list(tmp_path.iterdir())


@requires_linux
def test_failed_publication_preserves_stage_with_unrecorded_entry(
    tmp_path: Path, verified_test_root: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "report.txt"
    target.write_bytes(b"original")
    expected = _metadata_for(target)

    def write(fd: int, data: memoryview) -> int:
        operand = _descriptor_path(fd)
        if operand.name == "payload":
            (operand.parent / "unrecorded").write_bytes(b"private evidence")
            raise OSError(errno.ENOSPC, "first staged write error")
        return os.write(fd, data)

    monkeypatch.setattr(publication, "os", _OsView(write=write))
    with pytest.raises(publication.PublicationUncertain) as error:
        publication.publish_file(verified_test_root, target.name, b"complete", expected=expected)
    stage = tmp_path / error.value.staging_name
    assert error.value.publication_may_have_occurred is False
    assert isinstance(error.value.__cause__, OSError)
    assert error.value.__cause__.errno == errno.ENOSPC
    assert any("unrecorded entries" in note for note in error.value.__cause__.__notes__)
    assert {entry.name for entry in stage.iterdir()} == {"payload", "receipt.json", "unrecorded"}
    assert (stage / "unrecorded").read_bytes() == b"private evidence"
    assert target.read_bytes() == b"original"


@requires_linux
def test_recovery_preserves_evidence_for_a_different_filesystem_token(
    tmp_path: Path, verified_test_root: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "report.txt"
    stage = _leave_published_stage(target, verified_test_root, monkeypatch, None)
    token = publication._receipt_filesystem_id(verified_test_root)
    monkeypatch.setattr(publication, "_receipt_filesystem_id", lambda _fd: token + 1)
    with pytest.raises(publication.UnexpectedFileMetadata, match="receipt does not belong"):
        publication.recover_staging(verified_test_root, target.name, stage.name)
    assert sorted(p.name for p in stage.iterdir()) == ["payload", "receipt.json"]
    assert target.read_bytes() == b"complete"


@requires_linux
def test_unavailable_filesystem_token_refuses_before_allocating_stage(
    tmp_path: Path, verified_test_root: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(publication, "os", _OsView(fstatvfs=lambda _fd: SimpleNamespace(f_fsid=0)))
    with pytest.raises(publication.UnsupportedPublication, match="nonzero"):
        publication.publish_file(verified_test_root, "report.txt", b"complete")
    assert not list(tmp_path.iterdir())


@requires_linux
@pytest.mark.parametrize("entry", ["target", "payload", "stage", "receipt"])
def test_recovery_preserves_evidence_for_inconsistent_live_device(
    tmp_path: Path, verified_test_root: int, monkeypatch: pytest.MonkeyPatch, entry: str
) -> None:
    target = tmp_path / "report.txt"
    stage = _leave_published_stage(target, verified_test_root, monkeypatch, None)
    find_entry = publication._find_entry
    verify_stage = publication._verify_stage
    read_receipt = publication._read_receipt

    def observe(directory: int, name: str) -> os.stat_result | None:
        actual = find_entry(directory, name)
        if name == (target.name if entry == "target" else "payload") and actual is not None:
            return _with_renumbered_device(actual)
        return actual

    def stage_observation(
        parent: int,
        name: str,
        fd: int,
        observed: os.stat_result,
    ) -> os.stat_result:
        return _with_renumbered_device(verify_stage(parent, name, fd, observed))

    def receipt_observation(fd: int) -> tuple[publication._Receipt, os.stat_result]:
        receipt, observed = read_receipt(fd)
        return receipt, _with_renumbered_device(observed)

    message = "receipt does not belong"
    if entry == "stage":
        monkeypatch.setattr(publication, "_verify_stage", stage_observation)
    elif entry == "receipt":
        monkeypatch.setattr(publication, "_read_receipt", receipt_observation)
    else:
        monkeypatch.setattr(publication, "_find_entry", observe)
        message = "different filesystem" if entry == "target" else "payload differs"
    with pytest.raises(publication.UnexpectedFileMetadata, match=message):
        publication.recover_staging(verified_test_root, target.name, stage.name)
    assert sorted(p.name for p in stage.iterdir()) == ["payload", "receipt.json"]
    assert target.read_bytes() == b"complete"


@requires_linux
def test_recovery_syncs_parent_before_reporting_stage_absence(
    tmp_path: Path, verified_test_root: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "report.txt"
    parent_inode = tmp_path.stat().st_ino

    def fail_final_sync(fd: int) -> None:
        if (
            os.fstat(fd).st_ino == parent_inode
            and target.exists()
            and not list(tmp_path.glob(".atomic-publication-*"))
        ):
            raise OSError(errno.EIO, "sync after removing the stage failed")
        os.fsync(fd)

    with monkeypatch.context() as context:
        context.setattr(publication, "os", _OsView(fsync=fail_final_sync))
        with pytest.raises(publication.PublicationUncertain) as error:
            publication.publish_file(verified_test_root, target.name, b"complete")
    stage = tmp_path / error.value.staging_name
    assert not stage.exists()
    observed: list[int] = []

    def observe_sync(fd: int) -> None:
        observed.append(os.fstat(fd).st_ino)
        os.fsync(fd)

    monkeypatch.setattr(publication, "os", _OsView(fsync=observe_sync))
    assert (
        publication.recover_staging(verified_test_root, target.name, stage.name)
        is publication.RecoveryStatus.NO_STAGE
    )
    assert observed == [parent_inode]
    assert target.read_bytes() == b"complete"


@requires_linux
def test_interruption_after_native_link_keeps_recovery_evidence(
    tmp_path: Path, verified_test_root: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "report.txt"

    def link(source: str, destination: str, **options: Any) -> None:
        os.link(source, destination, **options)
        raise KeyboardInterrupt

    with monkeypatch.context() as context:
        context.setattr(publication, "os", _OsView(link=link))
        with pytest.raises(KeyboardInterrupt) as error:
            publication.publish_file(verified_test_root, target.name, b"complete")
    assert any("Reconcile the publication" in note for note in error.value.__notes__)
    (stage,) = list(tmp_path.glob(".atomic-publication-*"))
    assert target.read_bytes() == b"complete"
    assert (
        publication.recover_staging(verified_test_root, target.name, stage.name)
        is publication.RecoveryStatus.PUBLISHED
    )


@requires_linux
def test_interruption_while_checking_commit_outcome_keeps_recovery_evidence(
    tmp_path: Path, verified_test_root: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "report.txt"
    verify_entry = publication._verify_entry
    link_error = OSError("mocked publication failure")
    interruption = KeyboardInterrupt()
    publication_failed = False

    def fail_link(_source: str, _destination: str, **_options: Any) -> None:
        nonlocal publication_failed
        publication_failed = True
        raise link_error

    def interrupt_verification(parent: int, name: str, expected: os.stat_result) -> None:
        if publication_failed:
            raise interruption
        verify_entry(parent, name, expected)

    with monkeypatch.context() as context:
        context.setattr(publication, "os", _OsView(link=fail_link))
        context.setattr(publication, "_verify_entry", interrupt_verification)
        with pytest.raises(KeyboardInterrupt) as error:
            publication.publish_file(verified_test_root, target.name, b"complete")

    (stage,) = list(tmp_path.glob(".atomic-publication-*"))
    assert error.value is interruption
    assert error.value.__context__ is link_error
    assert f"Reconcile the publication before cleanup: {stage.name}" in getattr(
        error.value, "__notes__", ()
    )
    assert not target.exists()
    assert (
        publication.recover_staging(verified_test_root, target.name, stage.name)
        is publication.RecoveryStatus.UNPUBLISHED
    )


_INTERRUPTED_WORKER = """
import os
import stat
import sys
from pathlib import Path

source, root_name, phase, replace_existing = sys.argv[1:]
sys.path.insert(0, source)
from copilot_repo_template import secure_atomic_replace as publication

class InterruptPublication:
    def __getattr__(self, name):
        return getattr(os, name)

    def write(self, fd, content):
        operand = Path(f"/proc/self/fd/{fd}").readlink()
        if phase == "partial-write" and operand.name == "payload":
            os.write(fd, content[:1])
            os._exit(73)
        return os.write(fd, content)

    def link(self, *args, **kwargs):
        self.publish(os.link, args, kwargs)

    def replace(self, *args, **kwargs):
        self.publish(os.replace, args, kwargs)

    def publish(self, operation, args, kwargs):
        if phase == "before-publication":
            os._exit(73)
        operation(*args, **kwargs)
        if phase == "after-publication":
            os._exit(73)

root = os.open(root_name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
expected = None
if replace_existing == "True":
    initial = os.stat("report.txt", dir_fd=root, follow_symlinks=False)
    expected = publication.FileMetadata(initial.st_uid, initial.st_gid, stat.S_IMODE(initial.st_mode))
publication.os = InterruptPublication()
publication.publish_file(root, "report.txt", b"complete", expected=expected)
"""


@requires_linux
@pytest.mark.parametrize("replacing", [False, True])
@pytest.mark.parametrize("phase", ["partial-write", "before-publication", "after-publication"])
def test_recovery_after_process_exits_at_native_boundaries(
    tmp_path: Path, verified_test_root: int, replacing: bool, phase: str
) -> None:
    target = tmp_path / "report.txt"
    if replacing:
        target.write_bytes(b"original")
    assert publication.__file__
    source = Path(publication.__file__).resolve().parents[1]
    worker = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            _INTERRUPTED_WORKER,
            str(source),
            str(tmp_path),
            phase,
            str(replacing),
        ],
        capture_output=True,
        timeout=20,
        check=False,
    )
    assert worker.returncode == 73, worker.stderr.decode(errors="replace")
    (stage,) = list(tmp_path.glob(".atomic-publication-*"))
    committed = phase == "after-publication"
    expected_outcome = (
        publication.RecoveryStatus.PUBLISHED
        if committed
        else publication.RecoveryStatus.UNPUBLISHED
    )
    assert (
        publication.recover_staging(verified_test_root, target.name, stage.name) is expected_outcome
    )
    assert not stage.exists()
    if committed:
        assert target.read_bytes() == b"complete"
        assert target.stat().st_nlink == 1
    elif replacing:
        assert target.read_bytes() == b"original"
    else:
        assert not target.exists()


@requires_linux
@pytest.mark.parametrize(
    "change", ["destination", "content", "unrecorded-entry", "duplicate-receipt-field"]
)
def test_recovery_leaves_an_ambiguous_transaction_for_inspection(
    tmp_path: Path, verified_test_root: int, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    target = tmp_path / "report.txt"
    stage = _leave_published_stage(target, verified_test_root, monkeypatch, None)
    requested_name = target.name
    if change == "destination":
        requested_name = "somewhere-else.txt"
    elif change == "content":
        target.write_bytes(b"changed!")
    elif change == "unrecorded-entry":
        (stage / "unrecorded").write_bytes(b"local evidence")
    else:
        receipt = stage / "receipt.json"
        original = receipt.read_bytes()
        assert original.startswith(b"{")
        receipt.write_bytes(b'{"version": 1, ' + original[1:])
    with pytest.raises(publication.UnexpectedFileMetadata):
        publication.recover_staging(verified_test_root, requested_name, stage.name)
    assert (stage / "receipt.json").exists()
    assert (stage / "payload").exists()
    assert target.read_bytes() == (b"changed!" if change == "content" else b"complete")


@requires_linux
@pytest.mark.parametrize("with_payload", [False, True])
def test_recovery_refuses_unrelated_stage_shaped_directory(
    tmp_path: Path, verified_test_root: int, with_payload: bool
) -> None:
    stage = tmp_path / (".atomic-publication-" + "a" * 32)
    stage.mkdir(mode=0o700)
    if with_payload:
        (stage / "payload").write_bytes(b"unrelated")
    with pytest.raises(publication.UnexpectedFileMetadata, match="no transaction receipt"):
        publication.recover_staging(verified_test_root, "report.txt", stage.name)
    assert stage.is_dir()
    if with_payload:
        assert (stage / "payload").read_bytes() == b"unrelated"
    assert not (tmp_path / "report.txt").exists()
