"""The package's public surface.

``mtrack/__init__.py`` resolves everything lazily through PEP 562
``__getattr__``, which buys a fast import at the cost of a surface nothing
checks: a module can exist on disk, be documented, be imported by name — and
still not be reachable as ``mtrack.<name>``. That is exactly what happened to
``mtrack.curation``. ``from mtrack import curation`` worked (Python falls back
to a real submodule import), so the omission was invisible to every other test
in this suite, while the two-line form a Claude Science cell naturally writes

    import mtrack
    mtrack.curation.apply_curation(...)

raised ``AttributeError``. Enumerating the directory is the only check that
cannot drift: a new module is covered the moment it is added.
"""

from __future__ import annotations

import ast
import importlib
from pathlib import Path
from types import ModuleType

import pytest

import mtrack

PACKAGE_DIR = Path(mtrack.__file__).parent
TEST_DIR = Path(__file__).parent


def _modules_on_disk() -> list[str]:
    """Every public module in the package directory.

    Leading-underscore names are private by construction (``_viewer_assets`` is
    a generated blob), and ``__main__`` is an entry point, not API.
    """
    return sorted(
        p.stem
        for p in PACKAGE_DIR.glob("*.py")
        if not p.stem.startswith("_")
    )


def test_every_module_on_disk_is_reachable_as_an_attribute():
    missing = [name for name in _modules_on_disk() if name not in mtrack._SUBMODULES]
    assert not missing, (
        f"{missing} exist in {PACKAGE_DIR} but are absent from _SUBMODULES, so "
        f"`import mtrack; mtrack.{missing[0]}` raises AttributeError"
    )

    for name in _modules_on_disk():
        attr = getattr(mtrack, name)
        assert isinstance(attr, ModuleType), f"mtrack.{name} is {type(attr)}, not a module"
        assert attr is importlib.import_module(f"mtrack.{name}")


def test_submodules_all_exist():
    """The reverse direction: a name listed but deleted would fail at use, not
    at import, and the error would surface to a user rather than to us."""
    for name in mtrack._SUBMODULES:
        assert (PACKAGE_DIR / f"{name}.py").is_file(), (
            f"_SUBMODULES lists {name!r} but {name}.py does not exist"
        )


def test_no_test_module_replaces_the_real_package_with_a_namespace_stub():
    """A fake top-level package poisons every test collected after it.

    The real package is deliberately lazy, so tests can import one submodule
    without loading its siblings. Replacing ``sys.modules['mtrack']`` is no
    longer necessary and makes focused collection order-dependent.
    """
    offenders = []
    for path in sorted(TEST_DIR.glob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            targets = node.targets if isinstance(node, ast.Assign) else ()
            for target in targets:
                if not isinstance(target, ast.Subscript):
                    continue
                owner = target.value
                if not (
                    isinstance(owner, ast.Attribute)
                    and isinstance(owner.value, ast.Name)
                    and owner.value.id == "sys"
                    and owner.attr == "modules"
                ):
                    continue
                key = target.slice
                if isinstance(key, ast.Constant) and key.value == "mtrack":
                    offenders.append(f"{path.name}:{node.lineno}")
    assert not offenders, (
        "tests must import the real lazy mtrack package instead of replacing "
        f"it in sys.modules; offenders: {offenders}"
    )


def test_every_export_resolves():
    for name, (module_name, attr) in mtrack._EXPORTS.items():
        value = getattr(mtrack, name)
        assert value is getattr(importlib.import_module(f"mtrack.{module_name}"), attr)


def test_link_resolves_to_the_module_not_the_function():
    """``mtrack.link`` is both a submodule and, in ``_EXPORTS``, nearly a
    function name. The submodule has to win unconditionally: if resolution
    depended on what had been imported first, ``from mtrack import link`` would
    hand back different objects in different programs."""
    assert isinstance(mtrack.link, ModuleType)
    assert callable(mtrack.link.link)
    assert mtrack.link_detections is mtrack.link.link


def test_dir_matches_all():
    assert dir(mtrack) == mtrack.__all__
    assert set(mtrack.__all__) >= set(mtrack._SUBMODULES) | set(mtrack._EXPORTS)


def test_an_unknown_attribute_names_itself():
    with pytest.raises(AttributeError, match="no attribute 'not_a_module'"):
        mtrack.not_a_module


def test_lazy_submodule_does_not_mask_an_internal_import_failure(monkeypatch):
    module = importlib.import_module("mtrack.datasets")
    mtrack.__dict__.pop("datasets", None)
    real_import = importlib.import_module

    def broken_import(name, package=None):
        if name == ".datasets" and package == "mtrack":
            raise ImportError("cannot import required_dataset_dependency")
        return real_import(name, package)

    monkeypatch.setattr(importlib, "import_module", broken_import)
    try:
        with pytest.raises(
            ImportError, match="cannot import required_dataset_dependency"
        ):
            getattr(mtrack, "datasets")
    finally:
        mtrack.datasets = module
