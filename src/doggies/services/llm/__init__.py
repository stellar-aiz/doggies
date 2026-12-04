"""LLM backend abstraction package.

Provider-neutral plumbing used by each dog's ``commands/{dog}/adapters.py``
to acquire a configured ``StageBackend`` for a given ``StageSpec``.

Module map (each one is intentionally narrow so additional backends can plug
in without disturbing existing call sites):

- ``ports``         — ``StageSpec`` + ``StageModelConfig`` (adapter-layer types
  that compose ``domain/common/ports``' Protocols). The ``StageBackend`` and
  ``StageContext`` Protocols themselves live in ``domain/common/ports`` so
  the dogs' domain code can reference them without importing services.
- ``factory``       — ``resolve(spec, ctx) -> StageBackend``. Picks a
  backend, then validates the spec's capability requirements against the
  backend's advertised capabilities. Fails loudly
  (``IncompatibleBackendError``) before any expensive work begins.
- ``registry``      — ``collect(*modules) -> dict[str, StageSpec]``. Pure
  function that gathers ``ALL_STAGES`` from caller-supplied modules. The
  registry stays unaware of which dogs exist; the CLI / doctor code wires
  the concrete modules in. Detects ``name`` collisions.
- ``runlog_bridge`` — translates a backend's ``TurnResult`` into RunLog
  ``tool_use`` / ``tool_result`` / ``permission_decision`` events. Synthesises
  ``tool_call_id`` when the backend lacks a native id.
- ``backend/``      — concrete backend implementations (``claude.py`` today).

The package is the only place inside ``doggies.services`` that knows about
``StageBackend``; the rest of services treats LLM access as an injected
dependency.
"""

from doggies.services.llm.backend import TurnBudgetExhausted, TurnTransportError

__all__ = ["TurnBudgetExhausted", "TurnTransportError"]
