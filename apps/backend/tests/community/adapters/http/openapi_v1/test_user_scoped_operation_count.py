"""Count regression for the public user-scoped surface."""

from agentclaw.community.adapters.http.openapi_v1.principal import USER_ID_QUERY
from .test_explicit_user_id import _current_operations, _param, _schema, _user_scoped


def test_the_pinned_number_of_operations_take_it():
    """The count is pinned so a silent drop shows up as a number, not a shrug.

    60 → 62 with the resources file endpoints re-addressed by workspace path
    (#1000): four new operations (``DELETE ""``, ``/download``, ``/preview``,
    ``/mkdir``) replaced two id-addressed ones, and every one of them takes the
    caller's ``user_id`` like the rest of the user-scoped surface.

    65 → 61 when the resources group became files-only: five record-addressed
    operations were removed and ``GET /stat`` added. A *drop* is the direction
    this pin exists to catch, so it is worth saying plainly that this one is
    intended — the five went away with the link resources they served, not by
    losing the dependency.

    61 → 77 with the service-Bot lifecycle surface: conversion, approval config,
    version reads/actions and edit-lock operations all act for an explicit user.
    The five bot-first Editors operations bring the total to 119, and the four
    render-screen operations bring the total to 123, and the read-only Node
    inventory brings the current total to 124. Caller identity context plus MCP
    and CLI call-type configuration add three Bot-addressed, user-scoped operations.
    """
    taking = [
        1
        for path, method, operation in _current_operations(_schema())
        if _user_scoped(path, method) and _param(operation, USER_ID_QUERY)
    ]
    # 60 on the merge base, +3 for the startup-script operations, +2 for the
    # resources file endpoints re-addressed by workspace path (#1000), then -4
    # for the files-only resources group, then +19 for Spaces, work orders and
    # recipient-notification operations added by the collaboration API, then +2
    # for the Bot Chats operations. The combined Bot Workshop surface adds a
    # further net 32 user-scoped operations (27 bot-addressed and five
    # account-level operations), then +6 for Bot-scoped Channels CRUD/status,
    # then +1 for Bot Space reassignment, +3 for Session Favorites, +2 for
    # the merged IAM-token/Caller preparation operation, +1 for Space Skill list, then
    # +5 for Editors and +4 for render screens. The read-only Node inventory adds
    # the final operation. Skill Installation adds three further Bot-addressed
    # operations, Repo Catalog adds seven operations, SkillSet adds eleven, and
    # MCP adds eight operations, the Harness surface adds six Bot-addressed
    # operations, Session File adds six more, Bot metadata queries add one, and
    # Bot editor requests add one. The BCS publish-to-users route moved from the
    # internal /bots/{bot_id}/public-bcs path to the external contract path
    # /collaboration/bots/{bot_uuid}/public (same op count, {bot_uuid} not {bot_id}).
    # Service publication version upgrade adds one Bot-addressed operation.
    # GET .../collaboration/tasks/list briefly counted here; it now takes
    # ``user_id`` as a caller-selected filter with no owner-mismatch 403, so it
    # moved to _USER_ID_FILTER_ONLY (asserted by its own test) and left this
    # count: 182 → 181. execute/dashboard take no user_id at all — see
    # _NO_USER_DIMENSION.
    # Caller identity context plus MCP/CLI call-type updates add three operations.
    # Space Skill Grant management adds four Space-addressed operations,
    # editor-request command adds one, and permanent Draft Edit Lease adds four.
    # The owner-level routines aggregate (GET /bots/routines/all) adds one
    # account-level operation. Phase 2 Group 1 adds fourteen Space-addressed
    # creation/detail/Draft/Published-Version operations; none addresses a Bot,
    # and each carries the explicit user dimension. The merged surface contains
    # 207 operations. Phase 2 Group 3 Publication adds five Space-addressed
    # operations, Group 4 adds three Bot-addressed Reference operations plus
    # one account-level manual SC Public Sync operation, and Group 5 adds the
    # Offline impact and command operations. All twelve are user-scoped,
    # bringing the combined surface to 218. The public task execute operation is the single task submission surface;
    # static-template execution is selected inside execute rather than exposed as a route. The config
    # manifest adds four Bot-addressed operations — read, replace, clear, and
    # the capability read — all user-scoped, 223 after the obsolete
    # run-template route was removed. W3 (#1471) added a user-taking
    # PUT /source-credentials/{name} (223), and its rework took it back off
    # the user parameter — the surface is application-operated, the audit
    # actor composes off the principal alone — landing on 222 again.
    # Applying the manifest (W4, #1472) adds three more — apply, the
    # last-apply read, and the poll by ``apply_id``: 222 → 225. CLI caller
    # configuration adds an owner-addressed user-scoped operation: 225 → 226.
    # Creating a bot with its manifest (W13, #1696) adds two — the submission
    # and its status poll: 226 → 228. Both name the end user for the same
    # reason the ordinary create does: they spend that user's quota and read
    # that user's rows, and neither is admissible to an application caller.
    # Directory download adds one more user-scoped resource operation.
    # Space Skill Version Copy adds one more user-scoped operation.
    # W9's three cli-tools operations (#1477) are user-scoped for the reason the
    # config-manifest group beside them is: they may address a *shared* bot, so
    # the owner arrives on the wire while the caller stays the acting user —
    # which is what ``installed_by`` records: 230 → 233. Dormant recycle adds
    # one more user-scoped operation: 233 → 234. The two addressed-Bot BBS
    # write routes add two more user-scoped operations; the three tenant-wide
    # BBS reads deliberately have no user dimension: 234 → 236.
    # The three public Human BBS write routes (Topic create, reply, close) also
    # name an end user — the principal seam (``ActingCallerDep`` → ``UserIdDep``)
    # exposes ``user_id`` as a query param, and the handler authors Topic and
    # reply through that caller — bringing the count to 239. The addressed-Bot
    # BBS Topic close route shares the same owner→user_id seam (``OwnerIdDep``
    # depends on ``ActingCallerDep``), so it also names the operating user:
    # 239 → 240.
    # The BBS unify (this commit) deprecated the three addressed-Bot BBS writes
    # beneath /bots/{bot_id}/bbs and folded the three Human writes into three
    # unified routes under /openapi/v1/collaboration/tasks/bbs that all declare caller + optional
    # bot_id; the user_id seam still names an end user, so the three unified
    # writes stay counted, but the three deprecated routes drop out of
    # _current_operations: 240 -> 237.
    # BBS explicit-author (this edit): the three unified writes now declare
    # the author in the body instead of carrying ``ActingCallerDep``, so
    # they no longer expose ``user_id`` as a query parameter and drop out
    # of ``taking`` (237 -> 234); they moved to ``_NO_USER_DIMENSION``.
    # BBS legacy removal: the three deprecated /bots/{bot_id}/bbs writes
    # were later deleted entirely from the openapi surface -- every write
    # now goes through /openapi/v1/collaboration/tasks/bbs/* with the author in the body.
    # Counts are unchanged here: _current_operations already excluded
    # those routes via ``deprecated=True`` before deletion.
    # General feedback adds two tenant-wide operations (GET/POST /feedback)
    # with no bot_id; they sit in _NO_USER_DIMENSION (no user_id axis), so
    # ``taking`` is unchanged while ``none`` grows 113 -> 115.
    # BBS browse-subscription toggle: the two addressed-Bot writes
    # /openapi/v1/collaboration/tasks/bots/{bot_id}/bbs/browse-subscription take user_id (UserIdDep)
    # like the rest of the user-scoped addressed surface, so ``taking`` grows
    # 234 -> 236. The per-owner list GET /openapi/v1/collaboration/tasks/bbs/browse-subscriptions is
    # declared (owner_id), not user-scoped, so it does not add to ``taking``.
    # BBS browse-subscription unification (this edit): the two addressed-Bot
    # toggle writes no longer derive the owner from the logged-in caller via
    # ``UserIdDep`` -- they declare the owner with the required ``owner_user_id``
    # query and join the OPEN / NoCheck tier that the per-Bot reads already sit
    # in, mirroring the unified BBS writes under /bbs (which declared the author
    # in the body). The owner is named on the wire rather than resolved from the
    # principal, so neither write names an end user and both drop out of
    # ``taking`` while moving into ``_NO_USER_DIMENSION``: 236 -> 234.
    # Merge from dev `193256c75` (Caller token per session): the
    # collaborating-Bot collection adds one user-scoped account-level read and
    # desktop-metadata awareness stays path-addressed; counts grow 1 here.
    # Desktop-metadata mount (Q1 in this iteration): avatar/links surface joins
    # the public schema -- six path-addressed user-scoped operations take
    # user_id like the rest of the {bot_id}-path tier, so ``taking`` grows
    # 246 -> 252 (and mirrors _BOT_ID_PLACEMENT["path"] 172 -> 178).
    # The Local Skill security read adds one user-scoped path operation.
    # Engine release inspection adds one Bot-addressed read.
    # acli market CLIs: four path-addressed, user-scoped operations under
    # /bots/{bot_id}/clis take user_id like the identity switch beside them,
    # so ``taking`` grows 254 -> 258. The market search then moves to the
    # tenant-wide /bots/market/clis, which takes no user: 258 -> 257.
    # DWS management adds eight owner-scoped operations with explicit user_id.
    # acli operations add four path-addressed, user-scoped ones: 265 -> 269.
    # DWS rollout eligibility also requires the explicit caller: 269 -> 270.
    # The genome registry (RSI-03) adds thirteen: 270 -> 283.
    # The default-model read adds one Bot-addressed user-scoped operation.
    # The owner-scoped collaboration repair adds one more: 291 -> 292 (and its
    # path-addressed placement mirrors _BOT_ID_PLACEMENT["path"] 219 -> 220).
    # The six service-Bot evaluation operations add six user-taking,
    # path-addressed operations: 292 -> 298 / 220 -> 226.
    # All ten Todo routes, including the two persisted-artifact reads, are also
    # user-scoped, so the merged surface grows 298 -> 308. Context-collab derives
    # its actor from the verified principal and adds no user_id query.
    # Team-space deletion adds one more user-taking operation: 308 -> 309.
    # The standard evaluation workflow adds seven more user-taking operations:
    # sample-set read, task create/current read, environment create/current read/
    # destroy, and result save: 309 -> 316.
    # Admin Caller expiry correction keeps the verified actor user_id: 316 -> 317.
    # Read-only Caller status adds one user-taking operation: 317 -> 318.
    # Todo template capability discovery adds one account-level user-scoped
    # operation: 318 -> 319. The ten versioned Todo template management
    # operations are Space-scoped and explicitly user-scoped: 319 -> 329.
    # The five template-driven stage lifecycle operations are also explicitly
    # user-scoped: 329 -> 334. The three Dima Todo source reads are Human-scoped
    # and explicitly user-scoped: 334 -> 337. Bot MCP config read and update
    # both name the acting user: 337 -> 339. Dedicated recycle operation query
    # adds one OWNER-only read: 339 -> 340. Dima auto-import rule management
    # adds three Human-scoped operations; its five execution operations are
    # tenant-scoped and live in _NO_USER_DIMENSION: 340 -> 343. BotTeam list,
    # create, detail, update, and archive are Human/Space-scoped: 343 -> 348.
    # Product Dima batch import is also Human/Space-scoped: 348 -> 349.
    # Product runtime adds four more Human/Space-scoped operations, one
    # Todo progress read and three Product interaction operations: 349 -> 353.
    # The targeted Product state trigger adds one more explicit user-scoped
    # operation: 353 -> 354. Config-manifest export is user-scoped and
    # Bot-addressed like the manifest routes beside it: 354 -> 355. The
    # failed-publication reset-to-draft operation is user-scoped as well:
    # 355 -> 356.
    # The read-only batched publish progress route (GET /lifecycle/{publication_id}/progress)
    # adds one Bot-addressed, user-scoped operation: 356 -> 357.
    # The success-regret rollback routes (GET .../can-rollback, POST .../rollback)
    # each add one Bot-addressed, user-scoped operation: 357 -> 359.
    # Twelve Bot RSI operations plus two Genome observations/initialization routes: 359 -> 373.
    # Managed market CLI SkillSet operations (list/put/delete) and delivery retry add four
    # Bot-addressed, user-scoped operations: 373 -> 377.
    # BCN channel binding list, create, and delete take user_id: 377 -> 380.
    # File count adds one user-scoped Bot operation: 380 -> 381.
    # Failed-device retry adds one Bot-addressed user-scoped operation: 381 -> 382.
    # Build-ignore adds one user-scoped Bot write: 382 -> 383. Friend-request
    # withdrawal adds one user-scoped account-level operation: 383 -> 384.
    # Recording a Todo notification open adds one more: 384 -> 385.
    # Service-Bot lifecycle scale adds one user-scoped Bot operation: 385 -> 386.
    # POST /bots/{bot_id}/publish/precheck adds one user-scoped Bot operation: 386 -> 387.
    # Todo user-action metrics adds one account-level, explicitly user-scoped
    # operation with no Bot addressed on the wire: 387 -> 388.
    # Resource file-name search is Bot-addressed and carries the explicit user_id: 388 -> 389.
    # Todo follower follow/unfollow act for the authenticated Human only and
    # take the explicit user_id like the rest of the Todo surface: 389 -> 391.
    # Caller conversation-status and restart explicitly address the authenticated
    # user and source Bot: 391 -> 393.
    # Bot pin read/write are the caller's own preference and take user_id: 393 -> 395.
    assert len(taking) == 395
