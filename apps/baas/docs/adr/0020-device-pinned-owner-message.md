# ADR-0020: Device-pinned owner message delivery

## Status

accepted

## Date

2026-12-03

## Applies to

all

## Context

Ordinary Open API message delivery uses session affinity, and its queue worker
can resolve a different device after admission. Some owner operations must go
only to the BaaS device that the caller independently identified. An optional
field on the ordinary route is unsafe: older servers ignore unknown fields.

## Decision

Use a separate Bearer API-key route, `POST /openapi/v1/messages/owner`. The
requested BaaS device UUID is mandatory and is not an authorization grant.
Resolve the authorized Bot and one lifecycle stage (`online` for Personal
Bots). This route is OpenClaw-only. Reject any binding whose `engine_type`
is not `openclaw`, even if its adapter is registered, before device lookup,
session preparation, or WebSocket setup. Use the authenticated BaaS tenant
and server environment to resolve that exact active member. Require a
device-addressed WSS proxypass route; a shared or unverified direct endpoint
is not sufficient evidence of the pin. Resolve it again before sending and
reject if the binding or endpoint changed. Explicit
session keys must resolve on that device and are passed through unchanged.
Never create a substitute for an explicit session. Use a fresh WS-only
connection with redirects and replay disabled; retain it after acknowledgement
until terminal output or the result timeout. A disconnected socket can cause
the engine to cancel an accepted run. Do not enqueue for ordinary workers or
fall back to affinity, another device, caller provisioning, or the ordinary
message route. Reject reused message IDs rather than reporting an earlier
run as proof of strict delivery. Expose a target-independent authenticated
`HEAD` capability probe on the same path; it never resolves or sends.

## Consequences

**Positive:** Old servers reject the new route rather than dropping the pin.
Existing message routes, worker configuration, and engine wire contracts stay intact.

**Negative:** The API waits for an engine acknowledgement, not a reply. It does
not support callbacks or non-BaaS bindings without exact-device routing.

**Risks:** The pin identifies a BaaS device, not a process generation or the
historical origin of a session. The capability probe does not attest to an
individual target. The API key authorizes the BaaS request; `sender_options.from`
set to `owner` is only a sender hint, not authenticated owner identity at the
receiver. A positive `chat.send` ACK confirms acceptance on the pinned
connection, not owner authentication or that a workflow started or completed.
This route does not provide a host trust adapter. Timeout or loss of an ACK is
not proof of no send. Callers must not replay via another route or device.
See the [owner delivery flow](../flows/device-pinned-owner-message.md).

## Evidence

- community: `src/secbaas/community/adapters/web/routers/open_api/message_router.py`
- community: `src/secbaas/community/core/service/bot_runtime/dispatcher/_wss_dispatcher.py`
- community: `src/secbaas/community/core/service/bot_run/_async_chat_client_ws.py`
- community: `src/secbaas/community/core/service/bot_run/_owner_message.py`
- community: `tests/unit/adapters/web/open_api/test_owner_message_contract.py`
