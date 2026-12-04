# V1 Explicit API Auth and Compat Removal Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:executing-plans` to implement this plan task-by-task. `superpowers:subagent-driven-development` is an alternative only when delegation is explicitly authorized. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 删除旧 V1 compat 装配，要求服务启动显式配置 `[api.auth]`，完整迁移公共模板、启动器和测试，不破坏 legacy auth、resigner 或离线 admin。

**Architecture:** 保留原始配置的可缺省表示，在所有服务 composition 入口做必填检查；显式链返回现有 `BuiltApiAuth`，无默认 Gateway fallback。普通 launcher 校验继承输入；隔离 fixture 显式成对覆盖子进程 key。HTTP adapter 只消费统一 verifier。

**Tech Stack:** Rust/Tokio/Axum、TOML/JSON、Bash、Python 3.11+、现有 Cargo/Singlebox/E2E 工具；不增加第三方依赖。

---

## 执行约定与依赖

- 设计与基线见 [spec.md](spec.md)。这是待实施计划，所有 checkbox 初始未完成。
- 下列 shell 命令均从**仓库根目录**执行，Cargo 命令带 `--manifest-path`；进入子目录的命令使用子 shell。
- 当前 worktree 包含尚未提交的 spec/plan/index，先保留这些内容；不自动 rebase、reset、创建另一 worktree 或覆盖用户改动。
- 按 Task 0 → 1 → 2 → 3 → 4 → 5 → 6 → 7 执行。Task 4/5 的旧 fixture 暂时失败可记录为迁移中，但不得据此提交一个声称可发布的完成状态。
- 未获独立授权不 commit/push/deploy。获授权后才按“机械拆分 / key 与 fixture 准备 / explicit-only 与配套文档”组织可验证提交。
- 禁止全局 `cargo fmt`、更改 mandatory gates、扩大 coverage 排除或文件大小 allowlist。

## 文件责任图

路径相对仓库根；表内目录是需要审计消费者的范围，不授权无关修改。

| 任务 | 主要文件及责任 |
| --- | --- |
| 0 | `apps/bcs/scripts/start_bcs_bots.sh` 机械拆分；`singlebox/verity/test_bcn_plugin_source.sh`、`test_singlebox_bcs_prereqs.sh`、`test_singlebox_service_guards.sh` 更新函数定位 |
| 1 | 新建 `apps/bcs/scripts/local_principal_env.sh`、`test_local_principal_env.sh`、`local_principal_env.py`、`test_local_principal_env.py`：两种环境策略及可执行矩阵 |
| 2 | `singlebox/modules/bcs.sh`、`apps/bcs/scripts/start_bcs_bots.sh` 及其拆出的 runtime module、`apps/bcs/scripts/e2e_coverage.sh`：helper 接线及显式失败传播 |
| 2 | `apps/gateway/scripts/test_live_bcs_forwarding.sh`、`apps/gateway/tests/integration/test_live_bcs_forwarding.py`：修复 public BCS 路径，签名方消费同一可覆盖 key |
| 2 | `singlebox/verity/test_singlebox_bcs_runtime_config.sh`、`test_singlebox_bcs_prereqs.sh`、`test_singlebox_service_guards.sh`；`singlebox/ci/tests/test_singlebox_e2e_phases.py` 及复制真实 runner/module 的其他 fixture：携带 helper 依赖 |
| 3 | `apps/bcs/scripts/e2e-test/` 下四个 local-TOML story、三个 printed-config story、request-only story；`singlebox/compat/bailian/e2e.py`：实例级环境和配置迁移 |
| 4 | `apps/bcs/crates/bootstrap/bcs/src/{lib.rs,api_auth_wiring.rs}`、`src/server/{auth_resources.rs,server_construct.rs,server_infrastructure.rs,state.rs,resource_builders.rs,server_run.rs}`：完整入口与旧装配删除 |
| 4 | 删除 `apps/bcs/crates/bootstrap/bcs/src/compat_auth_principal.rs` 及 `lib.rs` 模块声明；保留 `browser_principal.rs` |
| 4 | `apps/bcs/crates/adapters/http/bcs-api-http/src/v1/{common/state.rs,openapi/routes/auth.rs}`：移除 `auth_user_verifier` |
| 5 | `apps/bcs/crates/bootstrap/bcs/tests/{helpers/mod.rs,support/e2e_helpers.rs,integration_oauth_routes.rs,integration_oauth_routes/compat_origins.rs,api_auth_config.rs,api_auth_session_keys.rs,api_auth_inventory.rs}` 及 constructor callers：分类迁移 |
| 5 | `apps/bcs/scripts/e2e-test/oauth/{harness.py,flows.py,regressions.py,story.py,config_cases.py}`：删除 compat 成功期待，不删除显式链/legacy 安全覆盖 |
| 6 | `apps/bcs/configs/bcs-config-{local,example}.toml`、`api-contracts/v1/authentication/contract.md`、`migrations/README.md`、BCS README、受影响 crate context/config schema 注释：当前契约与回退同步 |
| 7 | 最终全量测试、架构/API gate、真实入口及文档验证；将实际结果写回本 spec |

## Task 0 — 基线与超限文件处理

- [x] **0.1 核对实施基线，不改工作树。**

```bash
git status --short --branch
git rev-parse HEAD origin/dev
git diff --stat HEAD..origin/dev -- apps/bcs singlebox apps/gateway
wc -l apps/bcs/scripts/start_bcs_bots.sh \
  apps/bcs/crates/bootstrap/bcs/src/server/*.rs \
  apps/bcs/crates/bootstrap/bcs/tests/integration_oauth_routes.rs
```

本次审阅时 `start_bcs_bots.sh` 为 1,959 行，`integration_oauth_routes.rs` 为 975 行。
后续修改不得靠已有超限隐式豁免；读取 root/BCS/Gateway local guidance、development、
architecture 和对应 context，实施前运行受影响的基线测试并记录失败。

- [x] **0.2 先机械拆分 launcher，不改行为。**

新建 `apps/bcs/scripts/bcs_bots/` 下五个 source-only 文件，按下列完整函数边界移动。
不把顶层初始化、trap 或 case dispatch 搬入 helper；函数名、体、顺序和全局变量语义保留。

| 新文件 | 从旧 launcher 移动的连续函数范围 | 基线约行数 |
| --- | --- | --- |
| `config_checks.sh` | `config_has_bcs_core_tools` 至 `assign_bot_ports` | 179 |
| `model_config.sh` | `build_env_openclaw_models_json` 至 `build_agent_defaults_json` | 146 |
| `profiles.sh` | `copy_business_skill` 至 `setup_profile_dir` | 275 |
| `runtime.sh` | `start_bcs` 至 `cmd_onboard` | 412 |
| `plugin.sh` | `clean_profiles` 至 `link_bcn_plugin` | 130 |

在原定义位置替换成明确 source（另外四个文件使用各自文件名）：

```bash
source "$SCRIPT_DIR/bcs_bots/runtime.sh" || exit $?
```

根脚本预计降到约 830 行，拆出文件也低于 1,000；以实际 `wc -l` 为准。先做函数体
提取前后逐字比较，确认唯一差异是新文件头和 source 接线；不能混入格式化。

- [x] **0.3 更新按文件读取函数的测试并运行。**

`test_bcn_plugin_source.sh`、`test_singlebox_bcs_prereqs.sh`、
`test_singlebox_service_guards.sh` 中仍在根脚本的函数保持原定位；搬走的函数明确从
新文件提取，断言仍验证原行为。检查剩余调用点：

```bash
rg -n 'start_bcs_bots.sh|start_bcs\(\)|setup_profile_dir\(\)' singlebox/verity singlebox/ci/tests
bash -n apps/bcs/scripts/start_bcs_bots.sh
for file in apps/bcs/scripts/bcs_bots/*.sh; do bash -n "$file" || exit $?; done
bash singlebox/verity/test_bcn_plugin_source.sh
bash singlebox/verity/test_singlebox_bcs_prereqs.sh
bash singlebox/verity/test_singlebox_service_guards.sh
```

预期机械拆分不新增失败。遇到原有失败记录对照，不降低断言。

## Task 1 — 两种 Principal 环境策略及测试

**Create:** 文件责任图中的四个 `local_principal_env` 文件。

- [x] **1.1 先写普通 launcher 的 Shell 矩阵，验证 RED。**

`test_local_principal_env.sh` 的完整最小内容：

```bash
#!/usr/bin/env bash
set -euo pipefail
helper="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/local_principal_env.sh"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
resolve() {
  env -i PATH="$PATH" "$@" bash -c '
    source "$1" || exit $?
    bcs_resolve_local_principal_env || exit $?
    printf "%s|%s\n" "$AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE" "$BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY"
  ' _ "$helper"
}
default='avernet-dev-signing-key-NOT-FOR-PROD'
[ "$(resolve)" = "$default|$default" ]
[ "$(resolve AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE=old-only)" = 'old-only|old-only' ]
[ "$(resolve BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY=new-only)" = 'new-only|new-only' ]
[ "$(resolve AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE=same BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY=same)" = 'same|same' ]
[ "$(resolve AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE= BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY=)" = "$default|$default" ]
if resolve AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE=left-test-value BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY=right-test-value >"$tmp/out" 2>"$tmp/err"; then
  echo 'mismatched keys unexpectedly accepted' >&2
  exit 1
fi
[ ! -s "$tmp/out" ]
grep -F 'local Principal signing keys must match' "$tmp/err" >/dev/null
if grep -E 'left-test-value|right-test-value' "$tmp/err"; then exit 1; fi
printf 'local Principal environment tests: PASS\n'
```

运行 `bash apps/bcs/scripts/test_local_principal_env.sh`，helper 不存在时非零。
注意内部 `bash -c` 必须显式传播错误，不能让末尾 `printf` 覆盖失败。

- [x] **1.2 实现 Shell helper，再跑 GREEN。**

```bash
#!/usr/bin/env bash
bcs_resolve_local_principal_env() {
    local principal_key="${AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE:-}"
    local api_auth_key="${BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY:-}"
    if [ -n "$principal_key" ] && [ -n "$api_auth_key" ] && [ "$principal_key" != "$api_auth_key" ]; then
        echo 'local Principal signing keys must match' >&2
        return 1
    fi
    local effective_key="${principal_key:-${api_auth_key:-avernet-dev-signing-key-NOT-FOR-PROD}}"
    export AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE="$effective_key"
    export BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY="$effective_key"
}
```

source 不自动修改环境；调用方按 local 分支决定是否执行。测试预期 PASS，不输出真实 key。

- [x] **1.3 写 Python 矩阵，验证 RED。**

```python
import unittest
from local_principal_env import (
    API_AUTH_ENV, PRINCIPAL_ENV, DEFAULT_LOCAL_PRINCIPAL_KEY,
    resolve_local_principal_env, isolated_principal_env,
)

class PrincipalEnvTests(unittest.TestCase):
    def test_normal_matrix(self):
        for given, expected in [
            ({}, DEFAULT_LOCAL_PRINCIPAL_KEY),
            ({PRINCIPAL_ENV: "old"}, "old"),
            ({API_AUTH_ENV: "new"}, "new"),
            ({PRINCIPAL_ENV: "same", API_AUTH_ENV: "same"}, "same"),
            ({PRINCIPAL_ENV: "", API_AUTH_ENV: ""}, DEFAULT_LOCAL_PRINCIPAL_KEY),
        ]:
            with self.subTest(given=given):
                original = dict(given)
                result = resolve_local_principal_env(given)
                self.assertEqual(result[PRINCIPAL_ENV], expected)
                self.assertEqual(result[API_AUTH_ENV], expected)
                self.assertEqual(given, original)

    def test_mismatch_is_redacted(self):
        with self.assertRaises(ValueError) as caught:
            resolve_local_principal_env({PRINCIPAL_ENV: "left-value", API_AUTH_ENV: "right-value"})
        self.assertEqual(str(caught.exception), "local Principal signing keys must match")

    def test_isolated_fixture_overwrites_both_parent_aliases(self):
        parent = {PRINCIPAL_ENV: "parent", API_AUTH_ENV: "parent", "LLVM_PROFILE_FILE": "keep"}
        child = isolated_principal_env(parent, key="child")
        self.assertEqual(child[PRINCIPAL_ENV], "child")
        self.assertEqual(child[API_AUTH_ENV], "child")
        self.assertEqual(child["LLVM_PROFILE_FILE"], "keep")
        self.assertEqual(parent[API_AUTH_ENV], "parent")

    def test_custom_prefix_and_old_lookup_share_key(self):
        child = isolated_principal_env(
            {PRINCIPAL_ENV: "parent", API_AUTH_ENV: "parent"}, key="fixture",
            prefix="CUSTOM_E2E_", legacy_key_env="CUSTOM_E2E_SIGNING_KEY",
        )
        for name in (PRINCIPAL_ENV, API_AUTH_ENV, "CUSTOM_E2E_BCS_API_PRINCIPAL_SIGNING_KEY", "CUSTOM_E2E_SIGNING_KEY"):
            self.assertEqual(child[name], "fixture")

    def test_invalid_fixture_key_rejected(self):
        for key in ("", " "):
            with self.assertRaises(ValueError):
                isolated_principal_env({}, key=key)

if __name__ == "__main__":
    unittest.main()
```

运行 `PYTHONPATH=apps/bcs/scripts python3 apps/bcs/scripts/test_local_principal_env.py`，
新 helper 不存在时 import failure；不能在 RED 后声称测试已通过。

- [x] **1.4 实现 Python helper，再跑 GREEN。**

```python
from collections.abc import Mapping

PRINCIPAL_ENV = "AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE"
API_AUTH_ENV = "BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY"
DEFAULT_LOCAL_PRINCIPAL_KEY = "avernet-dev-signing-key-NOT-FOR-PROD"

def resolve_local_principal_env(env: Mapping[str, str]) -> dict[str, str]:
    result = dict(env)
    old, new = result.get(PRINCIPAL_ENV, ""), result.get(API_AUTH_ENV, "")
    if old and new and old != new:
        raise ValueError("local Principal signing keys must match")
    key = old or new or DEFAULT_LOCAL_PRINCIPAL_KEY
    result[PRINCIPAL_ENV] = result[API_AUTH_ENV] = key
    return result

def isolated_principal_env(
    env: Mapping[str, str], *, key: str,
    prefix: str = "BCS_SECRET_", legacy_key_env: str = PRINCIPAL_ENV,
) -> dict[str, str]:
    if not key.strip():
        raise ValueError("isolated Principal key must not be blank")
    result = dict(env)
    result[PRINCIPAL_ENV] = result[API_AUTH_ENV] = key
    result[prefix + "BCS_API_PRINCIPAL_SIGNING_KEY"] = key
    result[legacy_key_env] = key
    return resolve_local_principal_env(result)
```

显式 required `env`/`key`，不隐式读取或修改 `os.environ`；普通 launcher 不得调用
`isolated_principal_env` 来掩盖用户设置冲突。

## Task 2 — Bash 接线、Gateway proof 与复制依赖

- [x] **2.1 增加执行式接线测试，先 RED。**

扩展 `singlebox/verity/test_singlebox_service_guards.sh`，用临时环境和 stub binary
捕获实际 BCS 子进程的两个别名；默认/单边/同值均匹配，冲突时 stub 启动标记与
stop-port 标记都不得出现，non-local 分支不得注入默认 key。设置 stub key 仅用于断言，
不在正常 launcher 日志打印变量。静态断言只作为补充：

```bash
singlebox_start="$(sed -n '/^start_bcs_binary()/,/^}/p' "$ROOT/singlebox/modules/bcs.sh")"
five_bot_start="$(sed -n '/^start_bcs()/,/^}/p' "$ROOT/apps/bcs/scripts/bcs_bots/runtime.sh")"
grep -F 'bcs_resolve_local_principal_env || return $?' <<<"$singlebox_start" >/dev/null
grep -F 'bcs_resolve_local_principal_env || return $?' <<<"$five_bot_start" >/dev/null
```

文件级 source 在完整文件中检查，不能把函数文本当文件名；替换已经不适用的旧
export 字符串断言，保留 local 分支、group-session key 与 ownership 守卫。

- [x] **2.2 在服务副作用之前解析环境。**

5-bot 根脚本通过已定义的 `SCRIPT_DIR` source helper；runtime 的 `start_bcs`
在 stop-port 之前确定 `SERVER_ENV`，local 分支执行：

```bash
bcs_resolve_local_principal_env || return $?
```

Singlebox `bcs.sh` 用其源码位置加载 helper，不用可被替换的 `BCS_DIR`：

```bash
_BCS_MODULE_CODE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "${_BCS_MODULE_CODE_DIR}/../../apps/bcs/scripts/local_principal_env.sh" || return $?
```

`start_bcs_binary` local 分支在 stop-port/runtime-config 之前执行同一检查。
`e2e_coverage.sh` 在原 key export 处改为：

```bash
source "$bcs_dir/scripts/local_principal_env.sh" || exit $?
bcs_resolve_local_principal_env || exit $?
```

删除对应独立旧默认值，但保留 group-session secret 逻辑。helper 加载或执行失败必须
传播，即使调用函数处于 `if`/`||` 条件中，也不能依赖 `set -e` 隐式行为。

- [x] **2.3 更新 Gateway proof 的两端及路径。**

`apps/gateway/scripts/test_live_bcs_forwarding.sh` 的 `bcs_dir` 改为：

```bash
bcs_dir="${root_dir}/apps/bcs"
source "$bcs_dir/scripts/local_principal_env.sh" || exit $?
bcs_resolve_local_principal_env || exit $?
```

在构建/启动子进程之前执行；删除固定 `development_signing_key` 覆盖与 `unset`。
BCS child 明确传入两个 resolved 变量，保留其他 env cleanup。pytest 继承同一环境。
`apps/gateway/tests/integration/test_live_bcs_forwarding.py` 中固定 signer 常量改为
现有 env 的读取，让 default/custom 两种 proof 都使用真实同值签名：

```python
DEVELOPMENT_SIGNING_KEY = os.environ.get(
    "AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE",
    "avernet-dev-signing-key-NOT-FOR-PROD",
)
```

这是 opt-in fixture，不改变 Gateway 生产鉴权策略。

- [x] **2.4 同步隔离测试的复制清单。**

`singlebox/verity/test_singlebox_bcs_runtime_config.sh` 可以继续让 `BCS_DIR` 指向
临时数据目录；真实 module source 应加载真实代码 helper，不能向测试数据目录偷偷补生产路径。
复制真实 `e2e_coverage.sh` 的 `singlebox/ci/tests/test_singlebox_e2e_phases.py` 中增加：

```python
shutil.copy(ROOT / 'apps/bcs/scripts/local_principal_env.sh', scripts)
```

对其他复制真实 module/runner 的 fixture，同步相对代码树依赖；完全 stub runner 的
fixture 不强加不需要的 helper。用 `rg -n 'copy.*e2e_coverage|copy.*bcs.sh|source.*bcs.sh'
 singlebox/ci/tests singlebox/verity` 定位。不得 `source ... || true`。

- [x] **2.5 运行 shell 测试和 orchestration tests。**

```bash
bash apps/bcs/scripts/test_local_principal_env.sh
bash singlebox/verity/test_singlebox_service_guards.sh
bash singlebox/verity/test_singlebox_bcs_runtime_config.sh
bash singlebox/verity/test_singlebox_bcs_prereqs.sh
python3 -m pytest -q singlebox/ci/tests/test_singlebox_e2e_phases.py \
  singlebox/ci/tests/test_singlebox_parallel_pipeline.py
```

预期新接线断言通过，旧 fixture 不因缺 helper 提前退出；缺工具或基线失败单独报告。

## Task 3 — Python 配置、环境与签名客户端迁移

- [ ] **3.1 增加启动前快照回归测试，先 RED。**

新建 `apps/bcs/scripts/test_local_auth_launchers.py`，对以下五个 local-template
launcher 用受控父环境、固定 key 生成器和 stub `Popen`/`start`，捕获写出的 JSON/TOML
及实际 env，stub 在启动前抛出测试专用 sentinel，不真的启动服务：
`group_card_story.py`、`caller_config_storage_story.py`、`delivery_fault_isolation_story.py`、
`fuse_cards_story.py`、`singlebox/compat/bailian/e2e.py`。断言父 key 未变、两个 child
key 同值、`LLVM_PROFILE_FILE` 保留；restart 的 key 不变。不能只检验 import 字符串。

同时对三个 printed-config story stub `check_output` 返回 `{"api": {}}` 加其所需
现有默认配置字段，捕获临时配置后断言完整 `api.auth`。以真实 `--print-config`
输出的脱敏 fixture/临时输出为基础，不手抄全部 `BcsConfig`。
下面 `api.auth` 的断言仅用于三个 printed-config story；五个 template story 在本步骤
检查实际 child env，模板激活的完整配置断言在 Task 6/7 完成。核心断言为：

```python
assert config["api"]["auth"]["chain"] == ["gateway"]
assert config["api"]["auth"]["gateway"]["signing_key_secret"] == "bcs-api-principal-signing-key"
assert child_env["AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE"] == child_env[prefix + "BCS_API_PRINCIPAL_SIGNING_KEY"]
assert parent_env["BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY"] == "parent-key"
```

`python3 -m pytest -q apps/bcs/scripts/test_local_auth_launchers.py` 应在当前实现上
因缺 `api.auth`/child alias 失败；不要把 sentinel 当作产品失败。

- [ ] **3.2 接入 local-template story 的隔离策略。**

`apps/bcs/scripts/e2e-test/` 文件用 `Path(__file__).resolve().parents[1]` 加入
`sys.path` 后 import `isolated_principal_env`；不要假定每个文件已经 import `Path/sys`。
Bailian 使用 `Path(__file__).resolve().parents[3] / 'apps/bcs/scripts'`。

各实例在第一次启动前生成一次 `principal_key`（保留原来的 `uuid.uuid4().hex` 或
`secrets.token_hex(32)` 来源），删除 env 中单独生成旧 key 的表达式，改为：

```python
env = isolated_principal_env(env, key=principal_key)
```

Bailian 对 `self.env` 返回值赋值。Fuse Card 两次启动共用外层实例 key，并把 key
作为 `bcs_process` 的显式参数传递；不是每次 contextmanager 进入时重建。

- [ ] **3.3 明确补齐三个 printed-config story。**

对 `caller_execution_story.py`、`custom_binding_story.py`、`task_cache_story.py`，
在 `config_path.write_text`/`path.write_text` 之前添加同一显式配置：

```python
config["api"] = {"auth": {
    "chain": ["gateway"],
    "gateway": {
        "issuers": ["gateway", "backend"], "audience": "bcs", "key_id": "bare",
        "signing_key_secret": "bcs-api-principal-signing-key",
    },
}}
```

随后生成各自 child env：

```python
# caller_execution_story.py
# principal_key 独立于既有 channel ingress key；不能混用。
env = isolated_principal_env(env, key=principal_key, legacy_key_env="CALLER_E2E_SIGNING_KEY")
# custom_binding_story.py
env = isolated_principal_env(env, key=principal_key, prefix="CUSTOM_E2E_", legacy_key_env="CUSTOM_E2E_SIGNING_KEY")
# task_cache_story.py
env = isolated_principal_env(env, key=principal_key)
```

task-cache 的 Node probe 使用相同 `env`（现有 `subprocess.run(..., env=env)` 保留）。
这些修改不改变生产 `BcsConfig::default()`，也不修改 printed-default JSON 类型语义。

- [ ] **3.4 请求客户端只解析所属实例环境。**

`session_owner_story.py`、`agentpass_subbots_story.py` 在 signer 读取处使用：

```python
signing_key = resolve_local_principal_env(os.environ)[PRINCIPAL_ENV]
```

显式 import `resolve_local_principal_env, PRINCIPAL_ENV`；不要只调用 helper 丢弃返回值，
也不要为了让旧的 `os.environ.get` 生效而整体改写进程环境。父 runner 已统一两端 key。

- [ ] **3.5 回归与语法检查。**

```bash
PYTHONPATH=apps/bcs/scripts python3 apps/bcs/scripts/test_local_principal_env.py
python3 -m pytest -q apps/bcs/scripts/test_local_auth_launchers.py apps/bcs/scripts/test_group_card_story.py
```

对全部修改的 Python 文件逐个 `compile(source, path, 'exec')` 或将 `py_compile`
输出指向临时目录，避免把 `__pycache__` 当成提交物。

## Task 4 — 服务必填校验与完整 Rust 清理

- [x] **4.1 新增 `tests/api_auth_required.rs`，RED 证明服务边界。**

第一个 test 直接调用现有公共 selection（不经过 loader），无需新增测试 API：

```rust
#[tokio::test]
async fn selection_rejects_missing_auth_without_secret_access() {
    let config = bcs::BcsConfig::default();
    let result = bcs::api_auth_wiring::select_v1_authentication(
        &config,
        Some(bcs::identity_wiring::memory_identity_ports().auth_session_identity),
        std::sync::Arc::new(bcs_secret_local::NoopSecretAccess),
    ).await;
    let error = match result {
        Err(error) => error,
        Ok(_) => panic!("missing api.auth must not select compatibility authentication"),
    };
    assert!(matches!(&error, bcs::BcsError::InvalidConfig(_)));
    assert!(error.to_string().contains("api.auth"));
}
```

补充 file-load→start、direct `new_with_storage/new_with_infrastructure`、test-utils
入口的负例，使用 recording secret/DB double 验证缺配置时未读取、未迁移、未监听。
对 shared parser 与 admin 增加独立正例：不含 auth 的 DB-only config 可以读取。

```bash
cargo test --manifest-path apps/bcs/Cargo.toml -p bcs --test api_auth_required
```

现有实现第一个测试返回 Compat，预期 RED。

- [x] **4.2 统一无副作用 required check，保持离线 parser 边界。**

在 `api_auth_wiring.rs` 定义 crate-local helper：

```rust
pub(crate) fn required_api_auth(config: &crate::BcsConfig) -> crate::Result<&ApiAuthConfig> {
    config.api.auth.as_ref().ok_or_else(|| crate::BcsError::InvalidConfig(
        "api.auth is required for V1 server startup".to_string(),
    ))
}
```

在 `run_with_config`、`run_with_resolved_config`、`new_with_storage`、
`new_with_infrastructure` 第一段有副作用逻辑之前调用 `required_api_auth(&config)?`。
同步/test-utils 构造函数不能返回 Result 的位置用显式带 field 的 `expect`，不得自动
填入配置。selection 内也用 `let auth = required_api_auth(config)?;`，因此 direct call
安全。不改变通用 `config/validation.rs` 的缺省解析规则；已有结构检查仍执行。

- [x] **4.3 删除 selection wrapper 与旧 verifier plumbing。**

`select_v1_authentication` 改为 `crate::Result<BuiltApiAuth>`，末尾直接返回 `Ok(built)`；
删除整个 `ApiAuthSelection` enum，更新所有返回类型/import/match，包括 blocking wrapper、
`api_auth_inventory.rs` 和 `api_auth_session_keys.rs`。`assemble_v1_api_auth`、production
registry、显式 OAuth 共享 Cookie key 检查保持原行为。

`auth_resources.rs` 的 resource 不再携带旧 `Option<PrincipalVerifier>`；
`resolve_v1_selection` 收窄为接收 `BuiltApiAuth` 的拆解函数，不接受第二个 fallback 参数。
`server_construct.rs`、`server_infrastructure.rs` 移除对应构建/传递参数。
Stateful outer verifier 的包装次数不变，connection-token router 仍用与 ApiState 同一 Arc。

- [x] **4.4 删清所有 compat 专属生产路径。**

| 文件 | 精确处理 |
| --- | --- |
| `src/server/resource_builders.rs` | 删除 `build_gateway_principal_verifier`、`*_from_process`、`*_from_secret_access` 的旧装配；测试 direct verifier 改为显式 `GatewayPrincipalTokenVerifier::new`。保留 resigner 和其共用 `resolve_gateway_principal_material`/key 校验 |
| `src/server/state.rs` | 删除 `Default` 中 process-env→旧 verifier 的路径；默认测试 state 显式构造 fixture 配置并走同一 explicit constructor，不在 production default config 中注入 gateway |
| `src/server/server_run.rs` | `SecureOAuthEntries` 改为只承载 legacy state；删除 `v1_bridge`、旧 `v1_service`、`v1_public_base_url`、`if api.auth.is_some() ... else ...` 的 legacy→V1 mount；V1 只使用显式 facade |
| `src/compat_auth_principal.rs`、`src/lib.rs` | 删除文件及 `mod compat_auth_principal;` |
| `bcs-api-http/src/v1/common/state.rs` | 删除 `auth_user_verifier` 字段与初始化 |
| `bcs-api-http/src/v1/openapi/routes/auth.rs` | current_user 直接使用 `state.principal_verifier`，保留投影与错误映射 |

不得删除 `GatewayPrincipalTokenVerifier` 类型本身、`build_gateway_principal_resigner`、
`BrowserPrincipalVerifier`、legacy OAuth `exact_cors_origins` 或 session-key equality 检查。
最终 verifier 的历史字段名可以保留以避免无关重命名，但说明应表明它是 composite 而非 fallback。

- [x] **4.5 核查所有公开 Rust 消费者与版本。**

```bash
rg -n 'ApiAuthSelection|select_v1_authentication|auth_user_verifier|gateway_principal_verifier_for_tests' apps/bcs
cargo check --manifest-path apps/bcs/Cargo.toml --locked --workspace --all-targets --all-features
```

公共 bootstrap 函数返回类型和 adapter 字段删除不能伪装成无 API 变化；按架构规则
记录实际导出、全部实现者/调用者及下游迁移，处理需要的 manifest/lock 版本。现有
`check-public-api.sh` 只扫描列出的 service-api crate，并比较 base 与 HEAD，不会替
未提交的 bootstrap/adapter 变化完成检查；须另做这两者的导出差异人工审查及全 workspace
编译，授权提交后再复跑 HEAD-based gate。编译错误先按 Task 5 迁移 fixture，
不重新增加 cfg(test) compat 成功分支来通过测试。

## Task 5 — Rust fixtures 与 OAuth E2E 分类迁移

- [x] **5.1 为普通 Gateway fixture 提供实际可达的 secret 注入。**

`tests/helpers/mod.rs::create_test_config` 显式配置 gateway 表；`src/server/resource_builders.rs`
的 test-only secret helper 增加该约定的测试 key（保持现有测试 signer 的字节值）。
不能只在 test 内创建一个无人使用的 `InMemorySecretAccess`。

新增 test-utils 构造入口，将 `access` 传到 Task 4 已删除 fallback 参数的
`new_with_outbound_url_guards`；放在现有 `impl BcsServer` 内：

```rust
#[cfg(any(test, feature = "test-utils"))]
pub fn new_with_secret_access_for_tests(
    config: BcsConfig,
    access: Arc<dyn SecretAccessPort>,
) -> Self {
    crate::api_auth_wiring::required_api_auth(&config)
        .expect("api.auth is required for test server startup");
    Self::new_with_outbound_url_guards(
        config,
        OutboundUrlGuard::allowing_private_networks_for_tests(),
        OutboundUrlGuard::allowing_private_networks_for_tests(),
        OutboundUrlGuard::allowing_private_networks_for_tests(),
        access,
        true,
    )
}
```

不把 optional compat verifier 参数重新加回来。
`new_allowing_private_outbound_for_tests` 仅注入普通 gateway/group-session 测试 secret，
不改变传入的 `config.api.auth`。OAuth fixture 用新的明确 secret 注入入口。

`tests/support/e2e_helpers.rs` 手写 JSON 增加完整 `api.auth`，child command 同时设置
旧 signer 变量与 `BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY` 为现有 test key；不能只更新
in-process fixtures。同步 `src/http_adapter.rs` 中直接构造 state 的测试。

- [x] **5.2 分离 OAuth、legacy 与负例 fixture。**

| 分类 | 配置及保留的断言 |
| --- | --- |
| 普通 V1 Gateway | 显式 gateway-only + fixture key；无凭据 401、有效签名成功、Bot revalidation 不变 |
| V1 OAuth/mixed | 显式 OAuth source + session/client secret + `trusted_browser_origins`；共存 legacy 时 key 同值 |
| 只测 legacy `/auth/*` | legacy 配置保留，另配合法 gateway-only V1；只对 legacy 断言成功/CSRF/Cookie |
| 缺配置拒绝 | 故意不设 `api.auth`，断言 required-config 错误，不能通过 common helper 补齐 |

更新 `integration_oauth_routes.rs`、`integration_oauth_routes/compat_origins.rs`：
拆开遍历两个 route family 的旧测试。legacy CSRF/refresh/logout/身份投影测试保留；
V1 用明确 OAuth chain/origins 或断言 gateway-only 404。975 行 parent 只减少代码或把新增
用例放进 `integration_oauth_routes/explicit_origins.rs` 等小模块，不跨过 1,000 行。

`api_auth_compatibility.rs` 的 N1–N5 多数本来就是显式链安全回归，**按行为保留**，
特别是 N4 resigner 和 N5 单次 session read，不因文件名含 compatibility 删除整套测试。
`api_auth_config.rs`、config-api 的 absent 测试改为“raw parse 可表示缺省；server 拒绝”，
保留 null/value-domain、deep-merge 和默认 config serialization 测试。

- [x] **5.3 OAuth harness 不再排除在本轮之外。**

`oauth/harness.py` 保留 `OAUTH_E2E_` secrets、自有 provider stub 和显式配置生成；
删除 `mode='compat'` 正常启动模式。`flows.py::compatibility` 分拆：
删旧 compat-success 部分，保留 gateway-only 关闭登录族、chain precedence、unlisted
provider 的显式场景。`story.py` 更新调用及报告 scenario 名称。

`config_cases.py::invalid_configs` 利用现有 `reject` 增加真实启动负例：

```python
config, root, _ = env.config()
config.pop("api")
reject(env, config, root, "api.auth")
config, root, _ = env.config()
config["api"] = {}
reject(env, config, root, "api.auth")
```

`regressions.py::rollback_modes` 中“删 api 后重启并继续 login/refresh”改为
`reject(env, config, root, 'api.auth')`；之后显式 gateway-only 重启同一 DB 的流程保留，
仍证明 V1 关闭不等于 legacy 关闭。将函数/报告名改为 `explicit_cutover_modes`。
同时保留 `default_environment`、跨入口同一 identity、refresh/revoke、session key mismatch、
memory/SQLite 等回归。同步 `singlebox/ci/tests/test_bcs_oauth_e2e.py` 中确实依赖旧标签的断言。

- [x] **5.4 用完整受影响 suites 验证迁移后的 GREEN。**

```bash
cargo test --manifest-path apps/bcs/Cargo.toml --locked -p bcs \
  --test api_auth_required --test integration_oauth_routes \
  --test integration_auth_user --test openapi_v1_mount \
  --test api_auth_compatibility --test api_auth_session_keys --test api_auth_config
python3 -m pytest -q singlebox/ci/tests/test_bcs_oauth_e2e.py
```

这些不是最终全量门槛，Task 7 仍必须执行；旧成功期待的删除要逐条说明替代覆盖。

## Task 6 — 配置、当前契约与 rollback 文档

- [x] **6.1 增加并运行 local profile contract RED。**

新建 `apps/bcs/scripts/test_local_api_auth_config.py`（stdlib unittest + tomllib），
测试 `config['api']['auth']` 等于 spec 的 gateway-only 块、无 OAuth public fields、
`gateway_principal` 与 legacy `auth` 原值不变。当前注释模板应因缺 `api` 失败。
不以整段文本没有换行的 `assertIn` 代替 TOML/schema 验证。

- [x] **6.2 激活 local 块、修正 example 注释。**

使用 [spec §3.1](spec.md#31-显式-local-配置) 的完整 TOML，保留 logical secret 引用。
example 保留 active mixed 和两个显式 alternative；仅删省略 section 可进入 compat 的说明。
“no implicit gateway fallback”是仍然成立的安全约束，**不能为过时字符串测试删除它**。
local 旧“启用后移除 cookie fallback”注释改为准确的 required explicit-chain 描述。

- [x] **6.3 一次性同步全部当前知识。**

| 文件 | 必须说明 |
| --- | --- |
| `apps/bcs/api-contracts/v1/authentication/contract.md` | required server config、统一 V1 verifier、legacy 独立、显式 chain 的 route coverage、不可删配置回退 |
| `apps/bcs/migrations/README.md` | 删除 public runbook 的 config-only compat rollback；旧构件版本边界、显式 gateway-only 关闭 V1 与关闭 legacy 区别；不改迁移 SQL |
| `apps/bcs/crates/service-api/bcs-config-api/src/api_auth.rs` 及 `CONTEXT.md` | optional 是 raw-input/离线用途；不是可用 compat 部署；更新对应 schema test 命名与说明 |
| `apps/bcs/crates/bootstrap/bcs/src/config/root.rs`、bootstrap `CONTEXT.md` | 去除 absent-fallback 说明，记录 server preflight 与纯 parser 边界 |
| `apps/bcs/crates/adapters/http/bcs-api-http/CONTEXT.md` | current-user 不再有独立兼容 verifier，legacy native router 保持独立 |
| `apps/bcs/README.md` | local launcher/env secret 供给、直接 cargo run 的必需变量以及 gateway-only 不提供 OAuth login |
| `apps/bcs/docs/superpowers/specs/2026-08-28-openapi-auth-facade.md` | 当前 supersession 部分改为新契约；历史实现段保留并标明版本，不伪造历史验证 |

同时记录公开 Rust API 变化和下游重新编译要求；本仓不改私有配置，也不声称完成其发布。

- [x] **6.4 运行配置与契约测试。**

```bash
python3 apps/bcs/scripts/test_local_api_auth_config.py
python3 apps/bcs/scripts/test_api_auth_contract.py
cargo test --manifest-path apps/bcs/Cargo.toml --locked -p bcs-config-api
```

需要 PyYAML 的现有测试使用项目测试环境；缺依赖单独记录，不以删测试绕过。

## Task 7 — 最终验证与交付记录（全部修改完成后）

- [x] **7.1 全量受影响 Rust suites + 全 workspace 类型检查。**

```bash
cargo test --manifest-path apps/bcs/Cargo.toml --locked \
  -p bcs -p bcs-api-http -p bcs-config-api -p bcs-http -p bcs-admin
cargo check --manifest-path apps/bcs/Cargo.toml --locked --workspace --all-targets --all-features
(cd apps/bcs && bash scripts/ci/check-config-validation.sh)
(cd apps/bcs && bash scripts/ci/arch-check.sh)
(cd apps/bcs && bash scripts/ci/check-public-api.sh)
```

缺配置正负边界、offline admin、default test state、OAuth routes 必须在最终运行中覆盖。
API 工具缺失或任何基线失败如实记录；必须在同一基线验证归因，不把迁移引起失败叫作基线。

- [x] **7.2 Shell/Python tests、完整解析与复制依赖回归。**

运行 Tasks 0–3 的全部测试及 OAuth orchestration tests，新增行为测试必须接入现有测试
发现/CI self-test 列表；不新设弱 gate。对所有 changed `.sh` 逐个 `bash -n`（一次带
多个文件名只检查第一个文件是不够的），对所有 changed `.py` 使用编译检查。

- [x] **7.3 实例级 smoke，先检查归属再操作。**

不要杀共享端口进程。用此 checkout 的独立 runtime/port，确认没有他人服务后运行：

```bash
./singlebox/singlebox.sh setup bcs
./singlebox/singlebox.sh start bcs
curl --fail http://127.0.0.1:21000/health
./singlebox/singlebox.sh stop bcs
(cd apps/bcs && bash scripts/start_bcs_bots.sh start)
(cd apps/bcs && bash scripts/start_bcs_bots.sh stop)
bash apps/gateway/scripts/test_live_bcs_forwarding.sh
```

以上默认端口命令仅在该端口空闲/本 checkout 拥有时使用，否则设置支持的 `BCS_PORT`
并对应改 health URL。先 unset 两个 aliases 测默认，再仅设置旧 alias 测自定义，
再仅设置新 alias 测自定义；每轮重启两端，不能拿旧签名方证明新 key 可用。
两个 alias 不同时，确认服务启动/stop stub 无副作用；non-local 不注入默认值。

- [x] **7.4 真实 E2E companions 与 coverage gate。**

```bash
bash apps/bcs/scripts/caller_e2e_coverage.sh
bash apps/bcs/scripts/oauth_e2e_coverage.sh
bash apps/bcs/scripts/e2e_coverage.sh
```

独立运行 companions 证明它们不依赖外层 runner 偷渡环境；完整 coverage 再验证
“父 key 已导出 + 隔离实例新 key”的真实路径。只有确认已有本次构建的 instrumented
server 时才能用 `--skip-start`；普通 debug server 不能作为 coverage 前提。
保留所有现有 gate/覆盖分母；缺真实运行环境记为未验证，不是通过。

- [x] **7.5 验证 wire 行为与移除边界。**

复用 `oauth/config_cases.py::reject`、`flows.py` 显式 gateway 场景以及 Gateway live proof，
断言以下矩阵；调用要带合法参数以到达 auth 分支：

| 请求/场景 | 期望 |
| --- | --- |
| 有效 Principal → 受保护 V1 read / `/openapi/v1/auth/user` | 200 / 正确 Human 投影 |
| 错签或无 Principal → 受保护 read | 401，业务未调用 |
| GET `/openapi/v1/auth/url` | gateway-only 时 404 `auth_not_configured` |
| GET `/openapi/v1/auth/callback/github?code=x&state=x` | 同上 |
| POST `/openapi/v1/auth/refresh`、`/logout` | 同上 |
| POST `/openapi/v1/auth/url` | 405（该方法未注册），不要求 `auth_not_configured` |
| 删除临时配置的 `api` 或 `api.auth` 后启动 | required-config 拒绝，不发布路由 |
| 显式 OAuth/mixed + legacy 共存 | 原 lifecycle/CSRF/共享 session key/CAS 断言全部保留 |

结构搜索覆盖所有 crate 与 scripts，而非只查 bootstrap：

```bash
rg -n 'ApiAuthSelection|CompatAuthPrincipalVerifier|auth_user_verifier|build_gateway_principal_verifier_from_process|build_gateway_principal_verifier_from_secret_access' apps/bcs/crates
rg -n 'compat|rollback_modes|api.auth' apps/bcs/scripts/e2e-test/oauth apps/bcs/migrations/README.md apps/bcs/crates/*/*/CONTEXT.md
```

第一组旧符号无活动引用；第二组人工区分负例、历史记录、保留的 legacy 协议，不要求
字面清空所有 `compat`。保留 Gateway protocol verifier 和 resigner 的正例证明未误删。

- [x] **7.6 卫生与证据闭环。**

检查每个修改/新增源文件的实际行数（含未跟踪文件和 Rust），全部不超过 1,000；
拆分任何接近阈值的测试，不能忽略因本次变更触及的原超限文件。检查所有相对链接、
Markdown fence、旧路径引用、`git diff --check` 和 untracked 文档的 whitespace。
在 spec 的验证记录中分开写命令/结果、失败/归因、未执行项、公共 API 迁移、交付状态。
未经用户授权不提交/推送；任务勾选、文档检查或片段自测均不是上线证明。

## 审阅问题到任务的映射

| 审阅项 | 修复位置 |
| --- | --- |
| 隔离随机 key 与父 alias 冲突 | 1.3–1.4、3.1–3.2：专用显式覆盖策略，父环境不改 |
| printed-default 不含 api.auth | 3.3：写配置前补完整显式表，不修改生产 default |
| OAuth compat/rollback 被误排除 | 5.3、7.4–7.5：负例替换、保留其他安全场景 |
| Rust 清理不完整 | 4.2–4.5：完整生产/测试/adapter/legacy-facade 边界 |
| fixture 分类和最终回归缺失 | 5.1–5.4、7.1：实际 secret 注入、分类迁移、清理后全量 |
| Shell 错误被 printf 覆盖；grep 输入错误 | 1.1、2.1：显式退出、here-string、文件级 source |
| mock BCS_DIR 和复制 helper 缺失 | 2.2、2.4：源码相对位置和完整依赖复制 |
| public rollback/schema/context 遗漏 | 6.3：全部当前契约同步，历史记录标明版本 |
| 部署证据与必填边界 | spec §§1–2、4.2：需求方确认 / server preflight / offline parser |
| Gateway 路径、HTTP 方法、Cargo cwd | 2.3、7.5、所有 Cargo 命令 |
| 超限文件 | 0.2–0.3、7.6：机械拆分，无隐含豁免 |
