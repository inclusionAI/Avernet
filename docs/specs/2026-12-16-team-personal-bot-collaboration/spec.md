# Team Space personal Bot collaboration

## Status and ownership

Implementation authorized on 2026-12-16. Owners: Backend Bot collaborator / Bot
inventory / service edit-lock application service, and Frontend Nextgen Bot Workshop.
This record describes implementation in the working tree, not deployment.

## Scope and compatibility

Ordinary cloud personal Bots assigned to a Team Space reuse the existing editor
roster, Owner grants, manual/automatic editor-request approvals and Bot-level
edit lock. Coding engines (`aicoding`, `applicationCoding`, `claude_code`, form
markers and legacy coding templates) and desktop assets retain their existing
flows. Personal Spaces remain single-user. Moving a Bot into a Team Space does
not transfer its Owner or convert it to a service Bot.

Existing Owner-only operations remain Owner-only. Space membership grants view
and chat, not edit standing. An explicit editor grant is still subject to live
Space membership. Existing membership/approval workflows are reused; no new
approval store, database migration or runtime publication lifecycle is added.

## Contracts and propagation

- [Architecture constitution](../../arch/arch.rules.md), especially contract and
  propagation rules. No system-wide architectural decision is replaced.
- [Lock Service API](../../../apps/backend/src/agentclaw/community/core/service_bot/service_edit_lock_service_protocol.py):
  existing names and paths retained; scope expanded and `can_edit` is additive.
- [Service domain](../../../apps/backend/src/agentclaw/community/core/service_bot/README.md#team-space-personal-bot-edit-locks)
  and [HTTP contract](../../../apps/backend/docs/openapi-v1/service-bot-openapi-contract.zh-CN.md#团队空间普通个人-bot-的编辑锁扩展).
- [Inventory](../../../apps/backend/src/agentclaw/community/core/bot_inventory/README.md#team-space-personal-bot-lock-projection):
  existing batched collaborator/lock projection also enriches eligible personal cards.
- [Nextgen](../../../apps/frontend-nextgen/README.md#personal-bot-collaboration-in-team-spaces):
  cards expose locks and editor polling prevents editing with unknown/lost standing.

Deploy compatible Backend before Frontend: the new personal editor requires an
explicit `can_edit=true`; an older/failed lock response cannot enable writes.
Existing service/Coding editor paths do not use the new personal-editor hook.
Public Open Core changes must be carried to the upstream source before re-export,
per the app's existing export rules; host integration/deployment is unverified.

## Acceptance

1. A Team Space ordinary cloud personal Bot retains its identity and runtime.
2. Owner authorization and editor applications use existing transactions and policy.
3. Space-only readers cannot acquire, steal, release or bypass editor standing.
4. An Owner/explicit editor can acquire, steal and release the same Bot lock.
5. Protected configuration writes reject an old holder after stealing/release.
6. Editor status/read failures are read-only; stale requests cannot grant a new identity editing.
7. Personal-space, Coding and desktop behaviors remain outside the extension;
   existing service lifecycle and role bars stay intact.
8. No service publication is created by personal Bot editing.

## Implementation and verification

Implementation and verification results are recorded in [verification.md](verification.md).
No commit, merge, export or deployment is claimed by this working-tree change.
