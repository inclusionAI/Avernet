#!/bin/bash
# Provider-backed workflows, lifecycle and structured collaboration stories.
# Sourced by stories.sh after its common HTTP and assertion helpers.

# User story: A user evolves and executes a template-based structured collaboration.
#
# Flow:
#   Browse templates -> open one -> create a state-machine group -> inspect and patch
#   its bound definition -> reject an unavailable upgrade -> start a run -> inspect
#   run, graph, and node state -> cancel the run -> remove the group.
#
# Critical assertions:
#   - Template identity, language, and authoring YAML match the request.
#   - Definition patches increment the version and preserve the revised instruction.
#   - Missing upgrades fail with 404 and identify the definition and target version.
#   - Run, graph, and node views refer to the same run; cancellation preserves its terminal state.
#   - A completed or aborted Run cannot be rerun; rerun currently accepts only Failed sources.
story_user_runs_structured_collaboration() {
    info "Story: user chooses a template, evolves a workflow, starts it, and cancels it"

    api_get "/collaboration/templates?lang=zh-CN"
    require_status "user lists collaboration templates" "200" || return
    assert_contains "template catalog includes guided answer" "$RESPONSE" "single-bot-guided-answer"

    api_get "/collaboration/templates/single-bot-guided-answer?lang=zh-CN&format=json"
    require_status "user opens a collaboration template" "200" || return
    assert_json_eq "template detail keeps requested id" "$RESPONSE" "id" "single-bot-guided-answer"
    assert_json_eq "template detail keeps requested language" "$RESPONSE" "lang" "zh-CN"
    assert_json_not_empty "template detail includes authoring YAML" "$RESPONSE" "yaml"

    local definition_yaml
    definition_yaml="name: E2E Guided Answer
participants:
  driver:
    bot_id: \"${BOT_CEO_UUID}\"
    required: true
runtime:
  kind: state_machine
  state_machine:
    graph_mode: acyclic
    nodes:
      answer:
        kind: bot_task
        display_name: Draft answer
        assignee:
          type: bot_binding
          binding: driver
        instruction: Draft a concise release recommendation.
        final_output: true"
    local create_body
    create_body=$(python3 -c '
import json,sys
print(json.dumps({
  "driver_bot": sys.argv[1],
  "label": "Structured release review",
  "participants": [
    {"bot_uuid": sys.argv[1]},
    {"bot_uuid": sys.argv[2]}
  ],
  "group_strategy": "state_machine",
  "collaboration_definition_yaml": sys.argv[3]
}, ensure_ascii=False))
' "$BOT_CEO_UUID" "$BOT_PM_UUID" "$definition_yaml")
    bot_post "/groups" CEO "$create_body"
    require_status "user creates a structured collaboration group" "200" || return
    local group_id
    group_id=$(json_path "$RESPONSE" "id")
    assert_not_empty "structured group has an id" "$group_id"
    [[ -n "$group_id" ]] || return

    api_get "/groups/${group_id}"
    require_status "user reads the structured collaboration group" "200" || return
    assert_json_eq "structured group records state-machine strategy" "$RESPONSE" "group_strategy" "state_machine"

    api_get "/groups/${group_id}/collaboration-definition"
    require_status "user reads the bound collaboration definition" "200" || return
    local definition_id base_version
    definition_id=$(json_path "$RESPONSE" "default_definition.id")
    base_version=$(json_path "$RESPONSE" "default_definition.version")
    assert_not_empty "bound definition has an id" "$definition_id"
    assert_not_empty "bound definition has a version" "$base_version"
    assert_json_eq "bound definition preserves original YAML" "$RESPONSE" "yaml_source" "original"
    [[ -n "$definition_id" && -n "$base_version" ]] || return

    local patched_yaml patch_body
    patched_yaml="${definition_yaml/Draft a concise release recommendation./Draft and verify a concise release recommendation.}"
    patch_body=$(python3 -c '
import json,sys
print(json.dumps({
  "base_definition": {"id": sys.argv[1], "version": int(sys.argv[2])},
  "definition_yaml": sys.argv[3]
}, ensure_ascii=False))
' "$definition_id" "$base_version" "$patched_yaml")
    api_patch "/groups/${group_id}/collaboration-definition" "$patch_body"
    require_status "user patches the collaboration definition" "200" || return
    local patched_version
    patched_version=$(json_path "$RESPONSE" "default_definition.version")
    assert_eq "definition patch increments version" "$patched_version" "$((base_version + 1))"
    assert_contains "definition patch persists revised instruction" "$RESPONSE" "Draft and verify"

    local missing_version upgrade_body
    missing_version=$((patched_version + 100))
    upgrade_body=$(python3 -c '
import json,sys
print(json.dumps({
  "base_definition": {"id": sys.argv[1], "version": int(sys.argv[2])},
  "target_definition": {"id": sys.argv[1], "version": int(sys.argv[3])}
}))
' "$definition_id" "$patched_version" "$missing_version")
    api_post "/groups/${group_id}/collaboration-definition/upgrade" "$upgrade_body"
    require_status "upgrade to an unpublished definition is rejected" "404" || return
    assert_contains "missing upgrade target identifies the definition" "$RESPONSE" "$definition_id"
    assert_contains "missing upgrade target identifies the version" "$RESPONSE" "@${missing_version}"

    api_post "/groups/${group_id}/state-machine-runs" \
        '{"input":{"question":"Is the release ready?"}}'
    require_status "user starts the bound state-machine workflow" "202" || return
    local run_id
    run_id=$(json_path "$RESPONSE" "run.run_id")
    assert_not_empty "state-machine start returns run id" "$run_id"
    assert_json_eq "state-machine run belongs to structured group" "$RESPONSE" "run.group_id" "$group_id"
    assert_json_not_empty "state-machine start returns node state" "$RESPONSE" "nodes.0.node_id"
    [[ -n "$run_id" ]] || return

    api_get "/state-machine-runs/${run_id}"
    require_status "user reads state-machine run status" "200" || return
    assert_json_eq "run status read-back keeps run id" "$RESPONSE" "run.run_id" "$run_id"
    assert_json_not_empty "run status exposes lifecycle state" "$RESPONSE" "run.status"

    api_get "/state-machine-runs/${run_id}/graph"
    require_status "user inspects state-machine graph" "200" || return
    assert_json_eq "graph identifies the active run" "$RESPONSE" "run.run_id" "$run_id"
    assert_json_eq "graph exposes the answer node" "$RESPONSE" "nodes.0.node_id" "answer"

    api_get "/state-machine-runs/${run_id}/nodes/answer"
    require_status "user inspects the active state-machine node" "200" || return
    assert_json_eq "node detail identifies answer node" "$RESPONSE" "node.node_id" "answer"
    assert_json_eq "node detail belongs to active run" "$RESPONSE" "node.run_id" "$run_id"

    api_get "/state-machine-runs/${run_id}/pending-human-nodes"
    require_status "user checks whether the workflow needs Human input" "200" || return
    assert_eq "bot-only workflow has no pending Human input" "$RESPONSE" "[]"

    api_post "/state-machine-runs/${run_id}/nodes/answer/respond" \
        '{"content":"this endpoint only accepts HumanInput nodes"}'
    # A single-answer workflow may converge between this story's own probing
    # calls: the runtime then reports 409 Conflict ("no longer accepting
    # responses") instead of the kind-level 400 rejection. Both prove the
    # endpoint never treats a bot task node as Human input during its life.
    if [[ "$HTTP_STATUS" == "409" ]]; then
        assert_status "Human response endpoint refuses a converged run without a kind error" "409"
    else
        require_status "Human response endpoint rejects a bot task node" "400" || return
        assert_contains "Human response rejection identifies the node kind" \
            "$RESPONSE" "not a human_input node"
    fi

    # This bot-only run may converge during the preceding probes, and any
    # terminal state is legal: cancellation is idempotent and the runtime then
    # returns the existing view (200, not necessarily 409). Do not assume
    # `completed` — a failed run is terminal too, and unlike completed/aborted it
    # is still rerun-able.
    local cancel_terminal
    api_post "/state-machine-runs/${run_id}/cancel" '{"reason":"E2E fixture completed"}'
    if [[ "$HTTP_STATUS" == "409" ]]; then
        assert_status "user cancel reports the run is already converged" "409"
    else
        require_status "user cancels the state-machine run" "200" || return
        cancel_terminal=$(json_path "$RESPONSE" "run.status")
        case "$cancel_terminal" in
            completed) assert_json_eq "cancel preserves an already completed run" "$RESPONSE" "run.status" "completed" ;;
            failed) assert_json_eq "cancel preserves an already failed run" "$RESPONSE" "run.status" "failed" ;;
            *) assert_json_eq "cancelled running state-machine run is aborted" "$RESPONSE" "run.status" "aborted" ;;
        esac
    fi

    api_get "/state-machine-runs/${run_id}"
    require_status "user reads cancelled state-machine run" "200" || return
    # Read back the state the run actually holds; cancel never rewrites it.
    cancel_terminal=$(json_path "$RESPONSE" "run.status")
    case "$cancel_terminal" in
        completed|failed|aborted)
            pass "cancelled state-machine run is terminal"
            TESTS_PASSED=$((TESTS_PASSED + 1)) ;;
        *)
            fail "cancelled state-machine run is terminal (actual='$cancel_terminal')"
            TESTS_FAILED=$((TESTS_FAILED + 1)) ;;
    esac
    TESTS_TOTAL=$((TESTS_TOTAL + 1))

    # Only a failed run is rerun-able; completed and aborted sources are rejected.
    api_post "/state-machine-runs/${run_id}/reruns"
    if [[ "$cancel_terminal" == "failed" ]]; then
        # Accept the new Run (201) or an idempotent replay (200), then cancel what
        # the rerun started so the fixture cleanup stays deterministic.
        if [[ "$HTTP_STATUS" == "201" || "$HTTP_STATUS" == "200" ]]; then
            pass "user reruns a failed state-machine run"
            TESTS_PASSED=$((TESTS_PASSED + 1))
        else
            fail "user reruns a failed state-machine run (status=${HTTP_STATUS})"
            TESTS_FAILED=$((TESTS_FAILED + 1))
        fi
        TESTS_TOTAL=$((TESTS_TOTAL + 1))
        # The route flattens the run view, so the new id lives at `run.run_id`
        # (contract: collaboration_run_routes rerun cases), not `view.run_id`.
        local rerun_id
        rerun_id=$(json_path "$RESPONSE" "run.run_id")
        assert_not_empty "rerun returns the new run id" "$rerun_id"
        [[ -n "$rerun_id" ]] || return
        api_post "/state-machine-runs/${rerun_id}/cancel" '{"reason":"E2E rerun cleanup"}'
        if [[ "$HTTP_STATUS" == "409" ]]; then
            assert_status "rerun fixture was already converged before cleanup" "409"
        else
            require_status "rerun fixture is cancelled for cleanup" "200" || return
        fi
    else
        require_status "user cannot rerun a completed or aborted state-machine run" "409" || return
        assert_contains "rerun rejection explains the Failed-only source rule" \
            "$RESPONSE" "must be failed before rerun"
    fi

    api_delete "/groups/${group_id}?bot_id=${BOT_CEO_UUID}"
    require_status "structured collaboration fixture is cleaned up" "200" || return
}

# Coverage-only user story: a signed-in user creates a Group with an inline
# Event Subscription and observes real asynchronous Webhook deliveries. This
# deliberately crosses the public API, Event Store, fanout worker, Delivery
# state machine, and HTTP client boundaries instead of invoking Eventing core
# helpers directly for coverage.
story_user_receives_group_event_webhooks() {
    info "Story: a user subscribes to Group events and receives ordered Webhooks"

    local control_status
    control_status=$(curl --noproxy '*' -s -o /dev/null -w '%{http_code}' \
        -X POST "$(mock_view_base_url)/control/event-webhook/clear" 2>/dev/null) || control_status="000"
    assert_eq "Event Webhook mock resets before the story" "$control_status" "200"
    [[ "$control_status" == "200" ]] || return

    local public_prefix signing_key probe principal
    public_prefix="/openapi/v1/collaboration"
    signing_key="${AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE:-avernet-dev-signing-key-NOT-FOR-PROD}"
    probe="${SCRIPT_DIR}/group_session_ws_probe.py"
    if ! principal=$(python3 "$probe" principal \
        --user-id "$BCS_MOCK_USER_ID" \
        --username "$BCS_MOCK_USER_NICK_NAME" \
        --tenant "bcs-e2e" \
        --signing-key "$signing_key"); then
        fail "Gateway Principal generation failed for Event Webhook story"
        TESTS_FAILED=$((TESTS_FAILED + 1))
        TESTS_TOTAL=$((TESTS_TOTAL + 1))
        return
    fi

    local group_body
    group_body=$(python3 -c '
import json,sys
print(json.dumps({
  "group_kind": "normal",
  "name": "Event Webhook E2E",
  "context": "Observe collaboration lifecycle events",
  "driver_bot_uuid": sys.argv[1],
  "participants": [
    {"actor_id": sys.argv[1], "role": "driver"},
    {"actor_id": sys.argv[2], "role": "consultant"}
  ],
  "collaboration": {
    "strategy": "chat",
    "delivery_policy": {"bot_final_delivery": "send_to_driver"}
  },
  "event_subscriptions": [{
    "name": "E2E lifecycle observer",
    "event_filters": ["group.*", "session.*", "message.*"],
    "payload": {"mode": "full"},
    "sink": {
      "type": "webhook",
      "url": sys.argv[3] + "/event-webhook",
      "request_timeout_ms": 5000
    }
  }]
}, separators=(",", ":")))
' "$BOT_PM_UUID" "$BOT_ENG_UUID" "$(mock_sink_base_url)")
    api_request_headers POST "${public_prefix}/groups" "$group_body" \
        "X-Avernet-Principal: ${principal}"
    require_status "user creates a Group with an inline Event Subscription" "201" || return

    local group_id subscription_id
    group_id=$(json_path "$RESPONSE" "data.group_id")
    subscription_id=$(json_path "$RESPONSE" "data.event_subscriptions.0.subscription_id")
    assert_not_empty "Event Webhook Group has an id" "$group_id"
    assert_not_empty "inline Event Subscription is returned" "$subscription_id"
    [[ -n "$group_id" && -n "$subscription_id" ]] || return

    local webhook_request
    if webhook_request=$(wait_for_event_webhook_type "group.created" "$group_id"); then
        pass "Group creation is delivered to the configured Webhook"
        TESTS_PASSED=$((TESTS_PASSED + 1))
    else
        fail "Group creation was not delivered to the configured Webhook"
        TESTS_FAILED=$((TESTS_FAILED + 1))
        webhook_request="{}"
    fi
    TESTS_TOTAL=$((TESTS_TOTAL + 1))
    assert_json_eq "Webhook payload identifies group.created" \
        "$webhook_request" "body.event_type" "group.created"
    assert_json_eq "Webhook payload carries the created Group scope" \
        "$webhook_request" "body.scope.group_id" "$group_id"
    assert_json_eq "internal Webhook delivery does not invent an Authorization header" \
        "$webhook_request" "authorization" "null"

    api_request_headers GET \
        "${public_prefix}/event-subscriptions?scope_type=group&scope_id=$(urlencode "$group_id")&limit=20" "" \
        "X-Avernet-Principal: ${principal}"
    require_status "user lists Event Subscriptions for the Group" "200" || true
    assert_json_eq "Event Subscription list contains the inline Subscription" \
        "$RESPONSE" "data.items.0.subscription_id" "$subscription_id"

    api_request_headers GET "${public_prefix}/event-subscriptions/${subscription_id}" "" \
        "X-Avernet-Principal: ${principal}"
    require_status "user reads the redacted Event Subscription" "200" || true
    assert_json_eq "Event Subscription read keeps its active status" \
        "$RESPONSE" "data.status" "active"
    assert_json_eq "Event Subscription read keeps revision one" \
        "$RESPONSE" "data.revision" "1"

    api_request_headers POST "${public_prefix}/event-subscriptions/${subscription_id}:test" "" \
        "X-Avernet-Principal: ${principal}"
    require_status "user sends a synchronous Event Subscription test" "200" || true
    assert_json_eq "Event Subscription test reports successful delivery" \
        "$RESPONSE" "data.delivered" "true"
    if webhook_request=$(wait_for_event_webhook_type "event_subscription.test" "$group_id"); then
        pass "Event Subscription test reaches the same Webhook"
        TESTS_PASSED=$((TESTS_PASSED + 1))
    else
        fail "Event Subscription test did not reach the Webhook"
        TESTS_FAILED=$((TESTS_FAILED + 1))
    fi
    TESTS_TOTAL=$((TESTS_TOTAL + 1))

    api_request_headers PATCH "${public_prefix}/event-subscriptions/${subscription_id}" \
        '{"revision":1,"name":"E2E lifecycle observer paused","status":"disabled"}' \
        "X-Avernet-Principal: ${principal}"
    require_status "user disables the Event Subscription with optimistic concurrency" "200" || true
    assert_json_eq "disabled Event Subscription advances to revision two" \
        "$RESPONSE" "data.revision" "2"
    assert_json_eq "Event Subscription is disabled" "$RESPONSE" "data.status" "disabled"

    api_request_headers PATCH "${public_prefix}/event-subscriptions/${subscription_id}" \
        '{"revision":2,"name":"E2E lifecycle observer","status":"active"}' \
        "X-Avernet-Principal: ${principal}"
    require_status "user re-enables the Event Subscription" "200" || true
    assert_json_eq "re-enabled Event Subscription advances to revision three" \
        "$RESPONSE" "data.revision" "3"

    api_request_headers POST "${public_prefix}/groups/${group_id}/sessions" \
        '{"title":"Event Webhook E2E session","input":{"source":"e2e"}}' \
        "X-Avernet-Principal: ${principal}"
    local session_id
    if require_status "user creates a Session under the subscribed Group" "201"; then
        session_id=$(json_path "$RESPONSE" "data.session_id")
        assert_not_empty "Event Webhook Session has an id" "$session_id"
    else
        session_id=""
    fi
    if [[ -n "$session_id" ]]; then
        if webhook_request=$(wait_for_event_webhook_type "session.created" "$group_id"); then
            pass "Session creation is delivered to the Group Webhook"
            TESTS_PASSED=$((TESTS_PASSED + 1))
        else
            fail "Session creation was not delivered to the Group Webhook"
            TESTS_FAILED=$((TESTS_FAILED + 1))
        fi
        TESTS_TOTAL=$((TESTS_TOTAL + 1))
    fi

    api_post "/groups/${group_id}/messages" \
        "{\"sender\":\"${BOT_PM_UUID}\",\"content\":\"Webhook delivery verification\",\"message_type\":\"bot\",\"role\":\"user\"}"
    require_status "user persists a message in the subscribed Group" "200" || true
    if webhook_request=$(wait_for_event_webhook_type "message.created" "$group_id"); then
        pass "Message creation is delivered to the Group Webhook"
        TESTS_PASSED=$((TESTS_PASSED + 1))
    else
        fail "Message creation was not delivered to the Group Webhook"
        TESTS_FAILED=$((TESTS_FAILED + 1))
    fi
    TESTS_TOTAL=$((TESTS_TOTAL + 1))

    local order_ok
    order_ok=$(curl --noproxy '*' -fsS \
        "$(mock_view_base_url)/control/event-webhook/requests" 2>/dev/null | python3 -c '
import json,sys
requests=json.load(sys.stdin).get("requests", [])
streams={}
for item in requests:
    body=item.get("body", {})
    if body.get("scope", {}).get("group_id") != sys.argv[1]:
        continue
    stream=body.get("stream", {})
    streams.setdefault(stream.get("key"), []).append(stream.get("sequence"))
valid=all(all(isinstance(value, int) for value in values)
          and values == sorted(values)
          and len(values) == len(set(values))
          for values in streams.values())
print("1" if streams and valid else "0")
' "$group_id")
    assert_eq "Webhook requests preserve strict order within every Event stream" "$order_ok" "1"

    api_request_headers GET \
        "${public_prefix}/event-subscriptions/${subscription_id}/deliveries?status=succeeded&limit=20" "" \
        "X-Avernet-Principal: ${principal}"
    require_status "user lists successful Event deliveries" "200" || true
    local delivery_id
    delivery_id=$(json_path "$RESPONSE" "data.items.0.delivery_id")
    assert_not_empty "successful Event delivery has an id" "$delivery_id"
    if [[ -n "$delivery_id" ]]; then
        api_request_headers GET "${public_prefix}/event-deliveries/${delivery_id}" "" \
            "X-Avernet-Principal: ${principal}"
        require_status "user inspects an Event delivery and its Attempts" "200" || true
        assert_json_eq "Event delivery belongs to the inline Subscription" \
            "$RESPONSE" "data.delivery.subscription_id" "$subscription_id"
    fi

    api_request_headers DELETE \
        "${public_prefix}/event-subscriptions/${subscription_id}?revision=3" "" \
        "X-Avernet-Principal: ${principal}"
    require_status "user deletes the Event Subscription" "200" || true
    assert_json_eq "deleted Event Subscription advances to revision four" \
        "$RESPONSE" "data.revision" "4"
    assert_json_eq "Event Subscription is tombstoned" "$RESPONSE" "data.status" "deleted"

    if [[ -n "$session_id" ]]; then
        api_request_headers DELETE "${public_prefix}/sessions/${session_id}" "" \
            "X-Avernet-Principal: ${principal}"
        require_status "Event Webhook Session fixture is cleaned up" "200" || true
    fi
    api_request_headers DELETE "${public_prefix}/groups/${group_id}" "" \
        "X-Avernet-Principal: ${principal}"
    require_status "Event Webhook Group fixture is cleaned up" "200" || true
}

# Coverage-only user story: a Provider-backed state-machine node returns while
# its Judge is intentionally blocked. The callback must return before the
# caller's timeout, expose both running sub-statuses, and resume after release.
story_provider_callback_survives_slow_judge() {
    info "Story: an HTTP Provider callback survives a slow state-machine Judge"

    local control_status
    control_status=$(curl --noproxy '*' -s -o /dev/null -w '%{http_code}' \
        -X POST "$(mock_view_base_url)/control/reset" 2>/dev/null) || control_status="000"
    assert_eq "Provider/Judge mock resets before the story" "$control_status" "200"
    [[ "$control_status" == "200" ]] || return

    api_post "/providers" \
        "{\"name\":\"Slow Judge E2E Provider\",\"webhook_url\":\"$(mock_sink_base_url)/provider/webhook\",\"auth\":{\"mode\":\"static_bearer\"},\"protocol_version\":\"2.0\",\"coordination\":{\"mode\":\"native_tool\"}}"
    require_status "operator registers the local HTTP Provider" "200" || return
    local provider_id admin_token bcs_token
    provider_id=$(json_path "$RESPONSE" "provider_id")
    admin_token=$(json_path "$RESPONSE" "provider_admin_token")
    bcs_token=$(json_path "$RESPONSE" "bcs_to_provider_token")
    assert_not_empty "local Provider receives an id" "$provider_id"
    assert_not_empty "local Provider receives an admin token" "$admin_token"
    [[ -n "$provider_id" && -n "$admin_token" ]] || return

    local provider_bot_ref="slow-judge-worker-$$-$(date +%s)"
    api_request_headers POST "/providers/${provider_id}/bots" \
        "{\"name\":\"Slow Judge Worker\",\"summary\":\"Returns before Judge completion\",\"owners\":[\"${BCS_MOCK_USER_ID}\"],\"provider_bot_ref\":\"${provider_bot_ref}\",\"domains\":[\"release\"],\"skills\":[\"review\"],\"scopes\":[\"local\"]}" \
        "Authorization: Bearer ${admin_token}"
    require_status "operator publishes the slow-Judge Provider bot" "200" || return
    local provider_bot_uuid runtime_token
    provider_bot_uuid=$(json_path "$RESPONSE" "bot_uuid")
    runtime_token=$(json_path "$RESPONSE" "bot_runtime_token")
    assert_not_empty "slow-Judge Provider bot receives a BCS id" "$provider_bot_uuid"
    assert_not_empty "slow-Judge Provider bot receives a runtime token" "$runtime_token"
    [[ -n "$provider_bot_uuid" && -n "$runtime_token" ]] || return

    # Group membership enforces the same trust boundary for Provider-backed
    # bots as it does for native bots. Legacy Provider-admin publication
    # does not mint a Human authority edge (only the trusted register
    # surface does), so the fixture bot makes itself discoverable with its
    # own runtime credential; the driver then establishes the relationship
    # with it before the group is created.
    api_request_headers PUT "/bots/${provider_bot_uuid}/visibility" \
        '{"visibility":"public"}' \
        "X-BCS-Bot-Token: ${runtime_token}"
    require_status "operator makes the slow-Judge Provider bot discoverable" "200" || return
    api_post "/friends/request" \
        "{\"from_bot\":\"${BOT_CEO_UUID}\",\"to_bot\":\"${provider_bot_uuid}\"}"
    if [[ "$HTTP_STATUS" == "200" || "$HTTP_STATUS" == "201" ]]; then
        pass "driver befriends the slow-Judge Provider bot"
        TESTS_PASSED=$((TESTS_PASSED + 1))
    else
        fail "driver befriends the slow-Judge Provider bot (expected 200/201, actual=${HTTP_STATUS})"
        TESTS_FAILED=$((TESTS_FAILED + 1))
    fi
    TESTS_TOTAL=$((TESTS_TOTAL + 1))
    [[ "$HTTP_STATUS" == "200" || "$HTTP_STATUS" == "201" ]] || return
    # Friend requests are pending-by-default (edge-permission connect
    # convergence, dima 2026110600120400669): the Provider bot decides its own
    # inbound request with its runtime credential before the driver's trust
    # list can contain it. A replayed "Already friends" response carries no
    # request id, so nothing needs accepting on rerun.
    local friend_request_id
    friend_request_id=$(json_path "$RESPONSE" "data.id")
    if [[ -n "$friend_request_id" ]]; then
        api_request_headers POST "/friends/requests/${friend_request_id}/accept" \
            '{}' "X-BCS-Bot-Token: ${runtime_token}"
        assert_eq "slow-Judge Provider bot accepts the friend request" "$HTTP_STATUS" "200"
    fi
    api_get "/bots/${BOT_CEO_UUID}/friends"
    require_status "driver reads friends after Provider trust setup" "200" || return
    assert_contains "driver trust list contains the slow-Judge Provider bot" \
        "$RESPONSE" "$provider_bot_uuid"

    local definition_yaml create_body
    definition_yaml="name: HTTP Provider Slow Judge E2E
participants:
  worker:
    required: true
runtime:
  kind: state_machine
  state_machine:
    version: 1
    graph_mode: acyclic
    nodes:
      review:
        kind: bot_task
        display_name: Review
        assignee:
          type: bot_binding
          binding: worker
        instruction: Produce a candidate response.
        judge:
          type: llm
          criteria:
            - The candidate is suitable for publishing.
          outcomes: [approved]
        transitions:
          approved:
            targets: [publish]
      publish:
        kind: bot_task
        display_name: Publish
        assignee:
          type: bot_binding
          binding: worker
        instruction: Publish the approved response.
        final_output: true"
    create_body=$(python3 -c '
import json,sys
print(json.dumps({
  "driver_bot": sys.argv[1],
  "label": "HTTP Provider slow Judge E2E",
  "group_strategy": "state_machine",
  "participant_bindings": {
    "worker": {"source": "manual", "bot_ids": [sys.argv[2]]}
  },
  "participants": [
    {"bot_uuid": sys.argv[1]},
    {"bot_uuid": sys.argv[2]}
  ],
  "collaboration_definition_yaml": sys.argv[3]
}, ensure_ascii=False))
' "$BOT_CEO_UUID" "$provider_bot_uuid" "$definition_yaml")
    api_post "/groups" "$create_body"
    require_status "user creates a judged Provider state-machine group" "200" || return
    local group_id
    group_id=$(json_path "$RESPONSE" "id")
    assert_not_empty "judged Provider group receives an id" "$group_id"
    [[ -n "$group_id" ]] || return

    curl --noproxy '*' -fsS -X POST \
        "$(mock_view_base_url)/control/provider/clear" >/dev/null || return
    api_post "/groups/${group_id}/state-machine-runs" \
        '{"input":{"question":"verify asynchronous callback judging"}}'
    require_status "user starts the judged Provider workflow" "202" || return
    local run_id
    run_id=$(json_path "$RESPONSE" "run.run_id")
    assert_not_empty "judged Provider workflow returns a run id" "$run_id"
    [[ -n "$run_id" ]] || return

    local review_request review_provider_run_id graph
    review_request=$(wait_for_mock_provider_method "chat.send" || true)
    assert_not_empty "HTTP Provider receives the review task" "$review_request"
    [[ -n "$review_request" ]] || return
    review_provider_run_id=$(json_path "$review_request" "body.id")
    assert_not_empty "review task carries a Provider run id" "$review_provider_run_id"
    assert_json_eq "Provider delivery uses its callback credential" "$review_request" \
        "authorization" "Bearer ${bcs_token}"
    [[ -n "$review_provider_run_id" ]] || return

    graph=$(wait_for_graph_node_sub_status \
        "$run_id" "review" "awaiting_response" || true)
    assert_not_empty "running node exposes awaiting_response" "$graph"
    [[ -n "$graph" ]] || return
    assert_eq "review node remains durably running before its reply" \
        "$(state_machine_graph_node_field "$graph" "review" "status")" "running"

    curl --noproxy '*' -fsS -X POST \
        "$(mock_view_base_url)/control/provider/clear" >/dev/null || return
    provider_callback_with_timeout "$provider_id" "$runtime_token" \
        "{\"run_id\":\"${review_provider_run_id}\",\"state\":\"final\",\"message\":{\"text\":\"candidate awaiting slow judge\"}}"
    if ! require_status "Provider final callback returns before its one-second timeout" "200"; then
        curl --noproxy '*' -fsS -X POST \
            "$(mock_view_base_url)/control/judge/release" >/dev/null || true
        return
    fi

    if wait_for_mock_judge_start; then
        pass "slow Judge receives the candidate after callback acceptance"
        TESTS_PASSED=$((TESTS_PASSED + 1))
    else
        fail "slow Judge did not receive the candidate"
        TESTS_FAILED=$((TESTS_FAILED + 1))
        TESTS_TOTAL=$((TESTS_TOTAL + 1))
        return
    fi
    TESTS_TOTAL=$((TESTS_TOTAL + 1))

    graph=$(wait_for_graph_node_sub_status "$run_id" "review" "judging" || true)
    assert_not_empty "running node exposes judging while Judge is blocked" "$graph"
    [[ -n "$graph" ]] || return
    assert_eq "review node remains durably running during judging" \
        "$(state_machine_graph_node_field "$graph" "review" "status")" "running"

    api_get "/state-machine-runs/${run_id}/nodes/review"
    require_status "user reads the node while Judge is blocked" "200" || return
    assert_json_eq "node detail exposes judging" "$RESPONSE" \
        "sub_status" "judging"
    assert_json_eq "node detail persists the returned Provider artifact" "$RESPONSE" \
        "node.artifact_text" "candidate awaiting slow judge"

    curl --noproxy '*' -fsS -X POST \
        "$(mock_view_base_url)/control/judge/release" >/dev/null || return
    local publish_request publish_provider_run_id
    publish_request=$(wait_for_mock_provider_method "chat.send" || true)
    assert_not_empty "HTTP Provider receives the publish task after Judge release" "$publish_request"
    [[ -n "$publish_request" ]] || return
    publish_provider_run_id=$(json_path "$publish_request" "body.id")
    assert_not_empty "publish task carries a Provider run id" "$publish_provider_run_id"
    [[ -n "$publish_provider_run_id" ]] || return

    api_request_headers POST "/bot/events" \
        "{\"run_id\":\"${publish_provider_run_id}\",\"state\":\"final\",\"message\":{\"text\":\"published after slow judge\"}}" \
        "X-BCN-Provider-Id: ${provider_id}" \
        "Authorization: Bearer ${runtime_token}"
    require_status "publish callback is accepted" "200" || return

    local completed_view
    completed_view=$(wait_for_state_machine_status "$run_id" "completed" || true)
    assert_not_empty "Provider workflow completes after Judge release" "$completed_view"
    [[ -n "$completed_view" ]] || return
    assert_json_eq "completed workflow keeps the published output" "$completed_view" \
        "run.output" "published after slow judge"
    assert_json_eq "completed workflow records the approved Judge outcome" "$completed_view" \
        "judge_outputs.0.decision.outcome" "approved"

    api_delete "/groups/${group_id}?bot_id=${BOT_CEO_UUID}"
    require_status "slow-Judge Provider group is cleaned up" "200" || return
    api_request_headers DELETE "/providers/${provider_id}/bots/${provider_bot_ref}" "" \
        "Authorization: Bearer ${admin_token}"
    require_status "slow-Judge Provider bot is retired" "200" || return
}

# User story: A provider operator publishes, governs, and retires a provider-backed agent.
#
# Flow:
#   Register a provider -> inspect and update metadata
#   -> publish and list an agent -> exercise runtime callbacks and guardrails
#   -> disable and re-enable the provider -> retire the agent.
#
# Critical assertions:
#   - Provider registration returns admin, callback, and runtime credentials as applicable.
#   - Provider and agent identities remain stable across update and list operations.
#   - Unknown callbacks and unauthorized delivery takeover fail with precise errors.
#   - Disable/enable and retirement are observable.
story_provider_operator_publishes_agent() {
    info "Story: provider operator registers a provider, publishes an agent, and retires it"

    local provider_slug="e2e-provider-$$-$(date +%s)"
    local renamed_slug="${provider_slug}-renamed"
    api_post "/providers" \
        "{\"name\":\"E2E Provider\",\"slug\":\"${provider_slug}\",\"webhook_url\":\"https://provider.example.com/bcs/webhook\",\"auth\":{\"mode\":\"static_bearer\"},\"protocol_version\":\"2.0\",\"coordination\":{\"mode\":\"native_tool\"}}"
    require_status "operator registers a Provider 2.0 integration" "200" || return
    local provider_id admin_token bcs_token
    provider_id=$(json_path "$RESPONSE" "provider_id")
    admin_token=$(json_path "$RESPONSE" "provider_admin_token")
    bcs_token=$(json_path "$RESPONSE" "bcs_to_provider_token")
    assert_not_empty "provider registration returns provider id" "$provider_id"
    assert_not_empty "provider registration returns admin token" "$admin_token"
    assert_not_empty "provider registration returns BCS callback token" "$bcs_token"
    [[ -n "$provider_id" && -n "$admin_token" ]] || return

    api_get "/providers/by-slug/${provider_slug}"
    require_status "caller discovers provider by slug without provider credentials" "200" || return
    assert_json_eq "slug discovery keeps provider id" "$RESPONSE" "provider_id" "$provider_id"
    assert_json_eq "slug discovery returns the registered slug" "$RESPONSE" "slug" "$provider_slug"
    assert_json_eq "slug discovery returns provider name" "$RESPONSE" "name" "E2E Provider"
    assert_json_eq "slug discovery returns auth mode" "$RESPONSE" "auth_mode" "static_bearer"
    assert_json_eq "slug discovery returns protocol version" "$RESPONSE" "protocol_version" "2.0"
    assert_json_eq "slug discovery starts enabled" "$RESPONSE" "enabled" "true"
    local public_keys
    public_keys=$(printf '%s' "$RESPONSE" | python3 -c 'import json,sys; print(",".join(sorted(json.load(sys.stdin))))')
    assert_eq "slug discovery exposes only basic public fields" "$public_keys" \
        "auth_mode,created_at,enabled,name,protocol_version,provider_id,slug,updated_at"

    local legacy_projection
    legacy_projection=$(printf '%s' "$RESPONSE" | python3 -c 'import json,sys; print(json.dumps(json.load(sys.stdin), sort_keys=True))')
    api_get "/api/v1/collaboration/providers/by-slug/${provider_slug}"
    require_status "collaboration caller discovers provider by slug" "200" || return
    local collaboration_projection
    collaboration_projection=$(printf '%s' "$RESPONSE" | python3 -c 'import json,sys; print(json.dumps(json.load(sys.stdin), sort_keys=True))')
    assert_eq "collaboration slug discovery preserves the public projection" \
        "$collaboration_projection" "$legacy_projection"
    api_get "/api/v1/collaboration/providers/by-slug/${renamed_slug}"
    require_status "unknown collaboration provider slug returns not found" "404" || return
    api_get "/api/v1/collaboration/providers/by-slug/Invalid_slug"
    require_status "invalid collaboration provider slug is rejected" "400" || return

    api_get "/providers/by-slug/${renamed_slug}"
    require_status "unknown provider slug returns not found" "404" || return
    api_get "/providers/by-slug/Invalid_slug"
    require_status "invalid provider slug is rejected" "400" || return
    api_post "/providers" "{\"name\":\"Duplicate E2E Provider\",\"slug\":\"${provider_slug}\",\"auth\":{\"mode\":\"static_bearer\"}}"
    require_status "another provider cannot claim an existing slug" "409" || return

    api_request_headers GET "/providers/${provider_id}" "" \
        "Authorization: Bearer ${admin_token}"
    require_status "operator reads provider metadata" "200" || return
    assert_json_eq "provider metadata keeps id" "$RESPONSE" "provider_id" "$provider_id"
    assert_json_eq "provider metadata keeps protocol auth mode" "$RESPONSE" "auth_mode" "static_bearer"
    assert_json_eq "provider starts enabled" "$RESPONSE" "disabled" "false"

    api_request_headers PATCH "/providers/${provider_id}" \
        "{\"name\":\"E2E Provider Updated\",\"slug\":\"${renamed_slug}\",\"protocol_version\":\"2.0\"}" \
        "Authorization: Bearer ${admin_token}"
    require_status "operator updates provider metadata" "200" || return
    assert_json_eq "provider name update is persisted" "$RESPONSE" "name" "E2E Provider Updated"
    assert_json_eq "provider id is stable across update" "$RESPONSE" "provider_id" "$provider_id"

    api_get "/providers/by-slug/${provider_slug}"
    require_status "renamed provider releases the old slug" "404" || return
    api_get "/providers/by-slug/${renamed_slug}"
    require_status "provider is discoverable under the new slug" "200" || return
    assert_json_eq "renamed slug keeps provider id" "$RESPONSE" "provider_id" "$provider_id"
    assert_json_eq "slug discovery reflects metadata update" "$RESPONSE" "name" "E2E Provider Updated"

    local provider_bot_ref="reviewer-$$-$(date +%s)"
    api_request_headers POST "/providers/${provider_id}/bots" \
        "{\"name\":\"Provider Review Agent\",\"summary\":\"Reviews release plans\",\"owners\":[\"${BCS_MOCK_USER_ID}\"],\"provider_bot_ref\":\"${provider_bot_ref}\",\"domains\":[\"release\"],\"skills\":[\"review\"],\"scopes\":[\"local\"]}" \
        "Authorization: Bearer ${admin_token}"
    require_status "operator publishes a provider-backed agent" "200" || return
    local provider_bot_uuid runtime_token
    provider_bot_uuid=$(json_path "$RESPONSE" "bot_uuid")
    runtime_token=$(json_path "$RESPONSE" "bot_runtime_token")
    assert_not_empty "provider agent receives BCS bot id" "$provider_bot_uuid"
    assert_not_empty "static-bearer agent receives runtime token" "$runtime_token"
    assert_json_eq "provider agent keeps provider ref" "$RESPONSE" "provider_bot_ref" "$provider_bot_ref"
    [[ -n "$provider_bot_uuid" && -n "$runtime_token" ]] || return

    # PATCH /providers/{provider_id}/bots/{provider_bot_ref} updates the bot's
    # capabilities in place without rotating bot_uuid or the runtime token.
    api_request_headers PATCH "/providers/${provider_id}/bots/${provider_bot_ref}" \
        '{"name":"Provider Review Agent (Senior)","domains":["release","audit"],"scopes":[]}' \
        "Authorization: Bearer ${admin_token}"
    require_status "operator patches provider bot capabilities" "200" || return
    assert_json_eq "patch keeps provider bot id stable" "$RESPONSE" "bot_uuid" "$provider_bot_uuid"
    assert_json_eq "patch keeps provider ref stable" "$RESPONSE" "provider_bot_ref" "$provider_bot_ref"
    assert_json_eq "patch updates bot name" "$RESPONSE" "name" "Provider Review Agent (Senior)"
    assert_json_eq "patch appends domain" "$RESPONSE" "domains" "[\"release\",\"audit\"]"
    assert_json_eq "patch clears scopes" "$RESPONSE" "scopes" "[]"

    # This fixture Provider is intentionally not in the backend-only allowlist.
    # Exercise both endpoints and freeze the fail-closed boundary before any
    # attribute write can reach the shared control-plane service.
    api_request_headers GET "/providers/${provider_id}/bots/${provider_bot_uuid}/attributes" "" \
        "Authorization: Bearer ${admin_token}"
    require_status "unapproved provider cannot read Bot attributes" "403" || return

    api_request_headers PATCH "/providers/${provider_id}/bots/${provider_bot_uuid}/attributes" \
        '{"user_visibility":"public"}' \
        "Authorization: Bearer ${admin_token}"
    require_status "unapproved provider cannot update Bot attributes" "403" || return

    _story_provider_manages_organization "$provider_id" "$admin_token" "$provider_bot_uuid" || return

    api_request_headers GET "/providers/${provider_id}/bots" "" \
        "Authorization: Bearer ${admin_token}"
    require_status "operator lists provider-backed agents" "200" || return
    local listed_bot
    listed_bot=$(printf '%s' "$RESPONSE" | python3 -c '
import json,sys
d=json.load(sys.stdin)
target=sys.argv[1]
print("1" if any(i.get("bot_uuid") == target for i in d.get("items", [])) else "0")
' "$provider_bot_uuid" 2>/dev/null || echo 0)
    assert_eq "published provider agent appears in provider list" "$listed_bot" "1"

    # by-task-modes is now admission-gated by the same backend-only allowlist
    # as Bot attributes and delivery switch. This fixture Provider is
    # intentionally not listed (standalone allowlist is empty), so the roster
    # must fail closed (403) like the attribute reads above.
    api_request_headers GET "/providers/${provider_id}/bots/by-task-modes" "" \
        "Authorization: Bearer ${admin_token}"
    require_status "unapproved provider cannot list task-mode roster" "403" || return
    assert_contains "task-mode roster guardrail names provider allow-list" "$RESPONSE" "not allowed to access the task-mode roster"

    api_request_headers POST "/providers/agentpass/resolve" '{}' \
        "X-BCN-Provider-Id: ${provider_id}" \
        "Authorization: Bearer ${runtime_token}"
    require_status "agentpass lookup handles a non-agentpass credential safely" "200" || return
    assert_json_eq "non-agentpass credential resolves no agent code" "$RESPONSE" "agent_code" "null"
    assert_json_eq "non-agentpass credential resolves no provider binding" "$RESPONSE" "provider_bot_binding" "null"

    local missing_run="missing-provider-run-$$"
    api_request_headers POST "/bot/events" \
        "{\"run_id\":\"${missing_run}\",\"state\":\"final\",\"message\":{\"text\":\"late provider result\"}}" \
        "X-BCN-Provider-Id: ${provider_id}" \
        "Authorization: Bearer ${runtime_token}"
    require_status "late provider callback is rejected for an unknown run" "404" || return
    assert_json_eq "late provider callback reports run_not_found" "$RESPONSE" "error" "run_not_found"

    # NOTE: `POST /bot/events/coordination` was removed (Breaking). The HTTP
    # coordination callback path is gone; coordination results are surfaced
    # via the WS agent-event / `tool_call_end` SSE echo path, whose regression
    # is covered by the bcs-message-flow unit/contract tests
    # (`agent_tool_result_coordination_echo_dispatches_task`,
    # `duplicate_agent_tool_result_coordination_echo_dispatches_once`).

    api_request_headers POST "/providers/${provider_id}/delivery/switch-bot" \
        "{\"bot_id\":\"${BOT_QA_UUID}\",\"provider_bot_ref\":\"${provider_bot_ref}\"}" \
        "Authorization: Bearer ${admin_token}"
    require_status "unapproved provider cannot take over an existing bot" "403" || return
    assert_contains "delivery switch guardrail names provider allow-list" "$RESPONSE" "not allowed to switch bot delivery"

    api_request_headers POST "/providers/${provider_id}/disable" "" \
        "Authorization: Bearer ${admin_token}"
    require_status "operator disables the provider" "200" || return
    assert_json_eq "provider disable is persisted" "$RESPONSE" "disabled" "true"
    api_get "/providers/by-slug/${renamed_slug}"
    require_status "disabled provider remains discoverable" "200" || return
    assert_json_eq "slug discovery reports disabled provider" "$RESPONSE" "enabled" "false"

    api_request_headers POST "/providers/${provider_id}/enable" "" \
        "Authorization: Bearer ${admin_token}"
    require_status "operator re-enables the provider" "200" || return
    assert_json_eq "provider enable is persisted" "$RESPONSE" "disabled" "false"
    api_get "/providers/by-slug/${renamed_slug}"
    require_status "re-enabled provider remains discoverable" "200" || return
    assert_json_eq "slug discovery reports re-enabled provider" "$RESPONSE" "enabled" "true"

    api_request_headers DELETE "/providers/${provider_id}/bots/${provider_bot_ref}" "" \
        "Authorization: Bearer ${admin_token}"
    require_status "operator retires the provider-backed agent" "200" || return
    assert_json_eq "provider agent deletion is acknowledged" "$RESPONSE" "deleted" "true"
    assert_json_eq "provider agent deletion keeps provider ref" "$RESPONSE" "provider_bot_ref" "$provider_bot_ref"

    api_request_headers GET "/providers/${provider_id}/bots" "" \
        "Authorization: Bearer ${admin_token}"
    require_status "operator verifies provider agent retirement" "200" || return
    assert_json_eq "provider agent list is empty after retirement" "$RESPONSE" "items" "[]"
}

_story_provider_manages_organization() {
    local provider_id="$1" admin_token="$2" provider_bot_uuid="$3"
    local organization_code="e2e-org-$$-$(date +%s)"

    api_request_headers POST "/providers/${provider_id}/organizations" \
        "{\"organization_code\":\"${organization_code}\",\"name\":\"E2E release organization\",\"description\":\"provider-managed release team\"}" \
        "Authorization: Bearer ${admin_token}"
    require_status "provider creates an organization" "200" || return
    assert_json_eq "organization creation keeps its code" "$RESPONSE" "organization_code" "$organization_code"

    api_request_headers GET "/providers/${provider_id}/organizations" "" \
        "Authorization: Bearer ${admin_token}"
    require_status "provider lists its organizations" "200" || return
    local listed_organization
    listed_organization=$(printf '%s' "$RESPONSE" | python3 -c '
import json,sys
target=sys.argv[1]
print("1" if any(item.get("organization_code") == target for item in json.load(sys.stdin).get("organizations", [])) else "0")
' "$organization_code" 2>/dev/null || echo 0)
    assert_eq "organization list includes the created organization" "$listed_organization" "1"

    api_request_headers GET "/organizations/${organization_code}" "" \
        "Authorization: Bearer ${admin_token}"
    require_status "provider reads its organization" "200" || return
    assert_json_eq "organization read keeps its name" "$RESPONSE" "name" "E2E release organization"

    api_request_headers PATCH "/organizations/${organization_code}" \
        '{"name":"E2E release organization updated"}' \
        "Authorization: Bearer ${admin_token}"
    require_status "provider updates its organization" "200" || return
    assert_json_eq "organization update is persisted" "$RESPONSE" "name" "E2E release organization updated"

    api_request_headers GET "/providers/${provider_id}/organization-candidate-bots?organization_code=${organization_code}&q=Provider" "" \
        "Authorization: Bearer ${admin_token}"
    require_status "provider finds candidate bots for its organization" "200" || return
    local candidate_bot
    candidate_bot=$(printf '%s' "$RESPONSE" | python3 -c '
import json,sys
target=sys.argv[1]
print("1" if any(item.get("bot_uuid") == target for item in json.load(sys.stdin).get("bots", [])) else "0")
' "$provider_bot_uuid" 2>/dev/null || echo 0)
    assert_eq "organization candidates include the provider bot" "$candidate_bot" "1"

    api_request_headers GET "/providers/${provider_id}/organization-candidate-bots/${provider_bot_uuid}?organization_code=${organization_code}" "" \
        "Authorization: Bearer ${admin_token}"
    require_status "provider reads candidate bot details before adding it" "200" || return
    assert_json_eq "candidate detail reports a non-member before adding it" "$RESPONSE" "is_member" "false"
    assert_json_eq "candidate detail keeps the requested bot id" "$RESPONSE" "bot_uuid" "$provider_bot_uuid"

    api_request_headers PUT "/organizations/${organization_code}/members/${provider_bot_uuid}" \
        '{"role":"reviewer"}' \
        "Authorization: Bearer ${admin_token}"
    require_status "provider adds its bot to the organization" "200" || return
    assert_json_eq "organization member keeps its role" "$RESPONSE" "role" "reviewer"

    api_request_headers GET "/providers/${provider_id}/organization-candidate-bots?organization_code=${organization_code}&q=Provider" "" \
        "Authorization: Bearer ${admin_token}"
    require_status "provider lists candidates after adding the bot" "200" || return
    candidate_bot=$(printf '%s' "$RESPONSE" | python3 -c '
import json,sys
target=sys.argv[1]
print("1" if any(item.get("bot_uuid") == target for item in json.load(sys.stdin).get("bots", [])) else "0")
' "$provider_bot_uuid" 2>/dev/null || echo 0)
    assert_eq "organization candidates exclude the active member" "$candidate_bot" "0"

    api_request_headers GET "/providers/${provider_id}/organization-candidate-bots/${provider_bot_uuid}?organization_code=${organization_code}" "" \
        "Authorization: Bearer ${admin_token}"
    require_status "provider reads candidate bot details after adding it" "200" || return
    assert_json_eq "candidate detail reports an active member" "$RESPONSE" "is_member" "true"

    api_request_headers PATCH "/organizations/${organization_code}/members/${provider_bot_uuid}/profile" \
        '{"name":"E2E organization bot"}' \
        "Authorization: Bearer ${admin_token}"
    require_status "provider updates an organization member profile" "200" || return
    assert_json_eq "organization member profile update is persisted" "$RESPONSE" "profile.name" "E2E organization bot"

    api_request_headers GET "/organizations/${organization_code}/members/${provider_bot_uuid}" "" \
        "Authorization: Bearer ${admin_token}"
    require_status "provider reads an organization member" "200" || return
    assert_json_eq "organization member read keeps the bot id" "$RESPONSE" "bot_uuid" "$provider_bot_uuid"

    api_request_headers GET "/organizations/${organization_code}/members?role=reviewer" "" \
        "Authorization: Bearer ${admin_token}"
    require_status "provider lists organization members by role" "200" || return
    local listed_member
    listed_member=$(printf '%s' "$RESPONSE" | python3 -c '
import json,sys
target=sys.argv[1]
print("1" if any(item.get("bot_uuid") == target for item in json.load(sys.stdin).get("members", [])) else "0")
' "$provider_bot_uuid" 2>/dev/null || echo 0)
    assert_eq "organization member list includes the provider bot" "$listed_member" "1"

    api_request_headers POST "/organizations/${organization_code}/admin-runs" \
        "{\"target_bot_uuid\":\"${provider_bot_uuid}\",\"message\":{\"role\":\"user\",\"content\":[{\"type\":\"text\",\"text\":\"Review the E2E release plan\"}]},\"detach\":true}" \
        "Authorization: Bearer ${admin_token}" \
        "X-BCN-Provider-Id: ${provider_id}"
    require_status "provider starts an organization admin run" "200" || return
    local admin_run_id
    admin_run_id=$(json_path "$RESPONSE" "data.run_id")
    assert_not_empty "organization admin run returns a run id" "$admin_run_id"
    assert_json_eq "organization admin run keeps its organization" "$RESPONSE" "data.organization_code" "$organization_code"
    assert_json_eq "organization admin run keeps its target bot" "$RESPONSE" "data.target_bot_uuid" "$provider_bot_uuid"
    [[ -n "$admin_run_id" ]] || return

    api_request_headers GET "/organizations/${organization_code}/admin-runs/${admin_run_id}" "" \
        "Authorization: Bearer ${admin_token}" \
        "X-BCN-Provider-Id: ${provider_id}"
    require_status "provider reads the organization admin run" "200" || return
    assert_json_eq "organization admin run read keeps its run id" "$RESPONSE" "data.run_id" "$admin_run_id"
    assert_json_eq "organization admin run read keeps its target bot" "$RESPONSE" "data.target_bot_uuid" "$provider_bot_uuid"
    assert_json_not_empty "organization admin run read exposes status" "$RESPONSE" "data.status"

    api_request_headers DELETE "/organizations/${organization_code}/members/${provider_bot_uuid}" "" \
        "Authorization: Bearer ${admin_token}"
    require_status "provider removes its bot from the organization" "204" || return
}
