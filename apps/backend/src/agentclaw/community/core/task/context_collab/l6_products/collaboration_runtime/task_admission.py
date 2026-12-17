"""Private admission facts for one authenticated HandOff creation, never DSL input."""

from ...errors import ContextCollabValidationError as Invalid
from ..product_profile_service.candidate_scope import TASK_BUSINESS_CANDIDATE_HOOK
from ..product_profile_service.task_recruitment import active_task_admission
from .worker_skills import standard_operations


def task_creation(binding, options, profile_id, pending):
    admission = active_task_admission()
    reserved = binding.hook == TASK_BUSINESS_CANDIDATE_HOOK
    if admission is None and not reserved:
        return None
    selection = options.selection if options and options.selection else {}
    if (
        admission is None
        or not reserved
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
        raise Invalid("task scenario requires an authorized single HandOff")
    return admission


def freeze_task(admission, scoped_host, skills):
    # This runs only for new requests, never to reinterpret a committed receipt.
    scope = scoped_host.refresh()
    if scope.kind != "allowlist":
        raise Invalid("task requires a restricted candidate scope")
    result = {"scenario": "task", "version": 1, "policy_version": "v1"}
    if standard_operations(skills):
        result["worker_skills"] = "openclaw-repo@1"
    if admission.selector is not None:
        resolver = scoped_host.policy.hooks[scoped_host.binding.hook]
        target = resolver.resolve_target(admission.initiator, admission.selector, scope)
        if target not in scope.bot_ids:
            raise Invalid("unavailable task target")
        result["initial_target_uuid"] = target
    return result
