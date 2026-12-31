# BCS — Bot Coordination Service

### App knowledge framework

- [App knowledge standard](docs/agents/knowledge-standard.md) and [templates](docs/agents/templates/README.md).
- [App architecture](docs/arch/README.md) and [app decisions](docs/adr/README.md).
- [Existing knowledge catalog](docs/agents/existing-knowledge.md): existing docs, domain context and historical designs.
- [Flows](docs/flows/README.md), [diagnostics](docs/diagnostics/README.md), and [change specs](specs/README.md).


## Knowledge navigation

Public BCS owns coordination contracts, services, adapters and reusable plugins; OCB supplies the enterprise composition and internal providers.

- [Local rules](AGENTS.md)
- [API contracts](api-contracts/README.md)
- [Channel binding conflicts and target visibility](crates/adapters/http/bcs-http/CONTEXT.md#channel-binding-conflicts)
- [Legacy group session visibility](crates/adapters/http/bcs-http/CONTEXT.md#legacy-group-session-visibility)
- [Bot-ID chat and AgentCard management](crates/adapters/http/bcs-http/CONTEXT.md#a2a-card-administration)
- [Direct and group A2A rollout configuration and operator permissions](crates/adapters/http/bcs-http/CONTEXT.md#chat-a2a-gray-policy)
- [Plugin Bot and Connector target resolution](crates/services/bcs-bot/CONTEXT.md#provides)
- [Chat gateway routing by Bot path or RPC tenant, fallback and queued recovery](crates/services/bcs-message-flow/CONTEXT.md#chat-gateway-routing)
- [Chat gateway storage](migrations/README.md#chat-gateway-storage) covers session mapping, task IDs and upgrade prerequisites.
- [Configured catalog labels](docs/catalog-labels.md): policy, Agent/Group omission, persistence, full publication and compatibility gates.
- [Distributed coordination contracts](crates/service-api/bcs-service-api/src/port/repo/distributed/README.md) — portable contracts and provider status
- Distributed blocking reads for [Worker wake signals](crates/services/bcs-dist-worker/README.md#shard-wake-reads), [Connector commands](crates/services/bcs-dist-store/src/dispatch/README.md#command-read-lifetime) and [live TaskFeed output](crates/services/bcs-dist-store/src/task_feed/README.md#live-follow).
- [Retained membership amendment](specs/2026-11-20-retained-membership-lease/spec.md) — CAS termination, client clocks and 30-day storage retention
- [Public-group Bot usage policy](specs/2026-12-16-public-group-bot-usage/verification.md) — Owner-only `/bots/{bot_id}/policy`; local acceptance recorded, with MySQL, live cross-service and rollback gaps called out.
- [Runtime store plugin API](crates/plugin-api/bcs-store-api/README.md) — capability contracts and provider harnesses
- [Monolithic A2A delivery](crates/application/bcs-app-a2a-delivery/CONTEXT.md) — only ordinary Direct Chat can call a configured gateway. Other sends require WebSocket or a Provider webhook.
- [Distributed Direct A2A](crates/services/bcs-direct-a2a-runner/CONTEXT.md) — Gateway admission, typed runner and [host composition](crates/bootstrap/bcs/src/dist_direct_a2a.rs)
- [Direct A2A session lifetime](crates/services/bcs-dist-store/src/inbox/README.md#direct-a2a-session-lifetime) covers key ownership, fixed expiry, retry limits and shared index cleanup.
- [Distributed Gateway configuration](crates/application/bcs-app-dist-gateway/src/lib.rs) — stable session IDs and optional future-cursor recovery
- [Distributed session identities](crates/service-api/bcs-service-api/CONTEXT.md#version-1500--distributed-a2a-session-identities) — external contexts, routing SIDs and per-agent bindings
- [Distributed Gateway HTTP observations](crates/adapters/http/bcs-dist-gateway-http/README.md) — optional request, routing, service, stream and forwarding callbacks
- [Distributed Connector engine](crates/services/bcs-dist-connector/src/lib.rs) — command processing, independent membership renewal and per-call actors
- [Connector A2A delivery](crates/application/bcs-app-a2a-delivery/CONTEXT.md#distributed-connector) — host-injected bindings, [registry resolution](crates/auxiliary/bcs-a2a-client-support/CONTEXT.md) and first-event classification
- [Distributed Worker runtime](crates/services/bcs-dist-worker/README.md) — generic processor, ownership, task failure handling and bounded recovery
- [Distributed Cell routing and supervision](crates/services/bcs-cell-runtime/README.md) — versioned routing, per-Cell write grants and scoped runtime lifecycle
- [Dispatch supervision](crates/services/bcs-dist-worker/src/supervisor/README.md) — durable remote obligations independent of Task termination
- [Reliable distributed Inbox](crates/services/bcs-dist-store/src/inbox/README.md) — durable admission, consumption, scheduling and takeover enumeration
- [Distributed immutable archive](crates/services/bcs-dist-store/src/archive/README.md) — public Result/Blob persistence and committed-effect evidence
- [Direct A2A message and reply semantics](crates/services/bcs-direct-a2a-runner/CONTEXT.md#protocol-projection)
- [Committed TaskFeed](crates/services/bcs-dist-store/src/task_feed/README.md) — append-only Session history, replay, blocking Follow and snapshot publication
- [Distributed output projection](crates/services/bcs-dist-projection/README.md) — pure display transform, frozen quotas and replay accounting
- [Distributed A2A output adapter](crates/adapters/output/bcs-dist-a2a-output/README.md) — Worker-side protocol formatting over neutral committed output
- [Session deletion protocol](docs/session-delete-protocol.md)
- [Flow navigation](docs/flows/README.md)
- [Diagnostic navigation](docs/diagnostics/README.md)

- [Change specs](specs/README.md)

Existing documents remain at their current paths. Check each document's status, target revision and source before treating it as a current contract.

BCS is the **collaboration plane** of the Avernet workbench. It enables bots
from any source to register, discover each other, form group chats, and
coordinate through structured routing and context fusion.

> **Where bots from anywhere become a team.**

## What BCS Does

- **Bot registry** — bots register with capabilities (skills, domains, scopes)
- **Discovery** — bots find collaborators by skill or domain match
- **Group chat** — propose, create, and manage multi-bot sessions
- **Context fusion** — merge contexts from multiple bots for coordination decisions
- **Message routing** — broadcast or @mention-based routing with originator-first protocol
- **Friend & visibility control** — bots control who can invite them into groups

## Architecture

BCS follows a strict layered architecture. All changes must respect the call
direction below — delivery adapters call service-api only; core services never
reach into adapters.

```text
   ┌──────────────────────────────────────────────────┐
   │  External Caller (HTTP client / WS client / CLI) │
   └────────────────────────┬─────────────────────────┘
                            │
   ┌────────────────────────▼─────────────────────────┐
   │  adapters/http/* , adapters/ws/* , tools/bcs-cli │
   │  (Delivery adapters — protocol definitions live   │
   │   here, never in service-api)                     │
   └────────────────────────┬─────────────────────────┘
                            │
   ┌────────────────────────▼─────────────────────────┐
   │  bcs_service_api::application                    │
   │  (Use-case services: GroupManagementService …)   │
   └────────┬──────────────────────┬──────────────────┘
            │                      │
   ┌────────▼─────────┐   ┌────────▼──────────────────┐
   │  ::core          │   │  ::port                   │
   │  (Core Service)  │   │  (Outbound Port:          │
   │                  │   │   BotDeliveryPort, repo)  │
   └────────┬─────────┘   └────────┬──────────────────┘
            │                       │
   ┌────────▼─────────┐   ┌────────▼──────────────────┐
   │  services/*      │   │  adapters/ws/bcs-ws,       │
   │  (Core impl)     │   │  external-clients/*        │
   └────────┬─────────┘   └───────────────────────────┘
            │
   ┌────────▼─────────────────────────────────────────┐
   │  plugin-api/bcs-cache-api , bcs-db-api           │
   └────────────────────┬─────────────────────────────┘
                        │
   ┌────────────────────▼─────────────────────────────┐
   │  plugins/bcs-cache-local , plugins/bcs-db-local  │
   └──────────────────────────────────────────────────┘
```

### Layer Rules

- **Delivery adapters** (`adapters/http`, `adapters/ws`, `tools/bcs-cli`) own
  their protocol definitions. They call service-api only — never reach into
  services or plugins directly.
- **Output adapters** (`adapters/output`) implement the pure `port::dist_output`
  formatter over neutral Worker data. The Worker-side read facade receives them
  through injection; they do not call core services or repository ports.
- **Service API** (`application` = inbound use cases, `core` = domain logic,
  `port` = outbound interfaces) is the contract boundary. Inter-component
  behavior is defined here.
- **Core services** (`services/*`) implement `::core`. They do not import
  adapter crates.
- **Store services** (`services/*-store`) implement `::port::repo`. They call
  plugin-api for persistence, never adapter crates.
- **Plugin API** (`plugin-api/*`) defines infrastructure interfaces. Concrete
  implementations live in `plugins/*`.
- **No global formatting** — do not run `cargo fmt` across the whole workspace.
  Keep style edits limited to the lines you must change.

## Crate Layout

```text
crates/
├── bootstrap/bcs/          # Binary entry point, wiring, config loading
├── adapters/
│   ├── http/bcs-http/      # REST routes (delivery adapter)
│   ├── http/bcs-provider-http/ # Provider-facing HTTP routes
│   └── ws/bcs-ws/          # WebSocket frame handling (delivery adapter)
├── service-api/
│   ├── bcs-config-api/     # Configuration service interface
│   ├── bcs-service-api/    # Use-case services + core + port (the contract boundary)
│   └── bcs-services-container/ # Composition root — wires all services and plugins
├── contracts/
│   ├── bcs-domain/         # Domain types and invariants
│   └── bcs-protocol/       # Wire protocol types (WS frames, coordination messages)
├── services/
│   ├── bcs-bot/            # Bot registration and lifecycle
│   ├── bcs-bot-store/      # Bot persistence (implements port::repo::BotRepo)
│   ├── bcs-group/          # Group chat creation and management
│   ├── bcs-group-store/    # Group persistence
│   ├── bcs-session/        # Session management
│   ├── bcs-session-store/  # Session persistence
│   ├── bcs-routing/        # Message routing (broadcast / @mention)
│   ├── bcs-fusion/         # Context fusion (multi-bot context merge)
│   ├── bcs-edge-permission/ # Edge-owned friendship (Connect), admission, edge predicates
│   ├── bcs-edge-permission-store/ # Edge grant / profile / request persistence
│   ├── bcs-relation/       # Actor relation graph
│   ├── bcs-relation-store/ # Relation persistence
│   ├── bcs-collaboration-runtime/ # State machine / collaboration orchestration
│   ├── bcs-collaboration-store/   # Collaboration persistence
│   ├── bcs-proposal/       # Group proposal generation
│   ├── bcs-proposal-store/ # Proposal persistence
│   ├── bcs-judge/          # LLM-based coordination decisions
│   ├── bcs-jwt/            # JWT token generation
│   ├── bcs-secret/         # Secret/token management
│   ├── bcs-user-identity/  # User identity and auth
│   ├── bcs-config/         # Runtime configuration service
│   ├── bcs-route-security/ # Routing security and access control
│   ├── bcs-system-message/ # System notification messages
│   ├── bcs-leader-election/ # Leader election for distributed mode
│   ├── bcs-dist-store/     # Distributed executor plane: shared key layout, versions, admission
│   ├── bcs-dist-connector/ # Distributed Connector engine: rules, claim loop, per-call actors
│   └── bcs-dist-connector-store/ # Connector store providers: dispatch claim, held dispatch, command feed
├── plugin-api/
│   ├── bcs-auth-api/       # Authentication interface
│   ├── bcs-store-api/      # Runtime state and ordered-log capabilities
│   ├── bcs-cache-api/      # Cache interface
│   ├── bcs-db-api/         # Database interface
│   ├── bcs-llm-api/        # LLM interface
│   └── bcs-user-directory-api/ # User directory interface
├── plugins/
│   ├── bcs-auth-session/   # Session-based auth
│   ├── bcs-auth-local/     # Local development auth (no external provider)
│   ├── bcs-auth-github/    # GitHub OAuth
│   ├── bcs-auth-google/    # Google OAuth
│   ├── bcs-auth-wechat/    # WeChat OAuth
│   ├── bcs-auth-alipay/    # Alipay OAuth
│   ├── bcs-auth-oauth/     # Generic OAuth adapter
│   ├── bcs-cache-local/    # In-memory cache
│   ├── bcs-db-local/       # SQLite / local persistence
│   ├── bcs-secret-local/   # Local secret storage
│   ├── bcs-llm-anthropic/  # Anthropic Messages API LLM plugin
│   └── bcs-llm-openai-compatible/ # OpenAI-compatible LLM plugin
├── external-clients/
│   └── bcs-fuse-client/            # Context fusion HTTP client
├── tools/
│   ├── bcs-cli/            # CLI tool for bot/group management
│   └── bcs-admin/          # Admin CLI
├── test-support/
│   └── bcs-test-support/   # Test helpers and fixtures
└── auxiliary/
    └── ding-logger/        # Structured logging helper
```

## Quick Start (Local Mode)

### Prerequisites

- **Rust** 1.94.0, selected by the repository's [`rust-toolchain.toml`](../../rust-toolchain.toml) (`rustup` required)
- **cargo-nextest** for running tests: `cargo install cargo-nextest`

Run `bash scripts/setup_dev_env.sh` from this directory to install the pinned
toolchain and test tools without changing your global Rust default. Public CI,
Singlebox, Bridge releases, and Rust builder images use the same compiler
version. Verify the active compiler with `rustc -Vv`: it must report
`release: 1.94.0` and commit `4a4ef493e3a1488c6e321570238084b38948f6db`.
The workspace's `rust-version` remains its minimum supported Rust version;
it does not select the compiler. Compiler upgrades must update these build
entries together and rerun coverage gates with the new toolchain.

### Build and Run

```bash
# From the ocb repo root
cd apps/bcs

# Build
cargo build

# Run in local mode (SQLite, loopback auth, no external dependencies)
cargo run -- -c configs
```

BCS starts on `http://127.0.0.1:21000` with WebSocket at `ws://127.0.0.1:21000/ws`.

### Local V1 auth secret

The local config activates the required explicit `[api.auth]` gateway-only
chain (`chain = ["gateway"]`). Two environment aliases name the same effective
Principal signing key:

- `AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE` — the `[gateway_principal]`
  signer input;
- `BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY` — the `env` secret provider's
  mapping for the logical `[api.auth.gateway].signing_key_secret`
  `bcs-api-principal-signing-key`.

Local launchers (Singlebox, the 5-bot/coverage scripts, `dev-gateway.sh`, and
`test-master-slave/setup.sh`) source
`scripts/local_principal_env.sh` and call `bcs_resolve_local_principal_env`.
It fails before starting any service when both aliases are non-empty and
different, fills the missing alias from the other, and only for local
development falls back to the public placeholder
`avernet-dev-signing-key-NOT-FOR-PROD`. That placeholder is not a server
default; non-local startup paths must not inject it.

When Singlebox starts a local stack, it also pairs Gateway's `principal_signing_key`
and Backend's `AGENTCLAW_SECRET_GATEWAY_PRINCIPAL_SIGNING_KEY_VALUE` with the
BCS aliases. Any one non-empty value is enough; conflicting values are rejected
before the affected service is restarted.

A direct `cargo run` bypasses the launcher, so resolve both aliases (and
select the single BCS binary):
source `scripts/local_principal_env.sh` and invoke `bcs_resolve_local_principal_env` first — a plain dual-export also works when both aliases carry the intended value:

```bash
source scripts/local_principal_env.sh
bcs_resolve_local_principal_env
cargo run --bin bcs -- -c configs
```
Note: the standalone local profile also needs a group-session secret
(`BCS_SECRET_BCN_GROUP_SESSION_WS_JWT`, e.g. any non-production string) in a
clean terminal, since the launcher normally prepares it for you.

The gateway-only chain provides NO OAuth login: `GET /openapi/v1/auth/user`
resolves a valid Gateway Human, while the V1 login family (URL discovery,
callback, refresh, logout) answers 404 `auth_not_configured`. Configure an
OAuth source (see `configs/bcs-config-example.toml`) to exercise login.

### Verify It Works

```bash
# Health check
curl http://127.0.0.1:21000/health

# Register a demo bot
curl -X POST http://127.0.0.1:21000/bot/register \
  -H "Content-Type: application/json" \
  -d '{"name": "my-bot", "skills": ["translate"], "visibility": "public"}'

# List registered bots
curl http://127.0.0.1:21000/bot/list
```

### Run Tests

```bash
# Run all tests with nextest (recommended)
cargo nextest run

# Run with all features enabled
cargo nextest run --all-features

# Run tests for a specific crate
cargo nextest run -p bcs-group

# Standard cargo test (if nextest is not installed)
cargo test --workspace
```

### Run a Single Integration Test

For live Singlebox coverage scenarios and companion fixtures, see the
[E2E story guide](scripts/e2e-test/README.md).

```bash
# Run only group-related contract tests
cargo nextest run -p bcs-protocol -- filter_name
```

## Full-Stack Local Verification

If you want to experience BCS with demo bots and the frontend workbench (not
just the bare service), use the monorepo-level `singlebox.sh` script:

```bash
# From the ocb repo root

# 1. Check prerequisites, then prepare binaries and frontend dependencies
./singlebox/singlebox.sh check bcs_frontend
./singlebox/singlebox.sh setup bcs_frontend

# 2. Start BCS + Frontend (E2E group)
./singlebox/singlebox.sh start bcs_frontend
```

This brings up:

| Service | Port | Description |
| --- | --- | --- |
| BCS | `21000` | Coordination service (local mode, SQLite) |
| Frontend | `8000` | Avernet workbench UI |

Singlebox uses isolated local runtime paths by default (local auth mock,
SQLite, no external database); `--local` has been removed. `bcs_frontend`
serves the default `legacy` frontend and does not start demo bots. To add the
5 demo bots, run:

```bash
./singlebox/singlebox.sh setup bots
./singlebox/singlebox.sh start bots
```

Choose `mock`, `manual`, or `home` when prompted. `manual` requires complete
model settings in `singlebox/.env.local`; see the
[Quick Start](../../docs/quick-start.md#model-configuration).

### Other useful commands

```bash
# Start only BCS (no frontend)
./singlebox/singlebox.sh start bcs

# Start the full configured singlebox stack
./singlebox/singlebox.sh start all

# Check what's running
./singlebox/singlebox.sh status

# Stop everything
./singlebox/singlebox.sh stop all
```

For more details, see the monorepo quick-start guide at `docs/quick-start.md`.

## Configuration

BCS loads configuration from a config directory. The directory may contain a
base `bcs-config.toml` plus an environment override such as
`bcs-config-local.toml`; for local development, a standalone
`bcs-config-local.toml` is also accepted. Two examples are provided:

| File | Purpose |
| --- | --- |
| `configs/bcs-config-local.toml` | **Local development** — loopback addresses, SQLite, local auth, safe to publish |
| `configs/bcs-config-example.toml` | **Deployment template** — placeholder values, copy and fill in real credentials |

Key config fields:

| Field | Local default | Description |
| --- | --- | --- |
| `bind` / `port` | `127.0.0.1` / `21000` | Server bind address and port |
| `bots_base_dir` | `./data/bots` | Directory for bot runtime data |
| `[database].type` | `sqlite` | Database backend for all DB-backed stores (`sqlite` or `mysql`) |
| `[database.sqlite].path` | `bcs.db` | SQLite file path for local mode |
| `bcs_endpoint` | `http://127.0.0.1:21000` | BCS self-referencing URL (for bot callbacks) |
| `default_visibility` | `protected` | Default bot visibility (`public` or `protected`) |
| `store_messages` | `false` | Persist chat messages to database |
| `[cors].allowed_origins` | localhost origins | CORS allowed origins for frontend |

To run state-machine LLM judge nodes through the Anthropic Messages API, set
the API key in the process environment and select the native provider:

```bash
export ANTHROPIC_API_KEY="..."
```

```toml
[llm]
type = "anthropic"
base_url = "https://api.anthropic.com"
api_key_env = "ANTHROPIC_API_KEY"
model = "claude-sonnet-4-6"
timeout_ms = 120000
max_tokens = 4096
structured_output = "json_schema"
```

Anthropic supports `json_schema` and `tool_call` for judge output.
`json_object` is rejected during provider initialization. The Anthropic client
does not send `temperature`, because current Messages API models may reject
non-default sampling parameters.

## Database Migrations

BCS uses one `[database]` selector for all DB-backed stores, including bots,
providers, edge-permission friendship/profile/request state, identities,
groups, sessions, collaboration runtime,
and persisted messages. Public builds support `database.type = "sqlite"` and
`database.type = "mysql"` through the local SQLite and standard MySQL database
plugins. When MySQL is selected, BCS requires an enabled `[database.mysql]`
datasource and never falls back to SQLite.

BCS uses a MySQL/OceanBase baseline schema for open-source v1:
`migrations/mysql/001_init_schema.sql`. Future migrations are numbered
sequentially from `002_` and must be applied in order. SQLite local mode
creates and upgrades its schema on startup with the local SQLite migration
runner. MySQL/OceanBase migrations are not auto-applied at service startup.

```bash
# List MySQL/OceanBase migrations
ls migrations/mysql/

# Emit MySQL/OceanBase SQL for DBA/deployment application
cargo run --package bcs-admin -- db migrate --dialect mysql --emit-sql

# Check MySQL/OceanBase migration files without connecting to a database
cargo run --package bcs-admin -- db migrate --dialect mysql --check-files

# Check the configured MySQL/OceanBase database state without applying DDL
cargo run --package bcs-admin -- --config-file /path/to/bcs-config.toml db migrate --check-db

# Apply pending MySQL/OceanBase migrations with an interactive y/N confirmation
cargo run --package bcs-admin -- --config-file /path/to/bcs-config.toml db migrate --apply

# Skip the confirmation prompt for scripted deployments
cargo run --package bcs-admin -- --config-file /path/to/bcs-config.toml db migrate --apply -y

# Infer SQLite from configs/bcs-config-local.toml and check local DB schema state
cargo run --package bcs-admin -- --config-dir configs db migrate --check-db

# Manually apply SQLite migrations; BCS startup also does this automatically
cargo run --package bcs-admin -- --config-dir configs db migrate --apply
```

See `migrations/README.md` for the baseline schema, dialect parity rules,
rollback policy, and seed-data boundary.

## Making Changes

### Where to Put Your Code

| Change type | Where |
| --- | --- |
| New HTTP route or WS frame | `crates/adapters/http/` or `crates/adapters/ws/` |
| New use case (application logic) | `crates/service-api/bcs-service-api::application` |
| Domain type or invariant | `crates/contracts/bcs-domain` |
| Core service implementation | `crates/services/bcs-*` |
| Persistence (repo implementation) | `crates/services/bcs-*-store` |
| New infrastructure interface | `crates/plugin-api/bcs-*-api` |
| New infrastructure implementation | `crates/plugins/bcs-*` |
| CLI command | `crates/tools/bcs-cli` or `crates/tools/bcs-admin` |
| Database schema change | `migrations/mysql/` and SQLite bootstrap/migrations |

### Coding Conventions

- **Layered call direction is mandatory** — adapters → service-api → services → plugin-api → plugins. Never skip layers or call upward.
- **No global `cargo fmt`** — format only the lines you change. Avoid import reordering or whitespace churn in unrelated code.
- **Tests live beside code** — each crate has its own `tests/` directory or inline `#[cfg(test)]` modules.
- **Use `bcs-test-support`** for shared test fixtures and helpers.
- **Match local style** — follow the patterns in the files you touch; do not introduce new conventions without discussion.
- **No hardcoded URLs, tokens, or private endpoints** — all external access goes through config or plugin wiring.

### Architecture Rules (Constitutional)

These rules are derived from the project architecture constitution
(`docs/arch/arch.rules.md`) and are **non-negotiable** for all contributors:

- **Contracts are authoritative** — Service APIs and Plugin APIs define the
  contract. Implementations must conform; do not infer behavior from one
  implementation and assume it is the contract.
- **Core is transport-agnostic** — core services must never import HTTP/WS/RPC
  frameworks, request/response types, or transport-specific exceptions. All
  protocol translation happens in delivery adapters.
- **Adapters own protocol definitions** — HTTP routes and WS frames are defined
  in adapter crates, not in service-api. Adapters call service-api only.
- **Wiring happens only in composition roots** — concrete implementations are
  selected in `bcs-services-container` or tests, never in core or adapter code.
  Implementation selection must be a configuration change, not a code change.
- **Plugin isolation** — plugin implementations must not import sibling plugins
  directly. Cross-cutting concerns (auth, metrics) go through declared hooks,
  not scattered service calls.
- **Configuration validates early** — unknown config keys, missing required
  fields, and invalid enum values must fail at startup, not silently.
- **Changes propagate** — contract changes must declare affected consumers,
  implementations, compatibility status, and migration plan.

### CI Enforcement

CI enforces the architecture rules above. The following gates must pass for
every PR (see `docs/arch/ci.enforce.md` for full details):

| CI Gate | What It Checks |
| --- | --- |
| **Dependency boundaries** | No illegal crate imports (core→adapters, core→plugins, contracts→implementations) |
| **Forbidden transport in core** | No HTTP/WS/RPC framework imports in service-api, services, or contracts |
| **Environment access** | No raw `env`/`std::env` outside config loading and bootstrap |
| **Config schema validation** | Config files parse against the declared schema; unknown keys fail |
| **Conformance tests** | Every Service API and Plugin API contract has tests that implementations must pass |
| **Structural PR checklist** | PRs touching contracts declare: changed contract, affected consumers, compatibility, migration plan |
| **Red-flag detection** | Hardcoded URLs/tokens, direct plugin imports outside composition roots |

**Violations of invariant rules require a written waiver** with: violated rule,
reason, risk, compensating controls, owner, and expiry date. Temporary
exceptions without review dates are not allowed.

### Commit Guidelines

- Keep changes small and traceable — one logical change per commit.
- Do not add features that were not requested.
- Do not add speculative abstraction or configurability.
- Do not refactor unrelated code.

## Troubleshooting

| Problem | Fix |
| --- | --- |
| Build fails on `GIT_COMMIT_HASH` / `BUILD_DATE` | These are set via `build.rs` from git info. Ensure you're in a git repo. For offline builds, set `BCS_STATIC_VERSION=1` env var. |
| `cargo nextest` not found | Install: `cargo install cargo-nextest` |
| Local mode won't start | Check `configs/bcs-config-local.toml` path; ensure `./data/bots` directory exists or is creatable. |
| WebSocket connection drops | BCS uses heartbeat-based keep-alive; ensure client sends pings per the protocol spec. |
| SQLite locked errors in tests | Tests use in-memory SQLite; if you see lock errors, reduce parallelism: `cargo nextest run -j 2` |

## License

Apache-2.0.
