# Session reads and eval-environment selection

## Scope and ownership

The five Open API session GET endpoints are served by
[`session_router.py`](../../src/secbaas/community/adapters/web/routers/open_api/session_router.py):

- `GET /openapi/v1/sessions`
- `GET /openapi/v1/sessions/runtime/status`
- `GET /openapi/v1/sessions/{session_id}`
- `GET /openapi/v1/sessions/{session_id}/messages`
- `GET /openapi/v1/sessions/messages/query` (session id as a query parameter,
  for ids that cannot appear in a path segment)

Each read resolves a Bot binding through `BotRunner` / `BotBindingResolver`
and then reads session data from the selected binding. These endpoints are
read-only: they do not change message delivery, message-result polling or
authentication. Binding lookup goes through the configured `bot_service`
plugin; the community default is `stub`, and the real plugin forwards the
selected tag to the backend binding endpoint. The real plugin's retry budget,
cancellation boundary and error attribution are documented in [service-bot
binding lookup and request resilience](bot-binding-lookup.md).

## Environment selection

Without an environment header, the `lifecycle_stage` query keeps its existing
behaviour: default `online`, accepting `online`, `verify`, `draft` or `all`.
A caller that needs a named evaluation environment may instead send the
optional `X-Agentclaw-Default-Tag` header:

- Accepted forms are `default`, `eval`, `eval-<name>` and `eval_<name>`, with a
  nonempty suffix for named tags.
- When the header is present and valid, it overrides `lifecycle_stage`: the
  router selects the `eval` stage and passes the **full** tag as `default_tag`
  to the binding resolver. The resolver forwards it only for the `eval` stage,
  and the real `bot_service` plugin adds it to the binding request. For
  example, `eval-blue` selects the binding named `eval-blue`, not the generic
  `eval` binding.
- The header is not silently ignored when malformed: an empty or invalid value
  returns HTTP 422 before any binding lookup. Repeated header values that
  disagree return HTTP 400 `Conflicting evaluation headers`.
- A Bot-type API key cannot use the header to widen its scope. A `bot_id`
  other than the key's own Bot is rejected with HTTP 403; non-Bot keys still
  pass through the normal policy check.

For `default` and `eval`, `X-Eval-Env-Id` selects a specific environment;
see [standard evaluation environment routing](eval-environment-routing.md).
The ID pattern is `^[A-Za-z0-9_-]{1,32}$` (malformed values return 422).
Without an ID, the tag selects its binding. An ID alone implies `eval`;
combining it with `eval-<name>` or `eval_<name>` returns HTTP 400. A tag that
resolves to no binding, or an explicit ID that selects no environment, does
not fall back to the online binding; the read returns HTTP 404.

## Failure boundaries

- Invalid header: HTTP 422, no binding lookup and no read.
- Binding not found for the selected stage/tag: HTTP 404.
- Bot-key scope violation: HTTP 403.
- Once a binding is resolved, transport and provider failures keep their
  existing read-path mapping; the header adds no retry or fallback branch.

## Contracts and evidence

- [Router and header validation](../../src/secbaas/community/adapters/web/routers/open_api/session_router.py)
- [Binding resolution and tag forwarding](../../src/secbaas/community/core/service/bot_run/_binding_resolver.py)
- [Real bot-service binding request](../../src/secbaas/community/plugins/bot_service/real/_plugin.py)
- [Session read routing tests](../../tests/unit/adapters/web/open_api/test_session_read_routing.py)
  cover all five endpoints, valid and invalid tags, the no-header path, missing
  eval bindings, and Bot-key scope.
- Verified against Avernet dev `9c2d55e39`. Re-verify after the router or
  resolver moves.