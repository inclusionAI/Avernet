# bcs-cli Context

## Provides

- CLI and admin entrypoints for testing and operating BCS.
- Operator-facing flows such as debugging, admin commands, and protocol-level requests.
- DingTalk conversation-id lookup by BCS session id for channel diagnostics.
- `collaborate permission` and `collaborate run` for server-authorized,
  one-shot state-machine execution in the current BCS session.
- `collaborate query` inspects Run, exact Node, graph or authorized pending
  Human inputs. Text output displays server-provided logical node, iteration,
  retry attempt, route and LoopContext; JSON remains the complete response.
- `collaborate query --result` and `--submission-id` select mutually exclusive
  creator reads under the native v1 contract in `api-contracts/collaboration-creator`.
  A failed lookup never requests Run details. The caller retains responsibility
  for correlating Session, Group, creator and Run with its own operation.
- `collaborate respond` first confirms the exact execution ID in the authorized
  pending list, then submits only content to that ID. The server still owns
  authorization and race rejection. Paths encode returned IDs as opaque segments.
- Validation text preserves server warnings and authoring paths; a successful
  v2 preview does not enable production execution.
- Direct group creation via `create-group`, with explicit participants and a driver
  or manager. Discover collaborators first when participants are unknown.
- Group proposals and confirmation links are not exposed by this tool.
- A tool boundary separate from server runtime assembly.

## Consumes

- `bcs-protocol` wire DTOs.
- HTTP, OAuth, filesystem, and CLI framework crates.
- User-supplied flags, config file paths, and tokens.

## Allowed dependencies

- `bcs-protocol` wire contract crate, currently located at `service-api/bcs-protocol`
- CLI, HTTP client, auth SDK, and serialization crates

## Forbidden dependencies

- `bootstrap/bcs`
- `adapters/*`
- `services/*`
- `plugins/*`
- Server runtime ownership logic

## Configuration

- CLI args, optional config files, and tokens are read at tool entrypoints only.
- BCS API URL precedence is `--url`, `BCS_API_BASE_URL`, `MOLTIS_BCS_URL`,
  `$BOT_DATA_DIR/.bcs/session.json`, a runtime-selected compiled distribution
  default, then the local default.
- Distributions may compile both `BCS_CLI_DEFAULT_PRE_URL` and
  `BCS_CLI_DEFAULT_PROD_URL` into one binary. The CLI selects pre for
  `pre`/`prepub` and production for every other runtime environment. Public
  builds omit both values and retain the local default.
- This crate must not choose server-side concrete implementations.

## Runtime ownership

The crate owns operator workflows and diagnostics. It does not own BCS server runtime or request-time business rules.

## Tests

- `cargo test --package bcs-cli --manifest-path src/bcs/Cargo.toml`
- `cargo check --package bcs-cli --all-targets --manifest-path src/bcs/Cargo.toml`

## Per-Bot caller context

Bridge child processes receive `BCN_AUTH_MODE=agentpass-subbots` and
`BCN_ACTOR_BOT_ID=<Bot UUID>`. The CLI forwards the Actor through
`X-BCN-Actor-Bot-Id` on JSON and file-transfer requests. Parent contexts skip
ambient/session Static Tokens to avoid adopting another Bot's shared token;
an explicit token remains supported. Actor is a selector, never a credential.
