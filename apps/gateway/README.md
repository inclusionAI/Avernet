# gateway-community

teamclawgw community edition — open-source gateway skeleton.

## Architecture

The gateway uses **dependency injection** (via `dependency_injector`) to achieve a
pluggable architecture. Every swappable component follows the same pattern:

```
SPI Protocol  →  Stub/Bare Implementation  →  PluginContainer Selector
```

### Plugin Container

The composition root is `PluginContainer` (`bootstrap/plugins/_plugin_core.py`),
which exposes 6 **Selectors** that resolve the active implementation at runtime:

| Selector              | Config Key                   | Bare Default              | Purpose                                  |
|-----------------------|------------------------------|---------------------------|------------------------------------------|
| `database`            | `plugins.database`            | `sqlite`            | Database access (sync + async ORM; `mariadb` opts into the MariaDB backend) |
| `forwarder`           | `plugins.forwarder`          | `bare`                    | Upstream HTTP request forwarding         |
| `schema_catalog`      | `plugins.schema_catalog`     | `bare`                    | Upstream schema discovery and caching    |
| `cache_plugin`        | `plugins.cache`              | `stub`                    | Distributed cache abstraction            |
| `app_token_validator` | `plugins.authn.app_token`    | `bare`                    | Application token validation             |
| `tenant_resolver`     | `plugins.authn.tenant`       | `bare`                    | Multi-tenant resolution                  |

Each Selector maps a config string to a `providers.Singleton` or `providers.Callable`.
Runtime configuration is read from a single `application.yaml`; plugin selectors use `user_config.plugins.*`, while authn chains, route security, and upstream routing live under `user_config` in the same file.

```text
application.yaml
    └── user_config: UserConfig
            └── plugins: PluginConfig
                    ├── forwarder: "bare"       → HttpxForwarder
                    ├── schema_catalog: "bare"  → FileSchemaCatalog
                    ├── cache: "stub"           → InMemoryCachePlugin
                    ├── authn.app_token: "bare"    → StubAppTokenValidator
                    ├── authn.tenant: "bare"       → StubTenantResolver
└── database: "sqlite" → SqliteDatabasePlugin
                                     ("mariadb" → MariaDbOrmPlugin)
```

<details>
<summary>Database backends</summary>

The `database` selector supports two community backends:

- **`sqlite`** (default) — in-memory/file SQLite via `aiosqlite`. Used for
  bare/test mode; schema is created from ORM metadata by `create_all()`.
- **`mariadb`** — self-managed MariaDB (MySQL-wire compatible). Uses
  `aiomysql` (async) + `mysql-connector-python` (sync ORM) drivers.

MariaDB is configured with a single `database_url` under the top-level
`database` section (matching the BaaS backend contract):

```yaml
plugins:
  database: "mariadb"
database:
  database_url: "mysql+aiomysql://gateway:gatewaypass@127.0.0.1:33306/gateway_test?charset=utf8mb4"
  create_schema: true
  seed_data: true
```

`create_schema` / `seed_data` default to `false`; enable them only in the E2E
overlays. The E2E test overlay `configs/overlays/e2e-mariadb.yaml` is selected
with `SOFAPY_CONFIG_OVERLAY=e2e-mariadb` and targets a local devbox container:

```bash
docker run -d -p 33306:3306 -e MARIADB_DATABASE=gateway_test \
  -e MARIADB_USER=gateway -e MARIADB_PASSWORD=gatewaypass mariadb:11
```

</details>

### Bootstrap Flow

1. `get_container()` creates the `ApplicationContainer` singleton.
2. `_inject_enterprise_plugins()` checks for enterprise extensions and injects
   additional selector options if available.
3. `init_container_config()` loads defaults + `application.yaml` overrides into
   the container's `config` provider.
4. `initialize_services()` wires web adapters and resolves all plugin providers.
5. `shutdown_services()` tears down all providers on exit.

### Pre-Bootstrap Plugins

Some services are needed before the full DI container is available (tracing,
logging, the runner). These use Python **entry points** rather than the
PluginContainer Selector pattern:

| Plugin | Entry Point Group  | Bare Default                                      |
|--------|--------------------|---------------------------------------------------|
| Runner | `gateway.runner`   | `gateway.community.plugins.runner.bare:BareAppRunnerPlugin` |
| Logger | `gateway.logger`   | `gateway.community.plugins.logger.bare:BareLoggerPlugin`     |
| Tracer | `gateway.tracer`   | `gateway.community.plugins.tracer.bare:BareTracerPlugin`     |

### Enterprise Extension

Enterprise packages can register additional plugin implementations without
modifying community code. The `plugin_registry` module provides:

- `register_plugin_option(plugin_name, option_name, factory)` — register a new
  implementation for an existing Selector.
- `inject_into_plugin_container(container)` — inject all registered options
  into the active PluginContainer at bootstrap time.

This is called during `get_container()` before any providers are resolved.

### Adding a New Plugin

1. **Define the SPI protocol** — create a `Protocol` class in
   `spi/<domain>/_protocols.py`. This is the contract all implementations must
   satisfy.
2. **Create a bare/stub implementation** — in `plugins/<domain>/bare/`, create
   a class that satisfies the protocol with minimal open-source behavior.
3. **Add a Selector to PluginContainer** — in
   `bootstrap/plugins/_plugin_core.py`, add a new `providers.Selector` field
   keyed to the relevant config path, with at least one default option.
4. **Add the config schema** — extend `PluginConfig` (or a nested config) in
   `config/_models.py` with the new selector key and its allowed values.
5. **Register enterprise implementations** (optional) — use
   `plugin_registry.register_plugin_option()` to add production options.

### Directory Layout

```text
apps/gateway/
├── configs/                    # Single application.yaml plus schema artifacts
├── docs/                       # OpenAPI docs
├── scripts/                    # CI and utility scripts
├── specs/                      # Architecture specifications
├── apps/gateway/community/
│   ├── adapters/web/           # FastAPI (HTTP delivery)
│   ├── api/                    # Transport-agnostic service protocols
│   ├── bootstrap/              # Composition root (DI wiring)
│   │   └── plugins/            # PluginContainer definition
│   ├── config/                 # Configuration loading and models
│   ├── core/                   # Domain logic (transport-agnostic)
│   ├── plugins/                # Plugin implementations (bare/stub)
│   ├── spi/                    # Service Provider Interfaces (Protocols)
│   ├── main.py                 # CLI entry point
│   ├── plugin_accessor.py      # Legacy entry-point-based plugin loader
│   └── plugin_registry.py      # Enterprise plugin injection
└── tests/                      # All test suites
    ├── architecture/           # Architecture conformance tests
    ├── contracts/              # SPI contract tests
    ├── e2e/                    # End-to-end tests
    ├── integration/            # Integration tests
    └── unit/                   # Unit tests
```

## Quick Start

```bash
cd apps/gateway
uv sync

# Run in bare mode (no enterprise dependencies)
python -m gateway.community.main --mode bare

# Or with a config file
python -m gateway.community.main --mode bare --config configs/application.yaml
```

The gateway starts on port 8888 by default and exposes:

- `http://127.0.0.1:8888/health` — liveness probe
- `http://127.0.0.1:8888/docs` — OpenAPI documentation (when enabled)
- `http://127.0.0.1:8888/api/test` — connectivity test endpoint

## Registering an Application (`POST /admin/apps`)

`POST /admin/apps` registers a third-party application and returns its API key
once. The caller must be logged in: the gateway resolves them through the
configured `AuthPlugin` (`plugins.auth`), passing the request's `Cookie` and
`Referer` headers to `get_login_user`, and stores the user's `display_name` as
the application's `owners`.

```bash
curl -X POST http://127.0.0.1:8888/admin/apps \
  -H 'Content-Type: application/json' \
  -d '{"app_name": "Demo", "app_type": "assistant", "tenant": "t", "creator": "admin"}'
```

`owners` is not a request field. A body that still sends one is accepted and the
value is ignored, whatever it is; the `owners` in the 201 response is the name
that was stored.

Refusals use the standard error envelope, and none of them writes anything:

| Status | `code`   | Meaning                                                                                  |
|--------|----------|------------------------------------------------------------------------------------------|
| 401    | `401001` | Not logged in — the plugin raised `AuthError`.                                           |
| 403    | `403001` | Logged in, but the user has no `display_name`. The id or username is never used instead. |
| 503    | `503001` | The login lookup failed — the plugin raised anything other than `AuthError`.             |
| 503    | `503002` | No usable login provider: `plugins.auth` is `stub` outside a local environment.          |

### Local and single-box setups

The default `plugins.auth: "stub"` checks no credential and names every caller
`Bare User`. It is accepted **only when `SERVER_ENV` is `local`, `dev` or
`test`**; with any other value, or none, registration answers `503002`. A
deployment that is not local must configure a real `AuthPlugin` before it can
register applications through this route. So should a `dev` or `test`
deployment that untrusted callers can reach: a real `AuthPlugin` is never gated
by `SERVER_ENV`.

Singlebox (`singlebox/modules/gateway.sh`) and the single-box Docker image
(`docker/ocb-entrypoint.sh`) already default `SERVER_ENV` to `local`. A gateway
started by hand does not, so set it explicitly:

```bash
scripts/app.sh start --env local        # app.sh
SERVER_ENV=local just start             # just (app.sh inherits SERVER_ENV)
SERVER_ENV=local python -m gateway.community.main --mode bare
```

`SERVER_ENV=local` is not specific to this route. It also loads
`configs/application-local.yaml`, enables the `dev_cookie` strategy and the
`/_dev/login` page, and — through `app.sh` — exports the development principal
signing key.

## Browser Access (CORS)

The gateway is the origin a browser talks to, so it answers CORS itself: a
cross-origin page sends a credential-less `OPTIONS` preflight, and that request
is answered by the edge middleware before routing, `route_security`, or any
upstream sees it. An upstream's own CORS headers are stripped on the way back,
so exactly one `Access-Control-Allow-Origin` reaches the browser — the edge's.

Origins are configuration, not code. Add a deployment's frontend origins to the
`user_config.cors` block of its `application-<env>.yaml` overlay (selected by
`COMMUNITY_DEPLOY` when set — e.g. `COMMUNITY_DEPLOY=community` loads
`application-community.yaml` — otherwise by `SERVER_ENV`); the shipped
`configs/application.yaml` allows only localhost:

```yaml
user_config:
  cors:
    allow_origins:
      - "https://your-frontend.example.com"
    allow_origin_regex:
      - "https://[a-z0-9-]+\\.preview\\.example\\.com"
```

Responses carry `Access-Control-Allow-Credentials: true`, because a browser call
through the gateway carries the cookie or `Authorization` header it
authenticates with. Every origin must therefore be listed exactly or matched by a
regex (matched against the whole origin — scheme, host and port; each pattern is
compiled on its own, so a pattern's inline flags apply to that pattern alone).
`allow_origins: ["*"]` is refused at load time — with credentials enabled a
wildcard silently admits every origin rather than failing loudly — and so is a
catch-all regex, whichever scheme or port it names (`.*`, `https://.*`,
`http://.*`, `https://.*:8443`), since all of them reach the same place. Pin the
host: `http://localhost:[0-9]+` is accepted, `http://.*` is not. A malformed
regex is refused there too, naming the entry, rather than taking the gateway
down at boot. An overlay replaces a list rather than extending it.

A 500 that escapes the app is answered by Starlette above every installed
middleware, so `install_cors` also registers the handler that stamps the origin
on it; otherwise a browser would report a server error as a CORS failure.

## CI & Testing

```bash
# Lint and format
just lint
just format

# Run unit tests
just test-ut

# Run full CI pipeline
just test mode=bare overlay=e2e-sqlite
```

`bash scripts/ci_test.sh` enforces the same changed-line coverage gate
(threshold 90) as the GitHub CI job in `.github/workflows/unit-tests.yml`: when
`--base` is omitted it is derived via `singlebox/lib/resolve_base_ref.sh` (the
merge base of `origin/dev` by default, following the pre-push target contract
`AVERNET_PRE_PUSH_MERGE_TARGET` > `avernet.prePush.mergeTarget` > `origin/dev`);
if the target cannot be fetched, the gate fails loudly instead of silently
skipping. `just test` runs only the test pipeline without the coverage gate.

## Mounted RSI

Requests under `/openapi/v1/rsi/` require a user principal and retain their
path on the way to Backend. The [Backend control service](../backend/src/agentclaw/community/core/evolution_runs/control/README.md)
owns admission and execution. Publish the [generated contract](configs/schemas/README.md)
when changing operations.
