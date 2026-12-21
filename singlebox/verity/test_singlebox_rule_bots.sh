#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
FAILS=0

fail() {
    echo "FAIL: $*" >&2
    FAILS=$((FAILS + 1))
}

write_rule_manifest() {
    local directory="$1"
    mkdir -p "$directory"
    cat > "${directory}/bots.json" <<'JSON'
{
  "version": 2,
  "name": "rules",
  "bots": [
    {
      "profile": "friendly",
      "name": "友善助手",
      "summary": "fixed",
      "domains": "utility",
      "skills": "reply",
      "runtime": {
        "type": "rule",
        "behavior": {
          "type": "fixed",
          "replies": ["你好"]
        }
      }
    },
    {
      "profile": "echo",
      "name": "复读机",
      "summary": "echo",
      "domains": "utility",
      "skills": "echo",
      "runtime": {
        "type": "rule",
        "behavior": {
          "type": "echo",
          "repeat": 1000000
        }
      }
    }
  ]
}
JSON
}

with_rule_test_env() {
    local temporary="$1"
    BCS_DIR="${PROJECT_ROOT}/apps/bcs"
    LOG_DIR="${temporary}/logs"
    DEP_DIR="${temporary}/dependencies"
    BCS_PORT=21000
    BOTS_PROFILE_DIR="${temporary}/profile"
    BOTS_EXCLUDED_PROFILE_SOURCE=""
    OPENCLAW_PROFILE_ROOT="${temporary}/profiles"
    OPENCLAW_PROFILE_PREFIX=""
    mkdir -p "$LOG_DIR" "$DEP_DIR" "$OPENCLAW_PROFILE_ROOT"
    . "${SCRIPT_DIR}/../env/utils.sh"
    . "${SCRIPT_DIR}/../modules/bcs.sh"
    . "${SCRIPT_DIR}/../modules/bots.sh"
    port_is_listening() { return 1; }
    bots_dynamic_rule_profile_ready() { return 1; }
}

test_rule_manifest_has_no_ports_or_sources() {
    local temporary
    temporary="$(mktemp -d)"
    write_rule_manifest "${temporary}/profile"
    (
        with_rule_test_env "$temporary"
        bots_dynamic_validate_manifest || exit 1
        if bots_dynamic_has_runtime openclaw; then exit 1; fi
        bots_dynamic_has_runtime rule || exit 1
        bots_dynamic_specs | awk -F '\t' '
            NF != 10 { exit 1 }
            $3 != "-" { exit 1 }
            $4 != "-" { exit 1 }
            $9 != "rule" { exit 1 }
            $10 != "resident" { exit 1 }
            END { if (NR != 2) exit 1 }
        '
    ) || fail "version 2 rule-only manifest should not require ports or source directories"
    rm -rf "$temporary"
}

test_rule_prereqs_do_not_require_openclaw() {
    local temporary
    temporary="$(mktemp -d)"
    write_rule_manifest "${temporary}/profile"
    (
        with_rule_test_env "$temporary"
        check_openclaw_installed() {
            echo "OpenClaw prerequisite must not be checked for a rule-only profile" >&2
            return 1
        }
        check_bcs_cli_binary() { return 0; }
        bcs_cli_path() { printf '/usr/bin/true\n'; }
        bots_dynamic_rule_binary() { printf '/usr/bin/true\n'; }
        bots_dynamic_prereqs
    ) || fail "rule-only prerequisites should not require OpenClaw, Node.js, npm, or ports"
    rm -rf "$temporary"
}

test_version_two_rejects_unknown_fields_early() {
    local temporary
    temporary="$(mktemp -d)"
    write_rule_manifest "${temporary}/profile"
    jq '.unexpected = true' "${temporary}/profile/bots.json" \
        > "${temporary}/profile/bots.invalid.json"
    mv "${temporary}/profile/bots.invalid.json" "${temporary}/profile/bots.json"
    (
        with_rule_test_env "$temporary"
        ! bots_dynamic_validate_manifest
    ) || fail "version 2 manifests must reject unknown root fields before startup"
    rm -rf "$temporary"
}

test_default_five_are_explicitly_resident() {
    local temporary
    temporary="$(mktemp -d)"
    (
        with_rule_test_env "$temporary"
        BOTS_PROFILE_DIR="${PROJECT_ROOT}/singlebox/agents/5bots_profile"
        jq -e '.version == 1 and (.bots | length == 5) and all(.bots[]; .lifecycle == "resident")' \
            "$(bots_dynamic_manifest)" >/dev/null || exit 1
        bots_dynamic_validate_manifest || exit 1
        bots_dynamic_has_runtime openclaw || exit 1
        if bots_dynamic_has_runtime rule; then exit 1; fi
        bots_dynamic_specs | awk -F '\t' '
            NF != 10 { exit 1 }
            $3 !~ /^[0-9]+$/ { exit 1 }
            $4 == "-" { exit 1 }
            $9 != "openclaw" { exit 1 }
            $10 != "resident" { exit 1 }
            END { if (NR != 5) exit 1 }
        '
    ) || fail "all five default OpenClaw bots must be explicitly resident"
    rm -rf "$temporary"
}

test_manifest_lifecycle() {
    local version="$1" temporary directory profile invalid
    temporary="$(mktemp -d)"
    directory="${temporary}/profile"
    write_rule_manifest "$directory"
    for profile in friendly echo; do
        mkdir -p "$directory/$profile" "$temporary/profiles/$profile/.bcs"
        touch "$directory/$profile/"{AGENTS,IDENTITY,KNOWLEDGE}.md
        printf '{"bot_uuid":"uuid-%s","token":"test-token"}\n' "$profile" \
            > "$temporary/profiles/$profile/.bcs/session.json"
    done

    # V1 is OpenClaw-only; v2 also exercises rule dispatch in the same group.
    jq --argjson version "$version" '
        .version = $version | .port_start = 30001 | .port_step = 10
        | .bots[0].scopes = "production"
        | .bots[] |= (if $version == 1 or .profile == "friendly"
                      then del(.runtime) | .source = .profile else . end)
    ' "$directory/bots.json" > "$temporary/old.json"
    cp "$temporary/old.json" "$directory/bots.json"
    (
        with_rule_test_env "$temporary"
        bots_dynamic_validate_manifest || exit 1
        bots_dynamic_specs | awk -F '\t' '
            NF != 10 || $10 != "resident" { exit 1 }
            END { if (NR != 2) exit 1 }
        '
    ) || fail "v${version}: omitted lifecycle must default to resident"

    jq '.bots[0].lifecycle = "resident" | .bots[1].lifecycle = "ephemeral"' \
        "$temporary/old.json" > "$directory/bots.json"
    (
        with_rule_test_env "$temporary"
        bots_dynamic_validate_manifest || exit 1
        bots_dynamic_specs | awk -F '\t' -v version="$version" '
            NF != 10 { exit 1 }
            NR == 1 && $0 != "友善助手\tfriendly\t30001\tfriendly\tfixed\tutility\treply\tproduction\topenclaw\tresident" { exit 1 }
            NR == 2 && version == 1 && $0 != "复读机\techo\t30011\techo\techo\tutility\techo\tlocal\topenclaw\tephemeral" { exit 1 }
            NR == 2 && version == 2 && $0 != "复读机\techo\t-\t-\techo\tutility\techo\tlocal\trule\tephemeral" { exit 1 }
            END { if (NR != 2) exit 1 }
        '
    ) || fail "v${version}: mixed lifecycle must append column 10 without shifting runtime or metadata"
    (
        with_rule_test_env "$temporary"
        bots_status 2>&1 | awk '
            /test-token/ { exit 1 }
            /friendly/ && /Stopped/ && /lifecycle: resident/ { resident++ }
            /echo/ && /Stopped/ && /lifecycle: ephemeral/ { ephemeral++ }
            END { if (resident != 1 || ephemeral != 1) exit 1 }
        '
    ) || fail "v${version}: stopped bots must show lifecycle without session tokens"
    (
        with_rule_test_env "$temporary"
        port_is_listening() { [ "$1" = 30001 ] || [ "$1" = 30011 ]; }
        bots_dynamic_rule_profile_ready() { [ "$1" = echo ]; }
        bots_dynamic_rule_profile_behavior() { printf 'echo\n'; }
        bots_status 2>&1 | awk '
            /test-token/ { exit 1 }
            /uuid-friendly/ && /lifecycle: resident/ { resident++ }
            /uuid-echo/ && /lifecycle: ephemeral/ { ephemeral++ }
            END { if (resident != 1 || ephemeral != 1) exit 1 }
        '
    ) || fail "v${version}: status must show each running bot lifecycle and UUID without session tokens"

    for invalid in '"unknown"' '""' null false; do
        jq --argjson invalid "$invalid" '.bots[1].lifecycle = $invalid' \
            "$temporary/old.json" > "$directory/bots.json"
        (
            with_rule_test_env "$temporary"
            ! bots_dynamic_validate_manifest 2>/dev/null
        ) || fail "v${version}: accepted invalid lifecycle ${invalid}"
    done
    rm -rf "$temporary"
}

test_rule_manifest_has_no_ports_or_sources
test_rule_prereqs_do_not_require_openclaw
test_version_two_rejects_unknown_fields_early
test_default_five_are_explicitly_resident
test_manifest_lifecycle 1
test_manifest_lifecycle 2

if [ "$FAILS" -eq 0 ]; then
    echo "ALL PASS"
else
    echo "${FAILS} FAILURE(S)"
    exit 1
fi
