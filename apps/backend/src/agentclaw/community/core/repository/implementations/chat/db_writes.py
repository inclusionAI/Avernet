"""Persistence write operations for the bot-chat repository."""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from hashlib import sha256
import json
import logging
import re
from time import monotonic
from traceback import walk_tb
from typing import Any, TypeVar

from sqlalchemy import func, inspect
from sqlalchemy.exc import InterfaceError
from sqlalchemy.orm import Session

from agentclaw.community.core.bot_chat.models import (
    AcOtelLogBizRef,
    AcOtelLogObservation,
    AcOtelLogTrace,
)
from agentclaw.community.plugin_api.database import DatabasePlugin


_logger = logging.getLogger(__name__)

# The connector recognizes embedded directives and ASCII whitespace. On retry
# protect every match, since a second directive can silently split the statement.
_DELIMITER = re.compile(r"(deli)m(iter)(?=\s)", re.ASCII | re.IGNORECASE)


def _otel_name(value: str) -> str:
    # Both OTEL name columns are VARCHAR(256). Leave the original span intact.
    return value[:256] if isinstance(value, str) else value


_OtelRow = TypeVar("_OtelRow", AcOtelLogTrace, AcOtelLogObservation)
_RetryError = InterfaceError | UnicodeDecodeError


def _is_unsent_otel_write(error: _RetryError, table: str, updating: bool) -> bool:
    if isinstance(error, UnicodeDecodeError):
        # The connector may split a UTF-8 delimiter mid-character before cmd_query.
        # This error has no statement/params. Fail closed if either frame changes.
        frames = [(f.f_globals.get("__name__"), f.f_code.co_name) for f, _ in walk_tb(error.__traceback__)]
        return (
            ("sqlalchemy.orm.persistence", "_emit_update_statements" if updating else "_emit_insert_statements") in frames
            and frames[-1] == ("mysql.connector._scripting", "_split_statement")
        )

    prefix = f"UPDATE {table} SET " if updating else f"INSERT INTO {table} ("
    original = type(error.orig)
    return (
        original.__module__ == "mysql.connector.errors"
        and original.__name__ == "InterfaceError"
        and str(error.orig) == r"The backslash (\) character is not a valid delimiter."
        and not error.connection_invalidated
        and error.ismulti is False
        and (error.statement or "").startswith(prefix)
        and isinstance(error.params, dict)
    )


def _protect_otel_text(row: AcOtelLogTrace | AcOtelLogObservation) -> bool:
    # As in #5660, only touch values participating in this write.
    changed = False
    fields = ("name", "input", "output", "metadata_json")
    if isinstance(row, AcOtelLogObservation):
        fields += ("status_message",)
    state = inspect(row)
    for field in fields:
        if not state.attrs[field].history.has_changes():
            continue
        value = getattr(row, field)
        if isinstance(value, str):
            fixed, count = _DELIMITER.subn(r"\1_\2", value)
            if count:
                setattr(row, field, fixed)
                changed = True
    return changed


def _write_otel(
    db: DatabasePlugin,
    model: type[_OtelRow],
    identity: dict[str, str],
    populate: Callable[[Session, _OtelRow, _RetryError | None], None],
) -> str:
    dialect = None
    version = None
    try:
        with db.orm_session() as session:
            dialect = session.get_bind().dialect
            row = session.query(model).filter_by(**identity).first()
            if row is None:
                row = model(**identity)
                session.add(row)
            else:
                version = (row.id, row.payload_digest, row.gmt_modified)
            populate(session, row, None)
            return "updated" if version else "inserted"
    except (InterfaceError, UnicodeDecodeError) as error:
        if dialect is None or dialect.name != "mysql" or dialect.driver != "mysqlconnector":
            raise
        started = monotonic()
        operation = "update" if version else "insert"
        if not _is_unsent_otel_write(error, model.__tablename__, version is not None):
            _logger.info(
                "OTEL %s retry skipped table=%s elapsed_ms=%.2f",
                operation, model.__tablename__, (monotonic() - started) * 1000,
            )
            raise
        retry_error = error

    outcome = "failed"
    try:
        with db.orm_session() as session:
            row = session.query(model).filter_by(**identity).first()
            if version is None:
                if row is not None:
                    raise RuntimeError("OTEL row already exists on insert retry")
                row = model(**identity)
                session.add(row)
                populate(session, row, retry_error)
            else:
                if row is None or (row.id, row.payload_digest, row.gmt_modified) != version:
                    raise RuntimeError("OTEL row changed before update retry")
                # Prevent the usage query from flushing an unguarded UPDATE.
                with session.no_autoflush:
                    populate(session, row, retry_error)
                changes = {
                    getattr(model, attr.key): attr.value
                    for attr in inspect(row).attrs if attr.history.has_changes()
                }
                session.expunge(row)
                if changes:
                    guarded = session.query(model).filter_by(**identity).filter(
                        model.id == version[0],
                        model.payload_digest == version[1],
                        model.gmt_modified == version[2],
                    )
                    if guarded.update(changes, synchronize_session=False) != 1:
                        raise RuntimeError("OTEL row changed during update retry")
        outcome = "succeeded"
        return "updated" if version else "inserted"
    finally:
        _logger.info(
            "OTEL %s retry %s table=%s elapsed_ms=%.2f",
            operation, outcome, model.__tablename__, (monotonic() - started) * 1000,
        )


def _decimal_for_column_or_none(value: Any, column: Any) -> Decimal | None:
    if value is None:
        return None
    try:
        decimal_value = Decimal(str(value))
        column_type = column.property.columns[0].type
        scale = getattr(column_type, "scale", None)
        precision = getattr(column_type, "precision", None)
        if scale is not None:
            decimal_value = decimal_value.quantize(Decimal(1).scaleb(-scale), rounding=ROUND_HALF_UP)
        if precision is not None and scale is not None:
            max_integer_digits = precision - scale
            integer_digits = max(decimal_value.adjusted() + 1, 1)
            if integer_digits > max_integer_digits:
                return None
        return decimal_value
    except (AttributeError, InvalidOperation, TypeError, ValueError):
        return None


class BotChatDbWriteMixin:
    """Write-side persistence operations mixed into the chat repository."""

    def _json_dumps(self, value: Any) -> str | None:
        if value is None:
            return None
        if isinstance(value, str):
            return value
        return json.dumps(value, ensure_ascii=False)

    def _ref_digest(self, ref_value: str) -> str:
        return f"sha256:{sha256(ref_value.encode('utf-8')).hexdigest()}"

    def upsert_ocb_trace(self, trace: dict[str, Any], source: dict[str, Any] | None = None) -> str:
        source = source or {}
        trace_id = trace.get("trace_id")
        if not trace_id:
            raise ValueError("trace_id is required")
        usage = dict(trace.get("usage") or {})
        metadata = trace.get("metadata") or {}
        if (
            trace.get("usage_details")
            or trace.get("cost_details")
        ):
            metadata = dict(metadata)
            attributes = dict(metadata.get("attributes") or {})
            if trace.get("usage_details"):
                attributes["usage_details"] = trace.get("usage_details")
            if trace.get("cost_details"):
                attributes["cost_details"] = trace.get("cost_details")
            metadata["attributes"] = attributes
        user_id = trace.get("user_id")
        bot_id = trace.get("bot_id") or "default"
        if (
            user_id
            and bot_id == f"{user_id}_default"
        ):
            metadata = dict(metadata)
            metadata.setdefault("original_bot_id", bot_id)
            bot_id = "default"

        def populate(session: Session, row: AcOtelLogTrace, retry_error: _RetryError | None) -> None:
            row.biz_task_id = trace.get("biz_task_id")
            row.biz_scene = trace.get("biz_scene")
            row.session_id = trace.get("session_id")
            row.session_key = trace.get("session_key")
            row.user_id = user_id
            row.bot_id = bot_id
            row.engine = source.get("engine") or trace.get("engine")
            row.collector = source.get("collector") or trace.get("collector")
            row.name = _otel_name(trace.get("name") or "bot_chat")
            row.input = self._json_dumps(trace.get("input"))
            row.output = self._json_dumps(trace.get("output"))
            row.metadata_json = self._json_dumps(metadata)
            row.start_time_ms = trace.get("start_time_ms")
            row.end_time_ms = trace.get("end_time_ms")
            row.latency_ms = trace.get("latency_ms")
            has_trace_usage = (
                usage.get("input_tokens") is not None
                or usage.get("output_tokens") is not None
                or usage.get("total_tokens") is not None
                or trace.get("total_cost") is not None
            )
            if has_trace_usage:
                row.usage_input_tokens = (
                    usage.get("input_tokens")
                    if usage.get("input_tokens") is not None
                    else row.usage_input_tokens
                )
                row.usage_output_tokens = (
                    usage.get("output_tokens")
                    if usage.get("output_tokens") is not None
                    else row.usage_output_tokens
                )
                row.usage_total_tokens = (
                    usage.get("total_tokens")
                    if usage.get("total_tokens") is not None
                    else row.usage_total_tokens
                )
                row.total_cost = (
                    _decimal_for_column_or_none(trace.get("total_cost"), AcOtelLogTrace.total_cost)
                    if trace.get("total_cost") is not None
                    else row.total_cost
                )
            else:
                # Root CHAT spans normally omit usage; clear stale zeroes so child LLM spans can aggregate.
                row.usage_input_tokens = None
                row.usage_output_tokens = None
                row.usage_total_tokens = None
                row.total_cost = None
            if retry_error is not None and not _protect_otel_text(row):
                raise retry_error
            self._fill_ocb_trace_usage_from_observations(session, row)
            row.payload_digest = trace.get("payload_digest")

        return _write_otel(
            self._logs.database(self._db, write=True), AcOtelLogTrace, {"trace_id": trace_id}, populate,
        )

    def upsert_ocb_observation(self, observation: dict[str, Any]) -> str:
        observation_id = observation.get("observation_id")
        trace_id = observation.get("trace_id")
        if not observation_id:
            raise ValueError("observation_id is required")
        if not trace_id:
            raise ValueError("trace_id is required")
        usage = observation.get("usage") or {}
        metadata = observation.get("metadata") or {}
        if (
            observation.get("usage_details")
            or observation.get("cost_details")
        ):
            metadata = dict(metadata)
            attributes = dict(metadata.get("attributes") or {})
            if observation.get("usage_details"):
                attributes["usage_details"] = observation.get("usage_details")
            if observation.get("cost_details"):
                attributes["cost_details"] = observation.get("cost_details")
            metadata["attributes"] = attributes

        def populate(session: Session, row: AcOtelLogObservation, retry_error: _RetryError | None) -> None:
            row.trace_id = trace_id
            row.parent_observation_id = observation.get("parent_observation_id")
            row.biz_task_id = observation.get("biz_task_id")
            row.biz_scene = observation.get("biz_scene")
            row.session_id = observation.get("session_id")
            row.session_key = observation.get("session_key")
            row.type = observation.get("type") or "SPAN"
            row.name = _otel_name(observation.get("name") or "")
            row.model = observation.get("model")
            row.input = self._json_dumps(observation.get("input"))
            row.output = self._json_dumps(observation.get("output"))
            row.metadata_json = self._json_dumps(metadata)
            row.start_time_ms = observation.get("start_time_ms")
            row.end_time_ms = observation.get("end_time_ms")
            row.latency_ms = observation.get("latency_ms")
            row.status = observation.get("status")
            row.status_message = observation.get("status_message")
            row.usage_input_tokens = usage.get("input_tokens")
            row.usage_output_tokens = usage.get("output_tokens")
            row.usage_total_tokens = usage.get("total_tokens")
            row.total_cost = _decimal_for_column_or_none(observation.get("total_cost"), AcOtelLogObservation.total_cost)
            if retry_error is not None and not _protect_otel_text(row):
                raise retry_error
            row.payload_digest = observation.get("payload_digest")

        return _write_otel(
            self._logs.database(self._db, write=True), AcOtelLogObservation, {"observation_id": observation_id}, populate,
        )

    def upsert_biz_refs(self, relation: dict[str, Any]) -> dict[str, int]:
        biz_scene = relation.get("biz_scene")
        biz_task_id = relation.get("biz_task_id")
        refs = relation.get("refs") or []
        if not biz_scene:
            raise ValueError("biz_scene is required")
        if not biz_task_id:
            raise ValueError("biz_task_id is required")
        if not refs:
            raise ValueError("refs is required")

        inserted = 0
        updated = 0
        with self._logs.database(self._db, write=True).orm_session() as session:
            dialect = session.get_bind().dialect.name
            table = AcOtelLogBizRef.__table__
            for ref in refs:
                ref_type = ref.get("ref_type")
                ref_value = ref.get("ref_value")
                if not ref_type:
                    raise ValueError("ref_type is required")
                if not ref_value:
                    raise ValueError("ref_value is required")

                ref_digest = self._ref_digest(str(ref_value))
                row = (
                    session.query(AcOtelLogBizRef)
                    .filter(
                        AcOtelLogBizRef.biz_scene == biz_scene,
                        AcOtelLogBizRef.biz_task_id == biz_task_id,
                        AcOtelLogBizRef.ref_type == ref_type,
                        AcOtelLogBizRef.ref_digest == ref_digest,
                    )
                    .first()
                )
                if row is None:
                    inserted += 1
                else:
                    updated += 1

                metadata = relation.get("metadata") or {}
                if ref.get("metadata"):
                    metadata = {
                        **dict(metadata),
                        "ref_metadata": ref.get("metadata"),
                    }
                values = {
                    "biz_scene": biz_scene,
                    "biz_task_id": biz_task_id,
                    "ref_type": ref_type,
                    "ref_value": str(ref_value),
                    "ref_digest": ref_digest,
                    "engine": relation.get("engine"),
                    "collector": relation.get("collector"),
                    "user_id": relation.get("user_id"),
                    "bot_id": relation.get("bot_id"),
                    "metadata": self._json_dumps(metadata),
                }
                update_values = {
                    "ref_value": values["ref_value"],
                    "engine": values["engine"],
                    "collector": values["collector"],
                    "user_id": values["user_id"],
                    "bot_id": values["bot_id"],
                    "metadata": values["metadata"],
                    "gmt_modified": func.now(),
                }
                if dialect == "sqlite":
                    from sqlalchemy.dialects.sqlite import insert as _insert

                    stmt = _insert(table).values(**values)
                    stmt = stmt.on_conflict_do_update(
                        index_elements=[
                            "biz_scene",
                            "biz_task_id",
                            "ref_type",
                            "ref_digest",
                        ],
                        set_=update_values,
                    )
                else:
                    from sqlalchemy.dialects.mysql import insert as _insert

                    stmt = _insert(table).values(**values)
                    stmt = stmt.on_duplicate_key_update(**update_values)
                session.execute(stmt)

        return {
            "inserted": inserted,
            "updated": updated,
            "total": inserted + updated,
        }
