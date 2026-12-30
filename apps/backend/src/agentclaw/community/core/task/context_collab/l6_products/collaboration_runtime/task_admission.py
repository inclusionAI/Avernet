"""Private admission facts for one authenticated HandOff creation, never DSL input."""

from ...errors import ContextCollabValidationError as Invalid
from ..product_profile_service.candidate_scope import (
    INITIATOR_BOT_SPACE_CANDIDATE_HOOK,
    PRODUCT_HOOK_GRANTS,
)
from ..product_profile_service.task_recruitment import active_task_admission
from .worker_skills import standard_operations


def task_creation(binding, options, profile_id, pending):
    admission = active_task_admission()
    reserved = binding.hook in PRODUCT_HOOK_GRANTS
    if admission is None and not reserved:
        return None
    selection = options.selection if options and options.selection else {}
    if (
        admission is None
        or binding.hook != admission.hook
        or (not reserved and (
            binding.hook != INITIATOR_BOT_SPACE_CANDIDATE_HOOK or admission.selector is None
        ))
        or (reserved and PRODUCT_HOOK_GRANTS[binding.hook].caller != admission.caller)
        or binding.reference != admission.initiator
        or not admission.caller
        or profile_id is not None
        or pending is not None
        or selection.get("kind") != "standard_mode"
        or selection.get("mode") != "CollabModeHandOff"
        or selection["parameters"].get("max_rollout_num", 1) != 1
        or not options.request_id
        or options.bindings
        or options.product_key not in (None, "agent_collaboration")
    ):
        raise Invalid("scoped recruitment requires an authorized single HandOff")
    return admission


def freeze_task(admission, scoped_host, skills):
    # This runs only for new requests, never to reinterpret a committed receipt.
    scope = scoped_host.refresh()
    if scope.kind != "allowlist":
        raise Invalid("recruitment requires a restricted candidate scope")
    result = {"version": 2, "policy_version": "v1"}
    grant = PRODUCT_HOOK_GRANTS.get(admission.hook)
    if grant and grant.repository_workers and standard_operations(skills):
        result["worker_skills"] = "openclaw-repo@1"
    if admission.selector is not None:
        resolver = scoped_host.policy.hooks[scoped_host.binding.hook]
        if not callable(getattr(resolver, "resolve_target", None)):
            raise Invalid("candidate hook does not support an initial target")
        target = resolver.resolve_target(admission.initiator, admission.selector, scope)
        if target not in scope.bot_ids:
            raise Invalid("unavailable task target")
        result["initial_target_uuid"] = target
    elif admission.search_query:
        result["initial_search_query"] = admission.search_query
    return result
