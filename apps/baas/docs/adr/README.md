# BaaS Architecture Decision Records

This directory records the durable architectural decisions of the BaaS app —
`secbaas.community` (this repo, `apps/baas/`) and `secbaas.enterprise` (the
private overlay living in the internal OCB monorepo's `apps/baas/src/`).

Scope rules:

- Decisions here are **BaaS-app-level** and govern the community platform
  (including its side of the two-edition relationship). Hard-to-reverse,
  system-level decisions for the whole Avernet monorepo live in the repo-root
  [`docs/adr/`](../../../../docs/adr/) — see `CONTEXT-MAP.md` and
  `docs/agents/domain.md` for that numbering and lifecycle. No repo-root ADR
  concerns BaaS topics today, so the app-level numbering here starts at 0001.
- The internal OCB monorepo keeps its **own, separate** enterprise-focused ADR
  set under its `apps/baas/docs/adr/` (covering the `secbaas.enterprise`
  overlay architecture). The sets are intentionally not copies; this one is
  the platform authority, that one is the overlay authority.

| Number | Title | Status | Applies to | Summary |
| ------ | ----- | ------ | ---------- | ------- |
| [0001](0001-layered-architecture.md) | Layered architecture with inward dependencies | accepted | all | api/adapters/core/bootstrap layers; transport stays in adapters; spi ↔ plugins seam |
| [0002](0002-multi-protocol-serving-runtime-modes.md) | Multi-protocol serving with dual runtime modes | accepted | all | FastAPI web adapter everywhere; SOFA via enterprise runner plugin; `--mode bare\|sofa` |
| [0003](0003-spi-plugin-backend-selection.md) | SPI-based plugin backend selection | accepted | all | contract in `spi/`, implementations in `plugins/`, config-driven switch, enterprise registers extra options |
| [0004](0004-lifecycle-state-machines.md) | Explicit lifecycle state machines | accepted | all | Bot/Device/Publish machines with transition tables in enum docstrings |
| [0005](0005-gated-publish-pipeline.md) | Multi-stage gated publish pipeline | accepted | all | 8 publish types; PREPUB → GRAY → PROD batches; 0–3 approval gates; retry orchestration |
| [0006](0006-paas-provider-abstraction.md) | PaaS provider abstraction | accepted | all | sandbox plugin registry over Arca/Desktop/Docker/K8s/Poolab (+ enterprise TeClaw); async settle |
| [0007](0007-enterprise-community-packaging-split.md) | Enterprise / Community packaging split | accepted | all | PEP 420 `secbaas` namespace; community = platform, enterprise = overlay backends |
| [0008](0008-credential-security-sm4-apikey-gateway.md) | Credential security: SM4 at rest, API-key gateway | accepted | all | GMSSL/SM4 secret plugin (enterprise); API-key + policy gateway for external calls |
| [0009](0009-distributed-lock-cron.md) | Distributed locks for singleton cron execution | accepted | all | `DistributedLockService` around scheduled tasks; enterprise lock backend = ZCache |
| [0010](0010-tenant-isolation-repository-layer.md) | Tenant isolation at the repository layer | accepted | all | `tenant` threading enforced in repositories, not per-route |
| [0011](0011-local-paas-websocket-management.md) | Local PaaS management over WebSocket | accepted | all | `machine_id` connection manager, heartbeat sweep, command routing across instances |
| [0012](0012-sse-bcn-downlink-interactions.md) | SSE downlink streaming for BCN interactions | accepted | all | SSE transport, answer headers, ask-user resolution, bot-dimension abort |
| [0013](0013-async-repository-dal.md) | Async SQLAlchemy repository pattern | accepted | all | repository-per-aggregate quartet; pluggable engines (sqlite/mariadb vs enterprise ZDAS) |
| [0014](0014-background-job-model.md) | Background job model | accepted | all | `AppScheduler` with scheduled task classes; per-bot concurrency; TTL renewal and sweeper jobs |
| [0015](0015-one-way-assembly-from-bootstrap.md) | One-way assembly from bootstrap | accepted | all | bootstrap wires all components; reverse `get_container`/service-location outside bootstrap is forbidden (arch-test ratchet) |
| [0016](0016-chat-transport-state-ownership.md) | Chat transports own connections, not conversation state | accepted | all | WS/A2A transport split; each transport owns its connections and fallback routing, the facade owns conversation state |
| [0016](0016-wildcard-bot-mapping.md) | Wildcard bot grant in resource-key authorization | superseded by [0017](0017-exact-bot-claim.md) | all | `bot_id = '*'` mapping row authorizes a key for every bot; explicit row only, deny-by-default preserved |
| [0017](0017-exact-bot-claim.md) | Exact bot claim for service principals | accepted | all | `app.bot_id` claim matches inside the resource-key scope; narrows a token to the one bot it addresses, never a bypass |
| [0018](0018-session-runtime-observation.md) | Session runtime observation through the Bot boundary | accepted | all | Read-only Engine activity through Bot authorization, lifecycle routing and session affinity; no recovery credentials |
| [0019](0019-accepted-device-failure-skip.md) | Accepted device failure (`SKIPPED`) and `SUCCESS` ≠ full capacity | accepted | all | Operator may accept a device failure so a publish continues; record becomes `SKIPPED`, device stays `FAILED`, capacity gap exposed via `replica_shortfall` |
| [0020](0020-a2a-gateway-http-server.md) | A2A gateway transport plugin | accepted | community | Public Plugin API plus stub; internal SDK transport registered only from the enterprise overlay |
| [0021](0021-a2a-run-identity.md) | A2A task and run identity | accepted | community | One server-assigned ID per task and run; supersedes only the identity decision in ADR-0020 |
| [0022](0022-queued-destroy-behind-in-flight-publish.md) | Queue a DESTROY behind an in-flight publish | accepted | community | A delete is created `PENDING` with `extra_config["wait_for_publish_id"]` instead of returning `PUBLISH_CONFLICT`; every other type mismatch still conflicts |
| [0023](0023-reconnect-proxypass-remint.md) | Reconnect re-mints the proxypass credential snapshot | accepted | community | Main reconnect re-mints the snapshot through the injected token minter (bounded, last-known-token fallback); request legs still never mint. App-level numbering here is independent of the root `docs/adr/` set (see scope rules above) |
| [0024](0024-openapi-message-rate-limiting.md) | OpenAPI message admission by target bot | superseded by [0025](0025-enterprise-message-rate-limiter-zcache.md) | community | TBase `RATELIMITER` per-`bot_id` admission at the message entry; independent of `bot_qpm`; fail-open |
| [0025](0025-enterprise-message-rate-limiter-zcache.md) | ZCache token-bucket provider for message admission | superseded by [0026](0026-zcache-tbase-ratelimiter-message-admission.md) | community | Enterprise `zcache` provider evaluates an atomic ZCache Lua token bucket per bot; supersedes only ADR-0024's provider and storage primitive |
| [0026](0026-zcache-tbase-ratelimiter-message-admission.md) | ZCache TBase RATELIMITER provider for message admission | accepted | community | Enterprise `zcache` provider uses native TBase `RATELIMITER` fixed-window command with a `v2` key, bounded failure detail and fail-open; supersedes ADR-0025's provider, storage primitive and rejection timing |

**Number collision:** two ADR files use number 0016 —
`0016-chat-transport-state-ownership.md` (accepted, dated 2026-11-03) and
`0016-wildcard-bot-mapping.md` (superseded by 0017, dated 2026-11-04). Neither
has been renumbered: ADR bodies are not renumbered casually, and 0017 links to
the wildcard file. Identify these ADRs by file path, not by number alone, until
a maintainer resolves the numbering.

## Writing the next ADR

Next number: 0027

1. Run `python3 scripts/check_adr_docs.py`: it reports the next unused number
   and enforces `NNNN-kebab-title.md`, the seven ordered
   sections (`# ADR-NNNN: <Title>`, `## Status`, `## Date`, `## Applies to`,
   `## Context`, `## Decision`, `## Consequences` with `**Positive:**`,
   `**Negative:**`, `**Risks:**`, and `## Evidence`), the status/applies-to
   vocabulary, and the 120-line limit.
2. `## Status` uses the repo lifecycle vocabulary (`docs/agents/domain.md`):
   start `accepted` (or `proposed` if the decision is not yet in force); an
   ADR is never renumbered or deleted — a replacement gets a new number and
   links back ("supersedes ADR-NNNN"), and the superseded one keeps its text
   with status updated.
3. `## Evidence` path labeling:
   - `community: <path>` resolves under the Avernet `apps/baas/` root;
   - `enterprise: <path>` refers to the internal OCB monorepo's `apps/baas/`
     root (`secbaas.enterprise`, private) — an informative reference to the
     overlay edition, not a file in this repo;
   - unlabeled paths resolve under the Avernet `apps/baas/` root or repo root.
   Paths resolve from each allowed root, not from the ADR file, and must stay
   inside one of the allowed roots after symlink resolution.
   `scripts/check_adr_docs.py` validates
   relative inline-code paths (`./`, `../`, top-level paths/files at an allowed
   root, and glob or brace forms such as `src*`, `README.*`, or `src/{a,b}.py`)
   in `community:` and unlabeled entries; once a glob or brace form is recognized,
   every expanded alternative must resolve. It ignores `#fragment` and numeric
   `:N`/`:N-M` line suffixes and splits comma/semicolon/`and`/`or` lists.
   `enterprise:` entries, absolute paths, URLs, unrecognized bare names,
   and paths whose first segment is not a recognized top-level directory or
   file of the app or repository root (for example `plugins/...` or
   `core/repository/...`) are informational and not resolved. Code is the
   primary evidence; design notes are history.
4. Sections of this README and the ADR bodies follow the repo's ADR customs
   (accepted stays readable after replacement; see
   `docs/agents/domain.md`, "ADR lifecycle").
