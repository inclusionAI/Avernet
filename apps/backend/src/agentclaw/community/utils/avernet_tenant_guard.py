"""Enforcement of the Avernet data-isolation tenant, for any ORM model.

``utils/avernet_tenant`` carries the tenant; this module makes it binding. A
model passed to :func:`register_avernet_tenant_guard` gets two active halves of
one guarantee, both keyed on the request's current tenant and both impossible to
forget because neither lives at a call site:

* **read guard** — a ``do_orm_execute`` listener that appends a tenant ``WHERE``
  clause to every ``SELECT``/``UPDATE``/``DELETE`` touching a guarded model;
* **insert guard** — a ``before_insert`` listener that stamps the tenant on
  every new row (an ``INSERT`` has no ``WHERE``, so the read guard cannot reach
  it) and refuses a row that explicitly names a different tenant.

Stage 1 built both of these welded to ``BotModel`` inside ``plugin_api/models``.
Stage 5 needs them on models owned by other modules, so they live here instead:
``plugin_api`` declares plugin Protocols and must not import ``core`` model
modules, and ``utils/`` is the layer both can already depend on.

One listener covers every guarded model rather than one listener per model, so
there stays a single enforcement point to review. A ``with_loader_criteria``
option naming an entity a statement does not touch is a no-op — asserted by
``tests/community/plugins/test_avernet_tenant_guard.py``, which is what makes
that safe. Because such options are a no-op, the listener appends criteria only
for the models a statement can load (see ``_models_in_scope``): with every
registered model on every statement, building, cache-keying and compiling the
criteria dominated the Python CPU of each query.

A guarded model must declare ``avernet_tenant``:

    avernet_tenant = Column(String(64), nullable=False, server_default="teamclaw")

``server_default`` (not a Python ``default=``) so ``create_all`` emits the same
``DEFAULT 'teamclaw'`` the production DDL applies — backfilling existing rows and
covering any non-ORM insert. The context-aware value on ORM inserts comes from
the insert guard, not the column.
"""
from __future__ import annotations

from typing import Any, Final

from sqlalchemy import event
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import Session, with_loader_criteria
from sqlalchemy.sql.expression import TableClause
from sqlalchemy.sql.util import find_tables

from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant

# The column every guarded model must declare.
AVERNET_TENANT_COLUMN: Final[str] = "avernet_tenant"

# Execution option that opts a statement out of the read guard. Used only by the
# guards' own tests, which need to seed and inspect across tenants.
SKIP_GUARD_OPTION: Final[str] = "skip_avernet_tenant_guard"

# Guarded models, in registration order. A dict rather than a set so the order
# is stable and the criteria a statement receives are deterministic.
_GUARDED_MODELS: dict[type, None] = {}

_READ_GUARD_INSTALLED = False


class CrossTenantInsertError(RuntimeError):
    """An insert named a tenant other than the request's current one."""


def _read_guard(orm_execute_state: Any) -> None:
    """Confine every guarded model's SELECT/UPDATE/DELETE to the current tenant.

    Column loads are skipped because they only reload an object that a prior
    (already tenant-filtered) SELECT put in the session. Relationship loads
    are skipped because ``with_loader_criteria`` from that parent SELECT
    propagates to lazy loaders; the regression suite proves a parent cannot
    lazy-load a cross-tenant child through a malformed association.
    """
    if orm_execute_state.is_column_load or orm_execute_state.is_relationship_load:
        return
    if not (
        orm_execute_state.is_select
        or orm_execute_state.is_update
        or orm_execute_state.is_delete
    ):
        return
    if orm_execute_state.execution_options.get(SKIP_GUARD_OPTION):
        return
    tenant = get_current_avernet_tenant()
    for model in _models_in_scope(orm_execute_state):
        # A direct expression, never a lambda: the lambda form of
        # with_loader_criteria is cached and would pin the first tenant it saw
        # — a leak. Verified in Stage 1.
        orm_execute_state.statement = orm_execute_state.statement.options(
            with_loader_criteria(
                model,
                getattr(model, AVERNET_TENANT_COLUMN) == tenant,
                include_aliases=True,
            )
        )


class _GuardIndex:
    """Lookups over one snapshot of the registry, built once per registry change.

    ``models`` is the snapshot itself, in registration order. ``by_table`` maps
    a table's ``(schema, name)`` to the guarded models mapped onto it.
    ``reach`` memoizes, per mapper, the guarded models a statement on that
    mapper can load (see :meth:`reachable`).
    """

    def __init__(self, models: tuple[type, ...]) -> None:
        self.models = models
        self.by_table: dict[tuple[str | None, str], tuple[type, ...]] = {}
        for model in models:
            for table in sa_inspect(model).tables:
                key = _table_key(table)
                self.by_table[key] = self.by_table.get(key, ()) + (model,)
        self.reach: dict[Any, frozenset[type]] = {}

    def models_on(self, table: Any) -> tuple[type, ...]:
        return self.by_table.get(_table_key(table), ())

    def reachable(self, mapper: Any) -> frozenset[type]:
        """Guarded models loadable through ``mapper``, including ``mapper`` itself.

        A statement can load rows of a model it never names: a relationship
        loaded eagerly (``joinedload``, ``lazy="joined"``) or later (lazy and
        ``selectin`` loads, which inherit the parent statement's criteria), a
        polymorphic subclass, a relationship's ``secondary`` table, or a
        ``column_property`` subquery. The parent statement therefore has to
        carry criteria for every guarded model reachable through those edges.
        """
        cached = self.reach.get(mapper)
        if cached is not None:
            return cached
        found: set[type] = set()
        seen: set[Any] = set()
        pending = [mapper]
        while pending:
            current = pending.pop()
            if current in seen:
                continue
            seen.add(current)
            pending.extend(current.self_and_descendants)
            for table in current.tables:
                found.update(self.models_on(table))
            for prop in current.relationships:
                pending.append(prop.mapper)
                if prop.secondary is not None:
                    found.update(self._models_in(prop.secondary))
            for prop in current.column_attrs:
                for column in prop.columns:
                    found.update(self._models_in(column))
        result = frozenset(found)
        self.reach[mapper] = result
        return result

    def _models_in(self, clause: Any) -> set[type]:
        found: set[type] = set()
        for table in _tables_in(clause):
            found.update(self.models_on(table))
        return found


_INDEX: _GuardIndex | None = None


def _guard_index() -> _GuardIndex:
    # Snapshot the registry: model modules are routinely imported lazily inside
    # functions, so a registration can land on one thread while another is
    # inside the read guard. Iterating the live dict would raise "dictionary
    # changed size during iteration" from inside do_orm_execute. Rebuilding on
    # a changed snapshot keeps a late registration from being missed; a race
    # between two threads only builds the same index twice.
    global _INDEX
    models = tuple(_GUARDED_MODELS)
    index = _INDEX
    if index is None or index.models != models:
        index = _GuardIndex(models)
        _INDEX = index
    return index


def _table_key(table: Any) -> tuple[str | None, str]:
    return (getattr(table, "schema", None), table.name)


def _tables_in(clause: Any) -> list[Any]:
    """Every table ``clause`` names: FROM, joins, subqueries, aliases, DML targets."""
    return [
        element
        for element in find_tables(
            clause,
            check_columns=True,
            include_aliases=True,
            include_joins=True,
            include_selects=True,
            include_crud=True,
        )
        if isinstance(element, TableClause)
    ]


def _models_in_scope(orm_execute_state: Any) -> tuple[type, ...]:
    """The guarded models whose criteria this statement needs, in registration order.

    Appending one ``with_loader_criteria`` per registered model to every
    statement is correct but costs every query the construction, cache-key
    generation and compilation of all of them. Only a model the statement can
    load needs its criteria: one it names (in any FROM, join, subquery, alias
    or DML target) or one reachable from those and from the statement's result
    entities (see :meth:`_GuardIndex.reachable`). Criteria for any other model
    are a no-op, so leaving them out changes no SQL.

    Fails closed: if the statement cannot be inspected, or names no table at
    all, every registered model is returned, exactly as before this narrowing.
    """
    index = _guard_index()
    try:
        tables = _tables_in(orm_execute_state.statement)
        if not tables:
            return index.models
        found: set[type] = set()
        for table in tables:
            for model in index.models_on(table):
                found.update(index.reachable(sa_inspect(model)))
        for mapper in orm_execute_state.all_mappers:
            found.update(index.reachable(mapper))
    except Exception:  # noqa: BLE001 - an uninspectable statement keeps the full guard
        return index.models
    return tuple(model for model in index.models if model in found)


def _insert_guard(_mapper: Any, _connection: Any, target: Any) -> None:
    """Stamp the current tenant on a new row; reject a conflicting one.

    ``before_insert`` covers ORM unit-of-work inserts (``session.add`` + flush),
    including normal repository writes. Core/bulk inserts
    (``session.execute(insert(Model))``, ``bulk_insert_mappings``) bypass this
    event and must explicitly stamp a trusted current tenant. The bounded
    knowledge online projection does so from its tenant-guarded source Bot;
    its external-tenant regression covers that separate insertion boundary.
    """
    current = get_current_avernet_tenant()
    declared = getattr(target, AVERNET_TENANT_COLUMN, None)
    if declared is None:
        setattr(target, AVERNET_TENANT_COLUMN, current)
    elif declared != current:
        raise CrossTenantInsertError(
            f"{type(target).__name__} insert names tenant {declared!r} but the "
            f"request tenant is {current!r}"
        )


def register_avernet_tenant_guard(model: type) -> None:
    """Confine ``model`` to the request's tenant on reads, and stamp it on inserts.

    Call once, immediately after the model class. Idempotent per model, and the
    shared read listener installs once, so a re-import cannot double-register.

    Registered on the ``Session`` class and the mapped class, so both guards
    apply in every runtime — local SQLite, prod OceanBase, and the out-of-tree
    corp ``DatabasePlugin`` this repository does not contain.
    """
    global _READ_GUARD_INSTALLED

    # Validate against the mapper, not the class namespace. ``hasattr`` is true
    # for any class attribute, so a model declaring ``avernet_tenant`` as a
    # plain value would register happily — and then
    # ``getattr(model, ...) == tenant`` evaluates to a Python bool, which
    # with_loader_criteria renders as ``WHERE 1 = 1``: a silent, total
    # isolation bypass with no error and no warning. This registrar is the only
    # thing standing between a bad declaration in another module and a
    # cross-tenant read, so the check has to be about the mapped column.
    mapper = sa_inspect(model, raiseerr=False)
    if mapper is None or AVERNET_TENANT_COLUMN not in mapper.columns:
        raise TypeError(
            f"{model.__name__} cannot be tenant-guarded: it declares no mapped "
            f"{AVERNET_TENANT_COLUMN!r} column"
        )

    if not _READ_GUARD_INSTALLED:
        event.listen(Session, "do_orm_execute", _read_guard)
        _READ_GUARD_INSTALLED = True

    if model in _GUARDED_MODELS:
        return
    # Attach the insert guard *before* the model enters the registry. The
    # reverse order leaves a window in which the read guard is live but the
    # stamp is not, so an insert landing inside it would fall to
    # server_default. The window sits inside the model module's own import, so
    # nothing can hold a reference to the class yet — but the ordering costs
    # nothing and removes the need to reason about that.
    event.listen(model, "before_insert", _insert_guard)
    _GUARDED_MODELS[model] = None


def guarded_models() -> tuple[type, ...]:
    """The registered models, in registration order. For tests and diagnostics."""
    return tuple(_GUARDED_MODELS)


__all__ = [
    "AVERNET_TENANT_COLUMN",
    "CrossTenantInsertError",
    "SKIP_GUARD_OPTION",
    "guarded_models",
    "register_avernet_tenant_guard",
]
