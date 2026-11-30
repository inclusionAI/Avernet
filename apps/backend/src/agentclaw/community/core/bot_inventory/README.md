# Bot Inventory

Bot Inventory builds transport-agnostic display models and action policy for the
personal-cloud and local-bot public API surface.

## Context Boundary

```yaml
purpose: Aggregate personal cloud Bots and local desktop Bots into user-scoped inventory view models and action decisions.
provides:
  - BotInventoryItem
  - BotInventoryService
  - BotLifecycleView
  - LocalBotWorkflowService
  - BusinessSpaceContextProtocol
  - ServiceLifecyclePort
consumes:
  - BotInventoryBotPort
  - DesktopBotInventoryPort
  - BusinessSpaceContextProtocol
  - ServiceLifecyclePort
internal_dependencies:
  - agentclaw.community.core.bot_inventory
  - agentclaw.community.core.errors
  - agentclaw.community.core.desktop_bot.errors
  - agentclaw.community.core.workspace
  - agentclaw.community.plugin_api
```

### Change impact

Changes affect the public `/openapi/v1/bots/all` and
`/openapi/v1/bots/local` views that compose existing Bot management and desktop
Bot services.  The module does not own business-space membership, storage, or
CRUD; replacing the fallback space context with the business-space owner's
Service API changes filtering/visibility behavior without changing this core
boundary.

The composition root binds `DesktopInventoryAdapter` to the desktop port.
The delivery adapter translates BaaS restart errors (including HTTP status and
transport failures from the pool update path) into
the port's `DesktopBotServiceError` contract. The local workflow maps that
provider-neutral error, including subclasses, to `BotInventoryUpstreamError`,
which the HTTP adapter renders as 502. Personal-space and ownership checks
still run before restart; unrelated programming errors are not reclassified.

## Inventory status contract

`GET /openapi/v1/bots/all` orders Bots by creation time, newest first,
regardless of name or deployment mode. Within each service Bot, visible
publications are ordered by their own creation time, newest first. Pagination
applies to this combined card list. Editing a Bot or adding a publication
does not move it ahead of a more recently created Bot.

`GET /openapi/v1/bots/all` exposes the stored Bot status for every card kind
(`PENDING`, `PROVISIONING`, `ACTIVE`, etc.), matching `GET /openapi/v1/bots`.
Service cards additionally expose a bounded `publish` object with `id`,
`status` (the original publication status), and `version`. This is the
publication represented by that card, not necessarily the latest publication.
Non-service cards and service cards without a publication return `publish: null`.

This changes the meaning of service-card `status`: clients must migrate away
from checking it for `draft/deploying/prestable/running/offline`. Use
`publish.status` for the publication vocabulary, or the unchanged `display_state`
for normalized card presentation. Keep using `actions` for available operations.
The legacy `/api/bots/search`, `/bots`, and `/lifecycle` contracts are unchanged.
Existing publication identifiers, diagnostic state, edit locks, and action policy
remain intact. Projection reuses the batched publication read without fetching
offloaded configuration artifacts: inventory cards use publication metadata
only. The page's template configuration is loaded separately.

`actions` distinguishes the public/basic-information `view` face from the
configuration surface. `view_config` is emitted for an explicit service-Bot collaborator or an eligible
Team Space personal cloud Bot collaborator whose permission level is at least `MEMBER`; it is not emitted for
a user whose `MEMBER` level is synthesized only from Space membership. The
action grants read-only navigation and does not grant `edit` or any write
operation. Owners continue to be identified by `owner_entity_id`, and existing
clients that ignore the additive action remain compatible.

`actions` distinguishes the public/basic-information `view` face from the
configuration surface. `view_config` is emitted for an explicit service-Bot
collaborator whose permission level is at least `MEMBER`; it is not emitted for
a user whose `MEMBER` level is synthesized only from Space membership. The
action grants read-only navigation and does not grant `edit` or any write
operation. Owners continue to be identified by `owner_entity_id`, and existing
clients that ignore the additive action remain compatible.

For personal cloud Bots, stored `RECYCLED` maps to `display_state: dormant`
even when `ext.dormant` is absent. The Owner receives `activate` in `actions`;
collaborators do not. `RECYCLING` and `REACTIVATING` without a legacy dormant
flag remain `pending`, with no activation action while the transition runs.
The raw `status`, local/service card mappings, and activation endpoint are
unchanged. Clients still need to render and invoke the advertised action.

## Team Space personal Bot lock projection

Ordinary personal cloud Bots in Team Spaces share the batched collaborator/lock
projection used by service cards. `edit_lock.need_lock` is true when collaborators
exist. Coding engines and desktop assets retain their previous projection.
Space-only members still receive view/chat actions; lock visibility never grants
editing. An approved personal editor retains `view_config` standing when its
current lifecycle has no `edit` action, preventing duplicate applications.
Personal-space Bots and service-card lifecycle rules are unchanged.

The inventory `edit_lock` schema contains lock state only. Caller-specific
`can_edit` belongs to the standalone edit-lock endpoint response; inventory
consumers continue to derive permissions from `actions` and ownership. Sharing
lock state fields must not add an uncomputed `can_edit=false` to inventory cards.


## Personal Space migration hint

Inventory cards expose `needs_space_migration` for personal-Space Bots with
stored collaborator records. The page-slice collaborator projection also
covers owned personal cloud Bots, without exposing an edit lock for those
migration-only rows. It uses the existing batch collaborator read and skips
lock reads when only migration hints are needed. Team and local desktop cards
do not receive the hint. Owners can read their personal Bot's historical
editor roster for migration; editor mutation policy remains governed by the
existing collaboration contract.
