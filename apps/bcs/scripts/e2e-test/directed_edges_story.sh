#!/usr/bin/env bash
E2E_TESTS_STORIES+=(story_directed_relationship_round_trip)
story_directed_relationship_round_trip() {
    info "Story: Provider directed relationship positive/inverse operations and fixture cleanup"
    local result=0
    python3 "$SCRIPT_DIR/directed_edges_story.py" --base-url "$BCS_API_BASE_URL" \
        --owner "$BCS_MOCK_USER_ID" || result=$?
    assert_eq "Directed relationship HTTP lifecycle and cleanup" "$result" "0"
}
