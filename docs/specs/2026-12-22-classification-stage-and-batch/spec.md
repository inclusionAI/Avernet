# Bot classification stage visibility and bounded batch queries

Status: implemented 2026-12-22 (avernet working tree, PR pending).
Owners: Backend, Frontend nextgen. No Gateway or BCS change.

## Problem

`/workspace/collaboration` member lists (group management and session
management panels) show bot participants with a bare `Bot` type badge. A
collaboration member cannot tell which service Bot is in trial run (verify)
versus formally serving (online) versus still a draft — and the only
stage-bearing endpoints either require a MEMBER-level relationship the panel
reader does not have (`GET /bots/{id}/lifecycle`) or are scoped to bots the
caller manages (`GET /bots/all`). The group wire already carries a stage
*snapshot* in `Participant.tags` (written by group creation's specified-routing
flow), but the frontend drops it at the DTO boundary, and the snapshot is
stale the moment the owner republishes.

## Contract

### Stage on the single classification endpoint

`GET /openapi/v1/bots/{bot_id}/classification` now projects
`stage: "draft" | "verify" | "online" | null` beside `bot_id` and `bot_type`:

- `null` for non-service Bots (personal/desktop have only their workspace
  runtime).
- `online` when the newest SUCCESS publication carries a valid
  `ext.binding.online`;
- `verify` when the newest VALIDATING publication carries a valid
  `ext.binding.verify`, or — with nothing validating — the newest SUCCESS
  publication's verify binding is still ACTIVE on the device row (the
  retained pre-prod runtime promotion leaves behind);
- `draft` otherwise.

This is the same newest-record rule `engine_runtime.published_stage_record`
and cron targeting use, reduced by precedence `online > verify > draft`, and
resolved in `stage_catalog.resolve_classification_stages` (two bounded IN
queries per batch plus at most one ACTIVE check — never per-bot publication
reads).

### Bounded batch endpoint

`POST /openapi/v1/bots/classifications/queries` with body
`{"bots": [{"bot_id", "entity_id"?: 1..1024}]}` (min 1, max 100 items;
over-cap and empty bodies fail pydantic 422) returns
`Envelope<{items: BotClassificationQueryResult[]}>` where each item carries
`bot_id`, `entity_id` (echoed only when the request named a composite
identity), `bot_type`, `stage`. Entries are de-duplicated; unknown identifiers
are silently omitted so callers map by identifier, never by position.

Addressing, auth and error semantics mirror the single endpoint exactly:
signed human principal only (app-only/anonymous → 401), exact entity pairs,
bare bot ids resolving only unique live rows (ambiguity is a silent miss in
the batch — `get_unique_by_id`'s fail-closed rule — because one unreadable
identifier in a member list must not sink the rows beside it).

### Allowlist position (COSEC)

Both endpoints stay explicit allowlists: `bot_id`, `entity_id` (batch echo),
`bot_type`, `stage` — nothing else leaves. The stage is a bare enum; no
publish id, version, binding detail, owner, runtime or credential field
travels with it. Justification recorded in the handler docstrings: a
collaboration member reading the stage of a Bot already routed into their
group learns less than the routing snapshot the group detail already shows
them (BCS `Participant.tags`), and the batch adds no enumeration surface the
single endpoint did not already have.

### Frontend consumption

- `botClassificationService.queryBotMemberClassifications(actorIds)` batches a
  panel's bots into one request; a 404 (deployment window) or network failure
  falls back to per-member single queries, cancelled-toast-silent; other
  server errors keep the platform error surface and just leave badges absent.
- `useParticipantClassifications(participants)` (new hook) refetches when the
  member set changes (group/session switch); no polling.
- `MemberList` renders the stage badge (草稿/试运行/正式运行; warning /
  primary / success tones) in both `badgePolicy` tiers, folded into the
  `@max-w-[400px]` optional-collapse tier. Precedence: live stage > `tags`
  snapshot (now threaded through `GroupParticipantDto`/`SessionParticipantDto`
  → `mapParticipant` → `ParticipantView.tags`) > no badge.

## Acceptance and validation

The batch route is registered on every cross-cutting gate the openapi_v1
surface maintains: the AUTHORIZATION and ADMISSION tables (NoCheck /
AdmissionMode.REFUSED, both refusing machine callers), the endpoint
coverage baseline (framework-registered happy + error cases in
`test_openapi_bot_classification.py`), the published-document lint (no
double-backtick quoting in schema text), the explicit-user-id exemption
list (tenant-wide, not user-scoped), the path-convention `_BOT_FREE`
literal set and the README reserved-Bot-name list (`classifications`),
and the gateway service-backed contract snapshot
(`service_backed_rule01_GET_api_bots_id_classification` now carries
`stage`).

Backend: `resolve_classification_stages` unit tests cover draft / verify-only
(validating and retained-with-ACTIVE-binding) / online / online+verify
concurrent→online / unbound-validating-blocks-retained / malformed-binding
isolation / duplicate-pk batch budget (≤3 queries). Repository batch tests
cover exact pairs, bare-unique resolution, per-bot-id ambiguity fail-closed
(next to the same id addressed by entity), silent misses and bare-pair
entity-echo omission. HTTP tests cover allowlist exactness (leak bait:
owner/template/publish id/version dropped), staged passthrough, batch hits
and omissions, 422 caps, 401 app-only/anonymous, and single-endpoint
404/409/422 unchanged. Authorization table registers the batch route as a
NoCheck row mirroring the single classification entry.

Frontend: component tests cover three-tier badges, precedence over (and
fallback to) the tags snapshot, human/non-service/no-signal non-rendering,
session-tier retention; hook tests cover single batch request, member-set
change refetch, stale-response discard, error-path retention; service tests
cover the single POST shape, deployment-window fan-out fallback with
cancelled toasts, and dedupe. `tsc --noEmit` and the `test/pages/Workspace`
suite (1949 cases) pass locally.

Live deployment, real republish freshness and visual acceptance in the two
panels remain for the end-to-end checklist.
