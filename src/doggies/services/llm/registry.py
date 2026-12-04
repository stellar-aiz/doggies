"""Pure registry that collects ``StageSpec`` constants from caller-supplied modules.

Design choices:

- **Explicit ``ALL_STAGES`` tuple per ``commands/{dog}/stages.py``** rather
  than ``inspect.getmembers`` auto-walking. Auto-walking would silently pick
  up re-exports or test scaffolding; an explicit tuple keeps "I added a
  stage" visible as a one-line diff next to the constant definition.

- **Pure function that takes modules as arguments** rather than a global
  registry that modules self-register into. Self-registration via decorator
  would couple ``services/llm/`` to import ordering (which dog's
  ``stages.py`` got imported first?) and break parallel tests that mutate
  global state. By having ``collect(husky_stages, shepherd_stages,
  stage providers)`` live in the CLI / doctor code, ``services/llm/`` stays
  unaware of which dogs exist — symmetric to the CLAUDE.md per-dog scoping
  rule.

- **Name uniqueness enforced at collect time**. The factory caches the
  collected map on first ``resolve()``, so a duplicate ``name`` would
  silently shadow until startup — checking at ``collect()`` catches it
  during ``doggies models list`` instead (the only surface that calls it).

Failure surface: ``RegistryError`` — a typed exception so the CLI can
distinguish registry mistakes (a code-level bug) from runtime capability
mismatches (a config issue surfaced by ``factory.IncompatibleBackendError``).
"""

from __future__ import annotations

from types import ModuleType
from typing import Iterable

from doggies.services.llm.ports import StageSpec


class RegistryError(Exception):
    """Two stages declared the same ``StageDescriptor.name``."""


def collect(*modules: ModuleType) -> dict[str, StageSpec]:
    """Merge ``ALL_STAGES`` tuples from each module into a name-keyed map.

    Modules without an ``ALL_STAGES`` attribute contribute nothing; they
    are tolerated rather than rejected so callers can pass partially
    populated package modules during incremental migration.
    """
    out: dict[str, StageSpec] = {}
    for module in modules:
        specs: Iterable[StageSpec] = getattr(module, "ALL_STAGES", ())
        for spec in specs:
            existing = out.get(spec.name)
            if existing is not None and existing is not spec:
                raise RegistryError(
                    f"stage name conflict: {spec.name!r} declared in "
                    f"{module.__name__} but already registered by another module"
                )
            out[spec.name] = spec
    return out
