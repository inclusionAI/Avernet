# Scoped HandOff recruitment

The original Product Collet create route accepts the optional top-level
`candidate_scope_hook` and optional `collaboration.parameters.target_bot`.
Use a registered name explicitly exposed to the authenticated ingress. Never
resolve a module, URL or script from the caller. `public`, internal hooks,
unknown names, explicit null, and the old `collaboration.scenario` are rejected.
With either option, require an explicit single-root `CollabModeHandOff`, default
product, stable request ID, trusted initiator, no Profile, no custom bindings
and no caller-provided allowlist. Without either option ordinary creation is unchanged.

The business Entry fixes `task_business_candidates`. Only this business policy
uses `_PRE` / `_PROD` directory names, intersected with the live Space. With
only a target, use the default bounded initiator Space and an exact, unique
name or full ID. Public discovery cannot select an initial target. Neither
selection grants a wider scope for later dispatches.

Task and ordinary HandOff share the same deployment-restricted Product creation
ingress, tenant/environment resolution and G1 checks. Product hook grants are scoped to the ingress. The fixed system actor identifies
the ingress, not an authenticated individual Bot. The deployment must restrict
access and ensure that trusted callers supply their own initiator identity.
The browser alias cannot bind an initiator or opt into task creation. Roll out
by enabling the task consumer only for approved callers. To stop new work,
disable the consumer or restrict ingress; retain hooks for in-flight instances.

Trusted middleware can bind `request.state.required_candidate_scope` to a
`CandidateScopeBinding` before delivery. Mismatched or missing hook or initiator
then fails closed. This is not a JSON field or header. Without that upstream
binding, an unscoped fresh request cannot be distinguished from ordinary work.
Do not enable mandatory-scope deployments before installing the trusted binding.
No public fallback is allowed for scoped work. The runtime freezes an optional initial
target in the creation snapshot. Only initial recruitment is pinned; successor
selection and dispatch remain subject to live scope. Changing a selector under
the same request ID conflicts. A denied target is not replaced by another Bot.
Task instances reject whole-rollout replacements. Since the trusted interactive
ingress does not distinguish automation from manual intervention, both consume
the same one-stage revision budget. Identical command replays use the receipt.

For standard name-only Worker operations, only a server grant permitting
repository lookup freezes the
[restricted repository lookup policy](../collaboration_host/README.md#execution-and-authority).
The first and later Workers follow their assigned operations, never a path from
the request. Neither repository presence nor successful delivery grants access.

New recruitment snapshots use version 2 without scenario. Version 1 is read
only for existing snapshots and requires its original explicit repository grant.
Binding, selector and caller stay in the original idempotency fingerprint.
Deploy consumers and servers in coordination: there is no dual-write fallback.

See [admission](task_recruitment.py), [scope resolution](candidate_scope.py) and
[snapshot preflight](../collaboration_runtime/task_admission.py).
