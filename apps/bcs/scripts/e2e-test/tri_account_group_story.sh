#!/usr/bin/env bash
# Cross-account group story; enabled only when the private account file exists.
if [[ -n "${BCS_E2E_CROSS_ACCOUNTS_FILE:-}" ]]; then
    E2E_TESTS_STORIES+=(story_user_operates_cross_account_group)
fi

story_user_operates_cross_account_group() {
    info "Story: three employee accounts collaborate in one normal group"

    local result=0
    python3 "$SCRIPT_DIR/tri_account_group_story.py" \
        --accounts-file "$BCS_E2E_CROSS_ACCOUNTS_FILE" \
        --base-url "${BCS_API_BASE_URL:-https://bcs-pre.alipay.com}" \
        --origin "${BCS_E2E_CROSS_ACCOUNT_BROWSER_ORIGIN:-${BCS_TRI_ACCOUNT_BROWSER_ORIGIN:-https://teamclaw-pre.alipay.com}}" \
        || result=$?

    assert_eq "cross-account group create, visibility, message, and cleanup" "$result" "0"
}
