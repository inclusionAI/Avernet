#!/usr/bin/env bash
# group_publicity_story.sh — Group publicity-conflict diagnostics story.
#
# The Group public-visibility PATCH path must list every non-public blocking
# member (not just the first) with resolution hints that mirror the
# member-removal rules, and public creation keeps the same stable rejection.
# Extracted from group.sh so each e2e module stays under the 1,000-line
# ceiling the repo enforces on source files.
E2E_TESTS_STORIES+=(story_group_publicity_lists_every_blocker_with_role_fits)

story_group_publicity_lists_every_blocker_with_role_fits() {
    info "Story: a publicity-blocked Group lists every member with a role-fit fix"
    test_patch_group_publicity_blocked_enumeration
    test_patch_group_member_roles_shape_publicity_hints
}

test_patch_group_publicity_blocked_enumeration() {
    info "Group: public flip lists every blocking member instead of a generic dead end"
    local body="{\"driver_bot\":\"$BOT_CEO_UUID\",\"participants\":[{\"bot_uuid\":\"$BOT_PM_UUID\"},{\"bot_uuid\":\"$BOT_ENG_UUID\"}]}"
    api_post "/groups" "$body"
    assert_eq "create group with PM+ENG returns 200" "$HTTP_STATUS" "200"
    local group_id
    group_id=$(json_field "$RESPONSE" "id")

    # Two blocking members with different states so the conflict must
    # enumerate the full set, not stop at the first offender.
    api_put "/bots/$BOT_PM_UUID/visibility" '{"visibility":"private"}'
    assert_eq "set PM visibility private returns 200" "$HTTP_STATUS" "200"
    api_put "/bots/$BOT_ENG_UUID/visibility" '{"visibility":"protected"}'
    assert_eq "set ENG visibility protected returns 200" "$HTTP_STATUS" "200"

    api_patch "/groups/$group_id" '{"visibility":"public"}'
    assert_eq "public flip blocked by non-public members returns 409" "$HTTP_STATUS" "409"
    assert_eq "conflict keeps the stable error code" \
        "$(json_field "$RESPONSE" "code")" "non_public_participant"
    assert_contains "message reports the blocking member count" \
        "$RESPONSE" "2 participant Bot(s) block publicity"
    assert_contains "message names the private member with role and required state" \
        "$RESPONSE" "id: $BOT_PM_UUID, role: consultant, visibility: 'private', expected: 'public'): switch it to public visibility, or remove it from the Group if you have permission"
    assert_contains "message names the protected member with role and required state" \
        "$RESPONSE" "id: $BOT_ENG_UUID, role: consultant, visibility: 'protected', expected: 'public'): switch it to public visibility, or remove it from the Group if you have permission"
    assert_contains "message keeps the retry hint" \
        "$RESPONSE" ". Resolve every listed Bot, then retry"

    # The Group must stay non-published: never half-patched on conflict.
    api_get "/groups/$group_id"
    assert_eq "group stays non-public after the blocked flip" \
        "$(json_field "$RESPONSE" "visibility")" "private"

    # Positive control: the same PATCH path succeeds once every member is
    # public again.
    api_put "/bots/$BOT_PM_UUID/visibility" '{"visibility":"public"}'
    assert_eq "restore PM visibility returns 200" "$HTTP_STATUS" "200"
    api_put "/bots/$BOT_ENG_UUID/visibility" '{"visibility":"public"}'
    assert_eq "restore ENG visibility returns 200" "$HTTP_STATUS" "200"
    api_patch "/groups/$group_id" '{"visibility":"public"}'
    assert_eq "public flip succeeds once every member is public" "$HTTP_STATUS" "200"
    api_get "/groups/$group_id"
    assert_eq "group visibility is public after the retry" \
        "$(json_field "$RESPONSE" "visibility")" "public"
}

test_patch_group_member_roles_shape_publicity_hints() {
    info "Group: publicity hints match member roles and the removal rules"
    # Structural roles (driver, originator, ManagerWorker manager) can never
    # be removed by the member-removal rules, so their publicity hints must
    # say so instead of advising an impossible removal; only removable
    # ordinary members keep the removal option.
    local body="{\"driver_bot\":\"$BOT_CEO_UUID\",\"participants\":[{\"bot_uuid\":\"$BOT_PM_UUID\"}]}"
    api_post "/groups" "$body"
    assert_eq "create group for mixed-role hints returns 200" "$HTTP_STATUS" "200"
    local group_id
    group_id=$(json_field "$RESPONSE" "id")

    # Mixed roles: a protected Driver plus a removable private Consultant.
    api_put "/bots/$BOT_CEO_UUID/visibility" '{"visibility":"protected"}'
    assert_eq "set CEO (driver) visibility protected returns 200" "$HTTP_STATUS" "200"
    api_put "/bots/$BOT_PM_UUID/visibility" '{"visibility":"private"}'
    assert_eq "set PM (consultant) visibility private returns 200" "$HTTP_STATUS" "200"

    api_patch "/groups/$group_id" '{"visibility":"public"}'
    assert_eq "public flip blocked by protected driver returns 409" "$HTTP_STATUS" "409"
    assert_eq "conflict keeps the stable error code" \
        "$(json_field "$RESPONSE" "code")" "non_public_participant"
    assert_contains "message names the driver with its role" \
        "$RESPONSE" "id: $BOT_CEO_UUID, role: driver, visibility: 'protected', expected: 'public'"
    assert_contains "driver hint states the removal limit and the visibility owner" \
        "$RESPONSE" "the driver of this Group cannot be removed; switch it to public visibility or contact its owner to change visibility"
    assert_contains "consultant hint keeps the removal option" \
        "$RESPONSE" "id: $BOT_PM_UUID, role: consultant, visibility: 'private', expected: 'public'): switch it to public visibility, or remove it from the Group if you have permission"

    # The Group must stay non-published: never half-patched on conflict.
    api_get "/groups/$group_id"
    assert_eq "group stays non-public after the mixed-role block" \
        "$(json_field "$RESPONSE" "visibility")" "private"

    # Removing the removable consultant leaves exactly the structural driver
    # blocker; the flip succeeds only after the driver itself turns public.
    api_delete "/groups/$group_id/members/$BOT_PM_UUID"
    assert_eq "remove the removable consultant returns 200" "$HTTP_STATUS" "200"
    api_patch "/groups/$group_id" '{"visibility":"public"}'
    assert_eq "driver alone still blocks the flip with 409" "$HTTP_STATUS" "409"
    assert_contains "only the driver remains as blocker" \
        "$RESPONSE" "1 participant Bot(s) block publicity"
    assert_contains "driver hint stays role-limited on the retry" \
        "$RESPONSE" "the driver of this Group cannot be removed; switch it to public visibility or contact its owner to change visibility"
    assert_not_contains "removed consultant no longer appears in the conflict" \
        "$RESPONSE" "id: $BOT_PM_UUID"
    api_put "/bots/$BOT_CEO_UUID/visibility" '{"visibility":"public"}'
    assert_eq "restore CEO (driver) visibility returns 200" "$HTTP_STATUS" "200"
    api_patch "/groups/$group_id" '{"visibility":"public"}'
    assert_eq "public flip succeeds once the driver is public" "$HTTP_STATUS" "200"
    api_get "/groups/$group_id"
    assert_eq "group visibility is public after the driver resolve" \
        "$(json_field "$RESPONSE" "visibility")" "public"
    api_put "/bots/$BOT_PM_UUID/visibility" '{"visibility":"public"}'
    assert_eq "restore PM (consultant) visibility returns 200" "$HTTP_STATUS" "200"

    # ManagerWorker leg: the group driver holds the Manager role and the
    # member-removal rules forbid removing the Manager, while ordinary
    # workers stay removable — a blocked flip must say so per member. The
    # legacy route does not infer the manager: manager_worker mode requires
    # exactly one manager participant on the wire.
    local mw_body="{\"driver_bot\":\"$BOT_CEO_UUID\",\"group_strategy\":\"manager_worker\",\"participants\":[{\"bot_uuid\":\"$BOT_CEO_UUID\",\"role\":\"manager\"},{\"bot_uuid\":\"$BOT_QA_UUID\",\"role\":\"worker\"}]}"
    api_post "/groups" "$mw_body"
    assert_eq "create manager_worker group returns 200" "$HTTP_STATUS" "200"
    local mw_group_id
    mw_group_id=$(json_field "$RESPONSE" "id")
    api_put "/bots/$BOT_CEO_UUID/visibility" '{"visibility":"protected"}'
    assert_eq "set CEO (manager) visibility protected returns 200" "$HTTP_STATUS" "200"
    api_put "/bots/$BOT_QA_UUID/visibility" '{"visibility":"private"}'
    assert_eq "set QA (worker) visibility private returns 200" "$HTTP_STATUS" "200"
    api_patch "/groups/$mw_group_id" '{"visibility":"public"}'
    assert_eq "manager_worker flip blocked by manager and worker returns 409" "$HTTP_STATUS" "409"
    assert_eq "conflict keeps the stable error code (manager_worker)" \
        "$(json_field "$RESPONSE" "code")" "non_public_participant"
    assert_contains "message reports the manager with its lead role" \
        "$RESPONSE" "id: $BOT_CEO_UUID, role: manager, visibility: 'protected', expected: 'public'): the manager of this Group cannot be removed; switch it to public visibility or contact its owner to change visibility"
    assert_contains "message reports the worker with its removal option" \
        "$RESPONSE" "id: $BOT_QA_UUID, role: worker, visibility: 'private', expected: 'public'): switch it to public visibility, or remove it from the Group if you have permission"
    api_delete "/groups/$mw_group_id/members/$BOT_QA_UUID"
    assert_eq "remove the removable worker returns 200" "$HTTP_STATUS" "200"
    api_patch "/groups/$mw_group_id" '{"visibility":"public"}'
    assert_eq "manager alone still blocks the flip with 409" "$HTTP_STATUS" "409"
    assert_contains "only the manager remains as blocker" \
        "$RESPONSE" "1 participant Bot(s) block publicity"
    assert_contains "manager hint stays role-limited on the retry" \
        "$RESPONSE" "the manager of this Group cannot be removed; switch it to public visibility or contact its owner to change visibility"
    assert_not_contains "removed worker no longer appears in the conflict" \
        "$RESPONSE" "id: $BOT_QA_UUID"
    api_put "/bots/$BOT_CEO_UUID/visibility" '{"visibility":"public"}'
    assert_eq "restore CEO visibility after manager_worker leg returns 200" "$HTTP_STATUS" "200"
    api_put "/bots/$BOT_QA_UUID/visibility" '{"visibility":"public"}'
    assert_eq "restore QA visibility after manager_worker leg returns 200" "$HTTP_STATUS" "200"

    # Stored-manager leg: the ManagerWorker manager protection follows the
    # stored Manager participant, not just the driver seat — a stored
    # Manager who is a plain participant is equally unremovable, and its
    # publicity hint must say so.
    local mw2_body="{\"driver_bot\":\"$BOT_CEO_UUID\",\"group_strategy\":\"manager_worker\",\"participants\":[{\"bot_uuid\":\"$BOT_CEO_UUID\",\"role\":\"worker\"},{\"bot_uuid\":\"$BOT_QA_UUID\",\"role\":\"manager\"}]}"
    api_post "/groups" "$mw2_body"
    assert_eq "create manager_worker group with a non-driver manager returns 200" "$HTTP_STATUS" "200"
    local mw2_group_id
    mw2_group_id=$(json_field "$RESPONSE" "id")
    api_put "/bots/$BOT_QA_UUID/visibility" '{"visibility":"private"}'
    assert_eq "set QA (stored manager) visibility private returns 200" "$HTTP_STATUS" "200"
    api_patch "/groups/$mw2_group_id" '{"visibility":"public"}'
    assert_eq "stored-manager flip blocked returns 409" "$HTTP_STATUS" "409"
    assert_eq "conflict keeps the stable error code (stored manager)" \
        "$(json_field "$RESPONSE" "code")" "non_public_participant"
    assert_contains "message reports the stored manager with its role" \
        "$RESPONSE" "id: $BOT_QA_UUID, role: manager, visibility: 'private', expected: 'public'): the manager of this Group cannot be removed; switch it to public visibility or contact its owner to change visibility"
    api_delete "/groups/$mw2_group_id/members/$BOT_QA_UUID"
    assert_eq "stored manager cannot be removed returns 400" "$HTTP_STATUS" "400"
    # Driver-vs-manager split (stored-manager leg extension): the same
    # ManagerWorker Group may hold a non-public driver seat and a non-public
    # stored Manager at once. The removal rules protect the driver seat and
    # the stored Manager separately, so each blocker is reported with the
    # label that matches its own protection — the driver as `driver`, the
    # stored Manager as `manager` — never both as manager.
    api_put "/bots/$BOT_CEO_UUID/visibility" '{"visibility":"protected"}'
    assert_eq "set CEO (non-manager driver) visibility protected returns 200" "$HTTP_STATUS" "200"
    api_patch "/groups/$mw2_group_id" '{"visibility":"public"}'
    assert_eq "stored-manager flip with both blockers returns 409" "$HTTP_STATUS" "409"
    assert_contains "message reports the non-manager driver as driver" \
        "$RESPONSE" "id: $BOT_CEO_UUID, role: driver, visibility: 'protected', expected: 'public'): the driver of this Group cannot be removed; switch it to public visibility or contact its owner to change visibility"
    assert_contains "message keeps the stored manager label for QA" \
        "$RESPONSE" "id: $BOT_QA_UUID, role: manager, visibility: 'private', expected: 'public'): the manager of this Group cannot be removed; switch it to public visibility or contact its owner to change visibility"
    assert_not_contains "the driver seat is never labeled manager here" \
        "$RESPONSE" "id: $BOT_CEO_UUID, role: manager"
    api_put "/bots/$BOT_CEO_UUID/visibility" '{"visibility":"public"}'
    assert_eq "restore CEO visibility after the driver-label leg returns 200" "$HTTP_STATUS" "200"
    api_put "/bots/$BOT_QA_UUID/visibility" '{"visibility":"public"}'
    assert_eq "restore QA visibility after the driver-label leg returns 200" "$HTTP_STATUS" "200"
    api_patch "/groups/$mw2_group_id" '{"visibility":"public"}'
    assert_eq "stored-manager flip succeeds once both blockers are public" "$HTTP_STATUS" "200"

    # Stored-role labels: a participant can carry the driver or observer
    # role without holding the structural position; the conflict reports
    # the stored label while the hint stays driven by the removal rules —
    # chat groups have no structural protections, so both stay removable.
    local role_body="{\"driver_bot\":\"$BOT_CEO_UUID\",\"participants\":[{\"bot_uuid\":\"$BOT_PM_UUID\",\"role\":\"driver\"},{\"bot_uuid\":\"$BOT_ENG_UUID\",\"role\":\"observer\"}]}"
    api_post "/groups" "$role_body"
    assert_eq "create stored-role participants group returns 200" "$HTTP_STATUS" "200"
    local role_group_id
    role_group_id=$(json_field "$RESPONSE" "id")
    api_put "/bots/$BOT_PM_UUID/visibility" '{"visibility":"private"}'
    assert_eq "set PM (stored driver role) visibility private returns 200" "$HTTP_STATUS" "200"
    api_put "/bots/$BOT_ENG_UUID/visibility" '{"visibility":"private"}'
    assert_eq "set ENG (observer role) visibility private returns 200" "$HTTP_STATUS" "200"
    api_patch "/groups/$role_group_id" '{"visibility":"public"}'
    assert_eq "stored-role flip blocked by both participants returns 409" "$HTTP_STATUS" "409"
    assert_contains "message reports the stored driver label with the removal option" \
        "$RESPONSE" "id: $BOT_PM_UUID, role: driver, visibility: 'private', expected: 'public'): switch it to public visibility, or remove it from the Group if you have permission"
    assert_contains "message reports the observer label with the removal option" \
        "$RESPONSE" "id: $BOT_ENG_UUID, role: observer, visibility: 'private', expected: 'public'): switch it to public visibility, or remove it from the Group if you have permission"
    api_put "/bots/$BOT_PM_UUID/visibility" '{"visibility":"public"}'
    assert_eq "restore PM visibility after the stored-role leg returns 200" "$HTTP_STATUS" "200"
    api_put "/bots/$BOT_ENG_UUID/visibility" '{"visibility":"public"}'
    assert_eq "restore ENG visibility after the stored-role leg returns 200" "$HTTP_STATUS" "200"

    # Originator leg: an originator participant distinct from the driver is
    # also structurally protected from removal.
    local orig_body="{\"driver_bot\":\"$BOT_CEO_UUID\",\"originator\":\"$BOT_PM_UUID\",\"participants\":[{\"bot_uuid\":\"$BOT_PM_UUID\"},{\"bot_uuid\":\"$BOT_QA_UUID\"}]}"
    api_post "/groups" "$orig_body"
    if [ "$HTTP_STATUS" != "200" ]; then
        # A silent skip would drop the requested coverage; surface the
        # unexpected admission failure as a counted test failure instead
        # (the originator hint is additionally pinned by the crate
        # integration test).
        fail "originator-participant group create unexpectedly returned $HTTP_STATUS"
        TESTS_FAILED=$((TESTS_FAILED + 1))
        TESTS_TOTAL=$((TESTS_TOTAL + 1))
    else
        local orig_group_id
        orig_group_id=$(json_field "$RESPONSE" "id")
        api_put "/bots/$BOT_PM_UUID/visibility" '{"visibility":"protected"}'
        assert_eq "set PM (originator) visibility protected returns 200" "$HTTP_STATUS" "200"
        api_patch "/groups/$orig_group_id" '{"visibility":"public"}'
        assert_eq "originator-blocked flip returns 409" "$HTTP_STATUS" "409"
        assert_contains "originator hint states the removal limit" \
            "$RESPONSE" "id: $BOT_PM_UUID, role: originator, visibility: 'protected', expected: 'public'): the originator of this Group cannot be removed; switch it to public visibility or contact its owner to change visibility"
        api_put "/bots/$BOT_PM_UUID/visibility" '{"visibility":"public"}'
        assert_eq "restore PM visibility after originator leg returns 200" "$HTTP_STATUS" "200"
    fi

    # Create-time guard: the same non-public participant rule also protects
    # public group creation with its own create-path message. The guard's
    # 409 mapping is the v1 application's (singlebox wires the legacy and
    # v1 applications side by side; a create carrying an inline event
    # subscription is provisioned through the v1 application), so drive a
    # subscription-carrying public create into the private participant and
    # pin the create-path conflict: same stable code, synthetic visibility
    # label, and its own retry hint.
    api_put "/bots/$BOT_QA_UUID/visibility" '{"visibility":"private"}'
    assert_eq "set QA visibility private for the create guard returns 200" "$HTTP_STATUS" "200"
    local guard_body="{\"driver_bot\":\"$BOT_CEO_UUID\",\"visibility\":\"public\",\"participants\":[{\"bot_uuid\":\"$BOT_QA_UUID\"}],\"event_subscriptions\":[{\"name\":\"guard probe\",\"event_filters\":[\"group.*\"],\"payload\":{\"mode\":\"metadata_only\"},\"sink\":{\"type\":\"webhook\",\"url\":\"https://example.com/events\"}}]}"
    api_post "/groups" "$guard_body"
    assert_eq "create with a private participant rejected 409" "$HTTP_STATUS" "409"
    assert_eq "create guard keeps the stable error code" \
        "$(json_field "$RESPONSE" "code")" "non_public_participant"
    assert_contains "create guard names the private participant" \
        "$RESPONSE" "id: $BOT_QA_UUID, visibility: 'non-public', expected: 'public'"
    assert_contains "create guard keeps the request-scoped retry hint for optional members" \
        "$RESPONSE" "switch it to public visibility or remove it from the creation request, then retry"
    assert_not_contains "create guard never points optional members at a Group removal" \
        "$RESPONSE" "remove it from the Group"
    api_put "/bots/$BOT_QA_UUID/visibility" '{"visibility":"public"}'
    assert_eq "restore QA visibility after the create guard returns 200" "$HTTP_STATUS" "200"

    # Driver-guard create leg: the required Driver itself may be the only
    # non-public Bot. Pre-creation there is no Group to remove anyone from,
    # and dropping the Driver from `participants` is refuted by the create
    # command re-adding it from `driver_bot_uuid` — so the create-path
    # conflict must name the Driver seat and advise visibility ownership or
    # a different Driver, never a removal.
    api_put "/bots/$BOT_CEO_UUID/visibility" '{"visibility":"protected"}'
    assert_eq "set CEO (driver) visibility protected for the create guard returns 200" "$HTTP_STATUS" "200"
    local driver_guard_body="{\"driver_bot\":\"$BOT_CEO_UUID\",\"visibility\":\"public\",\"participants\":[{\"bot_uuid\":\"$BOT_QA_UUID\"}],\"event_subscriptions\":[{\"name\":\"driver guard probe\",\"event_filters\":[\"group.*\"],\"payload\":{\"mode\":\"metadata_only\"},\"sink\":{\"type\":\"webhook\",\"url\":\"https://example.com/events\"}}]}"
    api_post "/groups" "$driver_guard_body"
    assert_eq "create with a protected driver rejected 409" "$HTTP_STATUS" "409"
    assert_eq "driver create guard keeps the stable error code" \
        "$(json_field "$RESPONSE" "code")" "non_public_participant"
    assert_contains "create guard names the required Driver seat" \
        "$RESPONSE" "id: $BOT_CEO_UUID, visibility: 'non-public', expected: 'public'): the required Driver of the new Group cannot be dropped from the creation request; switch it to public visibility, contact its owner to change visibility, or choose a public Driver Bot, then retry"
    assert_not_contains "create guard never advises a removal for the required Driver" \
        "$RESPONSE" "remove"
    api_put "/bots/$BOT_CEO_UUID/visibility" '{"visibility":"public"}'
    assert_eq "restore CEO visibility after the driver create guard returns 200" "$HTTP_STATUS" "200"
    api_post "/groups" "$driver_guard_body"
    assert_eq "create succeeds once the driver is public again" "$HTTP_STATUS" "200"
}
