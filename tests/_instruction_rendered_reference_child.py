"""Child-only dependency controls copied into a temporary Python startup path."""

from __future__ import annotations

import importlib.abc
import importlib.machinery
import importlib.metadata
import json
import os
import sys
from pathlib import Path
from types import ModuleType
from typing import Any, cast

# Set solely by the fixture launching the real CLI under test.
fault = os.environ["INSTRUCTION_REFERENCE_CONTROL"]
evidence = Path(os.environ["INSTRUCTION_REFERENCE_CHILD_EVIDENCE"])
optional_roots = ("cmarkgfm", "html5lib")


def record(event: str, **fields: object) -> None:
    """Transport the event from the process where it occurred."""
    with evidence.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps({"event": event, "pid": os.getpid(), **fields}) + "\n")


record(
    "child_started",
    fault=fault,
    preloaded=[name for name in sys.modules if name.split(".", 1)[0] in optional_roots],
)
real_distribution = importlib.metadata.distribution


def distribution(distribution_name: str) -> importlib.metadata.Distribution:
    """Observe the actual distribution call and inject requested metadata conditions."""
    name = distribution_name
    if name in optional_roots:
        record("child_distribution_lookup", package=name)
    if fault in (f"missing-{name}", "missing-both") and name in optional_roots:
        record("child_fault_reached", target=name)
        raise importlib.metadata.PackageNotFoundError(name)
    result = real_distribution(name)
    if fault == f"wrong-{name}":
        record("child_fault_reached", target=name)
        return cast(importlib.metadata.Distribution, WrongDistributionVersion())
    return result


class WrongDistributionVersion:
    """Supply an out-of-contract version for the CLI's genuine version check."""

    @property
    def version(self) -> str:
        """Expose a deliberately incompatible distribution version."""
        return "0.0.0"


importlib.metadata.distribution = distribution


class NativeControls:
    """Pass through the loaded native library apart from a selected capability."""

    def __init__(self, module: ModuleType) -> None:
        self.ffi = module.ffi
        self.lib = module.lib

    def __getattr__(self, name: str) -> Any:
        if fault == "missing-option" and name == "CMARK_OPT_FOOTNOTES":
            record("child_fault_reached", target=name)
            raise AttributeError(name)
        if fault == "native-version" and name == "cmark_version_string":
            return self.version
        if fault == "missing-extension" and name == "cmark_find_syntax_extension":
            return self.extension
        return getattr(self.lib, name)

    def version(self) -> Any:
        """Provide a native version string using the actual loaded CFFI runtime."""
        record("child_fault_reached", target="cmark_version_string")
        return self.ffi.new("char[]", b"0.0.0")

    def extension(self, name: bytes) -> Any:
        """Keep actual extension resolution except for the controlled absence."""
        if name == b"tasklist":
            record("child_fault_reached", target="tasklist")
            return self.ffi.NULL
        return self.lib.cmark_find_syntax_extension(name)


class ControlledLoader(importlib.abc.Loader):
    """Preserve the module spec and real loader apart from a reached fixture fault."""

    def __init__(self, name: str, loader: Any) -> None:
        self.name = name
        self.loader = loader

    def create_module(self, spec: Any) -> ModuleType | None:
        """Inject a loader failure where the native dynamic library is opened."""
        if fault == "native-load" and self.name == "cmarkgfm._cmark":
            record("child_fault_reached", target=self.name, origin=spec.origin)
            raise OSError("controlled native library load failure")
        result: ModuleType | None = self.loader.create_module(spec)
        return result

    def exec_module(self, module: ModuleType) -> None:
        """Execute actual optional modules unless this case breaks the named import."""
        if fault == f"import-{self.name}":
            record("child_fault_reached", target=self.name, origin=module.__file__)
            raise ImportError("controlled optional package import failure")
        self.loader.exec_module(module)
        if self.name == "cmarkgfm" and fault in (
            "native-version",
            "missing-option",
            "missing-extension",
        ):
            native = sys.modules["cmarkgfm._cmark"]
            cast(Any, native).lib = NativeControls(native)


class ControlledFinder(importlib.abc.MetaPathFinder):
    """Use the actual distribution origin and interpose only on the fixture package."""

    def find_spec(
        self,
        fullname: str,
        path: Any = None,
        target: ModuleType | None = None,
    ) -> importlib.machinery.ModuleSpec | None:
        """Find the real installed loader for the controlled dependency."""
        if fullname not in ("cmarkgfm", "cmarkgfm._cmark", "html5lib"):
            return None
        spec = importlib.machinery.PathFinder.find_spec(fullname, path, target)
        if spec is not None and spec.loader is not None:
            spec.loader = ControlledLoader(fullname, spec.loader)
        return spec


sys.meta_path.insert(0, ControlledFinder())
