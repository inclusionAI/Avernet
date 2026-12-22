"""Static representative tri-account kit catalog."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class KitSpec:
    cmd: str
    profile: str
    extra: tuple[str, ...] = ()
    station: str | None = None
    templates: str | None = None
    cli: bool = False
    binary: bool = False
    receiver: bool = False


KIT_SPECS: dict[str, KitSpec] = {
    "kit-operator-cli": KitSpec("dual-operator-cli-run", "profile.json", cli=True),
    "kit-b2-operator-cli": KitSpec("dual-operator-cli-run", "profile.json", cli=True),
    "kit-b13-service-registration": KitSpec("dual-operator-cli-run", "profile.json", cli=True),
    "kit-collaboration-team": KitSpec("dual-collaboration-team-run", "profile.json", cli=True),
    "kit-group-context": KitSpec("dual-group-context-run", "profile.json", cli=True),
    "kit-channel-cli": KitSpec("dual-channel-run", "profile.json", cli=True),
    "kit-b12-channel-terminal": KitSpec("dual-channel-run", "profile.json", cli=True),
    "kit-session-cli-shared": KitSpec("dual-session-run", "profile-lifecycle.json", ("--case", "lifecycle"), cli=True),
    "kit-b16-session-edges": KitSpec("dual-session-run", "profile-collection.json", ("--case", "collection"), cli=True),
    "kit-b1-direct-chat": KitSpec("dual-direct-chat-run", "profile.json", ("--case", "direct-chat"), cli=True),
    "kit-b10-session-terminal": KitSpec("dual-session-run", "profile-lifecycle.json", ("--case", "lifecycle"), cli=True),
    "kit-b11-group-config": KitSpec("dual-custom-collaboration-run", "profile.json", cli=True),
    "kit-b14-chat-file-terminal": KitSpec("dual-session-file-run", "profile.json", cli=True),
    "kit-b17-recent-activity": KitSpec("dual-workspace-group-run", "profile-lifecycle.json", ("--case", "lifecycle")),
    "kit-b18-invitation-preflight": KitSpec("dual-workspace-group-run", "profile-governance.json", ("--case", "governance")),
    "kit-b20-discover-branches": KitSpec("dual-edge-friend-mutation-run", "profile-gateway.json", ("--case", "error-admission-branches"), station="profile-station.json"),
    "kit-b3-custom-collaboration": KitSpec("dual-custom-collaboration-run", "profile.json", cli=True),
    "kit-b4-slow-judge": KitSpec("dual-slow-judge-run", "profile.json", cli=True, binary=True),
    "kit-b9-session-group-page": KitSpec("dual-session-run", "profile-bot-groups.json", ("--case", "bot-groups"), cli=True),
    "kit-channel-bindings": KitSpec("dual-channel-bindings-run", "profile.json"),
    "kit-delivery-policy": KitSpec("dual-delivery-policy-run", "profile.json", ("--case", "delivery-policy"), cli=True),
    "kit-edge-admission": KitSpec("dual-edge-read-run", "profile.json", ("--case", "admission")),
    "kit-edge-bot-search": KitSpec("dual-edge-read-run", "profile.json", ("--case", "bot-search-candidates")),
    "kit-network-read": KitSpec("dual-network-read-run", "profile-bots-query.json", ("--case", "bots-query")),
    "kit-network-register": KitSpec("dual-network-register-run", "profile.json"),
    "kit-network-status": KitSpec("dual-network-status-run", "profile.json"),
    "kit-session-file-core": KitSpec("dual-session-file-run", "profile.json", cli=True),
    "kit-session-service": KitSpec("dual-session-service-run", "profile-service-lifecycle.json", ("--case", "service-lifecycle"), cli=True),
    "kit-structured-core": KitSpec("dual-structured-core-run", "profile.json"),
    "kit-structured-templates": KitSpec("dual-structured-templates-run", "profile.json"),
    "kit-structured-density": KitSpec("dual-structured-density-run", "profile-main.json", templates="profile-templates.json"),
    "kit-webhook-subscription": KitSpec("dual-webhook-subscription-run", "profile.json", receiver=True),
    "kit-workspace-group": KitSpec("dual-workspace-group-run", "profile-lifecycle.json", ("--case", "lifecycle")),
    "kit-edge-friend-conn": KitSpec("dual-edge-read-run", "profile.json", ("--case", "friend-connections")),
    "kit-edge-friend-requests": KitSpec("dual-edge-read-run", "profile.json", ("--case", "friend-requests")),
    "kit-edge-friend-mutation": KitSpec("dual-edge-friend-mutation-run", "profile-gateway.json", ("--case", "friend-accept-reject-cancel"), station="profile-station.json"),
    "kit-friend": KitSpec("dual-friend-run", "profile.json", cli=True),
    "kit-b19-private-friend-reject": KitSpec("dual-edge-friend-mutation-run", "profile-gateway.json", ("--case", "connect-private-discover"), station="profile-station.json"),
    "kit-b6-owner-friend-roster": KitSpec("dual-edge-friend-mutation-run", "profile-gateway.json", ("--case", "friend-revoke"), station="profile-station.json"),
    "kit-b7-provider-managers": KitSpec("dual-provider-publishes-run", "profile.json", cli=True, binary=True),
    "kit-b8-provider-a2a": KitSpec("dual-provider-publishes-run", "profile.json", cli=True, binary=True),
    "kit-c1-caller-identity-guarded-dispatch": KitSpec("dual-feature-gap-run", "profile.json", ("--case", "caller-identity-guarded-dispatch")),
    "kit-c10-manager-worker-task-handles": KitSpec("dual-feature-gap-run", "profile.json", ("--case", "manager-worker-task-handles")),
    "kit-c11-group-card-persistence": KitSpec("dual-feature-gap-run", "profile.json", ("--case", "group-card-persistence")),
    "kit-c12-fuse-cards": KitSpec("dual-feature-gap-run", "profile.json", ("--case", "fuse-cards")),
    "kit-c13-delivery-fault-isolation": KitSpec("dual-feature-gap-run", "profile.json", ("--case", "delivery-fault-isolation")),
    "kit-c14-v1-http-tracing": KitSpec("dual-feature-gap-run", "profile.json", ("--case", "v1-http-tracing")),
    "kit-c15-log-rotation": KitSpec("dual-feature-gap-run", "profile.json", ("--case", "log-rotation")),
    "kit-c16-caller-config-storage": KitSpec("dual-feature-gap-run", "profile.json", ("--case", "caller-config-storage")),
    "kit-c2-chat-final-coordination-claim": KitSpec("dual-feature-gap-run", "profile.json", ("--case", "chat-final-coordination-claim")),
    "kit-c3-owner-mode-master-relay": KitSpec("dual-feature-gap-run", "profile.json", ("--case", "owner-mode-master-relay")),
    "kit-c4-caller-delegation-chain-send": KitSpec("dual-feature-gap-run", "profile.json", ("--case", "caller-delegation-chain-send")),
    "kit-c5-caller-delegation-chain-inject": KitSpec("dual-feature-gap-run", "profile.json", ("--case", "caller-delegation-chain-inject")),
    "kit-c6-native-task-caller-delegation": KitSpec("dual-feature-gap-run", "profile.json", ("--case", "native-task-caller-delegation")),
    "kit-c7-late-caller-manager-protected-result": KitSpec("dual-feature-gap-run", "profile.json", ("--case", "late-caller-manager-protected-result")),
    "kit-c8-user-cancels-queued-messages": KitSpec("dual-feature-gap-run", "profile.json", ("--case", "user-cancels-queued-messages")),
    "kit-c9-queued-target-failures": KitSpec("dual-feature-gap-run", "profile.json", ("--case", "queued-target-failures")),
    "kit-provider-publishes": KitSpec("dual-provider-publishes-run", "profile.json", cli=True, binary=True),
    "kit-service-policy-density": KitSpec("dual-service-policy-density-run", "profile.json"),
    "kit-b15-state-machine-node": KitSpec("dual-fixed-loop-run", "profile.json", binary=True),
    "kit-b5-authority": KitSpec("dual-authority-run", "profile.json", cli=True, binary=True),
    "kit-draft-delivery": KitSpec("dual-draft-delivery-run", "profile.json", cli=True, binary=True),
    "kit-draft-group": KitSpec("dual-draft-group-run", "profile.json", binary=True),
    "kit-fixed-loop": KitSpec("dual-fixed-loop-run", "profile.json", binary=True),
    "kit-nested-fixed-loop": KitSpec("dual-nested-fixed-loop-run", "profile.json", cli=True, binary=True),
    "kit-provider-owner": KitSpec("dual-provider-owner-run", "profile.json", cli=True, binary=True),
    "kit-provider-subbots": KitSpec("dual-provider-subbots-run", "profile.json", ("--case", "provider-subbots")),
    "kit-result-queue": KitSpec("dual-result-queue-run", "profile.json", binary=True),
    "kit-session-owner": KitSpec("dual-session-owner-run", "profile.json", cli=True, binary=True),
    "kit-workspace-field": KitSpec("dual-workspace-field-run", "profile.json"),
}
