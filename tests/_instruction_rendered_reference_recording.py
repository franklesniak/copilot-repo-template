"""Observe installed reference lookups within a registered test context."""

from __future__ import annotations

import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from importlib.metadata import version
from typing import Any

from tests._pytest_compat import pytest

OBSERVER: ContextVar[Callable[[str, dict[str, object]], None] | None] = ContextVar(
    "instruction_reference_observer", default=None
)
PACKAGES = ("cmarkgfm", "cmarkgfm.cmark", "cmarkgfm._cmark", "html5lib")


def observe_reference(event: str, **details: object) -> None:
    """Record only the registered context that reaches this helper."""
    observer = OBSERVER.get()
    if observer is not None:
        owner = FIXTURE_OWNER.get()
        if owner is not None:
            details["fixture"] = owner
        observer(event, details)


def installed_reference_runtime(support: Any, load_runtime: Callable[[], Any]) -> Any:
    """Record the real optional runtime lookup before it reaches the production loader."""
    for name in PACKAGES:
        observe_reference("reference_lookup", package=name, cached=name in sys.modules)
    try:
        runtime = load_runtime()
    except support.RenderedPhrasePrerequisiteError as error:
        detail = str(error)
        observe_reference("reference_unavailable", diagnostic=detail)
        if detail.endswith(("is not installed", "is unavailable on the import path")):
            pytest.skip(detail)
        raise
    native = runtime.native
    observe_reference(
        "reference_runtime",
        modules={name: getattr(sys.modules[name].__spec__, "origin", None) for name in PACKAGES},
        distributions={name: version(name) for name in ("cmarkgfm", "html5lib")},
        native_version=native.ffi.string(native.lib.cmark_version_string()).decode("ascii"),
        html5lib_version=runtime.html5lib.__version__,
        options=runtime.options,
        extensions=list(support.RENDERED_PHRASE_EXTENSIONS),
    )
    return runtime


ACTIVE_ITEM: ContextVar[str | None] = ContextVar("instruction_reference_item", default=None)
FIXTURE_OWNER: ContextVar[dict[str, object] | None] = ContextVar(
    "instruction_reference_fixture_owner", default=None
)


@contextmanager
def observe_fixture(request: Any) -> Iterator[None]:
    """Mark a designated fixture while retaining the reached pytest item and phase."""
    owner = {
        "name": request.fixturename,
        "scope": request.scope,
        "owner": request.node.nodeid,
        "parameter": repr(request.param) if hasattr(request, "param") else None,
        "setup_item": ACTIVE_ITEM.get(),
    }
    token = FIXTURE_OWNER.set(owner)
    try:
        yield
    finally:
        FIXTURE_OWNER.reset(token)


def register_reference_finalizer(request: Any, callback: Callable[[], None]) -> None:
    """Carry only fixture ownership forward to the callback's actual pytest phase."""
    owner = FIXTURE_OWNER.get()
    if owner is None:
        raise RuntimeError("Register a reference finalizer inside its observed fixture")

    def finalize() -> None:
        token = FIXTURE_OWNER.set(owner)
        try:
            callback()
        finally:
            FIXTURE_OWNER.reset(token)

    request.addfinalizer(finalize)
