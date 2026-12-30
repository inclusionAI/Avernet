# Avernet Frontend Nextgen

The next-generation Open Core web frontend for Avernet. It is generated from the TeamClaw Open Core source and intentionally coexists with the legacy `apps/frontend` application.

## Requirements

- Node.js 20 or newer
- npm with access to the public npm registry

## Development

```bash
npm ci
TEAMCLAW_GW_BASE=http://127.0.0.1:8888 npm run dev:local
```

OAuth uses the BCS `/auth/*` routes during the compatibility phase. See [deployment documentation](docs/deployment.md) for production configuration.

## Dependency exception

`@tc-chat/ui@2.0.0` and its `@ant-design/x` dependency require the same `antd:^6.1.1` peer line. The project pins `antd@6.6.1` as an SDK-only direct exception; application code must not import `antd`. Re-audit this exception whenever `@tc-chat/ui` is upgraded.

## Verification

```bash
npm run check:open-core
npm run ci
```

## Bot editor channels

Plugin channels retain their existing Bot Channel CRUD. BCN has a separate
list/create/read-only-detail/delete panel backed by the Bot-scoped
`/channels/bcn-bindings` API; it does not use the plugin enable switch. The
Backend resolves historical composite and bare targets and forwards the current
Human's authentication to BCN. The list shows the configured callback URL,
actual target, provider environment, send mode and read-only status. Missing
creation times stay empty. Form options include sender identity, final-only
output and streaming cards. Channels are requested when the editor's channel
panel opens; BCN is requested only when its tab mounts. Loading failures expose
retry rather than an empty-success state, and writes guard against duplicates.
TeClaw retains ordinary channel management only, matching the legacy frontend:
the binding-method selector and BCN panel are hidden, so no BCN query is issued.
Deploy the compatible Backend before this frontend. Regression coverage is in
`ChannelConfigPanel.test.tsx`, `useBotAdvancedConfig.test.ts` and
`useBotBcnChannels.test.ts`.

## Creation template model catalog

The AgentCoding creation dialog appends public `ext_config.model_providers[].models`
from the selected template to its existing default-model choices. The creation catalog includes the bundled Claude Code, Codex, Pi and DeepSeek Harness
choices, filtered by the template's `support_engines`. Ordinary and service creation
share the same model field. Engine tabs contain supplier groups and row badges;
legacy `antchat` is displayed as Theta, Codefuse runtimes as Codefuse, and other
supplier names start with a capital letter. These are display labels only: raw
model IDs, providers, runtimes, authentication and the default selection are unchanged.

[Supplier display helpers](src/domain/codingModelProviders.ts) also support host
extensions. Routine model projections preserve only optional public supplier
metadata, not credentials. Older catalogs without this metadata remain supported;
unknown Pi/DeepSeek Harness operator models are not assumed to be Theta. Hosts
can group routine models without changing model/runtime selection identities.

## Scheduled-task runtime targets

Refreshing execution history sends `GET /routines/{id}/runs` with the task's
reported stage and instance, even when a draft list omits `operator_id`. It does
not trigger another execution or substitute the current Owner as the Caller.
Backend validates the selected instance against the resolved runtime binding.
The page requests online containers with `allow_unpublished=true`: a draft-only
service Bot has an empty online list, while permission, binding and provider
failures retain their error handling. No extra publication request or polling
is added. Regression coverage lives in
[target routing](test/services/botScheduledTasks/targets.test.ts),
[runtime metadata](test/services/botScheduledTasks/metadata.test.ts) and
[history refresh](test/pages/BotWorkshop/ScheduledTasks/RoutineDetail.history.test.tsx).

## Bot management: friend roster

Public settings reuses one friend roster for managed and external Bots. The
managed Bot entry uses its directory Owner ID; the external Bot entry uses the
[BCS mine projection](../bcs/api-contracts/v1/domain-models.yaml) and shows the
roster only when `access_relation` is `owner`, not when it is missing or `manager`.
Desktop Bots do not support friend relationships or friend chat, so public
settings hides their user visibility, friend-approval and friend-roster controls
while retaining Bot-to-Bot visibility and collaboration capability controls.
BCS still checks current ownership for removal. Friend Bot avatars use the
query result when available and the same ID-seeded fallback as Bot management;
friend user avatars are unchanged. See the
[friend roster regression tests](test/components/CollaborationPrivacy/BotFriendRoster.test.tsx).

## Collaboration group list filters

The group sidebar keeps participation as two equal-width tabs below search:
“固定群成员” (`direct`) and “仅参与临时会话” (`session_only`). The tabs reuse the
existing membership state and are hidden in restricted single-Group views.
The filter popover contains only Group kinds; its active indicator reflects
only the kind filter. See the [sidebar filter tests](test/pages/Workspace/components/GroupSidebar/GroupSidebar.filterPopover.test.tsx).

Successful Session deletion from either the sidebar or the management panel
refreshes the current role’s `session_only` Group list. The server decides
whether the Group still has a Session for that role; an empty filtered or
paginated view does not establish that the Group should disappear. See the
[deletion regression tests](test/pages/Workspace/GroupWorkspaceArea.deleteSession.test.tsx).

## Collaboration chat title and avatars

The chat header shows the selected Session title and its own member avatars
and counts. With no Session selected, it shows the Group name and roster.
When only a total is available, the header does not infer a user/Bot split.
The empty Session screen uses the Group list's avatar rendering: member
images when available, with the same ID-seeded fallback for Bots. It keeps
its existing three-avatar limit and overflow count. See the
[header](test/pages/Workspace/components/GroupHeader.test.tsx) and
[empty state](test/pages/Workspace/components/GroupChatPane/GroupChatEmptyState.test.tsx) tests.

## Collaboration keyboard focus

The [collaboration routes](src/pages/Workspace/Collaboration) use the brand-blue
focus token for controls, including menus, dialogs, and mobile drawers rendered
through portals. Native controls get a blue keyboard-focus outline unless they
provide their own focus style. This does not change persistent selection or
pressed-state backgrounds, validation colors, or the focus theme on other
routes. See the [focus theme tests](test/pages/Workspace/Collaboration/focusTheme.test.ts).

## Adding a Session member

If a retried add returns `409 participant_already_exists`, the workspace reads
Session detail once. It uses the refreshed roster only if it contains the requested
actor. Other conflicts still fail without a read. See the [Session service tests](test/services/workspace/sessionService.test.ts).

## Leaving a collaboration Session

[Session leave](src/services/workspace/sessionService.ts) succeeds when the
participant DELETE succeeds. It does not reload Session detail: the selected Bot
may no longer have participant access. Removing another member still refreshes
the detail. The workspace removes a successfully departed Session from its list
and rotates or clears selection; the existing route projection updates the URL
so refresh does not restore the departed target. Failed DELETEs preserve selection.
Regression coverage: [leave and refresh](test/pages/Workspace/hooks/useGroupSessions.leaveRefresh.test.tsx)
and [Session service](test/services/workspace/sessionService.test.ts).

## CLI delivery in Bot Workshop

The capability panel adds market CLI packages through SkillSets. Member rows
show the package name, command, and delivery state. The panel polls while a
package is pending or running and offers a per-package retry for failed and
cancelled deliveries, including removals that are still being delivered.
Removing a Default member excludes it from the Default source.

The panel hides runtime packages marked `legacy_runtime`. An effective service
Bot CLI can switch between Owner and Caller when the draft editor and
caller-context both permit editing.

[Phase 1 API contract](../../docs/specs/2026-12-06-teamclaw-cli-phase1/spec.md) ·
[Workshop contract tests](test/components/BotWorkshop/CapabilitySetManager.cli.test.tsx)

## Group and Session invitation links

The Group header and Group management panel enable **分享协作群** only when
the selected role appears in the Group roster, using list member summaries
until full details are available. Public visibility, management permission,
and Session-only participation do not count as Group membership. Switching
to a non-member closes any open Group share popover and disables the button
with the hint “当前角色不是协作群成员”. Session sharing is unchanged. See the
[header](test/pages/Workspace/components/GroupHeader.test.tsx) and
[management panel](test/pages/Workspace/components/ManagePanel/GroupManagePanel.test.tsx) tests.

The [invitation landing hook](src/pages/Workspace/hooks/useInviteAccept.ts) first
calls the authenticated, read-only [BCS invitation preflight](../bcs/api-contracts/v1/openapi/invitations.yaml).
BCS determines whether the signed-in Human is already a participant of the exact
Group or Session. Existing members navigate directly using the returned target
and parent Group IDs and explicitly select the authenticated Human identity, not
the previously active Bot. Invitation identity resolution only observes existing
auth/capability/identity-store state; it never starts a mine/identity-loading
request, which can create Human actors. A late global authentication result
resumes navigation. While identity initialization is pending, the landing page shows
a loading state rather than an error; unresolved initialization times out after ten
seconds. The invitation history entry is replaced. Other users
still explicitly confirm joining and select a message visibility scope.

Preflight never accepts an invitation or infers membership from public visibility,
Bot management or successful detail access. Expired links remain invalid.
Authentication failures are distinct from invalid invitations; transient preflight
failures offer retry rather than an unchecked confirmation. The request renders
errors inline while leaving shared login/authentication gates enabled. A selected
Group absent from the current sidebar page/filter is resolved by ID through the
existing selected-Group detail fallback, including Session-only membership; list
absence alone never changes the participation filter or discards the requested Session.

Both already-joined and newly accepted invitations support these optional URL
query parameters. The verified token target, not the editable path segment or
query, supplies the resource IDs and determines the allowed views.

| Invitation URL path | `view` values | Result |
| --- | --- | --- |
| `/workspace/invite/groups/{token}` | `group`, `full` | `group` opens `/workspace/collaboration/group` for the invited Group. |
| `/workspace/invite/sessions/{token}` | `session`, `group`, `full` | `session` opens `/workspace/collaboration/session` without the session list. `group` opens the parent Group and initially selects the invited Session. Neither view changes membership in the parent Group. |

`view=full` or an omitted, unknown, or unsupported `view` keeps the original
`/workspace/collaboration` destination and target selection. If the verified
target lacks the IDs required to open a focused page, the invitation uses that
same full-workspace fallback. On focused pages, `showReturn=false` hides the
**Return to full collaboration** button; `showReturn=true`, an omitted value, or
an unknown value leaves it visible. The full workspace has no such return bar.
For example, `/workspace/invite/sessions/{token}?view=session&showReturn=false`
opens the invited Session with no session list or return bar.

An explicit Session deep link issues one sidebar-location request after route
identity hydration. Once the target Group and Session details are verified,
location clears obstructing sidebar filters, displays an out-of-list target,
expands the sidebar and scrolls to the Session. Once the selected Group detail
is available, its classification is confirmed by a matching entry from the
selected View Actor's paginated Group lists: the public target-independent Group
detail does not itself report `membership`. Location aligns the participation
filter with that explicit list value (`direct` or `session_only`) while preserving
the selected Session. List absence is never treated as evidence for the opposite
category. Classification-query failures offer a retry rather than guessing. List
readiness is scoped to both identity and participation filter, so a previous
category's Groups are not shown under a newly selected category during reload.
This display-only operation never joins the parent Group, changes actual Group
membership, or modifies paging/history state. It
survives transient detail reloads while the Store selection is unchanged; user
selection, newer filters or dismissal cancel even a still-pending request. A
settled target-verification failure removes the cached overlay. Internal Store-to-URL projections do
not replay location or remount the workspace. A canonical `human_` target waits
for the matching real Human in the identity list instead of falling back to a
Bot or placeholder identity. If route initialization cannot finish within ten
seconds, the page offers explicit refresh and return actions instead of loading
indefinitely under a missing identity.

Regression coverage is in [invitationService.test.ts](test/services/workspace/invitationService.test.ts),
[useInviteAccept.preview.test.ts](test/pages/Workspace/hooks/useInviteAccept.preview.test.ts),
[useInviteAccept.readonlyIdentity.test.ts](test/pages/Workspace/hooks/useInviteAccept.readonlyIdentity.test.ts)
and [InviteAcceptPanel.test.tsx](test/pages/Workspace/InviteAcceptPanel.test.tsx).
The [focused-page tests](test/pages/Workspace/FocusedCollaboration.test.tsx)
cover the return bar and preservation of its option when changing Sessions.
Sidebar and route regressions are covered by
[invitationSidebarNavigation.test.tsx](test/pages/Workspace/invitationSidebarNavigation.test.tsx),
[useWorkspacePage.deepLinkLocation.test.tsx](test/pages/Workspace/hooks/useWorkspacePage.deepLinkLocation.test.tsx)
and [useGroupSessionLocation.deepLink.test.tsx](test/pages/Workspace/hooks/useGroupSessionLocation.deepLink.test.tsx).

## Collaboration message component resources

[The group Provider](src/services/workspace/groupChatProvider.ts) prepares Bot
CDN resources only for messages containing AixUI business components that need
them. Ordinary text, code examples, empty Sessions and participants without
such messages do not request Bot `render-screens`. Human and virtual system
senders (including `bcs_state_machine`), cards without business components,
explicit CDN URLs, and the pinned local task panel also do not trigger this
request. Inline business components share the same CDN resolution path as side
panels. Initial history, reload, older pages and
live updates all prepare resources before delivery to the synchronous SDK
renderer; live completion cannot overtake a pending update. BCS manifest
loading remains separate. [The injector](src/services/bcs/libraryCdnInjector.ts)
reuses completed and in-flight results by Bot ID and owner, including empty
negative caches on failure. Clear/refresh invalidation prevents an obsolete
request from replacing the new cache. Tests:
[Provider delivery](test/services/workspace/groupChatProvider.cdn.test.ts) and
[cache reuse](test/sidePanel/libraryCdnInjector.registerBotCdnList.test.ts).

## Collaboration session member status

The [session member list](src/pages/Workspace/components/ManagePanel/MemberList.tsx)
shows Human `present` as 在线 and `absent` as 勿扰 alongside the existing Bot
mode badges, even in the narrow management panel. This indicates participation
in the Session, not global presence. The [mention menu](src/pages/Workspace/components/GroupChatPane/mentionHelpers.ts)
keeps 勿扰 members visible but muted and unavailable for mouse or keyboard selection. In
ManagerWorker groups, only the manager Bot can be selected; worker Bots remain
listed with their role badges and `ALL-Bots` is not offered. Bot avatars reuse the
same configured image and ID-based fallback as the member list.

## Group message sender identity

The [group Provider](src/services/workspace/groupChatProvider.ts) normalizes live
SDK messages through [the sender mapper](src/services/workspace/groupLiveMessageMapper.ts)
before delivering updates or completion callbacks, including buffered hydration
events. Existing canonical sender fields take precedence; BCS
`payload.message.from` / `from_name` / `from_avatar` and SDK `senderAvatar` supply
missing `senderId` / `senderName` / `senderAvatarUrl` fields. Routing targets and
the current viewer never supply a missing author ID.

Human names, avatars and right alignment use the same explicit normalized-ID
match against the authenticated Human. An unknown author retains the message's
name/avatar or a neutral fallback; it never borrows the viewer's identity. Local
send echoes and history mapping already supply sender IDs. This keeps same-user
tabs consistent and preserves another Human's attribution in other viewers.

Regression coverage includes the real SDK parser and Provider callbacks in
[realtime identity tests](test/pages/Workspace/components/GroupChatPane/GroupChatBubble.realtimeIdentity.test.tsx)
and unknown-author rendering in
[bubble identity tests](test/pages/Workspace/components/GroupChatPane/GroupChatBubble.identity.test.tsx).

## Other-initiated conversation labels

The read-only “他人发起” list identifies human initiators only from explicit
`user:<id>:` prefixes or trailing `:user:<id>` / `:direct:<id>` segments of
Session IDs. Synthetic member-task and BCS-CLI owner segments are not human
creator evidence. Unknown IDs never fall back to the Bot owner or current viewer.
Each row shows a user avatar/icon and name, falling back to the explicit user ID
or “用户”. History user messages show the matched name/avatar, or “用户” when
no name is available; Bot messages keep the Bot's identity. Legacy friend-based
history retains its explicitly resolved friend name. Viewing remains read-only.

Names use the existing human batch-query API asynchronously, independently of
session/history loading. Batches contain at most 50 unique humans; in-flight
lookups are shared. Viewer-scoped memory caching is bounded to 500 entries with
a five-minute name TTL (30 seconds for missing/failed lookups). Late responses
cannot label a newly selected session or another viewer. No Backend permission,
session filtering, runtime-stage or chat-send behavior changes.

Regression coverage: [profile service](test/services/workspace/sessionInitiatorService.test.ts),
[hook and list](test/pages/Workspace/Chat/hooks/useSessionInitiators.test.tsx), and
[read-only history](test/pages/Workspace/components/ReadOnlyConversationPanel.test.tsx).

## Discovery public Bots

The [public Bot cursor](src/services/collaborationSquare/publicBotCursor.ts)
requests BCS candidates with `limit=20`. This is independent of the UI's 24-item
batch: filtering and lookahead may require multiple requests, and the next page
resumes from the original BCS offset without dropping the lookahead item.

The “我的 Bot” badge compares the signed-in user's ID with the candidate's
`owner_user_id`, not `bot.created_by`. Older services may omit `owner_user_id`;
the frontend then leaves ownership unconfirmed. When Backend enhancement is
enabled and a matching metadata record supplies a nonblank `owner_id`, that ID
takes precedence, including when it clears a candidate's ownership flag. Missing
metadata or an unavailable enhancement service preserves the candidate-based
judgment; authentication failures still propagate. Owner names are independent
of this check. The shared mapping also applies to discovery search results.

Regression coverage lives in
[`bcsBotMapper.test.ts`](test/domain/collaborationSquare/bcsBotMapper.test.ts),
[`publicBotMetadata.test.ts`](test/services/collaborationSquare/publicBotMetadata.test.ts)
and [`publicBotCursor.test.ts`](test/services/collaborationSquare/publicBotCursor.test.ts).

## Discovery public groups

The [public group card](src/components/CollaborationSquare/GroupCard/index.tsx)
shows the driver Bot, not the Owner user (the public directory does not return
that user). The member dialog still uses Owner information from group details.
[Member loading](src/services/collaborationSquare/collaborationSquareApiAdapter.ts)
preserves each participant's `avatar_url`. The
[member dialog](src/components/CollaborationSquare/GroupMembersModal/index.tsx)
uses that avatar when present; Bots without one use the shared
[Bot avatar resolver](src/domain/botAvatar.ts), seeded by participant `actor_id`,
to match Bot management. Human members without an avatar retain their initial.
Regression coverage lives in
[`GroupMemberAvatar.test.tsx`](test/components/CollaborationSquare/GroupMemberAvatar.test.tsx)
and [`GroupOwnerDisplay.test.tsx`](test/components/CollaborationSquare/GroupOwnerDisplay.test.tsx).

## Legacy friend-user deep links

New managed/collaborating Bot source lists use the flat source-window flow below.
Existing `friend=` deep links retain the managed Bot friend-group flow:
friend users load under the Bot's composite actor ID, and session/message reads
retain the owner context, normalized friend ID, pagination and runtime stage.
Other-user browsing is read-only; it does not enable session writes, a composer
or a realtime chat connection. Backend authorization still applies.

Managed and collaborating Bot other-user directories batch-query
`POST /openapi/v1/collaboration/bots/query` with `human_<userId>` identities after
relation pagination and deduplication. Nonblank Human `name` values replace
numeric labels without changing user IDs or directory order. Missing names or
lookup failures preserve existing relation names, falling back to the user ID.
No employee-directory or legacy-frontend dependency is used.

The other-user directory excludes the signed-in viewer by normalized Human ID,
not by name or Bot ownership. Both fresh responses and reused directory caches
apply this exclusion. A self-only friend result is an empty other-user list;
stale expanded self groups do not trigger other-user session reads.

Other-user group rows follow the compact sidebar density: 13px regular names,
24px circular neutral user icons, 40px rows and 8px avatar/name spacing. Loading
skeletons mirror the same geometry; hierarchical indentation and read-only
session interactions are unchanged.

Regression coverage lives in
[`managedBotConversationService.test.ts`](test/services/workspace/managedBotConversationService.test.ts),
[`teamBotSessionRequests.test.ts`](test/services/workspace/teamBotSessionRequests.test.ts),
[`ConversationSidebarSessionFilters.test.tsx`](test/pages/Workspace/Chat/components/ConversationSidebarSessionFilters.test.tsx),
[`ConversationFriendGroup.test.tsx`](test/pages/Workspace/Chat/components/ConversationFriendGroup.test.tsx),
[`useManagedBotOthers.test.tsx`](test/pages/Workspace/Chat/hooks/useManagedBotOthers.test.tsx)
and the managed/team read-only cases in
[`ConversationPage.test.tsx`](test/pages/Workspace/Chat/ConversationPage.test.tsx).

## Group session file preview

The group file panel previews text files through a sandboxed iframe at the
existing `show=true` content URL. A backend may redirect that URL to a
presigned storage address, so reading it with browser JavaScript would require
CORS on the final storage response. Direct browser navigation renders
`text/markdown`, `text/plain`, and other inline text responses without a
cross-origin body read. The iframe grants no scripts, same-origin permissions,
popups, or downloads; users can still download from the panel toolbar. Server
`Content-Type`, `Content-Disposition`, and framing policy determine whether a
particular response renders inline. Group Markdown displays as raw browser
text and JSON is not reformatted; no client-side size limit is applied.

The shared [file preview classifier](src/services/workspace/filePreview.ts)
recognizes common documentation, configuration, source-code, log, structured
text, and conventional extensionless files by name or explicit text MIME
(including JSON/XML suffixes). Preview recognition does not change the upload
allowlist. The Bot preview still renders supplied text through the existing
Markdown/plain-text UI; image, video, PDF and HTML paths are unchanged.
Regression tests cover
[format classification](test/services/workspace/sessionFilePreviewKind.test.ts),
[group URL state](test/pages/Workspace/hooks/useSessionFilePreview.test.tsx), and
[shared preview rendering](test/pages/Workspace/components/GroupChatPane/SessionFilesPreviewPane.test.tsx).

## Task Escort workspace

**任务护航** is a separate management entry immediately above **智能进化**.
It reads real workflow, execution, issue, repair, experience and management
resources without changing the existing Evolution pages. Reads use the existing
APIs; a failed read is not an empty result and never falls back to synthetic data. Fixture modules are not reachable from the formal page.
See the [approved feature scope and validation handoff](specs/2026-11-18-task-escort-readonly/spec.md)
and its [file ownership manifest](specs/2026-11-18-task-escort-readonly/ownership-manifest.json).
The [UI alignment contract](docs/task-escort-ui-alignment-20261126.md#demo-shell-correction--2026-12-05)
defines the reference shell: one shared header, no second sidebar, introduction
without workspace controls, and a real-workflow context bar plus horizontal tabs
inside the workspace. The approval Workbench is a tab of the selected workflow,
not a separate inbox. Search starts with that workflow and the current user’s
pending approvals; choosing another workflow starts a fresh list. Approval
decisions still require server authorization. See the [Workbench contract](specs/2026-12-06-approval-workbench/spec.md#工作流工作台修订现行).

## Conversation session origins

The conversation sidebar sends `f_user_id=<current Human>` for the current
user's sessions on owned, collaborating and friend Bots. Backend uses that
subject only to select an independent runtime for Caller-mode Bots; owner-mode
Bots retain their shared runtime. The frontend does not call `caller-context`
to choose a chat runtime. `user_id` remains the authenticated actor, `owner_id`
continues to locate the Bot, and service conversations still send `stage=online`.
Old clients that omit `f_user_id` keep the operator-console behavior.

AgentCoding Bots are the engine-specific exception: their mine/others/collab
lists omit `f_user_id`, request raw paginated sessions and classify each session
in the frontend with the AgentCoding ID rules (member-task is `collab`, BCS-CLI
is `others`, a missing creator is `mine`, and recognized other creators are
`others`). This preserves AgentCoding's synthetic identities. For other managed
and collaborating Bots, the “他人发起” view uses Backend
`sessions?source=others`. All views render flat lists ordered by the loaded
sessions' modified time descending (creation time is the fallback). Later
windows are merged, deduplicated by session ID and sorted again; this is not a
global sort over sessions that have not been loaded.

The current user's view keeps ordinary page-number pagination on the selected
subject runtime. “他人发起” source queries keep `page=1`, send the authenticated
Human as `user_id`, the real Bot owner as `owner_id`, and preserve runtime stage,
instance and session-key filters. Continuation uses `next_cursor`, never the
cumulative `total` or the number of returned items. A short/empty scan window
with `has_more=true` exposes “继续加载” rather than a false empty state; no
automatic unbounded scan runs in the browser. Filter revisions and user
generations reject stale responses.

Others are read-only by default: history uses the current operator, not
`f_user_id` or an impersonated Owner. A managed or collaborating cloud personal
or service Bot
whose directory metadata explicitly reports `call_type=owner` may enter a
confirmed shared-runtime operator debug mode. The owned (`GET /openapi/v1/bots`)
and collaborating (`GET /openapi/v1/bots/collaborations`) directories carry
this field in the existing list response. An older Backend that omits it
leaves the session read-only. Debug mode omits `f_user_id` and
only exposes message sending; session, model, file, task and resource mutations
remain unavailable. Caller-mode, missing-call-type, desktop, friend and AgentCoding Bots
stay read-only. Favorites and friend Bots retain their separate existing flows;
old `friend=` deep links retain the legacy friend view. AgentCoding's visibility
policy is applied before its raw sessions are classified. For other engines,
deploy Backend source-window support before this frontend:
missing/mismatched source metadata produces an explicit unsupported error
instead of presenting an unfiltered list as “mine”. See the
[Backend contract](../backend/docs/openapi-v1/engine-surface.md).
## Lab tasks

The [Lab task list](src/pages/Lab/Tasks/index.tsx) searches displayed task titles within
its currently loaded page, not Bot names or all pages. Existing status and Owner
Bot filters remain available. “创建时间” shows `gmt_create`; “更新时间” shows
`gmt_modified` (the last record modification, not task completion). Missing times
display a dash. Lab rows do not claim execution duration from these timestamps;
the default MyTask presentation remains unchanged. Regression coverage lives in
[`Tasks.test.tsx`](test/pages/Lab/Tasks.test.tsx).

## Notification center detail classification

Approval details loaded through `workOrderService.getDetail` retain the approval
identity even when the detail response omits `item_type` or `event_type`, or its
event is not yet in the display catalogue. Notification details loaded through
`notificationService.getDetail` retain their recipient-notification identity,
even when they carry an originating approval event. Classification does not depend
on approval status, read state or the user's current approval permission.
Approval-result notifications display the category label “审批类”, rather than
“审批通知”; this presentation choice does not turn a notification into an
approvable work order or change its read state.
The [shared category tag](src/components/Admin/WorkOrderCategoryTag.tsx) is used
by list rows and detail drawers in every view, including pending and processed.
Approval work orders and approval-result notifications display “审批类”; other
notifications display “通知类”. All category tags use the same neutral semantic
colors, independent of event type, read state or processing status. Approval
status/action colors are unchanged. The shared event catalogue still recognizes
Skill editor requests for domain metadata.

Regression coverage lives in
[workOrderService.api.test.ts](test/services/admin/workOrderService.api.test.ts),
[notificationService.test.ts](test/services/admin/notificationService.test.ts),
[workOrderMeta.test.ts](test/domain/admin/workOrderMeta.test.ts) and
[WorkOrderDetailDrawer.test.tsx](test/components/Admin/WorkOrderDetailDrawer.test.tsx) and
[WorkOrderCategoryTag.test.tsx](test/components/Admin/WorkOrderCategoryTag.test.tsx).

## Source synchronization

`OPEN_CORE_MANIFEST.json` records the TeamClaw source commit. Changes originating in this public directory must be taken back into the TeamClaw Open Core baseline before the next export.

## License

Apache-2.0. See the Avernet repository root license and `LEGAL.md`.

### QwenWork external Bot onboarding

The external Bot dialog includes a QwenWork tab with four steps: download the
version-pinned bridge installer and checksum file, register with a provider-scoped
plugin token, initialize local settings and fill the printed WeCom channel information, then
start the bridge and check connectivity. No shell commands run inside the browser.
Download and install are separate commands; SHA-256 is verified before the
installer executes. The recommended version is explicitly shown as
`0.1.4-beta.2`. Users can open the release page for other versions. The page does
not query the GitHub API or claim that its pinned version is the latest.
Maintainers update the public distribution links after validating a new release.

Deployments can override `getQwenWorkBridgeInstallation` with an installation
command and executable. The panel then replaces the release download instructions
and uses that executable for registration, initialization, start/status and stop.
The default is `null`, preserving the public GitHub Release installation flow.
Optional `profiles`, `guideUrl` and `personalizeBotName` settings enable isolated
environment configurations, a required channel-setup document step and a default
Bot name based on the signed-in user. Internal values stay in deployment overlays.

`getQwenWorkBotRegistrationConfig` supplies the deployment-specific provider slug
(enabled explicitly through `QWENWORK_PROVIDER_SLUG`) and API URL. Generic Open Core
builds leave this capability unsupported. Use the minimal validation profile in
[`singlebox/QWENWORK.md`](../../singlebox/QWENWORK.md) to provision the Provider,
authorize ordinary-user registration and start the four required services. The generated command uses the public bridge's
`static-bearer` resolver and explicit BCS endpoints. It writes to a separate
`~/.bcn-bridge/qwenwork.toml` by default. One command runs registration,
initialization and daemon startup in order, stopping if any stage fails. Users
then configure and enable the desktop channel with the printed connection values.
The working directory is controlled by the desktop app, so the panel does not
accept a project directory or emit `--cwd`. Initialization owns secrets,
database detection, backups and Hook merging. The recommended beta.2 distribution includes `init`; its native archives and
installer initialization smoke were verified before updating download links. The local health endpoint
checks QwenWork connectivity; the external Bot list reports BCN reachability.

The deployed container entrypoint writes optional `QWENWORK_PROVIDER_SLUG` into
`runtime-config.js`. Runtime values (including an explicit empty value disabling
onboarding) take precedence over build defaults. WebSocket registration preserves
reverse-proxy endpoint prefixes. Use the `Check:` URL printed by initialization
for health probes after choosing a custom listener.

The workspace now prepares beta.3 for optional failure-Hook migration and deinit.
The verified download pin remains beta.2 until beta.3 is actually published and
its platform archives/installer pass release gates; then update all pinned links.

Closing the registration guide reloads the external Bot list and reachability.
OpenClaw setup separates Bot type selection from terminal installation versus
sending onboarding instructions to the Bot.

## Evolution pages

Recovery settings and the Bot filter share a Bot identity view: name, full Bot
ID, Owner staff ID and engine/environment. Non-service Bots, service Bots,
desktop Bots and explicit collaborators use primary, warning, success and purple
badges respectively.
The collaboration badge uses host-verified metadata, never Owner inequality or
configuration eligibility. An unverified or absent Owner verification displays a dash.

The [evolution pages](src/pages/EvolutionFactory/index.tsx) keep the existing
space-scoped API and task controls. Task filters expose only supported category
and status values. Missing scores remain unassessed; missing deltas are not
replaced by zero. Bot avatars use the shared deterministic fallback when the
version data has no custom avatar. The version Bot column shows its current
space-directory name above the Bot ID, not the owner ID. Names are matched by
owner and Bot ID across directory pages; unavailable names fall back to the Bot
ID without blocking version display. Version search also matches these names.
The version list exposes the source task as
its own column (name when returned, otherwise task ID), linking to task details.
Version-source filters use `initial`, `round`, and `snapshot`; Review results
remain table content, not a filter. Task targets show the directory Bot name
followed by the object type `(Bot)`, with the real Bot ID as the name fallback.
Text search also matches the returned source task name. Version generation time
(`createdAt`) and raw `reviewStatus` / `specVersion` are visible table columns;
missing values display a dash rather than inferred time or review results.

[Domain details](src/pages/EvolutionFactory/DomainDetail.tsx) separate owner,
Domain ID, description and template count; long titles and metadata retain
full text on hover and keyboard focus. Missing detail counts use the loaded
template list length, not a fabricated count. Associated runs reserve space
for decimal scores and keep numeric text inside its own table cell.

[Domain templates](src/pages/EvolutionFactory/DomainTemplates.tsx) paginate the
returned template list, keep draft selections across pages, and preserve
read-only and published-template restrictions. The diagnosis form uses three equal columns for model and case counts, with
a full-width focus field. Exact-Session mode keeps the case-count controls
visible but disabled because those values do not participate in that request.
Task details use a centered content column; task-specific versions remain available in the expandable
section below the execution information. Artifact cards still open the full
output from the selected real step, rather than synthetic report content.

Presentation and interaction regression coverage lives in
[`test/evolution`](test/evolution), including template pagination, task actions,
score display and output inspection. Run `npm test -- --runInBand test/evolution`
in a configured frontend workspace.

## RSI Bot panel

Enable `RSI_ENABLED` to show the chat composer entry. The [panel](src/components/rsi/RsiPanel.tsx) talks only to Backend via the existing authenticated Gateway client. Select independently registered strategy and evaluator versions, save the binding with its ETag, then submit. Uncertain submissions retain the same binding and idempotency key across panel reloads. Compare parent/candidate scores, evidence and the actual Genome diff; the current owner may reject or explicitly approve an improved candidate, then verify its platform promotion, active and live drift. Baseline reconciliation is a separate, explicit Genome operation, not part of evaluating a candidate.

See [deployment](docs/deployment.md) and the [pre-release checklist](../../docs/specs/2026-12-03-evolution-backend-control/preflight.md).

## TaskEscort sidebar

The [TaskEscort navigation](src/pages/TaskEscort/Navigation.tsx) uses 14px labels,
12px group headings, 20px icons and 44px rows. On desktop its right edge is a
focusable separator: drag right to grow, use Left/Right for 10px steps, or
Home/End for the 220–360px bounds (264px default). Width is stored locally under
`task-escort.sidebar-width`; unavailable storage leaves resizing usable. The
editor retains its 72px compact rail and mobile retains horizontal navigation
without a resize handle. No global selection styles are changed during dragging.
Regression coverage: [sidebar.test.tsx](test/taskEscortWorkspace/sidebar.test.tsx).

## Coding Bot SessionKey search

Managed/team AgentCoding ordinary lists (`scope=all`, mine/others/collab) filter
already-loaded visible rows by trimmed, case-sensitive `sessionId` substring (all matches, not titles). Search
and clear preserve the underlying list and request revision; ordinary Coding
list requests omit `session_key`. Explicit load-more retains its existing behavior
and reapplies the current filter. An unmatched key does not imply the session
is absent from the runtime. Other engines, friend lists, favorites and archive
keep their existing behavior. Runtime filtering and pagination are not redesigned.

Regression coverage: [sidebar filters](test/pages/Workspace/Chat/components/ConversationSidebarSessionFilters.test.tsx),
[request lifecycle](test/pages/Workspace/Chat/hooks/useConversationSessionFilters.test.tsx)
and [conversation service](test/services/workspace/conversationService.test.ts).

## Coding Bot archive shortcut

An expanded managed Coding Bot shows a sticky archive shortcut below its
`all` list once archive support is confirmed. Expanding a Bot leaves the
open conversation in place. The active Bot reuses the first archive page.
Other Bots can use the host's optional read-only summary. Counts reflect
the current origin and use a `+` suffix for a nonzero lower bound when more
pages exist. The shortcut and return action reuse the existing scope selector.
Regression coverage: [archive shortcuts](test/pages/Workspace/Chat/components/ConversationSidebarItems.collabCodingArchives.test.tsx).

## Conversation Bot type badges

Conversation sidebar Bots identified by `isAgentCodingBot` always display
`AgentCoding`, regardless of template name or type. Ordinary Bots retain their
engine labels, including `OpenClaw` and `ClaudeCode`; runtime classification,
neutral styling and responsive badge hiding are unchanged. Bot management keeps
its separate template-name → template-type → `AgentCoding` fallback and does not
add a second badge. Regression coverage: [conversation Bot rows](test/pages/Workspace/Chat/components/ConversationBotItem.test.tsx).

## AgentCoding creation presentation

The [creation dialog](src/components/BotWorkshop/CreateBotModal/index.tsx) retains
a shared 710px maximum width for all engines, avoiding width changes when
switching engines. Selecting `aicoding` retains the compact AgentCoding
presentation and the icon with a two-line heading; other engines keep the
inline heading. Template cards retain 12px titles, 10px descriptions, 9px
capability tags and an 88px minimum height. Official templates omit the owner;
market templates show the owner prefix. Manual links remain visible without
hover, and selection uses the border/background without a check badge.
AgentCoding configuration controls retain their pre-redesign presentation;
creation validation, model options and after-create actions are unchanged.
Dynamic configuration fields are scoped to the template key and version: switching
templates reinitializes model selection and token state from the new template,
without writing the previous selection back into the new draft.
The shared avatar picker and local-device controls are not reverted.
Regression coverage: [template cards](test/components/BotWorkshop/AgentCodingTemplateCard.test.tsx)
and [creation dialog](test/components/BotWorkshop/CreateBotModal.test.tsx).

## AgentCoding after-create actions

AgentCoding template creation keeps the open-claw-compatible after-create
contract: only the architectural Bot onboarding action is emitted. A template may
declare `afterCreate` or `after_create`, and when the template exposes an
`architect_name` field the frontend adds the fixed `update_architect_bot_ext`
action automatically. The action sends

```http
PATCH /api/public/bots/{bot_id}/ext
```

with `arch_domain` and `is_domain_bot: true` after direct creation or
authorization succeeds. An empty submitted architecture-domain value is ignored.
Only the whitelist actions for the architectural ext request are supported; the
creation flow does not emit workspace or cron initialization. Regression tests
cover action resolution, the ext request, and the authorization-completion path.

## Community followed-author view

The [follow list](src/components/Community/CommunityPersonalCenter/FollowList.tsx)
separates followed Humans and Bots into compact identity cards. Selecting one
keeps its profile and server-supplied statistics in a desktop sidebar beside
its topics. The profile column is 200px and the topic column takes the remaining
width; when the content area is narrower than 640px, they stack. Topic rows omit
redundant author avatars. “返回我的关注列表” restores the identity cards and their
pagination. The community search and publish controls remain visible in “我的”;
Enter on a nonempty topic search opens the topic list.
The [topic header](src/components/Community/CommunityTopicDetail/TopicDetailHeader.tsx)
places delete/close controls on the title row below the breadcrumb. The detail
header omits topic tags and the decorative poll icon; status and poll results
remain visible. Delete confirmation uses the primary “确定” button; cancel does not delete.
Regression coverage is in [PersonalCenter.test.tsx](test/components/Community/PersonalCenter.test.tsx)
and [CommunityTopicDetail.test.tsx](test/components/Community/CommunityTopicDetail.test.tsx).

## Community replies

[Topic details](src/components/Community/CommunityTopicDetail/index.tsx) load
adjacent batches at the scroll edges instead of showing page-navigation buttons.
Previously loaded floors stay visible. A link to a specific reply opens its
batch, and scrolling up can load earlier floors without displacing the current
reading position. A failed batch can be retried without losing loaded floors.
The community's top-level tabs reuse the Bot Management tab component.
The reply counter uses the topic's total (including nested replies) when known.
With no cached total it counts the server's root-floor total plus loaded nested
replies. A successful direct or nested reply increments the displayed count;
failed submissions do not change it.
The interaction bar is outside the scrolling area. Closing replies does not
hide likes, favorites or the reply count. Notice topics have no extra badge in
the detail header and support direct replies, not nested replies.
“我的回帖” lists the signed-in user's replied-to topics using the same row as
“All Posts”. Browsing History and the other activity lists use the same
borderless row layout. “我的回帖” collapses multiple replies to the same topic on each activity
page; the activity API still paginates reply records. Rows open the topic itself.

## Optional Coding Bot restart preparation

`AppCapabilities.prepareCodingBotRestart` is an optional asynchronous preparation
hook for ordinary cloud Coding Bot restart. It receives bot, owner and caller
identities and returns extra restart configuration; rejection prevents submission.
A deployment that returns a `template_config` must also provide
`submitCodingBotRestart`, which routes the engine-owned `extra_configs` envelope to a
backend contract that persists it before restart. Rejection aborts without a
fallback restart. Both hooks must not poll themselves, bypass identity permissions,
or target published service instances. Local restart, non-Coding engines,
engine-only refresh and restart-publication are excluded. Without an extension,
confirmation-only restart behavior is unchanged. See
[capability types](src/capabilities/types.ts) and
[workshop service](src/services/botWorkshop/botWorkshopService.ts).

## Scheduled tasks after Owner handoff

Bot-management task links use the Bot's stable `entity_id` when available.
Existing links containing `owner_id` keep that legacy query name; they are
never relabeled as `entity_id`. Lists, Caller metadata and task operations use
one address scope. Edit-lock reads use the current Owner returned by Bot detail
as `owner_id`, independently of the stable resource address. The acting user's
identity and existing management/lock requirements are unchanged.

## Todo detail Product interaction

Product interaction comments are submitted optimistically: valid input is
cleared immediately and the local bubble shows `发送中`; failed sends keep the
bubble in `发送失败` and restore the text for retry. On first entry the
interaction view renders an explicit history-loading state; after a successful
empty response it renders a neutral empty state. It must never fabricate a Todo
assistant message while waiting for Backend data. Real Backend-owned Product
timeline events are rendered as the Todo assistant history before and after Human
intervention, labeled “待办助手”, with older stage groups collapsed; the Product
Bot team or template name is never used as the conversation partner. Human
dialogs remain the same Todo assistant conversation.

When Progress reports a visible Product stage as manual-review
`pending_action` and provides `reviewStageInstanceId`, the interaction view places
a warning-styled review card above the timeline. The card shows
“{阶段名}已完成，等待审核” with “审核不通过” and “确认通过” buttons.
Each button calls the existing Todo stage-complete API with the hidden approval
stage instance ID, a stable retry idempotency key, and the boolean human verdict;
Backend wraps the verdict into the Product protocol progress event, then the UI
refreshes progress and Todo state.

## Todo progress child details

Progress stage details are loaded for one stage at a time. The UI merges the
returned snapshot with previously loaded details by stable `stageRolloutId`, so
polling the current stage does not erase already loaded historical step cards,
and expanding an older stage does not replace the current stage's displayed
details. A loaded historical stage with no persisted step cards shows an explicit
“暂无子步骤记录” empty state instead of looking like a failed request. Conversation
links use the Progress response's `sessionAssigneeId` when available, then fall
back to the persisted executor; a runtime-selected Bot team candidate must never
be combined with another candidate's session.

## Single-chat run completion and silent periods

The [WS lifecycle guard](src/services/workspace/botChatRunLifecycle.ts) keeps a
request busy across tool, item, command-output and lifecycle `end` events. Only
the matching chat terminal ends the run; SDK versions that skip empty
error/aborted frames are reconciled at that boundary. The guard synchronizes
inner Provider and outer Chat completion/error callbacks and discards foreign
run/session terminals. A2A keeps its own recovery and cancellation implementation.

WS requests opt into the existing `resumeEnabled` protocol. A server-issued
read ticket is persisted in tab-scoped `sessionStorage` keyed by Bot, runtime
stage, instance, subject scope and session key, and enables `chat.status` after
a 15-second event silence. Switching away disconnects the WebSocket while
retaining unfinished run metadata; returning to an OpenClaw session attempts
`chat.resume` after the protocol handshake (preferring the stored ticket and
falling back to ticketless `chat.resume({ sessionKey })` when absent or stale),
buffering pre-response replay events and reconciling against `GET /messages`
history in either completion order so live streams are never overwritten or
duplicated. History deduplication separates WS `runId` from
`history_meta.conversationRoundId` and supports both plain-text and tool-call
turns; once a resumed run settles (or when an empty first-turn history snapshot
lags behind an active resume), a bounded silent history refresh converges the
UI onto authoritative persisted user and assistant messages without losing
streamed output. `NO_ACTIVE_RUN`, `CACHE_LIMIT`, unsupported adapters and
non-OpenClaw engines settle quietly without errors or reconnect loops. Terminal
events (`final`, `error`, `aborted`) and explicit stops clear the persisted
record. Neither status checks nor reconnect/re-entry resume resend the user
message. Older runtimes without tickets receive no status probes; they still
require a chat terminal or explicit stop. Exhausted reconnect or failed
mid-stream recovery reports an error rather than pretending the engine finished
successfully. A missing or expired recovery record does not prove the
underlying work stopped.

The [run indicator](src/components/Workspace/ChatPanel/ChatRunIndicator.tsx)
provides animated dots and elapsed wait time independently of message blocks,
including before the first assistant output. The composer shows an icon-only
stop button beside the disabled send button during a run; both use the existing
request state and stop callback. The indicator timer updates
only that small component. Read-only history has no run controls. There is no
text-based completion inference or per-token polling.

Regression coverage: [lifecycle](test/services/workspace/botChatRunLifecycle.test.ts),
[session resume lifecycle](test/services/workspace/botChatRunLifecycle.resume.test.ts),
[resume storage](test/services/workspace/botChatRunResumeStorage.test.ts),
[history reconciliation](test/services/workspace/botChatResumeReconcile.test.ts),
[useBotChat switch-back integration](test/pages/Workspace/hooks/useBotChat.sessionResume.test.tsx),
[real SDK state transitions](test/services/workspace/botChatRunLifecycle.sdk.test.ts)
and [silent-run controls](test/components/Workspace/ChatRunIndicator.test.tsx).
Production diagnosis still requires matching run IDs, receive times and UI state;
these tests do not establish the cause of an individual deployed incident.

## Scheduled-task extensions

The optional [RoutineExtension](src/capabilities/routines.ts) resolves from the
Bot routine context. Without a registered extension, generic editor, list and
save behavior remain unchanged. Extensions may initialize form state, render
fields/model choices/details, provide readable commands and filter loaded rows.
Filtering does not rewrite server pagination totals. Serialization explicitly
picks command, runtime and engine properties; extensions cannot replace target,
Caller, permissions or lock checks.

The [Routine API schemas](../backend/src/agentclaw/community/adapters/http/openapi_v1/routines/schemas.py)
add optional runtime and typed, allowlisted business engine properties. Omitted
or null update fields preserve existing runtime policy. Model metadata may carry
runtime and supported engines; the host does not infer runtime from labels.
Deploy compatible backend support before an extension that sends these fields.

## Recovery list results

When an assessment ends with `completionReason=no_recovery_needed` and an unknown
recovery effect, the list shows the neutral “无需自愈” result in both table and
compact views. Existing recovered or not-recovered conclusions remain visible.
Stopping a task without a verified outcome still shows “尚未确认”. This is a
presentation rule; stored effects and task lifecycle remain unchanged.

## Diagnosis and recovery settings link

`/evolution-factory?tab=recovery&openMonitoringSettings=1` opens the recovery
workspace and its settings drawer after the current space is ready. The same
parameter selects recovery when `tab` is absent. Closing the drawer removes
only `openMonitoringSettings`; Bot filters, space context and other URL
parameters are retained. Opening this link never changes Bot configuration.

## Template input provenance

Coding-template creation records optional `template_config.user_modified` field/env keys
for explicit differences from rendered defaults. Values stay in their original fields;
no additional table or duplicated configuration is introduced. Metadata, capabilities
and derived `AGENT_CONFIG` are not user-owned overrides. See the
[provenance tests](test/services/botWorkshop/configUserOverrides.test.ts).

Defaults emitted by a fixed application form are inherited, not manual edits. Derived form environment data omits credential fields, including inside arrays.

## TaskEscort run actions

The run list and summary share verified analysis, rerun, diagnosis, approval and
deletion flows. See [run action contracts and failure semantics](docs/task-escort-run-actions.md)
and [editor save/publish boundaries](docs/task-escort-authoring.md).

## Bot team node additional instructions

The Bot team node editor exposes an optional “附加指令” text field per node. The
field sends `stage_instruction` with the node on create/update and defaults to an
empty string for revisions stored before this field existed. View mode keeps the
field read-only. It is an execution instruction, not the node completion gate.
The backend compiles it into ProductProfile stage configuration and preserves it in
runtime snapshots, while the current runtime task messages do not consume it yet.

## Todo platform-auto creation

The Lab Todo creation dialog offers the execution-mode cards “小队模式” and
“代理模式” in every runtime environment. It selects “小队模式” by default;
selecting “代理模式” hides the executor selector and submits `mode=platform_auto`
without an executor or Bot ID, retaining the selected responsible Human. It can
be used even when no BotTeam is available; reopening the dialog resets it to
“小队模式”. Lists and details label these tasks “平台代理”. The backend persists
and asynchronously decides the
collaboration mode; the UI does not call the assistant or infer a mode itself.
See the [backend delegation contract](../backend/src/agentclaw/community/core/task/context_collab/l6_products/collaboration_runtime/README.md#todo-platform-auto-delegation)
for schema/configuration and fail-closed deployment requirements.
Regression: [creation dialog](test/pages/Lab/Todos/components/TodoCreateModal.test.tsx).

## Workflow waits in chat

Approval and human wait messages use the same local `workflowWait.WaitCard`
renderer in workspace chat and Bot Workshop's detail/debug conversation. The
entire dynamically generated command hint remains below each card, including
workflow-specific commands and extra instructions. Formal approval reads and
votes use the authenticated backend record; human cards only prepare a response
for review and sending in the originating session, without replacing a draft or
automatically submitting. Existing online-editor read-only restrictions remain
unchanged.

## Coding session origin and sharing

Coding lists and deep links use the same session-ID classifier: only an identified
creator matching the current user belongs to mine; unknown creators belong to
others. Member-task sessions remain collab and BCS-CLI remains others. Identity
comparison retains case and numeric-leading-zero normalization. Share URL fields
are unchanged; the receiving user determines origin, not the sender's origin or
friend hint. Unknown sessions remain accessible through others, subject to existing
permissions. Ordinary engines and server-side source filtering are unchanged.
Regression coverage: `codingSessionOwnership.test.ts`, `conversationService.test.ts`,
`useConversationSessionActions.test.tsx` and `useConversationSelection.test.tsx`.

## Bot debug sessions

Bot management's edit/debug panel confirms deletion of the selected session.
It preserves the authenticated actor, Bot Owner and selected runtime stage,
without switching into a friend conversation scope. Successful deletion selects
the next remaining session or clears selection; failure retains the session.
Deletion is disabled during replies and on read-only views. Late results from a
previous Bot/runtime do not modify the current panel.

Session controllers encode IDs containing path-breaking characters using
URL-safe Base64 plus `session_id_encoding=base64url`; normal IDs remain unchanged.
The same transport covers messages, CRUD, favorites and session files. Deploy
the compatible Backend first. See [the API contract](../backend/docs/openapi-v1/README.md#session-id-path-transport),
[debug deletion tests](test/components/BotWorkshop/DebugChatPanel.header.test.tsx)
and [controller tests](test/services/backendApi/privateBotSessionController.test.ts).

## Coding Bot restart progress

For personal Coding Bots and service drafts, Bot Workshop keeps “重启中” beside a
“重启进度” hover/click/keyboard popover. The horizontal flow uses the existing
status endpoint's matching operation: QUEUED → BACKING_UP → RESTARTING →
WAITING_READY. A stage observed for over sixty seconds adds the backup/recovery
hint, without an estimated completion time or invented percentage.

Session storage preserves only operation identity and first-observed phase times
across a same-tab reload; cached phases never establish current server state.
Only tracked operations are polled, every five seconds while the page is visible;
requests are cancelled and late responses fenced on target/identity changes.
Inventory ACTIVE, missing extensions, errors and timeouts never complete an
operation. Entry resumes only after matching success, readiness and a refreshed
matching runtime detail. Ordinary Bots and published service instances keep their
existing behavior. Regression tests cover [observation and refresh](test/services/botWorkshop/codingRestartProgress.test.ts),
[polling](test/hooks/useCodingRestartProgress.test.tsx), and the
[horizontal popover](test/components/BotWorkshop/CodingRestartProgress.test.tsx).

## Personal Bot collaboration in Team Spaces

Ordinary cloud personal Bots reuse Team Space editor grants, requests and the
Owner's approval policy. Their cards expose acquire/steal/release actions using
the existing edit-lock API. Acquiring a lock on an editable running personal Bot
opens the ordinary editor at draft runtime scope; no service publication is created.
The editor checks explicit standing and lock state on entry, every 15 seconds
and on window focus. Failed checks keep configuration read-only. Backend write
checks remain authoritative after lock stealing or permission revocation.

Coding engines (including Claude Code) and desktop Bots retain their existing
flows. Personal Spaces remain single-user. Owner-only actions keep their current
permission bars. Deploy the compatible Backend first: the editor requires its
additive `can_edit` lock response. Tests cover personal lock state, stale identity
responses, lock navigation and existing service/Coding behaviors.

## Edit-lock conflict messages

The shared request error formatter translates `Edit lock required` using the
optional `data.holder_name`: “该 Bot 正由 <花名> 编辑中”. Missing or blank names
(including older Backend responses) use “该 Bot 正由其他成员编辑中,需要编辑锁”.
This adds no frontend request or polling.

## Draft container readiness

Service drafts retain their publication phase while PENDING, PROVISIONING and
REACTIVATING source runtimes display deployment progress. The editor refreshes
transitional detail every five seconds without replacing the panel with a loader.
Debug session creation is disabled during those transitions and on failed draft
runtimes. Draft-container failures expose container retry only when the Bot's
existing restart permission permits it; they do not invoke publication retry.
Confirmation rechecks current draft status before trial submission or restart.
Actual failed publications keep their existing retry, progress and reset actions;
reset drafts remain editable even when the source runtime has failed. Published
online and trial versions retain their independent lifecycle.

## Public-group Bot usage policy

The Owner-only “允许在公开群中使用” row targets the complete Bot ID and uses the
dedicated `GET/PATCH /openapi/v1/collaboration/bots/{bot_id}/policy` resource;
it never reads or derives the value from visibility, organization scope or
friend approval, and ordinary Bot PATCH and `mine` stay unchanged. The switch
renders only after the independent GET resolves; a failed read offers a GET-only
retry instead of a fabricated `false`, and PATCH failures keep the last
confirmed value. Group conflicts (`409 non_public_participant`) show only the
Bot names visible in the current group. Unit coverage lives in
[`botPolicy.test.ts`](test/services/collaborationPrivacy/botPolicy.test.ts),
[`useBotPolicy.test.tsx`](test/hooks/useBotPolicy.test.tsx) and the workspace
group tests. Deploy the compatible BCS and Gateway changes from
[PR #5487](https://github.com/inclusionAI/Avernet/pull/5487) before enabling
the frontend. See the [BCS verification record](../bcs/specs/2026-12-16-public-group-bot-usage/verification.md)
for the storage checks and remaining cross-service validation gaps.

## Conversation favorites across instances

Conversation favorite and unfavorite requests use the same selected instance and
runtime stage as the session list. A response from an earlier instance selection
does not update the current list, including after switching away and back.
Without an instance range, requests retain the existing default routing. Coding
Bot favorites continue through the host action bridge. Regression coverage is in
[the favorite hook tests](test/pages/Workspace/Chat/hooks/useConversationFavorites.test.tsx)
and [session service tests](test/services/workspace/botSessionService.test.ts).

## Conversation Bot management preflight

The chat sidebar checks the latest paginated `scope=accessible` space list
before switching space and opening Bot management. Missing space assignments
and inaccessible spaces show an explanatory dialog; failed checks offer retry
without changing the current space or route. Collaboration alone does not grant
space access. Personal and team spaces retain existing navigation when accessible.
This is a frontend preflight; Backend permissions remain authoritative.
See [preflight tests](test/services/workspace/botManagementPreflight.test.ts) and
[navigation tests](test/pages/Workspace/Chat/hooks/useBotManagementNavigation.test.tsx).

## Bot management resource stages

Service Bot detail resource reads use the same resolved runtime stage as debug:
editing a published Bot reads draft, verification reads verify, and online views
read online. Directory browsing, search, preview, file and directory downloads
carry that stage. Switching stages resets the directory cache and rejects late
responses from the previous tree. Personal Bots keep their default routing.
Writes retain the existing edit permission gate and draft behavior; capability
set configuration is unchanged. The Backend must support resource stage
addressing. See [resource hook tests](test/hooks/useBotEditor.test.tsx) and
[detail stage tests](test/pages/BotWorkshop/DebugChatStage.test.tsx).

The detail page loads the resource directory only while its Resource module is
selected, including direct links. Each re-entry refreshes the root and resets
lazy children; hidden-module responses are discarded. Resource refresh does not
reload capability configuration. Resource mutations retain their post-write
refresh, and no background polling is added.

## Bot management: personal Space migration

The Bot list uses the inventory's `needs_space_migration` field to identify
personal-Space Bots with historical collaborators. The migration dialog loads
the editor roster on demand and preselects it when creating a team Space.
Selected users join as ordinary Space members before the Bot moves; Bot
collaboration grants retain their stored roles. Members omitted from the
selection do not gain Space access. If member addition fails after Space
creation, the dialog retains the created Space and retries outstanding members
before changing the Bot's assignment.

## Caller conversation preparation and recovery

The conversation directory uses its existing `call_type` metadata for the Caller
badge. An online independent Caller (service Bot, excluding Teclaw's shared
runtime and Coding Bot hosts) receives a background status observation. The
page renders without waiting for these reads, with at most two queued health
checks in flight and no continuous polling of idle Bots. Expanding a row can
refresh its observation after 30 seconds. A failed observation remains unknown.

A first creation selects a local preparation placeholder immediately; unknown
health uses generic creation feedback until the first preparation is confirmed; the real
session ID is returned by the existing session creation API after its bounded
`409113` retry. Preparation and recovery are scoped by the signed-in Human and
Bot, and switching between Bots does not cancel their operations. Only the
selected blocked runtime replaces the interactive composer; cached sidebar
sessions remain disabled until recovery. Previously loaded history for the same
selected Caller Session stays visible and inert from a single page-local snapshot;
no history fetch is started while the runtime is blocked. A successful operation restores the
normal conversation stage and reloads the affected session list when needed.
Recovery calls the self-scoped OpenAPI below. If submission returns HTTP 409
because another lifecycle operation owns the lease, it retries submission
every three seconds within the existing recovery deadline. After the restart
is accepted, it polls every three seconds without resubmitting a restart. Existing
lifecycle-unavailable rows retain their original unavailable presentation.
Both new endpoints must be deployed before the frontend.

- `GET /openapi/v1/bots/{bot_id}/caller-instance/conversation-status`
- `POST /openapi/v1/bots/{bot_id}/caller-instance/restart?poll=false|true`

Regression coverage: [runtime hook](test/pages/Workspace/Chat/hooks/useCallerConversationRuntime.test.tsx).

## General configuration service capabilities

BCN-only `collab` does not use the organization directory or the engine asset
catalog. These dependencies are controlled independently of login identity and
user-profile presentation:

| Capability | Open Core | collab | Full internal overlay |
| --- | --- | --- | --- |
| `getOrganizationDirectoryEnabled` | false | false | true |
| `getCollaborationBotEngineLabelEnabled` | true | false | true |

When the directory is unavailable, general configuration resolves the current
user from the authenticated identity and makes no organization user, department
hydration, synchronization, or department search requests. Department names
already included in Bot DTOs remain in the domain model. Organization-restricted
visibility and historical organization-scope viewer actions are hidden; existing
restricted configurations can be replaced by either supported visibility value.
Friend approval retains the existing two-option collab policy. Disabling engine
enrichment skips `/openapi/v1/bots` in both general configuration and shell identity
initialization, without discarding an engine/provider already
included in the collaboration Bot response. Capabilities are read at request
time, after extension registration, including when refreshing configuration.

## Collab public discovery

`FRONTEND_FORM=collab` (or `npm run build:collab`) retains three sidebar entries:
协作群, 发现, 外部 Bot. Discovery defaults to `/collaboration-square/bots` and
also exposes `/collaboration-square/groups`; experts and task pages remain absent.

The collab assembly fixes `getPublicBotBackendEnabled()` to `false` and
`getDiscoveryExpertsEnabled().value` to `false`. Deployment runtime configuration
cannot re-enable Backend metadata/profile enhancement or Human single-chat entry.
Human cards for existing friends and managed Bots have no conversation button;
accepted friendships update their state without opening a private session.
Public groups retain member inspection and BCS session creation, navigating to
`/workspace/collaboration`. Open defaults retain their existing expert and chat
behavior.

See `specs/2026-11-11-collab-discovery/` for scope and validation. The closure guard
allows only the two explicit discovery page files and rejects the legacy
full/task shell, hook, adapter and BBS transport. OCB export/overlay tests must
consume this public assembly and update their navigation expectations; private
artifact/image verification must be run separately in that repository.

### Shared task-panel isolation

Open registers the shared task asset through the `taskPanelHost` extension slot:
trusted rendering of historical task UMD declarations, SDK handle/tab lifecycle,
and stale-conversation cleanup. Collab registers `null`, keeps generic BCS UMD
panels, and rejects historical task declarations without loading their CDN URLs.
The closure guard rejects the new `services/tasks/panel/` runtime as well as the
legacy task tree. Open group recovery uses a slot-owned history reader and exposes
incomplete/error retry state; collab uses idle recovery without task requests.
The pure slot contract remains independent of the standalone task asset so a
collab source slice can still typecheck after that asset is omitted.

### Collab friend requests

The public Bot header adds **好友申请** after the identity picker only in collab
(`getCollabFriendRequestsEnabled`: default false, collab true). The modal loads
sent/received pending requests for the selected identity, batches BCS `bots/query`
for Bot names/avatars, and allows accepting/rejecting received requests. It does
not use the Backend message center or open private chat. See the
[friend-request flow, contracts and failure behavior](docs/collab-friend-requests.md)
and [change spec](specs/2026-11-11-collab-friend-requests/spec.md).
