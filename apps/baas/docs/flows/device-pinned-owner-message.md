# Open API device-pinned owner delivery

Call `POST /openapi/v1/messages/owner` with the existing Bearer API key.
This route supports OpenClaw only; ordinary chat is unchanged. It requires
`bot_id` in `bot:owner` form, `message`, and `expected_device_id`,
the exact BaaS device UUID (not the bot binding ID or provider device ID).
The optional fields are `message_id`, `metadata.session_id`,
`metadata.bot_options.lifecycle_stage` (`online` by default; also `verify` or
`draft`), and `metadata.sender_options: {"from": "owner"}`. Unknown fields are
rejected. The caller cannot supply the tenant, environment, or a routing override.
Use `online` for Personal Bots, which have a single binding. `verify` and
`draft` are valid only for Service Bots. The literal `personal` is not accepted.

BaaS checks the API key and exact bot/owner policy (only numeric employee
IDs use existing zero-padding normalization) and resolves the specified stage.
It rejects non-OpenClaw bindings even if their engine adapter is registered,
before device lookup, session preparation, or WebSocket setup. For OpenClaw,
BaaS verifies that the UUID is an active device for that binding in the key's
tenant and the server's environment. The service checks an explicit
session on that exact endpoint without creating a replacement; without a
session ID, it creates one on that device. BaaS opens a dedicated WebSocket and
rechecks the binding and endpoint before sending once on that connection,
including a membership check after the provider resolves the endpoint.
Only an authenticated, device-addressed WSS proxypass route is accepted;
a shared or unverified direct endpoint is not a delivery target. There is no
queue, transport fallback, device reselection, or automatic replay.

HTTP 200 with `{"code":0,"message":"success","data":{"message_id":"…","session_id":"…"}}`
means the pinned connection positively acknowledged `chat.send`. The socket
stays open for terminal output or the result timeout. If the ACK carries a
run ID, terminal events for other runs in the same session cannot close the
socket. With no run ID in the ACK, BaaS retains the socket until the result
timeout. The Bearer key authorizes the BaaS request; `sender_options.from`
set to `owner` is only a sender hint. Neither the hint nor the ACK proves the
receiver authenticated the turn as the owner, and the ACK does not prove that
a workflow started or completed. The binding engine is routing metadata, not
proof of which engine admitted the turn. Do not enable workflow recovery until
the exact receiver both enforces OpenClaw at turn admission and authenticates
the Bot owner for that turn. This route does not provide those receiver checks. The [existing message result route](message-result-polling.md)
can read the run record, but is not an exact-device proof probe. No separate
read-only proof probe is provided; neither an ACK nor this run record proves a
session's historical origin or which process generation hosted it.

### Readiness (no send)

Send `HEAD /openapi/v1/messages/owner` with the same Bearer header and no
body or target. A valid `app` or `system` API key with a nonempty BaaS tenant
gets `204 No Content` with `Cache-Control: no-store`. HEAD does not check the
Bot whitelist, look up a binding or device, open a connection, or write a run
record. `400` means a malformed Authorization header; `401` means missing or
invalid key; `403` means the principal type or tenant is not allowed. An older
BaaS returns `404` or `405`. A `204` proves support for the authenticated route,
not that a particular POST is permitted, the binding is OpenClaw, or the device
is ready.

### POST errors and rollout

| HTTP | Meaning | Body |
| --- | --- | --- |
| `400` | Malformed Bearer header | `{"detail":{"code":40002,"message":"Parameter missing"}}` |
| `401` | Missing or invalid API key | `detail.code`: `40101` (missing) or `40103` (invalid), plus `detail.message` |
| `403` | Wrong app type, missing tenant, or exact Bot/owner denied | `{"detail":{"code":40301,"message":"…"}}` |
| `422` | Request schema rejected | `{"detail":[…]}` |
| `404` | Binding lookup reports not found, or BaaS Bot is missing | `{"detail":{"disposition":"not_sent","message":"…"}}` |
| `409` | Target denied by runtime (e.g. non-OpenClaw engine, unavailable device, route changed, mismatched explicit session, unsupported Personal Bot stage) or ID already used | `{"detail":{"disposition":"not_sent","message":"…"}}` |
| `502` | Upstream or persistence failure before `chat.send`, or no positive ACK after a send attempt (including negative or malformed ACK) | `detail.disposition`: `not_sent` or `unconfirmed`, plus `detail.message` |
| `504` | Deadline before `chat.send`, or deadline while its disposition is unknown | `detail.disposition`: `not_sent` or `unconfirmed`, plus `detail.message` |

`not_sent` applies only to this request's `chat.send`; it does not undo session
preparation or tell you what happened under an already-used ID. A lost response,
`unconfirmed`, or an unrecognized gateway error is not proof of no send. Do not
automatically replay or use the ordinary route as a fallback. Older servers
reject the distinct POST with `404`/`405`; prefer the HEAD probe during rollout.

- [Routing decision and evidence](../adr/0020-device-pinned-owner-message.md)
- [Request model](../../src/secbaas/community/adapters/web/routers/open_api/model.py)
- [Mocked contract tests](../../tests/unit/adapters/web/open_api/test_owner_message_contract.py)
