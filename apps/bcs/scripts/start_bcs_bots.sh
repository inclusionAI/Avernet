#!/bin/bash
# Start BCS and 5 OpenClaw demo bots: CEO, Product, Engineering, Verification, Customer
# 使用 OpenClaw 的 BCN plugin 连接到 BCS

set +x  # Never trace gateway or session credentials.
set -euo pipefail

# ============================================================================
# Configuration
# ============================================================================

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO_ROOT="$(cd "$PROJECT_ROOT/../.." && pwd)"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BOTS_BASE_DIR="$PROJECT_ROOT/bcs_bots_test_dir"
BCS_PORT="${BCS_PORT:-21000}"
BCS_URL="ws://127.0.0.1:${BCS_PORT}/ws/bot"
BCS_API_BASE_URL="${BCS_API_BASE_URL:-http://127.0.0.1:${BCS_PORT}}"
BCS_CONFIG_DIR="${BCS_CONFIG_DIR:-$PROJECT_ROOT/configs}"
BCS_BOTS_DETACHED="${BCS_BOTS_DETACHED:-0}"
BCS_BOT_PORT_AUTO="${BCS_BOT_PORT_AUTO:-0}"
OPENCLAW_MODEL_CONFIG_SOURCE="${OPENCLAW_MODEL_CONFIG_SOURCE:-$HOME/.openclaw/openclaw.json}"
OPENCLAW_PROFILE_ROOT="${OPENCLAW_PROFILE_ROOT:-$HOME}"
OPENCLAW_PROFILE_PREFIX="${OPENCLAW_PROFILE_PREFIX-.openclaw-}"
OPENCLAW_WORKSPACE_ROOT="${OPENCLAW_WORKSPACE_ROOT:-$BOTS_BASE_DIR}"
OPENCLAW_WORKSPACE_LAYOUT="${OPENCLAW_WORKSPACE_LAYOUT:-profile-source}"
OPENCLAW_EXTENSIONS_ROOT="${OPENCLAW_EXTENSIONS_ROOT:-$HOME/.openclaw/extensions}"
OPENCLAW_EXTENSIONS_REPLACE_LINKS="${OPENCLAW_EXTENSIONS_REPLACE_LINKS:-0}"
OPENCLAW_LOG_ROOT="${OPENCLAW_LOG_ROOT:-$BOTS_BASE_DIR/logs}"
FIVE_BOTS_PROFILE_DIR="${FIVE_BOTS_PROFILE_DIR:-$REPO_ROOT/singlebox/agents/5bots_profile}"
OPENCLAW_MODELS_JSON=""
OPENCLAW_AGENT_MODEL_FIELDS_JSON="{}"
if [ -z "${MOLTIS_BCS_CONFIG:-}" ]; then
    if [ -f "$BCS_CONFIG_DIR/bcs-config.toml" ]; then
        MOLTIS_BCS_CONFIG="$BCS_CONFIG_DIR/bcs-config.toml"
    elif [ -f "$BCS_CONFIG_DIR/bcs-config-local.toml" ]; then
        MOLTIS_BCS_CONFIG="$BCS_CONFIG_DIR/bcs-config-local.toml"
    fi
fi
export BCS_API_BASE_URL
export BCS_CONFIG_DIR
export MOLTIS_BCS_CONFIG
BCS_CLI="${BCS_CLI_BIN:-$PROJECT_ROOT/target/debug/bcs-cli}"
BCS_ADMIN="$PROJECT_ROOT/target/debug/bcs-admin"
BCS_BIN="${BCS_BIN:-$PROJECT_ROOT/target/debug/bcs}"
# BCN plugin: source (build monorepo tree) or npm (consume installed package)
BCN_PLUGIN_SOURCE="${BCN_PLUGIN_SOURCE:-source}"
BCN_PLUGIN_VERSION="${BCN_PLUGIN_VERSION:-latest}"
BCN_PLUGIN_SRC_DIR="$PROJECT_ROOT/crates/plugins/openclaw-channel-bcn"
BCN_PLUGIN_PACKAGE_DIR="$BCN_PLUGIN_SRC_DIR/package"
if [ "$BCN_PLUGIN_SOURCE" = "npm" ]; then
    BCN_PLUGIN_LOAD_DIR=""
    for _bcn_cand in \
        "${OPENCLAW_EXTENSIONS_ROOT:-$HOME/.openclaw/extensions}/openclaw-channel-bcn" \
        "$HOME/.openclaw/extensions/openclaw-channel-bcn"; do
        if [ -f "$_bcn_cand/openclaw.plugin.json" ] && [ -f "$_bcn_cand/dist/esm/index.js" ]; then
            BCN_PLUGIN_LOAD_DIR="$_bcn_cand"
            break
        fi
    done
elif [ -f "$BCN_PLUGIN_SRC_DIR/openclaw.plugin.json" ] && [ -f "$BCN_PLUGIN_SRC_DIR/dist/esm/index.js" ]; then
    BCN_PLUGIN_LOAD_DIR="$BCN_PLUGIN_SRC_DIR"
elif [ -f "$BCN_PLUGIN_PACKAGE_DIR/openclaw.plugin.json" ] && [ -f "$BCN_PLUGIN_PACKAGE_DIR/dist/esm/index.js" ]; then
    BCN_PLUGIN_LOAD_DIR="$BCN_PLUGIN_PACKAGE_DIR"
else
    BCN_PLUGIN_LOAD_DIR="$BCN_PLUGIN_SRC_DIR"
fi

LOG_DIR="$OPENCLAW_LOG_ROOT"
BCS_LOG="$LOG_DIR/bcs.log"
BCS_BOT_PORTS_FILE="${BCS_BOT_PORTS_FILE:-$LOG_DIR/bcs_bot_ports.env}"

profile_dir_for() {
    local profile="$1"
    printf '%s/%s%s\n' "$OPENCLAW_PROFILE_ROOT" "$OPENCLAW_PROFILE_PREFIX" "$profile"
}

bcs_session_file_for() {
    local profile="$1"
    printf '%s/.bcs/session.json\n' "$(profile_dir_for "$profile")"
}

session_bot_uuid_for() {
    local profile="$1"
    local session_file
    session_file="$(bcs_session_file_for "$profile")"

    [ -f "$session_file" ] || return 0
    command -v jq >/dev/null 2>&1 || return 0

    jq -r --arg bcs_url "$BCS_URL" '
      if ((.bot_uuid | type) == "string")
        and ((.bot_uuid | length) > 0)
        and ((.token | type) == "string")
        and ((.token | length) > 0)
        and (.bcs_url == $bcs_url)
      then .bot_uuid else empty end
    ' "$session_file" 2>/dev/null | head -n 1
}

workspace_dir_for() {
    local bot_id="$1"
    local profile="$2"
    local profile_source="${3:-$profile}"
    case "$OPENCLAW_WORKSPACE_LAYOUT" in
        profile)
            printf '%s/%s\n' "$OPENCLAW_WORKSPACE_ROOT" "$profile"
            ;;
        profile-source)
            printf '%s/%s/workspace\n' "$OPENCLAW_WORKSPACE_ROOT" "$profile_source"
            ;;
        *)
            printf '%s/%s/workspace\n' "$OPENCLAW_WORKSPACE_ROOT" "$bot_id"
            ;;
    esac
}

# ============================================================================
# Bot Configurations - 基于「一个人 + 一支队」5 bot profile
# ============================================================================

# Bot 1: CEO
BOT1_ID="CEO"
BOT1_NAME="CEO"
BOT1_PROFILE="ceo"
BOT1_PORT="${BOT1_PORT:-30001}"
BOT1_PROFILE_SOURCE="ceo"
BOT1_SUMMARY="CEO，团队总控 Bot，负责把 Chairman 的模糊目标压缩成清晰任务，用第一性原理识别关键约束，调度产品、研发、验证、客服协作，并在冲突中做最终取舍和推进闭环"
BOT1_DOMAINS="strategy,execution,first-principles,orchestration,leadership,resource-allocation,tradeoff,team-coordination,decision-making"
BOT1_SKILLS="goal-framing,first-principles-analysis,task-decomposition,priority-ranking,agent-routing,resource-allocation,risk-framing,tradeoff-analysis,decision-escalation,execution-followup"
BOT1_SCOPES="production"

# Bot 2: Product
BOT2_ID="产品经理"
BOT2_NAME="产品经理"
BOT2_PROFILE="product-manager"
BOT2_PORT="${BOT2_PORT:-30011}"
BOT2_PROFILE_SOURCE="product-manager"
BOT2_SUMMARY="产品经理，产品判断 Bot，负责从用户场景和体验闭环出发定义需求，识别真正痛点，裁剪功能范围，明确不做什么，并把产品判断转成研发和验证可执行的验收标准"
BOT2_DOMAINS="product,user-experience,requirement,prioritization,prd,scope,design-quality,user-value,acceptance-criteria"
BOT2_SKILLS="product-judgment,user-scenario-framing,requirement-clarification,scope-pruning,mvp-definition,ux-review,copy-review,acceptance-criteria-design,non-goal-definition,product-risk-review"
BOT2_SCOPES="production"

# Bot 3: Engineering
BOT3_ID="研发"
BOT3_NAME="研发"
BOT3_PROFILE="engineering"
BOT3_PORT="${BOT3_PORT:-30021}"
BOT3_PROFILE_SOURCE="engineering"
BOT3_SUMMARY="研发，工程实现 Bot，负责把产品目标落到真实代码和系统边界上，评估架构影响、实现复杂度、技术风险和维护成本，优先选择简单、可测试、可演进的工程路径"
BOT3_DOMAINS="engineering,architecture,code,maintainability,implementation,technical-design,code-quality,system-boundary,technical-debt"
BOT3_SKILLS="implementation-planning,architecture-review,code-review,technical-risk-analysis,complexity-control,dependency-analysis,contract-impact-review,testability-review,debugging-plan,maintainability-assessment"
BOT3_SCOPES="production"

# Bot 4: Verification
BOT4_ID="验证"
BOT4_NAME="验证"
BOT4_PROFILE="verification"
BOT4_PORT="${BOT4_PORT:-30031}"
BOT4_PROFILE_SOURCE="verification"
BOT4_SUMMARY="验证，质量验证 Bot，负责把团队结论转成可证伪假设，设计测试、寻找反例、检查边界条件，区分已验证和未验证内容，并在发布或承诺前给出证据化质量门禁"
BOT4_DOMAINS="verification,testing,evidence,quality,edge-case,regression,acceptance,quality-gate,risk-classification"
BOT4_SKILLS="test-design,edge-case-analysis,counterexample-search,evidence-review,quality-gate,regression-risk-review,acceptance-validation,log-evidence-analysis,coverage-gap-analysis,release-readiness-check"
BOT4_SCOPES="production"

# Bot 5: Customer
BOT5_ID="客服"
BOT5_NAME="客服"
BOT5_PROFILE="customer-service"
BOT5_PORT="${BOT5_PORT:-30041}"
BOT5_PROFILE_SOURCE="customer-service"
BOT5_SUMMARY="客服，客户服务 Bot，负责接住用户现场问题和情绪，整理诉求、影响范围、复现线索和承诺风险，把用户反馈转成产品、研发、验证可处理的输入，并推动服务补救和回访闭环"
BOT5_DOMAINS="customer-service,feedback,support,service-recovery,user-voice,incident-intake,complaint-handling,followup,escalation"
BOT5_SKILLS="customer-intake,issue-triage,service-recovery,feedback-synthesis,user-voice-summarization,impact-assessment,commitment-tracking,escalation,followup-planning,external-response-drafting"
BOT5_SCOPES="production"

# Fixed gateway tokens for each bot
BOT1_GATEWAY_TOKEN="ceo_test_token"
BOT2_GATEWAY_TOKEN="product_manager_test_token"
BOT3_GATEWAY_TOKEN="engineering_test_token"
BOT4_GATEWAY_TOKEN="verification_test_token"
BOT5_GATEWAY_TOKEN="customer_service_test_token"

BOT_PROFILE_FILES=(
    "SOUL.md"
    "AGENTS.md"
    "IDENTITY.md"
    "USER.md"
    "TOOLS.md"
    "HEARTBEAT.md"
    "MEMORY.md"
    "BOOTSTRAP.md"
    "OKR.md"
    "OUTPUT.md"
    "RULES.md"
    "SAFETY.md"
    "KNOWLEDGE.md"
)

BCS_PID=""
BOT1_PID=""
BOT2_PID=""
BOT3_PID=""
BOT4_PID=""
BOT5_PID=""

# ============================================================================
# Colors
# ============================================================================

if [ -t 1 ] && [ -z "${NO_COLOR:-}" ]; then
    GREEN='\033[0;32m'
    RED='\033[0;31m'
    YELLOW='\033[1;33m'
    CYAN='\033[0;36m'
    NC='\033[0m'
else
    GREEN=''
    RED=''
    YELLOW=''
    CYAN=''
    NC=''
fi

pass() { echo -e "  ${GREEN}✓${NC} $1"; }
fail() { echo -e "  ${RED}✗${NC} $1"; }
info() { echo -e "  ${CYAN}→${NC} $1"; }
warn() { echo -e "  ${YELLOW}⚠${NC} $1"; }

singlebox_cmd() {
    local action="$1"
    local target="$2"
    echo "./singlebox/singlebox.sh ${action} ${target}"
}

bot_reset_hint() {
    if [ -n "${SINGLEBOX_COMMAND:-}" ]; then
        if [ -n "${BOTS_PROFILE_DIR:-}" ]; then
            echo "$(singlebox_cmd clean bcs_bots) --profile-dir ${BOTS_PROFILE_DIR}"
        else
            singlebox_cmd clean bcs_bots
        fi
    else
        echo "./apps/bcs/scripts/start_bcs_bots.sh reset-bots (together with resetting this stack's BCS database)"
    fi
}

health_ready() {
    local port="$1"
    curl --noproxy '*' --connect-timeout 1 --max-time 2 -s "http://127.0.0.1:${port}/health" > /dev/null 2>&1
}

require_lsof_for_cleanup() {
    if ! command -v lsof >/dev/null 2>&1; then
        fail "lsof is required to verify stopped services before $1"
        return 1
    fi
}

_tcp_port_has_kernel_listener() {
    local port="$1" hex_port file
    printf -v hex_port '%04X' "$port"
    if [ -e /proc/net/tcp ] || [ -e /proc/net/tcp6 ]; then
        local readable=0
        for file in /proc/net/tcp /proc/net/tcp6; do
            [ -e "$file" ] || continue
            [ -r "$file" ] || return 2
            readable=1
            if grep -qE "^[[:space:]]*[0-9]+:[[:space:]]*[0-9A-Fa-f]+:${hex_port}[[:space:]]+[0-9A-Fa-f]+:[0-9A-Fa-f]+[[:space:]]+0A([[:space:]]|$)" "$file" 2>/dev/null; then
                return 0
            fi
        done
        [ "$readable" -eq 1 ] && return 1
        return 2
    fi
    if [ "$(uname -s)" = Darwin ] && command -v netstat >/dev/null 2>&1; then
        local ns_out=""
        ns_out="$(netstat -an -p tcp 2>/dev/null)" || return 2
        if printf '%s\n' "$ns_out" | grep -Eq "[.:]${port}[[:space:]].*[[:space:]]LISTEN([[:space:]]|$)"; then
            return 0
        fi
        return 1
    fi
    return 2
}

# Tri-state listener probe:
#   rc=0: one or more listeners found (PIDs written to stdout)
#   rc=1: confirmed no listener on this port
#   rc=2: probe failed (invalid port, lsof missing, lsof error, or kernel mismatch)
port_pids() {
    local port="$1" pids="" rc=0 err_file="" err_msg="" kernel_rc=0
    case "$port" in
        ''|*[!0-9]*)
            fail "Invalid port for listener probe: $port" >&2
            return 2
            ;;
    esac
    if [ "$port" -lt 1 ] || [ "$port" -gt 65535 ]; then
        fail "Port out of range (1..65535) for listener probe: $port" >&2
        return 2
    fi
    if ! command -v lsof >/dev/null 2>&1; then
        fail "lsof is required to probe port $port" >&2
        return 2
    fi
    err_file="$(mktemp "${TMPDIR:-/tmp}/lsof-probe.XXXXXX" 2>/dev/null)" || {
        fail "Failed to create temporary file while probing port $port" >&2
        return 2
    }
    pids="$(lsof -w -nP -tiTCP:"$port" -sTCP:LISTEN 2>"$err_file")" || rc=$?
    err_msg="$(cat "$err_file" 2>/dev/null || true)"
    rm -f -- "$err_file"
    if [ "$rc" -eq 0 ] && [ -n "$pids" ]; then
        printf '%s\n' "$pids"
        return 0
    fi
    if [ "$rc" -eq 1 ] && [ -z "$pids" ]; then
        if [ -n "$err_msg" ]; then
            fail "Failed to probe listening processes on port $port (lsof stderr: $err_msg)" >&2
            return 2
        fi
        _tcp_port_has_kernel_listener "$port" || kernel_rc=$?
        if [ "$kernel_rc" -eq 0 ]; then
            fail "Failed to probe listening processes on port $port: lsof reported no listener, but kernel TCP table still shows a listener" >&2
            return 2
        fi
        return 1
    fi
    fail "Failed to probe listening processes on port $port (lsof exit=$rc${err_msg:+; $err_msg})" >&2
    return 2
}

# Tri-state port occupancy check:
#   rc=0: listening (occupied)
#   rc=1: confirmed free (no listener)
#   rc=2: probe failed
port_is_occupied() {
    local rc=0
    port_pids "$1" >/dev/null || rc=$?
    return "$rc"
}

require_port_free_for_cleanup() {
    local port="$1" label="$2" action="$3" probe_rc=0
    port_is_occupied "$port" || probe_rc=$?
    if [ "$probe_rc" -eq 1 ]; then
        return 0
    elif [ "$probe_rc" -eq 0 ]; then
        fail "$label port $port is still occupied after stop; refusing to $action"
        return 1
    else
        fail "Cannot confirm $label port $port is stopped (probe exit=$probe_rc); refusing to $action"
        return 1
    fi
}

saved_gateway_port_for() {
    local profile="$1" config_file raw=""
    config_file="$(profile_dir_for "$profile")/openclaw.json"
    [ -e "$config_file" ] || [ -L "$config_file" ] || return 0
    if [ ! -f "$config_file" ] || [ -L "$config_file" ]; then
        fail "Refusing to read non-regular OpenClaw config: $config_file" >&2
        return 1
    fi
    if ! command -v jq >/dev/null 2>&1; then
        fail "jq is required to inspect persisted gateway port in $config_file" >&2
        return 1
    fi
    if ! raw="$(jq -s -r '
        if length != 1 or (.[0] | type != "object") then
            error("not a single JSON object")
        else
            .[0]
            | if (has("gateway") | not) or .gateway == null then
                ""
              elif (.gateway | type != "object") then
                error("gateway is not an object")
              elif (.gateway | has("port") | not) or .gateway.port == null then
                ""
              elif (.gateway.port | type != "number") or (.gateway.port != (.gateway.port | floor)) then
                error("gateway.port is not an integer")
              else
                (.gateway.port | tostring)
              end
        end
    ' "$config_file" 2>/dev/null)"; then
        fail "Refusing to proceed with empty, unreadable, or corrupted OpenClaw config: $config_file" >&2
        return 1
    fi
    [ -n "$raw" ] || return 0
    case "$raw" in
        ''|*[!0-9]*)
            fail "Invalid saved gateway port in $config_file: $raw" >&2
            return 1
            ;;
    esac
    if [ "$raw" -lt 1 ] || [ "$raw" -gt 65535 ]; then
        fail "Saved gateway port out of range (1..65535) in $config_file: $raw" >&2
        return 1
    fi
    printf '%s\n' "$raw"
}

bcs_cmd_pattern() {
    local bin_name escaped
    bin_name="${BCS_BIN:-bcs}"
    bin_name="${bin_name##*/}"
    if [ -n "$bin_name" ] && [ "$bin_name" != "bcs" ]; then
        escaped="$(printf '%s' "$bin_name" | sed 's/[.[\\*^$()+?{|]/\\&/g')"
        printf '^[[:space:]]*([^[:space:]]*/)?(bcs|%s)([[:space:]]|$)\n' "$escaped"
    else
        printf '^[[:space:]]*([^[:space:]]*/)?bcs([[:space:]]|$)\n'
    fi
}

source "$SCRIPT_DIR/bcs_bots/openclaw_process.sh" || exit $?

port_already_assigned() {
    case " ${_ASSIGNED_BOT_PORTS:-} " in
        *" $1 "*) return 0 ;;
        *) return 1 ;;
    esac
}

source "$SCRIPT_DIR/bcs_bots/config_checks.sh" || exit $?

process_cwd() {
    local pid="$1"
    lsof -a -p "$pid" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p' | head -1
}

process_command() {
    local pid="$1"
    ps -p "$pid" -o command= 2>/dev/null || true
}

path_is_under_dir() {
    local path="$1"
    local dir="$2"
    case "$path" in
        "$dir"|"$dir"/*)
            return 0
            ;;
        *)
            return 1
            ;;
    esac
}

describe_process() {
    local pid="$1"
    local cwd
    local command
    cwd="$(process_cwd "$pid")"
    command="$(process_command "$pid")"
    echo "PID ${pid}, cwd=${cwd:-unknown}, command=${command:-unknown}"
}

terminate_process() {
    local pid="$1"
    local label="$2"
    local waited=0

    if ! kill -0 "$pid" 2>/dev/null; then
        return 0
    fi

    info "Stopping $label ($(describe_process "$pid"))"
    kill "$pid" 2>/dev/null || true
    while [ "$waited" -lt 5 ]; do
        if ! kill -0 "$pid" 2>/dev/null; then
            return 0
        fi
        sleep 1
        waited=$((waited + 1))
    done

    if kill -0 "$pid" 2>/dev/null; then
        warn "$label did not exit after SIGTERM; force killing PID $pid"
        kill -9 "$pid" 2>/dev/null || true
    fi
}

stop_pid_if_owned() {
    local pid="$1"
    local label="$2"
    local cmd_pattern="${3:-}" profile_dir="${4:-}"
    local cwd command

    if [ -z "$pid" ] || ! kill -0 "$pid" 2>/dev/null; then
        return 0
    fi

    cwd="$(process_cwd "$pid")"
    if [ -z "$cwd" ]; then
        warn "Skipping $label PID $pid: cannot verify process cwd"
        return 1
    fi

    if ! path_is_under_dir "$cwd" "$REPO_ROOT"; then
        warn "Skipping $label PID $pid: process is outside current checkout (cwd=$cwd)"
        return 1
    fi

    if [ -n "$cmd_pattern" ]; then
        command="$(process_command "$pid")"
        if [ -n "$profile_dir" ]; then
            if ! [[ "$command" =~ $cmd_pattern ]] && ! openclaw_gateway_title_matches "$command"; then
                warn "Skipping $label PID $pid: command does not match expected service (${command:-unknown})"
                return 1
            fi
            if ! openclaw_process_matches_state_dir "$pid" "$profile_dir"; then
                warn "Skipping $label PID $pid: command does not match expected service (${command:-unknown}; OPENCLAW_STATE_DIR does not match ${profile_dir})"
                return 1
            fi
        elif ! [[ "$command" =~ $cmd_pattern ]]; then
            warn "Skipping $label PID $pid: command does not match expected service (${command:-unknown})"
            return 1
        fi
    fi

    terminate_process "$pid" "$label"
    return 0
}

stop_port_if_owned() {
    local port="$1"
    local label="$2"
    local cmd_pattern="${3:-}"
    local profile_dir="${4:-}"
    local policy="${5:-strict}"
    local pids=""
    local pid
    local probe_rc=0
    local stop_rc=0

    pids="$(port_pids "$port")" || probe_rc=$?
    if [ "$probe_rc" -eq 1 ]; then
        return 0
    fi
    if [ "$probe_rc" -ne 0 ]; then
        return 1
    fi
    for pid in $pids; do
        stop_pid_if_owned "$pid" "$label on port $port" "$cmd_pattern" "$profile_dir" || stop_rc=1
    done
    [ "$policy" = strict ] || return 0
    return "$stop_rc"
}

source "$SCRIPT_DIR/bcs_bots/model_config.sh" || exit $?

effective_server_env() {
    echo "${SERVER_ENV:-${BCS_SERVER_ENV:-local}}"
}

should_onboard_after_start() {
    case "${RUN_ONBOARD_AFTER_START:-auto}" in
        1|true|yes|on)
            return 0
            ;;
        0|false|no|off)
            return 1
            ;;
        auto|"")
            return 0
            ;;
        *)
            fail "Invalid RUN_ONBOARD_AFTER_START: ${RUN_ONBOARD_AFTER_START}"
            fail "Valid values: auto, 1, 0"
            exit 1
            ;;
    esac
}

# ============================================================================
# Cleanup
# ============================================================================

cleanup() {
    echo ""
    info "Cleaning up..."
    [ -n "$BOT1_PID" ] && kill "$BOT1_PID" 2>/dev/null || true
    [ -n "$BOT2_PID" ] && kill "$BOT2_PID" 2>/dev/null || true
    [ -n "$BOT3_PID" ] && kill "$BOT3_PID" 2>/dev/null || true
    [ -n "$BOT4_PID" ] && kill "$BOT4_PID" 2>/dev/null || true
    [ -n "$BOT5_PID" ] && kill "$BOT5_PID" 2>/dev/null || true
    [ -n "$BCS_PID" ] && kill "$BCS_PID" 2>/dev/null || true
    sleep 1
    [ -n "$BOT1_PID" ] && kill -9 "$BOT1_PID" 2>/dev/null || true
    [ -n "$BOT2_PID" ] && kill -9 "$BOT2_PID" 2>/dev/null || true
    [ -n "$BOT3_PID" ] && kill -9 "$BOT3_PID" 2>/dev/null || true
    [ -n "$BOT4_PID" ] && kill -9 "$BOT4_PID" 2>/dev/null || true
    [ -n "$BOT5_PID" ] && kill -9 "$BOT5_PID" 2>/dev/null || true
    [ -n "$BCS_PID" ] && kill -9 "$BCS_PID" 2>/dev/null || true
}

# ============================================================================
# Copy business skills to bot workspace
# ============================================================================

source "$SCRIPT_DIR/bcs_bots/profiles.sh" || exit $?

# ============================================================================
# Start BCS Server
# ============================================================================

source "$SCRIPT_DIR/local_principal_env.sh" || exit $?
source "$SCRIPT_DIR/bcs_bots/runtime.sh" || exit $?


# ============================================================================
# Bot Onboarding
# ============================================================================

#==============================================================================
# Trusted-registration seeding helper: seeds the local 5bot ownership
# through the GET /register/token -> POST /register chain so the mock
# story human controls these bots (see the helper file for details).
source "$SCRIPT_DIR/bots_trusted_seed.sh" || exit $?


# ============================================================================
# BCN Plugin
# ============================================================================

source "$SCRIPT_DIR/bcs_bots/plugin.sh" || exit $?

# ============================================================================
# Check Prerequisites
# ============================================================================

check_prerequisites() {
    info "Checking prerequisites..."

    if [ "${START_BOTS_ONLY:-0}" != "1" ]; then
        # Check BCS binary
        if [ ! -f "$BCS_BIN" ]; then
            fail "BCS binary not found: $BCS_BIN"
            info "Run: cargo build --package bcs"
            return 1
        fi
        pass "BCS binary found"
    fi

    # Check BCS CLI
    if [ ! -f "$BCS_CLI" ]; then
        fail "BCS CLI not found: $BCS_CLI"
        info "Run: cargo build --package bcs-cli"
        return 1
    fi
    pass "BCS CLI found"

    if [ "${START_BOTS_ONLY:-0}" != "1" ]; then
        # Check BCS Admin
        if [ ! -f "$BCS_ADMIN" ]; then
            fail "BCS Admin not found: $BCS_ADMIN"
            info "Run: cargo build --package bcs-admin"
            return 1
        fi
        pass "BCS Admin found"
    fi

    # Check openclaw command
    if ! command -v openclaw &> /dev/null; then
        fail "openclaw command not found"
        info "Install openclaw first"
        return 1
    fi
    pass "openclaw command found"

    # jq is used to safely copy only model-related JSON fields from the user's
    # local OpenClaw config into isolated 5bot profiles.
    if ! command -v jq &> /dev/null; then
        fail "jq command not found"
        info "Install jq before running the 5bot stack"
        return 1
    fi
    pass "jq command found"

    # Check BCN plugin
    if [ -z "$BCN_PLUGIN_LOAD_DIR" ]; then
        fail "BCN plugin (npm mode) not installed under extensions root; run singlebox setup first"
        return 1
    fi
    if [ ! -d "$BCN_PLUGIN_SRC_DIR" ]; then
        fail "BCN plugin source not found: $BCN_PLUGIN_SRC_DIR"
        return 1
    fi
    if [ ! -f "$BCN_PLUGIN_LOAD_DIR/openclaw.plugin.json" ]; then
        fail "BCN plugin manifest not found: $BCN_PLUGIN_LOAD_DIR/openclaw.plugin.json"
        return 1
    fi
    if [ ! -f "$BCN_PLUGIN_LOAD_DIR/dist/esm/index.js" ]; then
        warn "BCN plugin build output not found, will build in setup phase"
    else
        pass "BCN plugin build output found"
    fi
    pass "BCN plugin found: $BCN_PLUGIN_LOAD_DIR"

    local occupied=false
    for bot_info in "$BOT1_ID:$BOT1_PROFILE:$BOT1_PORT:$BOT1_PROFILE_SOURCE" \
                    "$BOT2_ID:$BOT2_PROFILE:$BOT2_PORT:$BOT2_PROFILE_SOURCE" \
                    "$BOT3_ID:$BOT3_PROFILE:$BOT3_PORT:$BOT3_PROFILE_SOURCE" \
                    "$BOT4_ID:$BOT4_PROFILE:$BOT4_PORT:$BOT4_PROFILE_SOURCE" \
                    "$BOT5_ID:$BOT5_PROFILE:$BOT5_PORT:$BOT5_PROFILE_SOURCE"; do
        local bot_id="${bot_info%%:*}"
        local rest="${bot_info#*:}"
        local profile
        profile="${rest%%:*}"
        rest="${rest#*:}"
        local port="${rest%%:*}"
        local profile_source="${rest#*:}"
        local pids="" probe_rc=0
        pids="$(port_pids "$port")" || probe_rc=$?
        if [ "$probe_rc" -gt 1 ]; then
            return 1
        fi
        if [ "$probe_rc" -eq 0 ] && [ -n "$pids" ]; then
            if bot_runtime_matches_local "$bot_id" "$profile" "$port" "$profile_source"; then
                pass "$bot_id port $port already has matching local OpenClaw runtime; will reuse it"
            else
                fail "$bot_id port $port is already in use by a non-matching process (PID: $(echo "$pids" | tr '\n' ' ' | xargs))"
                occupied=true
            fi
        fi
    done
    if [ "$occupied" = true ]; then
        info "Only existing OpenClaw bot processes whose port, profile, workspace, BCS URL, and plugin path match this local stack are reused."
        info "Stop the unrelated process, or set BCS_BOT_PORT_AUTO=1 to choose available bot gateway ports automatically."
        return 1
    fi

    local profile_mismatch=false
    for bot_info in "$BOT1_ID:$BOT1_PROFILE:$BOT1_PORT:$BOT1_PROFILE_SOURCE" \
                    "$BOT2_ID:$BOT2_PROFILE:$BOT2_PORT:$BOT2_PROFILE_SOURCE" \
                    "$BOT3_ID:$BOT3_PROFILE:$BOT3_PORT:$BOT3_PROFILE_SOURCE" \
                    "$BOT4_ID:$BOT4_PROFILE:$BOT4_PORT:$BOT4_PROFILE_SOURCE" \
                    "$BOT5_ID:$BOT5_PROFILE:$BOT5_PORT:$BOT5_PROFILE_SOURCE"; do
        local bot_id="${bot_info%%:*}"
        local rest="${bot_info#*:}"
        local profile
        profile="${rest%%:*}"
        rest="${rest#*:}"
        local port="${rest%%:*}"
        local profile_source="${rest#*:}"
        local profile_dir
        profile_dir="$(profile_dir_for "$profile")"
        check_existing_bot_session "$profile" || return 1
        if [ -f "$profile_dir/openclaw.json" ] && ! bot_config_matches_local "$bot_id" "$profile" "$port" "$profile_source"; then
            if bot_config_base_matches_local "$bot_id" "$profile" "$port" "$profile_source"; then
                info "$bot_id profile will be refreshed with current BCN plugin path or BCS session bot identity: $profile_dir"
            else
                fail "$bot_id profile exists but does not match this singlebox local stack: $profile_dir"
                info "Expected port=$port, BCS URL=$BCS_URL, workspace=$(workspace_dir_for "$bot_id" "$profile" "$profile_source")"
                info "Use matching local settings or choose an isolated standalone root."
                profile_mismatch=true
            fi
        fi
    done
    if [ "$profile_mismatch" = true ]; then
        return 1
    fi

    return 0
}

# Detached launch workers own only gateways created by this attempt. Reused
# gateways never enter the shell job table and are not rolled back on failure.
start_detached_bots_parallel() {
    local temp_dir
    temp_dir="$(mktemp -d)" || return 1
    local spec bot_id profile port profile_source i rc=0 status
    trap 'exit 143' TERM
    trap 'exit 130' INT
    trap 'cleanup_detached_bot_workers' EXIT
    _detached_bot_temp="$temp_dir"
    _detached_bot_workers=()
    for i in "${!bot_start_specs[@]}"; do
        spec="${bot_start_specs[$i]}"
        IFS=':' read -r bot_id profile port profile_source <<< "$spec"
        (
            set -m
            trap 'exit 143' TERM
            trap 'exit 130' INT
            trap 'owned=$(jobs -pr); for p in $owned; do terminate_detached_process_group "$p"; done; [ -z "$owned" ] || wait $owned 2>/dev/null || true' EXIT
            status=0
            start_openclaw "$bot_id" "$profile" "$port" "$LOG_DIR/${bot_id}.log" "$profile_source" > "$temp_dir/$i.pid" || status=$?
            jobs -pr > "$temp_dir/$i.owned"
            if [ "$status" -eq 0 ]; then
                trap - EXIT
            fi
            exit "$status"
        ) > "$temp_dir/$i.log" 2>&1 &
        _detached_bot_workers+=("$!")
    done
    # Reap every worker, even after a sibling fails, then replay in bot order.
    for i in "${!_detached_bot_workers[@]}"; do
        status=0
        wait "${_detached_bot_workers[$i]}" || status=$?
        cat "$temp_dir/$i.log"
        if [ "$status" -ne 0 ]; then
            fail "${bot_start_specs[$i]} start failed (exit=$status)"
            rc=1
        fi
        printf -v "BOT$((i + 1))_PID" '%s' "$(cat "$temp_dir/$i.pid" 2>/dev/null)"
    done
    if [ "$rc" -eq 0 ]; then
        trap - EXIT INT TERM
        rm -rf "$temp_dir"
        _detached_bot_temp=""
    else
        cleanup_detached_bot_workers
        trap - EXIT INT TERM
    fi
    return "$rc"
}

terminate_detached_process_group() {
    local root_pid="$1"
    [ -n "$root_pid" ] || return 0
    local self_pgid pid_pgid target_pgid="" desc_pids="" pid attempt alive
    self_pgid="$({ ps -o pgid= -p "$$" 2>/dev/null || true; } | tr -d ' ')"
    pid_pgid="$({ ps -o pgid= -p "$root_pid" 2>/dev/null || true; } | tr -d ' ')"
    if [ -n "$pid_pgid" ] && [ "$pid_pgid" != "$self_pgid" ]; then
        target_pgid="$pid_pgid"
    elif [ "$root_pid" != "$self_pgid" ]; then
        # Under `set -m`, the launcher's PID is also its process group ID even
        # if the launcher itself already exited after respawning a child.
        target_pgid="$root_pid"
    fi
    desc_pids="$({ ps -eo pid=,ppid= 2>/dev/null || true; } | awk -v root="$root_pid" '
        { children[$2] = children[$2] " " $1 }
        END {
            n = 1; queue[1] = root
            for (i = 1; i <= n; i++) {
                p = queue[i]
                print p
                split(children[p], arr, " ")
                for (j in arr) {
                    if (arr[j] != "") queue[++n] = arr[j]
                }
            }
        }
    ')"
    if [ -n "$target_pgid" ]; then
        kill -TERM -- "-$target_pgid" 2>/dev/null || true
    fi
    for pid in $desc_pids; do
        kill -TERM "$pid" 2>/dev/null || true
    done
    for attempt in 1 2 3 4 5 6 7 8 9 10; do
        alive=0
        if [ -n "$target_pgid" ] && kill -0 -- "-$target_pgid" 2>/dev/null; then
            alive=1
        else
            for pid in $desc_pids; do
                if kill -0 "$pid" 2>/dev/null; then
                    alive=1
                    break
                fi
            done
        fi
        [ "$alive" -eq 0 ] && break
        sleep 0.05
    done
    if [ -n "$target_pgid" ]; then
        kill -KILL -- "-$target_pgid" 2>/dev/null || true
    fi
    for pid in $desc_pids; do
        kill -KILL "$pid" 2>/dev/null || true
    done
}

cleanup_detached_bot_workers() {
    local pid file
    for pid in "${_detached_bot_workers[@]}"; do
        kill -TERM "$pid" 2>/dev/null || true
    done
    for pid in "${_detached_bot_workers[@]}"; do
        wait "$pid" 2>/dev/null || true
    done
    for file in "$_detached_bot_temp"/*.owned; do
        [ -f "$file" ] || continue
        while read -r pid; do
            [ -n "$pid" ] || continue
            terminate_detached_process_group "$pid"
        done < "$file"
    done
    # When invoked as a full stack launcher, also stop the BCS server this
    # attempt created. Reused servers and start-bots have no owned BCS_PID.
    if [ -n "${BCS_PID:-}" ]; then
        terminate_detached_process_group "$BCS_PID"
        wait "$BCS_PID" 2>/dev/null || true
    fi
    rm -rf "$_detached_bot_temp"
    _detached_bot_temp=""
}

# ============================================================================
# Main
# ============================================================================

case "${1:-start}" in
    start)
        if [ "$BCS_BOTS_DETACHED" != "1" ]; then
            trap cleanup EXIT INT TERM
        fi

        # Resolve the paired Principal signing keys BEFORE any persisted
        # state is touched: a conflict detected after `assign_bot_ports` would
        # still rewrite `ports.env` with this failed launch's assignment, and
        # the plugin link / bot profiles are rewritten below. Non-local
        # branches must not inject the dev placeholder, so gate the resolver
        # on the local launcher path (start_bcs re-resolves defensively
        # before its stop-port step).
        if [ "$(effective_server_env)" = "local" ]; then
            bcs_resolve_local_principal_env || exit $?
        fi

        # Re-verify tools before any persisted state: missing prerequisites
        # must not rewrite `ports.env` or overwrite bot workspace files with
        # fresh templates even when preservation mode is requested.
        check_prerequisites || exit 1

        if [ "$BCS_BOT_PORT_AUTO" = "1" ]; then
            load_bot_ports
            assign_bot_ports
        fi

        info "Setting up environment..."

        # Link BCN plugin to system extensions
        link_bcn_plugin

        info "Preserving existing bot profile and workspace files"
        mkdir -p "$LOG_DIR"

        prepare_openclaw_model_config

        # Setup Bot 1: CEO
        setup_profile_dir "$BOT1_ID" "$BOT1_PROFILE" "$BOT1_PORT" \
            "$BOT1_SUMMARY" "$BOT1_DOMAINS" "$BOT1_SKILLS" "$BOT1_SCOPES" \
            "" \
            "" \
            "" \
            "$BOT1_GATEWAY_TOKEN" \
            "" \
            "$BOT1_PROFILE_SOURCE"

        # Setup Bot 2: Product
        setup_profile_dir "$BOT2_ID" "$BOT2_PROFILE" "$BOT2_PORT" \
            "$BOT2_SUMMARY" "$BOT2_DOMAINS" "$BOT2_SKILLS" "$BOT2_SCOPES" \
            "" \
            "" \
            "" \
            "$BOT2_GATEWAY_TOKEN" \
            "" \
            "$BOT2_PROFILE_SOURCE"

        # Setup Bot 3: Engineering
        setup_profile_dir "$BOT3_ID" "$BOT3_PROFILE" "$BOT3_PORT" \
            "$BOT3_SUMMARY" "$BOT3_DOMAINS" "$BOT3_SKILLS" "$BOT3_SCOPES" \
            "" \
            "" \
            "" \
            "$BOT3_GATEWAY_TOKEN" \
            "" \
            "$BOT3_PROFILE_SOURCE"

        # Setup Bot 4: Verification
        setup_profile_dir "$BOT4_ID" "$BOT4_PROFILE" "$BOT4_PORT" \
            "$BOT4_SUMMARY" "$BOT4_DOMAINS" "$BOT4_SKILLS" "$BOT4_SCOPES" \
            "" \
            "" \
            "" \
            "$BOT4_GATEWAY_TOKEN" \
            "" \
            "$BOT4_PROFILE_SOURCE"

        # Setup Bot 5: Customer
        setup_profile_dir "$BOT5_ID" "$BOT5_PROFILE" "$BOT5_PORT" \
            "$BOT5_SUMMARY" "$BOT5_DOMAINS" "$BOT5_SKILLS" "$BOT5_SCOPES" \
            "" \
            "" \
            "" \
            "$BOT5_GATEWAY_TOKEN" \
            "" \
            "$BOT5_PROFILE_SOURCE"

        if [ "${START_BOTS_ONLY:-0}" = "1" ]; then
            ensure_existing_bcs || exit 1
        else
            echo ""
            info "Starting BCS server..."
            start_bcs || exit 1
        fi

        if [ "${BCS_TRUSTED_SEED_BOTS:-1}" = "1" ]; then
            seed_trusted_registrations || exit 1
        else
            warn "BCS_TRUSTED_SEED_BOTS=0: skipping trusted registration seeding;"
            warn "bots will stay human-unowned and Human->Bot story ops will 403"
        fi

        echo ""
        if [ "$BCS_BOTS_DETACHED" = "1" ]; then
            info "Starting OpenClaw bots (parallel, detached)..."
        else
            info "Starting OpenClaw bots (parallel)..."
        fi

        bot_start_specs=(
            "$BOT1_ID:$BOT1_PROFILE:$BOT1_PORT:$BOT1_PROFILE_SOURCE"
            "$BOT2_ID:$BOT2_PROFILE:$BOT2_PORT:$BOT2_PROFILE_SOURCE"
            "$BOT3_ID:$BOT3_PROFILE:$BOT3_PORT:$BOT3_PROFILE_SOURCE"
            "$BOT4_ID:$BOT4_PROFILE:$BOT4_PORT:$BOT4_PROFILE_SOURCE"
            "$BOT5_ID:$BOT5_PROFILE:$BOT5_PORT:$BOT5_PROFILE_SOURCE"
        )

        if [ "$BCS_BOTS_DETACHED" = "1" ]; then
            start_detached_bots_parallel || exit 1
        else
            # Start all bots in parallel; each start_openclaw waits for its own
            # health check before returning, so they all progress concurrently.
            # We use temp files to capture the PID each sub-shell echoes to stdout
            # (since $(...) would serialize the calls).
            _bot_start_pids=()
            _bot_pid_files=()
            for spec in "${bot_start_specs[@]}"; do
                IFS=':' read -r bot_id profile port profile_source <<< "$spec"
                _pid_file=$(mktemp)
                _bot_pid_files+=("$_pid_file")
                start_openclaw "$bot_id" "$profile" "$port" "$LOG_DIR/${bot_id}.log" "$profile_source" > "$_pid_file" &
                _bot_start_pids+=($!)
            done

            _start_failed=0
            for i in "${!_bot_start_pids[@]}"; do
                if ! wait "${_bot_start_pids[$i]}"; then
                    _start_failed=$((_start_failed + 1))
                fi
            done

            if [ "$_start_failed" -gt 0 ]; then
                fail "$_start_failed bot(s) failed to start"
                exit 1
            fi

            # Read captured PIDs into the global variables (for cleanup)
            BOT1_PID=$(cat "${_bot_pid_files[0]}" 2>/dev/null | tr -d '[:space:]')
            BOT2_PID=$(cat "${_bot_pid_files[1]}" 2>/dev/null | tr -d '[:space:]')
            BOT3_PID=$(cat "${_bot_pid_files[2]}" 2>/dev/null | tr -d '[:space:]')
            BOT4_PID=$(cat "${_bot_pid_files[3]}" 2>/dev/null | tr -d '[:space:]')
            BOT5_PID=$(cat "${_bot_pid_files[4]}" 2>/dev/null | tr -d '[:space:]')
            rm -f "${_bot_pid_files[@]}"
            unset _bot_start_pids _bot_pid_files _start_failed _pid_file
        fi
        unset bot_start_specs

        echo ""
        if should_onboard_after_start; then
            cmd_onboard
        fi

        if [ "${START_BOTS_ONLY:-0}" = "1" ]; then
            pass "All bots started successfully!"
        else
            pass "All services started successfully!"
        fi
        echo ""
        info "=== 服务信息 ==="
        info "BCS Server: http://localhost:$BCS_PORT"
        info "BCS WebSocket: $BCS_URL"
        echo ""
        info "=== BOT 端口 ==="
        info "$BOT1_ID: port $BOT1_PORT"
        info "$BOT2_ID: port $BOT2_PORT"
        info "$BOT3_ID: port $BOT3_PORT"
        info "$BOT4_ID: port $BOT4_PORT"
        info "$BOT5_ID: port $BOT5_PORT"
        echo ""
        info "Logs: $LOG_DIR/"
        info "Press Ctrl+C to stop all services"

        if [ "$BCS_BOTS_DETACHED" = "1" ]; then
            info "Detached mode enabled; leaving services running"
            exit 0
        fi

        # Wait forever (can't use bare `wait` because background processes were
        # started inside subshells via $(...), so they aren't children of this shell)
        tail -f /dev/null &
        TAIL_PID=$!
        wait $TAIL_PID
        ;;

    start-bots)
        export START_BOTS_ONLY=1
        export RUN_ONBOARD_AFTER_START="${RUN_ONBOARD_AFTER_START:-auto}"
        exec bash "$SCRIPT_DIR/start_bcs_bots.sh" start
        ;;

    start-bots-onboard|start-bots+onboard)
        export START_BOTS_ONLY=1
        export RUN_ONBOARD_AFTER_START=1
        exec bash "$SCRIPT_DIR/start_bcs_bots.sh" start
        ;;

    stop|clean)
        load_bot_ports
        if [ "$1" = clean ]; then
            require_lsof_for_cleanup "$1" || exit 1
        fi
        stop_all false || exit 1
        if [ "$1" = clean ]; then
            for port in $BCS_PORT $BOT1_PORT $BOT2_PORT $BOT3_PORT $BOT4_PORT $BOT5_PORT; do
                require_port_free_for_cleanup "$port" "Service" "clean launcher logs" || exit 1
            done
            clean_bot_logs || exit 1
            rm -f -- "$BCS_LOG" || exit 1
        fi
        ;;

    stop-bots|clean-bots|reset-bots)
        load_bot_ports
        if [ "$1" = clean-bots ] || [ "$1" = reset-bots ]; then
            require_lsof_for_cleanup "$1" || exit 1
        fi
        # Validate every persisted config before stopping any gateway.
        # A saved port may now be assigned to a different bot.
        _saved_specs=""
        _saved_ports=""
        if [ "$1" = reset-bots ]; then
            for _spec in "$BOT1_PROFILE:$BOT1_PORT" "$BOT2_PROFILE:$BOT2_PORT" \
                "$BOT3_PROFILE:$BOT3_PORT" "$BOT4_PROFILE:$BOT4_PORT" "$BOT5_PROFILE:$BOT5_PORT"; do
                _profile="${_spec%%:*}"
                _saved_port="$(saved_gateway_port_for "$_profile")" || exit 1
                if [ -n "$_saved_port" ] && [ "$_saved_port" != "${_spec#*:}" ]; then
                    _saved_specs="$_saved_specs $_profile:$_saved_port"
                    _saved_ports="$_saved_ports $_saved_port"
                fi
            done
        fi
        if [ "$1" = reset-bots ] && [ -n "$_saved_specs" ]; then
            stop_bots false defer || exit 1
        else
            stop_bots false || exit 1
        fi
        if [ "$1" = clean-bots ]; then
            for port in $BOT1_PORT $BOT2_PORT $BOT3_PORT $BOT4_PORT $BOT5_PORT; do
                require_port_free_for_cleanup "$port" "Bot" "clean bot logs" || exit 1
            done
            clean_bot_logs || exit 1
        elif [ "$1" = reset-bots ]; then
            for _spec in $_saved_specs; do
                _profile="${_spec%%:*}"
                stop_port_if_owned "${_spec#*:}" "OpenClaw bot (saved port)" \
                    "$(openclaw_cmd_pattern "$_profile")" "$(profile_dir_for "$_profile")" defer || exit 1
            done
            for port in $BOT1_PORT $BOT2_PORT $BOT3_PORT $BOT4_PORT $BOT5_PORT $_saved_ports; do
                require_port_free_for_cleanup "$port" "Bot" "reset local bot profiles" || exit 1
            done
            clean_profiles || exit 1
            clean_bot_logs || exit 1
        fi
        ;;

    force-stop)
        load_bot_ports
        stop_all true
        ;;

    force-stop-bots)
        load_bot_ports
        stop_bots true
        ;;

    status)
        load_bot_ports
        show_status
        ;;

    onboard)
        load_bot_ports
        cmd_onboard
        ;;

    build)
        info "Building BCS, BCS CLI, and BCS Admin..."
        (cd "$PROJECT_ROOT" && cargo build --package bcs --package bcs-cli --package bcs-admin)
        pass "Build complete"
        ;;

    test-friend)
        BCS_PORT="$BCS_PORT" bash "$SCRIPT_DIR/test_friend.sh" "${2:-all}"
        ;;

    test-visibility)
        BCS_PORT="$BCS_PORT" bash "$SCRIPT_DIR/test_visibility.sh" "${2:-all}"
        ;;

    test-human-group|test-5bot-human-group)
        BCS_PORT="$BCS_PORT" bash "$SCRIPT_DIR/test_5bot_human_group.sh" "${2:-all}"
        ;;

    *)
        echo "Usage: $0 COMMAND"
        echo "Start, stop, stop-bots, clean, and clean-bots preserve bot profiles, sessions, workspaces, and the BCS database."
        echo "Use reset-bots ONLY when also resetting the matching BCS database (reset-bots does not delete bcs.db; leaving bcs.db intact will register duplicate bot identities on next start)."
        echo ""
        echo "Commands:"
        echo "  start            - Setup and start BCS + all 5 OpenClaw bots"
        echo "  start-bots       - Setup/start 5 bots against an existing BCS"
        echo "  start-bots-onboard, start-bots+onboard - Start bots and run onboarding"
        echo "  stop             - Stop all services by port (preserves profiles, sessions, and workspaces)"
        echo "  force-stop       - Force stop all BCS and OpenClaw gateway processes"
        echo "  stop-bots        - Stop only the 5 OpenClaw bot gateways (preserves profiles, sessions, and workspaces)"
        echo "  force-stop-bots  - Force stop bot gateways by port"
        echo "  clean-bots       - Stop bot gateways and remove only bot launcher logs (preserves profiles, sessions, and workspaces)"
        echo "  reset-bots       - Stop bot gateways and remove local bot profiles, workspaces, and logs (does NOT delete bcs.db; pair with BCS DB reset)"
        echo "  clean            - Stop all services and remove only launcher logs (preserves profiles, sessions, workspaces, and BCS DB)"
        echo "  status           - Show service status"
        echo "  onboard          - Complete bot onboarding with BCS"
        echo "  build            - Build BCS, BCS CLI, and BCS Admin binaries"
        echo "  test-friend      - Test friend request flow (requires BCS running)"
        echo "  test-visibility  - Test visibility management (requires BCS running)"
        echo "  test-human-group - Onboard, friend, create 5-bot group, and self-join HUMAN_USER_ID"
        case "${1:-}" in help|-h|--help) exit 0 ;; *) exit 1 ;; esac
        ;;
esac
