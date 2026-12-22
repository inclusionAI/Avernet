#!/bin/bash
# register.sh — Human-initiated bot registration + owner delete e2e tests.
#
# Closed loop: GET /register/token  ->  POST /register  ->  DELETE /bots/{id}.
#
#   GET  /register/token   routes::register::get_register_token
#   POST /register         routes::register::register_bot
#   DELETE /bots/{id}      routes::bots::leave_bot
#
# All three run under the mock human identity (X-Mock-User-Id: 001, set by the
# api_* helpers). GET /register/token mints a human-bound register token
# (human_001), POST /register consumes it to create a bot owned by that human,
# and DELETE /bots/{id} (owner delete) removes it — then GET /bots/{id} must
# 404, proving the deletion stuck and closing the loop.

# Test registration (consumed by e2e.sh)
E2E_TESTS_REGISTER=(
    "test_register_token"
    "test_register_full_flow"
)

# ============================================================================
# Tests
# ============================================================================

# GET /register/token — the mock human fetches a registration token.
test_register_token() {
    info "Register: GET /register/token (mock human)"
    bot_fixture_check_token || return 1
}

# The shared fixture asserts both credentials and confirms deletion by GET 404.
test_register_full_flow() {
    info "Register: GET token -> POST /register -> DELETE /bots/{id} -> verify gone"
    local bot_name="reg-e2e-$$-$(date +%s)" BOT_FIXTURE_TOKEN=""
    bot_fixture_create "$bot_name" || return 1
    local bot_uuid="$BOT_FIXTURE_UUID"

    api_get "/bots/${bot_uuid}"
    assert_status "registered bot visible via GET /bots/{id} before delete" "200"
    bot_fixture_delete "$bot_uuid" || return 1

    # The owner's bot list must not resurrect the deleted fixture.
    api_get "/bots/my?limit=100"
    assert_status "owner can list bots after delete" "200"
    [[ "$HTTP_STATUS" = "200" ]] || return 1
    assert_not_contains "deleted bot is absent from the owner bot list" "$RESPONSE" "$bot_uuid"
}
