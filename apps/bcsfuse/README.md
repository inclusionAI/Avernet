# BCSFuse - Open Source Runtime Candidate

### App knowledge framework

- [App knowledge standard](docs/agents/knowledge-standard.md) and [templates](docs/agents/templates/README.md).
- [App architecture](docs/arch/README.md) and [app decisions](docs/adr/README.md).
- [Existing knowledge catalog](docs/agents/existing-knowledge.md): existing docs, domain context and historical designs.
- [Flows](docs/flows/README.md), [diagnostics](docs/diagnostics/README.md), and [change specs](specs/README.md).


## Knowledge navigation

Public BCSFuse owns the shared search core, provider contracts and TC application; OCB owns its enterprise adapters and assembly.

- [Existing document index](docs/README.md)
- [Search architecture and boundaries](docs/architecture/search-core-boundary.md)
- [Provider contracts](packages/search-core/docs/provider-contracts.md)
- [Flow navigation](docs/flows/README.md)
- [Diagnostic navigation](docs/diagnostics/README.md)
- [Simulator E2E coverage](tests/e2e/FEATURE-MAP.md)

- [Change specs](specs/README.md)

Existing documents remain at their current paths. Check each document's status, target revision and source before treating it as a current contract.

## Project Overview

BCSFuse is a collaboration control plane for AI worker management, providing task understanding, retrieval, team composition, and OpenClaw integration. This is the open-source runtime candidate designed for public release.

**IMPORTANT:**
- This OSS candidate must not use internal DRM/Layotto/Sofa/ZDAS dependencies
- Do not commit runtime data, logs, SQLite/Qdrant storage, or real secrets
- Enterprise hosts compose the public TC application with their own providers

Documentation starts at the [BCSFuse document index](docs/README.md).
The shared Card API is a library; TC mounts it in its own composition, and TC V1 and V2 share the Card/Doc backend and index-update tasks. The legacy TC storage backend is archived; restoring it requires deploying a version that still supports it.

## Quick Start

For the `app` / `search_core` package layout, current extraction scope and
public/enterprise boundaries, see [search architecture](docs/architecture/search-core-boundary.md).

### Installation

```bash
# Using uv (recommended)
uv sync

# Or using pip, from apps/bcsfuse in a complete repository checkout
pip install -e packages/search-core -e .
```

### Start Server

Start [Qdrant Server 1.20 or later](docs/qdrant-modes.md) before running any mode.

```bash
# Runtime mode (requires MySQL and Qdrant Server)
export BCSFUSE_AUTH_TOKEN="your-token-here"
export BCSFUSE_PROVIDER_MODE="runtime"
export QDRANT_URL="http://127.0.0.1:6333"
python main.py

# Dev mode (SQLite + Qdrant Server)
export BCSFUSE_AUTH_TOKEN="your-token-here"
export BCSFUSE_PROVIDER_MODE="dev"
python main.py

# Dev smoke mode (SQLite and Qdrant, no external model credentials)
export BCSFUSE_AUTH_TOKEN="dev-smoke-token"
export BCSFUSE_PROVIDER_MODE="dev_smoke"
python main.py

# Test mode (temporary SQLite and Qdrant Server)
export BCSFUSE_AUTH_TOKEN="test-token"
export BCSFUSE_PROVIDER_MODE="test"
python main.py
```

### Verify Installation

```bash
# Health check
curl http://localhost:8765/health

# OpenAPI spec
curl http://localhost:8765/openapi.json

# Providers status (requires auth)
curl -H "Authorization: Bearer your-token-here" http://localhost:8765/providers
```

## Provider Modes

| Mode | Database | Vector Store | HTTP Providers | Auth | Use Case |
|------|----------|--------------|----------------|------|----------|
| `runtime` | MySQL | Qdrant Server | Real HTTP | Required | Production deployment |
| `dev` | SQLite | Qdrant Server | Real HTTP | Required | Local development |
| `dev_smoke` | SQLite | Qdrant Server | Fake/Noop | Required | Offline testing |
| `test` | Temporary SQLite | Qdrant Server | Fake/Noop | Required | CI/CD testing |

## Authentication

### Public Endpoints (No Auth Required)

- `GET /health` - Health check
- `GET /ready` - Ready check
- `GET /openapi.json` - OpenAPI spec
- `GET /docs` - Swagger UI
- `GET /redoc` - ReDoc UI

### Protected Endpoints (Auth Required)

All `/v1/*` endpoints require authentication:

```bash
# Example: Create worker
curl -X POST \
  -H "Authorization: Bearer your-token-here" \
  -H "Content-Type: application/json" \
  -d '{"name": "test-worker", "summary": "Test worker"}' \
  http://localhost:8765/v1/workers
```

### Token Configuration

```bash
# Environment variable
export BCSFUSE_AUTH_TOKEN="your-token-here"

# Or in application.yaml
auth:
  token: ${BCSFUSE_AUTH_TOKEN}
```

### Test Tokens

- `test-token` - For test mode
- `dev-smoke-token` - For dev_smoke mode

**Security Rules:**
- Token is NEVER printed or logged
- Token is NEVER in response body
- Only dummy tokens are used in tests
- Real production tokens are NEVER committed

## Configuration

### Application Config

**File:** `configs/application.yaml`

This is the main configuration file for OSS deployment. All credentials are loaded from environment variables.

### Required Environment Variables (Runtime Mode)

```bash
# Auth
export BCSFUSE_AUTH_TOKEN="your-token-here"

# MySQL
export MYSQL_HOST="127.0.0.1"
export MYSQL_PORT="3306"
export MYSQL_DATABASE="bcsfuse_oss"
export MYSQL_USER="bcsfuse"
export MYSQL_PASSWORD="<YOUR_PASSWORD_HERE>"

# Qdrant Server (separate process)
export QDRANT_MODE="server"
export QDRANT_URL="http://127.0.0.1:6333"
export QDRANT_COLLECTION_NAME="worker_profiles"

# Server
export BCSFUSE_SERVER_HOST="0.0.0.0"
export BCSFUSE_SERVER_PORT="8765"

# Provider Mode
export BCSFUSE_PROVIDER_MODE="runtime"
```

### Optional Environment Variables

```bash
# SQLite (for dev mode, defaults used if not set)
export WORKER_REGISTRY_SQLITE_DB_PATH="/tmp/bcsfuse_dev.db"

# Embedding Provider (optional)
export EMBEDDING_BASE_URL="http://your-embedding-service:19998"
export EMBEDDING_AUTH_TOKEN="your-embedding-token-here"
export EMBEDDING_MODEL="text-embedding-3-small"
export EMBEDDING_DIMENSION="1024"

# Reranker Provider (optional)
export RERANKER_BASE_URL="http://your-reranker-service:19998"
export RERANKER_API_KEY="your-reranker-key-here"
export RERANKER_MODEL="Qwen3-Reranker-4B"

# LLM Provider (optional)
export LLM_BASE_URL="http://your-llm-service:19998"
export LLM_AUTH_TOKEN="your-llm-token-here"
export LLM_ENABLED="true"
export LLM_FAST_MODEL="claude-3-5-sonnet-20241022"
export LLM_REASONING_MODEL="claude-3-5-sonnet-20241022"
```

### Reranker Inputs

When reranking is enabled, the built-in default model is `Qwen3-Reranker-4B`.
An explicit request model takes precedence over `RERANKER_MODEL`, which takes
precedence over the built-in default. BGE remains available through either
override. Disabling reranking still bypasses the model.

The reranker receives the Bot name and valid profile text. Default capabilities,
skill sets, generated worker IDs, retrieval scores, and empty configuration
placeholders are excluded. The selected model determines the HTTP input format:

- `bge-reranker-v2-m3`: send the original query and documents without adding
  `Passage:` prefixes, trailing newlines, or a chat template.
- `Qwen3-Reranker-4B`: format the query with the system prefix and
  `<Instruct>`, `<Query>`, and `<Document>` fields; append the assistant suffix
  and empty think block to each document. Use the official default instruction,
  `Given a web search query, retrieve relevant passages that answer the query`.

Preserve document whitespace. This adapter targets a `/rerank` endpoint that
accepts client-formatted Qwen inputs; an SDK that already adds the model template
must not wrap those inputs again. Model scores are returned without local
normalization. Thresholds need evaluation for each model and instruction;
scores are not calibrated probabilities of a Bot solving a task.

References: [BAAI BGE usage](https://huggingface.co/BAAI/bge-reranker-v2-m3#usage)
and [Qwen usage](https://huggingface.co/Qwen/Qwen3-Reranker-4B#usage).

## Runtime Storage

### MySQL (Runtime Mode)

BCSFuse requires MySQL 8.0+ for runtime mode. The schema is auto-created on startup.

Profile fusion reads the `worker_profile_content_store` registered in the application
context, sharing the same MySQL provider as profile CRUD and activation. A missing
provider is an error; fusion must not fall back to a separate SQLite profile store.

```sql
-- Tables auto-created:
-- - workers (worker profiles)
-- - worker_bindings (user-worker bindings)
-- - worker_skills (worker skill tags)
-- - worker_profiles_raw (raw profile storage)
```

### Qdrant Server

TC uses Qdrant Server for dense and keyword retrieval. Direct startup defaults to
`http://127.0.0.1:6333`. Set `QDRANT_URL` to use another endpoint. gRPC is
preferred by default (`QDRANT_GRPC_PORT=6334`). The public Compose file starts
a Qdrant container. See [Qdrant deployment modes](docs/qdrant-modes.md).

### SQLite (Dev and Test)

Set `WORKER_REGISTRY_SQLITE_DB_PATH` to choose the database. The test and
dev-smoke modes use a temporary database when no path is set.

## Testing

### Run All Tests

```bash
cd .

# Full regression suite
python tests/smoke/provider_registry_dry_run.py
python tests/smoke/startup_smoke.py
python tests/smoke/config_contract_smoke.py
python tests/smoke/auth_regression.py
python tests/smoke/business_api_smoke.py
python tests/smoke/basic_business_regression.py
python tests/smoke/basic_lifecycle_regression.py
python tests/smoke/dev_lifecycle_regression.py
python tests/smoke/runtime_provider_contract_smoke.py
python tests/smoke/runtime_local_lifecycle_smoke.py
```

### Run Individual Test Suites

```bash
# Provider registry (8 tests)
python -m pytest tests/smoke/provider_registry_dry_run.py -v

# Startup smoke (13 tests)
python -m pytest tests/smoke/startup_smoke.py -v

# Config contract (11 tests)
python -m pytest tests/smoke/config_contract_smoke.py -v

# Auth regression (16 tests)
python -m pytest tests/smoke/auth_regression.py -v

# Business API smoke (14 tests)
python -m pytest tests/smoke/business_api_smoke.py -v

# Basic business regression (16 tests)
python -m pytest tests/smoke/basic_business_regression.py -v

# Lifecycle regressions (31 + 21 operations)
python tests/smoke/basic_lifecycle_regression.py
python tests/smoke/dev_lifecycle_regression.py

# Runtime provider contract (15 tests)
python -m pytest tests/smoke/runtime_provider_contract_smoke.py -v

# Runtime local lifecycle (21 tests) - Requires MySQL
python -m pytest tests/smoke/runtime_local_lifecycle_smoke.py -v
```

**Expected Results:**
- Total: 166 tests
- PASS: 166
- FAIL: 0
- SKIP: 0 (if MySQL credentials provided)

### Simulator E2E

The Code-First black-box E2E cases live under `tests/e2e/simulator/` and are
indexed in the [E2E Feature Map](tests/e2e/FEATURE-MAP.md). They exercise a
running BCSFuse service over HTTP and skip when `SIM_BCSFUSE_URL` is unset.
Set `SIM_BCSFUSE_AUTH_TOKEN` (or `BCSFUSE_AUTH_TOKEN`) when the target requires
Bearer authentication. Run them with the backend test environment from the
repository root:

```bash
SIM_BCSFUSE_URL=http://127.0.0.1:<port> \
uv run --project apps/backend python -m pytest \
  --confcutdir=apps/bcsfuse/tests/e2e/simulator \
  apps/bcsfuse/tests/e2e/simulator -v
```

`--confcutdir` keeps the black-box suite isolated from the unit-test fixtures
in `apps/bcsfuse/conftest.py`. Without `SIM_BCSFUSE_URL`, each case calls
`mark_not_run` and skips instead of validating a live service.
`.github/workflows/e2e-gates.yml` detects a `test_*.py` file in this directory
and runs the same command. The shared contract, case selection and
FEATURE-MAP rules are defined in the
[E2E standard](../../docs/verify/e2e-standard.md).

## Secret Safety Policy

### Forbidden Content

**NEVER commit:**
- `.env.real_token`
- `.env.live.local`
- Real production tokens
- Real passwords
- Real API keys
- Real user credentials
- Internal URLs
- Internal domain names

**ONLY allowed placeholders:**
- `test-token`
- `dev-smoke-token`
- `your-token-here`
- `your-real-token-here`
- `your-production-token`
- `dummy-local-mysql-password`
- `<YOUR_PASSWORD_HERE>`

### Secret Scanning

Before committing, run:

```bash
# Check for potential secrets
grep -R -n -I -E 'Bearer [A-Za-z0-9._-]{12,}|AUTH_TOKEN=.*[^_A-Z]|PASSWORD=.*[^_A-Z]|SECRET=.*[^_A-Z]' \
  . \
  && echo "BLOCKER_POSSIBLE_SECRET_LITERAL" \
  || echo "NO_SECRET_LITERAL_PASS"
```

## Runtime Artifact Policy

### Forbidden Runtime Files

**NEVER commit:**
- `logs/`
- `data/`
- `qdrant_storage/`
- `*.log`
- `*.sqlite`
- `*.sqlite3`
- `*.db`
- `*.faiss`
- `*.index`

### Correct Runtime Paths

**Use system temp directories:**
- Qdrant: `/tmp/bcsfuse_qdrant/` or `/var/lib/bcsfuse/qdrant_storage/`
- SQLite: `/tmp/bcsfuse_dev.db` or `/var/lib/bcsfuse/bcsfuse.db`
- Qdrant: `/tmp/bcsfuse_qdrant` or `/var/lib/bcsfuse/qdrant`

**WRONG (do NOT use):**
- Qdrant: `./qdrant_storage/` (in source directory)
- SQLite: `./data/bcsfuse.db` (in source directory)
- Qdrant: `./qdrant_storage` (in source directory)

### Cleanup Runtime Artifacts

```bash
# Clean up after testing
rm -rf /tmp/bcsfuse_*
rm -rf /var/folders/*/T/bcsfuse_*
```

## Dependencies

### Core Dependencies

- `fastapi>=0.100.0` - Web framework
- `uvicorn[standard]>=0.23.0` - ASGI server
- `pydantic>=2.0.0` - Data validation
- `pydantic-settings>=2.0.0` - Settings management
- `httpx>=0.24.0` - HTTP client
- `httpx-sse>=0.4.0` - SSE support
- `requests` - HTTP library
- `numpy==1.26.4` - Numerical computing
- `qdrant-client>=1.12.0` - Vector database client
- `mysql-connector-python>=8.0.0` - MySQL driver
- `apscheduler>=3.10.0` - Task scheduling
- `prometheus-client>=0.17.0` - Metrics
- `python-dotenv>=1.0.0` - Environment management
- `pyyaml>=6.0` - YAML parser
- `jsonschema>=4.0.0` - JSON schema validation

### Development Dependencies

- `pytest>=7.0.0` - Testing framework
- `pytest-asyncio>=0.21.0` - Async testing
- `pytest-cov>=4.0.0` - Coverage reporting

## Known Limitations

1. **MySQL Required for `runtime` Mode**
   - Full lifecycle tests require MySQL
   - Use `dev_smoke` or `test` mode for offline testing

2. **External HTTP Providers Optional**
   - Embedding/Reranker/LLM providers can be faked
   - Use `dev_smoke` mode for full offline testing

3. **Qdrant Path on macOS**
   - Python's `tempfile.mkdtemp()` returns `/var/folders/...` not `/tmp`
   - This is expected and safe

4. **No Rust Components in OSS**
   - BCS Rust service not included in OSS candidate
   - OSS candidate only includes Python components

5. **Provider Mode `dev_smoke` vs `test`**
   - Both modes use Qdrant Server and fake model providers. Set
     `WORKER_REGISTRY_SQLITE_DB_PATH` to keep the SQLite database across runs.

## Public Candidate Status

**Current Status:** Release Candidate Preflight Ready

This OSS candidate has passed:
- ✅ Original bcsfuse protection verified (never modified)
- ✅ Full regression suite (166/166 tests passed)
- ✅ Auth policy enforced on all protected endpoints
- ✅ Config contract verified (no hardcoded secrets)
- ✅ MySQL stores implemented and tested
- ✅ QdrantLocal vector store implemented and tested
- ✅ Fake providers work for offline testing
- ✅ Runtime local lifecycle fully verified
- ✅ No forbidden imports in OSS code
- ✅ No forbidden directories created
- ✅ No secrets or runtime artifacts in git

**NOT READY Conditions:**

The public candidate is NOT READY for release if:
1. Original `src/bcsfuse/` has been modified
2. Full regression tests are failing
3. Secrets or runtime artifacts in git
4. Forbidden imports in OSS candidate
5. Forbidden directories created
6. Config contract violations
7. Dependencies missing or incomplete

## License

Apache License 2.0

## Support

For issues and feature requests, please use the GitHub issue tracker.

---

**Document Version:** 1.0
**Last Updated:** 2026-06-23
**Status:** OSS Public Candidate

### Local vector store migration

Local TC uses SQLite for durable records and Qdrant Server for both dense and
keyword retrieval. Startup restores the index from the saved Docs. FAISS
snapshots and Python Local index files require re-syncing the source Workers
when the SQLite catalog has no Docs. Qdrant applies payload filters before top-k,
so indexed test records need the requested runtime state and visibility fields.

### 独立 Card 搜索示例

SQLite + Qdrant Server 的 Card 写入、检索、更新和删除示例见 [独立启动指南](packages/search-core/docs/local-catalog.md)。
