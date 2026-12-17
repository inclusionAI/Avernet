# Restricted task HandOff

Only the original Product Collet create route admits `collaboration.scenario: task`.
Use an explicit `CollabModeHandOff`, a single rollout, stable request ID, no Profile,
no custom bindings or caller-supplied scope, and the trusted initiator UUID.
`parameters.target_bot` is optional. Supply exactly one complete `bot_id` or
exact `bot_name` from the same deployment directory. Both ID and name come
from `_PRE` in pre and `_PROD` in prod. No cross-environment name fallback.

Task and ordinary HandOff share the same deployment-restricted Product creation
ingress, tenant/environment resolution and G1 checks. There is no additional
per-task signature, grant list or enable flag. The fixed system actor identifies
the ingress, not an authenticated individual Bot. The deployment must restrict
access and ensure that trusted callers supply their own initiator identity.
The browser alias cannot bind an initiator or opt into task creation. Roll out
by enabling the task consumer only for approved callers. To stop new work,
disable the consumer or restrict ingress; retain hooks for in-flight instances.

The live Space allowlist narrows the environment directory plus the authorized
initiator. No public fallback is allowed. The runtime freezes an optional initial
target in the creation snapshot. Only initial recruitment is pinned; successor
selection and dispatch remain subject to live scope. Changing a selector under
the same request ID conflicts. A denied target is not replaced by another Bot.
Task instances reject whole-rollout replacements. Since the trusted interactive
ingress does not distinguish automation from manual intervention, both consume
the same one-stage revision budget. Identical command replays use the receipt.

For standard name-only Worker operations, new task admissions freeze the
[restricted repository lookup policy](../collaboration_host/README.md#execution-and-authority).
The first and later Workers follow their assigned operations, never a path from
the request. Neither repository presence nor successful delivery grants access.

See [admission](task_recruitment.py), [scope resolution](candidate_scope.py) and
[snapshot preflight](../collaboration_runtime/task_admission.py).
