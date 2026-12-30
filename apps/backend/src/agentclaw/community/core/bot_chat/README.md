# `agentclaw.community.core.bot_chat`

Single-user bot chat domain — errors, schemas, service entry points for the per-user chat session flow.

## Context Boundary

```yaml
purpose: "Single-user bot chat domain — errors, schemas, service entry points for the per-user chat session flow."
provides:
  - "BotChatService"
  - "Errors + request/response schemas"
  - "BcnHumanBotFriendshipService"
consumes:
  - "(low fanout — mostly self-contained today)"
internal_dependencies:
  - agentclaw.community.core.repository.protocols.chat    # repository contracts consumed by this module
  - agentclaw.community.core.repository.implementations.chat.db    # repository contracts consumed by this module
  - agentclaw.community.core.repository.implementations.chat.open    # repository contracts consumed by this module
  - agentclaw.community.core.bot_collaborator
  - agentclaw.community.di.config
  - agentclaw.community.log
  - agentclaw.community.plugin_api.database
  - agentclaw.community.plugin_api.models
  - agentclaw.community.plugin_api.http_client
  - agentclaw.community.utils.env_utils
```

### Change impact

Local to the bot-chat flow. Changes here affect the single-user chat path; group chat lives separately.

## Query contract

The external read contract is exposed by the thin Public API adapter under
`/openapi/v1/bots/logs`: separate Session, Task, Group and user-Bot Trace-list
operations plus a Trace-detail operation. The adapter only translates HTTP;
query semantics remain in this package. Public Bot Logs use a separate service
and repository, so they do not depend on product Bot Chat authorization or
query behavior. The former `/api/v1/open/bot-chats/**` compatibility routes are
not registered.

`GET /api/v1/bot-chats` keeps exact matching and the existing 72-hour default
window for backward compatibility. Optional product-query capabilities are:

- `biz_scene` and `biz_task_id`: merge direct trace fields with relations
  recorded by `POST /api/bot-chat/log-relations`;
- `group_id`: resolve all BCS sessions for the group and normalize missing
  `agent:main:` prefixes before querying traces. Group queries are open across
  Bots and Owners, but retain the default 72-hour window unless the caller
  explicitly passes `time_scope=all`; the latter is the opt-in used by the
  Group aggregation view to query the complete group history;
- `match_mode=contains`: fuzzy ID/business matching, limited to a 90-day range;
- `include_output_match=true`: include trace output in keyword matching;
- `time_scope=all`: allowed only for an exact identifier lookup.

List and detail responses may include `bot_id`, `bot_name`, `group_id`, and
`session_kind`. These are optional display fields; `session_kind` is not a
filter. A missing/deleted Bot leaves `bot_name` null so clients can fall back
to `bot_id`. Observation responses preserve raw metadata for detail rendering.
For detail requests, a user who owns or collaborates on any Bot participating
in the Trace's BCS Group may read traces from every Bot in that Group; traces
without a resolvable Group retain the ordinary Bot access check.

Task relations with an explicit `user_id` are isolated to that user; legacy
relations without identity remain readable for backward compatibility. ORM
index declarations create indexes for new local databases only. Existing
deployments must apply equivalent DDL through their normal database migration
process.

OpenAPI task-label enrichment is stricter than the product query: every Trace
uses only relations matching its own `user_id` and `bot_id` (including the
established `default` Bot alias). Identity-free legacy task relations are not
used by this surface. Group labels are enriched through the environment-scoped
BCS session relation; `(env, session_id)` is unique and is used only for display
enrichment, not as user or Bot authorization evidence.

## Log database routing

[`log_database.py`](log_database.py) defines the extension point for deployments
that store Bot log rows separately from the primary database. The default
`ChatLogDatabases.select()` returns the primary database. A deployment may
subclass it and override `select(primary, *, write)` to route reads and writes
independently; the public application configuration reserves an optional
`agentclawdb_log_ds` ZDAS datasource for a deployment-provided selector.

`log_request()` is a FastAPI dependency on the Bot Chat, OTEL, relation and
OpenAPI bot-log routers, and `log_operation()` wraps background exporters. Both
pin a per-operation context (`ContextVar`) so `database()` caches one selection
per selector identity, primary identity and direction, resetting at operation
end. It stores database plugins, never ORM sessions. `database(primary,
write=False)` uses the cached selection inside an operation and selects
directly outside one. `read_sessions(primary)` yields `(log, business)`; when
the selected log database is the primary it opens one `primary.orm_session()`
and yields it for both, otherwise it opens nested `logs.orm_session()` and
`primary.orm_session()`.

The chat repositories in `core/repository/implementations/chat/` call
`read_sessions` for reads and `database(primary, write=True)` in `db_writes.py`
for writes, accepting an optional `ChatLogDatabases | None` constructor argument
that defaults to `ChatLogDatabases()`. `experience_exporter.py` uses
`@log_operation()`. Keep this mechanism separate from product query
authorization, and do not persist ORM sessions in the context cache.

## OTEL write guards

OTEL trace and observation writes bound `name` to the first 256 Unicode code
points because both columns are `VARCHAR(256)`; absent or empty trace names still
default to `bot_chat` and absent or empty observation names to `""`. On MySQL
with the `mysqlconnector` driver only, if the connector rejects a write before
sending because stored span text parses as a script directive (`InterfaceError`
or `UnicodeDecodeError` raised in its statement splitter), the write is retried
once in a fresh ORM session on the same datasource. Only on that retry are the
`m`/`M` in `DELIMITER` followed by ASCII whitespace replaced with `_` (for
example, `DELI_ITER $$`) on the changed `name`, `input`, `output`,
`metadata_json` and observation `status_message` values, so mysql-connector does
not parse them as SQL script commands. Ordinary writes keep the stored text
byte-for-byte; the retry refuses to switch between INSERT and UPDATE, logs one
INFO outcome, and re-raises the original error when nothing changed. Other SQL
errors, including plain syntax errors, are never retried. Bindings, queries and
the source span/digest are unchanged.
