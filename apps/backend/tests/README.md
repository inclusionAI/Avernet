# Backend 测试用例放置说明

## 目录边界

```text
apps/backend/tests/
├── community/   L1–L4：进程内测试、共享基础设施及显式启用的实栈验收
└── e2e/         L5：Code-First 黑盒 E2E，受 Gate 1/2/3 保护
```

按被验证的边界选择目录。L1–L3 验证源码行为、架构规则或同进程组件协作；
L4 验证 Singlebox 运行时和落盘结果。L5 通过公开 API 或 WebSocket 验证可观察的
契约和场景，使用独立的 [E2E conftest](e2e/conftest.py) 与 Code-First 用例元数据。
`community/e2e/` 是历史进程内业务流测试，归属 L3。

## 五层测试契约

物理路径相对于 `apps/backend/tests/`。现有目录承载逻辑分层，pytest 仍按实际路径收集。

| 物理路径 | 逻辑层级 | 运行环境 / Fixture 作用域 | Marker | CI 入口 |
| --- | --- | --- | --- | --- |
| `community/{core, adapters, endpoints, api, repository, di, plugins, plugin_api, services, knowledge_management, knowledge_composition, bot_copy, shell, config, http, kernel, local, utils, unit, …}/` | L1 Unit（源码镜像单测） | 默认 `DEPLOY_PROFILE=test`；继承 `community/conftest.py`，自动拦截测试进程内的真实 BaaS HTTP 调用 | `unit`（按用例标注） | [Backend Unit Tests](../../../.github/workflows/backend-unit-tests.yml) → [ci_test.sh](../scripts/ci_test.sh) |
| `community/contracts/`、`community/contract/`、`community/architecture/`、`community/compatibility/` | L2 Contract & Architecture | 继承 Community fixtures，验证协议、架构约束和兼容性。[E3](community/architecture/test_e2e_module_coverage.py) 要求核心模块有已注册业务流覆盖或显式豁免 | 按用例标注，例如 `unit`；目录区分契约和架构检查 | Backend Unit Tests；Legacy Skill 兼容性另有显式门禁 |
| `community/integration/`、`community/e2e/`、`community/_flows/` | L3 In-Process Integration & Flows | 同进程 DI、TestClient 或本地数据库；`_flows/` 提供可复用业务流 helper | `integration`、`e2e`（按用例标注）；helper 由调用套件执行 | Backend Unit Tests |
| `community/acceptance/`、`community/singlebox/` | L4 Acceptance & Singlebox | 实栈验收使用 Singlebox 后端，可断言磁盘产物；`singlebox/` 提供该子树的 fixtures | `acceptance`；显式选址并设置 `RUN_ACCEPTANCE=1` | [Singlebox Coverage](../../../.github/workflows/singlebox-coverage.yml) → [singlebox/ci/](../../../singlebox/ci/) 中的显式验收目标 |
| `e2e/` | L5 Top-Level Black-Box E2E | 独立 `e2e/conftest.py`；由用例层级选择 ASGI、Simulator 或目标环境，断言公开接口行为 | `@e2e_case(...)` 注册 `e2e_case` 元数据并生成 [Backend E2E Feature Map](e2e/FEATURE-MAP.md) | [E2E Quality Gates](../../../.github/workflows/e2e-gates.yml) |

## 共享基础设施与路径稳定

[community/conftest.py](community/conftest.py) 管理 Community 子树的 pytest
引导和自动 fixtures。[framework/](community/framework/)、
[fixtures/](community/fixtures/)、[factories/](community/factories/) 和
[_flows/](community/_flows/) 供仓库内套件和 downstream extension suites
复用。保留其物理位置、导入路径及 fixture 发现行为。任何移动或重命名都需先提供兼容方案。

Pytest 按目录祖先应用 `conftest.py`，所以 `community/conftest.py` 的自动
fixtures 仅作用于 Community 子树。顶层 E2E 由自己的 conftest 显式复用共享
框架 fixtures，用例仍通过公开接口发起操作并断言结果。

## Marker 与默认收集

[pytest.ini](../pytest.ini) 以 `tests` 为默认收集目录（`testpaths`），设置
`pythonpath = . src` 让测试包和应用源码可导入，并通过
`--ignore=tests/community/acceptance` 排除默认递归收集的验收用例。
Backend 单测 CI 显式选择 `tests/community`，顶层黑盒 E2E 由独立工作流选择。

| Community marker | 用途 |
| --- | --- |
| `unit`、`integration`、`e2e` | 用例分类；`e2e` 用于 Community 业务流，顶层黑盒使用 `e2e_case` |
| `acceptance` | 实栈验收，设置 `RUN_ACCEPTANCE=1` 后运行 |
| `requires_mosn`、`requires_zdas`、`requires_services` | 依次用 `RUN_MOSN_TESTS=1`、`RUN_ZDAS_TESTS=1`、`RUN_SERVICE_TESTS=1` 启用；`RUN_ALL_TESTS` 可放开这三类跳过条件 |

## 新增测试选址

| 要验证什么 | 放置位置 |
| --- | --- |
| 新黑盒 API 契约或跨步骤场景（`/openapi/v1/*` 与 `/api/*` 接口默认入口） | `apps/backend/tests/e2e/`（严禁 `monkeypatch`/mock/raw SQL；纯 Backend 鉴权/DB/状态机优先 `layer="service-api"`，跨 Gateway/BaaS/OpenClaw 容器再选 `layer="simulator"`），用 `@e2e_case` 登记并同步 Feature Map，不再往 `community/e2e/` 堆叠 |
| 新单测 | `apps/backend/tests/community/<matching-layer>/`，沿用对应源码的测试目录 |
| 新架构约束 | `apps/backend/tests/community/architecture/` |
| 新 Singlebox 验收 | `apps/backend/tests/community/acceptance/`，接入对应的 Singlebox 验收目标 |

## 本地运行与 E2E 门禁

从仓库根目录运行以下命令。单测路径可收窄到本次变更的源码层。

```bash
uv run --project apps/backend pytest apps/backend/tests/community/unit -q
uv run --project apps/backend pytest apps/backend/tests/community/architecture/test_e2e_module_coverage.py
uv run --project apps/backend pytest apps/backend/tests/e2e --collect-only -q
```

Gate 1 校验生成索引与静态质量，Gate 2 保护基线分支已有的 ready 用例。
Gate 3 在 PR 改动 Backend 源码时比较 base / head schema，要求新增
`/openapi/v1/*` 与 `/api/*` operation 有用例覆盖或有效豁免。由工作流在基线检出中生成
`/tmp/base_openapi.json`，下列命令使用相同的输入约定。

```bash
# Gate 1
python3 tests/e2e/cli.py check-map
DEPLOY_PROFILE=test uv run --project apps/backend python apps/backend/scripts/dump_openapi.py /tmp/head_backend_openapi.json --contract-prefixes
uv run --project apps/baas python apps/baas/scripts/dump_openapi.py /tmp/head_baas_openapi.json
python3 tests/e2e/cli.py lint --openapi-spec /tmp/head_backend_openapi.json --openapi-spec /tmp/head_baas_openapi.json

# Gate 2
python3 tests/e2e/cli.py check-base --base-ref origin/dev

# Gate 3
python3 tests/e2e/cli.py check-openapi-coverage \
  --base-openapi /tmp/base_openapi.json \
  --head-openapi /tmp/head_backend_openapi.json \
  --exempt-file docs/verify/e2e-openapi-exempt.json
```

- [全仓 E2E Feature Map](../../../FEATURE-MAP.md)
- [Backend 开发指南](../README.md)
- [知识框架规范](../../../docs/agents/knowledge-standard.md)

## Legacy product API E2E

The Code-First suite also covers `/api/*`. Export gate input with
`DEPLOY_PROFILE=test uv run python scripts/dump_openapi.py /tmp/backend-contract.json --contract-prefixes`
from `apps/backend`; the default exporter still produces only the Gateway public
schema. Gate 1 validates app-qualified exact operations under both Backend
prefixes. Gate 3 blocks every added operation without active coverage or a valid
short-term exemption. Historical uncovered operations are tracked by the shrinking
[`legacy baseline`](../../../docs/verify/e2e-legacy-api-baseline.json); Identity is
already enforced with zero uncovered operations. Gate 2 protects ready legacy
cases, including their suite/layer, and prevents increasing legacy debt.

Use `legacy_signed_api` for local signed/LocalAuth HTTP contracts and `legacy_api`
for Simulator cookie calls. Both return status plus the complete response payload;
legacy `success`, `content`, `files`, `detail` and raw text are never unwrapped.
Query spoofing stays separate from the authenticated actor. Set
`SIM_LEGACY_BASE_URL` only when `/api` needs a frontend origin different from the
OpenAPI gateway. `BACKEND-LEGACY-IDENTITY-004` is ready after Simulator
validation; `005` remains draft pending a dedicated entity device baseline.
Local validation/authorization cases are service-api.

The explicit domain registry selects related OpenAPI and legacy suites. Shared
response/runtime edits select eight ready Simulator representatives; unknown
source paths select app representatives and emit `unknown_mapping_paths`.
Service-api still runs in full. See the
[E2E standard](../../../docs/verify/e2e-standard.md#legacy-api-contracts-and-domain-selection)
for debt, authentication, representative and entity-baseline cleanup contracts.
