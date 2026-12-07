# ADR-0020: BaaS never returns a 5xx HTTP status

## Status

accepted

## Date

2026-12-07

## Applies to

all

## Context

The BaaS HTTP surface (FastAPI app, `adapters/web/app.py`) answers some failures
with `500`, `501`, `502`, and `504`. These come from four places: the global
exception handlers, explicit `HTTPException` raises in routers, the
`http_status` attributes of `DomainError` subclasses (including the
`DomainError` base itself), and the file-transfer proxy, which forwards the
upstream object store's status verbatim.

Downstream clients interpret any `5xx` as "the BaaS server is broken". That is
wrong for most of these conditions — an unsupported operation, a tenant whose
file-transfer proxy is not configured, or a PaaS backend that is unreachable
are not server faults — and it produces blind retries and noisy error-rate
alarms on a service that is otherwise answering fine.

The project already removed `503` on the same reasoning (see the note in
`API.md`: capacity exhaustion became `429`, unavailable-becomes-`409`/`404`,
upstream-unavailable became `502`). This decision generalises that: the
remaining `50X` codes go too.

Alternatives considered and rejected:

- **Keep `502`/`504` because they are "externally meaningful".** They are
  meaningful about the *upstream*, but the caller still reads them as "BaaS
  broke", which is the confusion this ADR removes.
- **Re-map to richer codes (`405`, `408`, `424`).** More precise per case, but
  every mapping is a judgement call a client must learn, and some have no good
  fit. A uniform status with a preserved `error_code` is simpler and keeps the
  diagnostic value where clients already look.
- **Rewrite `5xx` to `400` in an outbound middleware.** One place, but it hides
  the intent: the raise site still says `500`, and a reviewer cannot tell a
  deliberate mapping from a bug. It is also order-sensitive with
  `StreamingResponse`.

## Decision

1. **No BaaS endpoint returns a `5xx` status.** Every former `5xx` condition is
   answered with HTTP `400`.

2. **The error `error_code` and `message` are unchanged.** Clients keep mapping
   on `detail.error_code` (or `error.code` in the BCN envelope). Only the status
   class moves.

3. **`DomainError.http_status` means "the status BaaS emits"**, so its own
   default and the four subclasses that inherited a `5xx` (`BcnError`,
   `BcnUnsupportedMethodError`, `SessionError`,
   `SessionFileTransferProxyUnavailableError`) become `400`, as do the `5xx`
   rows of `DEVICE_CREATION_ERROR_TO_HTTP_STATUS`.

4. **BCN's `retryable` no longer derives from the status.** It becomes an
   explicit class attribute: transient-unavailability failures are `True`,
   client-side failures `False`. Deriving it from a status that is now always
   `4xx` would erase the signal.

5. **Body business codes that mirror the old status class are reclassified.**
   The Open API code `50001` was documented as "50xxx: HTTP 500"; it moves into
   the `40xxx` class so a client never reads a `400` response carrying a `50xxx`
   code.

6. **The rule is enforced, not merely documented.** Architecture test
   `tests/architecture/test_no_5xx_outbound_status.py` fails on any outbound
   `5xx` literal, including non-keyword forms (`.get(key, 500)` defaults and
   computed `StreamingResponse` status arguments). The rule is recorded in the
   repo architecture constitution and listed as a CI gate.

## Consequences

**Positive:** clients see one consistent failure shape and branch on
`error_code`; genuine server faults stop being indistinguishable from
client/configuration faults at the status layer; the regression test makes the
rule durable rather than a one-time cleanup.

**Negative:** consumers that retry on `status >= 500` lose the signal they
relied on and must switch to `error_code`; ops alerting keyed on `5xx`
rate must move to log-based or `error_code`-based signals. Both are breaking
for those consumers and require coordinated release.

**Known downstream instance:** the backend's `BaasService`
(`apps/backend/src/agentclaw/community/core/service_bot/services/baas_service.py`,
`get_ws_info_by_bot_uuid` and `get_http_info`) classifies `>= 500` as a
transient error it retries. After this change those responses arrive as `400`
and are treated as permanent. It must be migrated to classify on
`detail.error_code` (`PLATFORM_UNAVAILABLE`, `DEVICE_UNAVAILABLE`, `*_TIMEOUT`)
in its own change.

**Risks:** updating ~146 test assertions to `400` could encode the new status
without still proving the raise path; mitigated by reviewing each assertion
against its source rather than a blind rename. A future contributor may add a
`5xx` through a form the scanner does not model; mitigated by testing the
scanner itself against synthetic violations.

## Evidence

- community: `src/secbaas/community/api/__init__.py` — `DomainError.http_status`
- community: `src/secbaas/community/api/bcn/_exceptions.py` — `BcnError`, `BcnUnsupportedMethodError`
- community: `src/secbaas/community/api/device_manage/_errors.py` — `DEVICE_CREATION_ERROR_TO_HTTP_STATUS`
- community: `src/secbaas/community/adapters/web/app.py` — global exception handlers
- community: `src/secbaas/community/adapters/web/routers/bcn_downlink/bcn_router.py` — `bcn_exception_handler`
- community: `src/secbaas/community/adapters/web/routers/file_proxy/file_transfer_proxy_router.py` — upstream passthrough
- community: `src/secbaas/community/api/open_api/_codes.py` — `50xxx` documented as HTTP 500
- enterprise: `docs/API.md` — the earlier "no 503" precedent
- enterprise: `apps/baas/src/secbaas/enterprise/` — overlay raises no `5xx` of its own