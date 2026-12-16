# Restricted task HandOff

Only the original Product Collet create route admits `collaboration.scenario: task`.
Use an explicit `CollabModeHandOff`, a single rollout, stable request ID, no Profile,
no custom bindings or caller-supplied scope, and the authenticated initiator UUID.
`parameters.target_bot` is optional. Supply exactly one complete `bot_id` or
canonical `bot_name`. A declaration is not proof of identity. The gateway must
authenticate the caller and strip client-supplied principal headers before signing.

Only the Task HTTP adapter reads `AGENTCLAW_TASK_RECRUITMENT` on explicit task creation. Its JSON shape is
`{"enabled":false,"grants":[]}` by default. Each grant is an exact ordered tuple
`[tenant, environment, numericAppId, agentCode, botUuid]`. A missing or malformed
policy denies task creation. Configure grants through trusted deployment settings
only, after signed ingress and tenant resolution have been verified. Disable new
work by removing the opt-in on every worker. Existing records retain their hooks.
The ordinary Product routes retain their previous trusted-ingress requirements;
the task create guard does not secure access to other routes.

The live Space allowlist narrows the environment directory plus the authorized
initiator. No public fallback is allowed. The runtime freezes an optional initial
target in the creation snapshot. Only initial recruitment is pinned; successor
selection and dispatch remain subject to live scope. Changing a selector under
the same request ID conflicts. A denied target is not replaced by another Bot.
Task instances reject whole-rollout replacements. Since the trusted interactive
ingress does not distinguish automation from manual intervention, both consume
the same one-stage revision budget. Identical command replays use the receipt.

See [admission](task_recruitment.py), [scope resolution](candidate_scope.py) and
[snapshot preflight](../collaboration_runtime/task_admission.py).
