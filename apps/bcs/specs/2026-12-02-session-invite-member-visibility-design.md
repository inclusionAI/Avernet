# Session invite (share-link) members: wrong count and invisible chat content (design)

## Record

- Work item: [2026120100121130525](https://project.alipay.com/workItem?workItemId=2026120100121130525) —
  【新平台】通过分享链接进入群聊，会话成员人数和对话内容问题. Reported defects:
  > ［缺陷描述］：会话成员人数错误，实际5个展示4个。新加入的成员对话后，群聊看不到内容。
  > ［复现］：分享链接 `https://teamclaw.renderoffice-pre.antgroup-inc.cn/workspace/invite/sessions/<token>`.
- Owner: BCS (server) + frontend-nextgen (presentation). Scope: public Avernet only; the
  renderoffice-pre deployment is the evidence source, not a code location.
- Branch: `doc/dima-2026120100121130525` (documents only; implementation lands on its own branch later).
- Status: proposed design, awaiting requester review. Every call marked "executor's call" is a
  guess the requester can veto; it is not something they agreed to.
- Requester posture (dima thread, 张雪珍(映日) 2026-12-01): 「非本次引入问题，不影响主流程的使用，
  延后解决」 — treated as deferred timing, not as a veto of this analysis.
- Evidence base: code reading at HEAD `09892d644` (this branch). Environment-dependent claims are
  marked **[env]** and gated on the plan's reproduction task.
- Revision 2 (2026-12-02, builder-check round): a fresh builder reviewed revision 1 and raised six
  questions. Dispositions (all executor's calls; none required the requester):
  1. Header scope: D1 previously fixed only the members panel while leaving the group header
     showing 4 with a session selected — acceptance could pass with the reported symptom intact.
     D1 revised: with a session selected, the header chips/avatar stack are session context too,
     rendering the session-roster union; with no session selected, group surfaces keep the group
     roster. Human/bot split and data-source precedence defined in D1.
  2. Roster freshness: revision 1 was silent on a member joining while viewers have the page open.
     Settled: load/navigation-time correctness is the scope of this fix; no new live invalidation
     path. Recorded as a follow-up (D1 "freshness").
  3. M2 canonicalization security hole: revision 1's "accept a bare staff id" wording would let any
     caller read another session participant's participant-scoped history. D3-M2 revised: a bare id
     is accepted only when it equals the authenticated caller's own staff no (maps to self);
     anything else keeps today's rejection path. Backward-compatible security posture unchanged.
  4. D2 evidence ownership and the M1 config-pin value were unspecified. D2 now names ownership and
     a blocked-degradation path; D3-M1 proposes the pin value `100000000` (parity with the repo
     TOMLs) as the executor's recommended pre/prod value, subject to ops/requester.
  5. Contingency if the invitee's `participant_join_seq` is absent on reproduction: non-goals ("no
     BCS write-path changes") stand; the contingency is a separate follow-up work item, not a fix
     smuggled into this one (D3-M1).
  6. D4 (`kind: ParticipantKind::Bot` in session-bound connect): the builder verified no in-repo
     consumer reads `kind` from the connect ack (member surfaces read REST; `groupChatProvider`
     reads only `speaking_mode`). D4 therefore has no observable defect and is **removed from this
     delivery**; the wire-truthfulness observation is kept in "Related observations" for separate
     disposition, and CF-4 is withdrawn.

## Intent and why

Joining via a share link is the intended zero-friction entry to a collaboration session. Two
reported symptoms break the WeChat mental model (BCS principle P2, "所有人看到所有消息"):

- **S1 count**: after a fifth member joins through the link, member surfaces show 4 — the invited
  member is invisible in counts and in the member-management panel.
- **S2 content**: 「新加入的成员对话后，群聊看不到内容」 — chat content around the invited member is
  not visible. The sentence supports two parsings, both analyzed below:
  - **S2-A** the invited member's own messages do not reach the rest of the group;
  - **S2-B** the invited member sees an empty or heavily truncated history after joining.

S1 has a code-confirmed mechanism. S2 has several live candidate mechanisms whose distinguishing
evidence lives in the deployment; this design therefore fixes S1 directly and gates S2 on a
reproduction step, with a fix path prepared per confirmed cause.

## Root cause, S1 (code-confirmed)

A session invite adds the Human to the **session roster only**, never to the parent **group
roster**:

- `join_session_by_invite` (`crates/services/bcs-group/src/application/invite.rs:395-497`) resolves
  the invitee to `human_<staff_no>` and calls `SessionManagementService::add_participant`
  (`Participant { actor_kind: Human, mode: Present, role: Consultant, … }`). It contains no
  `group.mutate(...)` call — only the *group* invite path mutates group membership
  (`GroupMutationKind::AddParticipant`, same file :379-384). The frontend-nextgen README (:90-140)
  documents this as intended: "Neither view changes membership in the parent Group."
- `add_participant` persists the roster into `bcs_group_sessions.participants` +
  `participant_join_seq` and upserts the presence table `bcs_session_participants`
  (`crates/services/bcs-session-store/.../operations_2.rs:237-466`; join-seq write verified at
  `mysql_operations/operations_2.rs:274-288`).

The new-platform member surfaces that show "4" all render the **group** roster, even when a session
is selected:

| Surface | Source | Effect for a session-only invitee |
| --- | --- | --- |
| Members side panel 「成员管理 · N 个成员」 | `apps/frontend-nextgen/src/pages/Workspace/components/MembersPanel.tsx:112-117` — iterates `group.participants`, merely *overlays* session state per actor (`sessionByActorId.get(p.actorId) ?? p`); header prints `renderedParticipants.length` | invitee dropped → **4** |
| Workspace header (users/bots chips, avatar stack) | `GroupHeader.tsx:109-114,157-171` — humans/bots/total derived from `selectedGroup.participants` / `participantCount` regardless of `selectedSession` | 4 |
| Sidebar group row ·「成员 N」, group cards | `GroupItem.tsx:76`, `GroupSidebarCollapsedRail.tsx:50`, `CollaborationSquare/GroupCard` — `group.participantCount` | 4 |
| Session surfaces (SessionManagePanel 成员数量, MemberList 会话成员 N) | `session.participants` | 5 (correct) |

So "实际5个展示4个" is the product of two truths: the session roster is right (5), and the most
visible member surfaces read a different roster (4). The same heterogeneity is why views disagree
with each other.

## Candidate mechanisms, S2 (gated)

Ranked by likelihood given the report; distinguishing evidence in parentheses; all **[env]** where
noted.

- **M1 — join-window truncation of the invitee's history (S2-B).**
  `MessageService::compute_visible_from_seq` (`crates/services/bcs-message/src/lib.rs:167-195`)
  computes `visible_from = MAX(1, base_seq - N + 1)`, `N = [message_history].new_participant_visible_limit`
  (`crates/bootstrap/bcs/src/config/message_history.rs:24-30`, **default 100**). The repo TOMLs pin
  `100000000` (`configs/bcs-config-local.toml:285`, `configs/bcs-config-example.toml:512`) — if the
  renderoffice-pre deployment omits the pin, an invitee in a busy session silently sees only the
  last ~100 messages; an invitee whose `participant_join_seq` entry is absent falls back to
  `base_seq = current_msg_seq`, a still tighter window. Evidence: deployed `[message_history]`
  config; the session row's `participant_join_seq` map; replay
  `GET /openapi/v1/collaboration/sessions/{sid}/messages?view_bot_id=human_<staff>` for the
  affected session.
- **M2 — view identity mismatch at history read (S2-B, and misattribution).**
  The join writes the roster key `human_<staff_no>` (`invite.rs:437-441` via `ensure_human`). The
  frontend history paginator sends `view_bot_id: this.identityId` verbatim
  (`apps/frontend-nextgen/src/services/workspace/groupChatHistoryPaginator.ts:101-115`; constructor
  input at `groupChatProvider.ts:180`). Human normalization (`human_` prefix) exists for the WS
  send path (`groupChatProviderHelpers.ts:8-11`, `toHumanBotUuid`), but the paginator's input at
  the inspected boundary is not visibly normalized. A bare-staff `view_bot_id` misses the
  `participant_join_seq` JSON key (M1 fallback) and, server-side, `resolve_view_actor`
  (`crates/application/v1/bcs-app-session/src/authorization.rs:274-310`) treats it as a Bot id →
  403 or an empty/incorrect view. Evidence: browser network capture of the invitee's
  `view_bot_id`; roster key comparison.
- **M3 — ManagerWorker audience semantics (S2-A).**
  If the reported group is not a plain `Chat` group, a Human message persists with
  `audience = directed([sender])` (`bcs-message-flow/src/group_flow/persistence.rs:277-310`), the
  live echo goes to sender + managers only (`delivery.rs:221-300`), and viewers with
  `message_view_scope=participant` (invite accept inherits the group scope else `Full`,
  `api-contracts/v1/openapi/invitations.yaml`) will not see it in history either. Evidence: the
  group's strategy; the invitee's `message_view_scope`; `bcs_messages.audience` rows for the
  session.
- **M4 — live fan-out targeting (S2-A, transient).**
  Human echoes target `FrontendDeliveryTarget::Session{session_id}`; a client subscribed under
  `group_id` only misses session-targeted frames (history reload still converges). Evidence: WS
  connect frames of the existing members (whether `session_id` is bound).
- **M5 — roster snapshot drift beyond the invitee (S1/S2-B amplifiers).**
  Session rosters are snapshots cloned at session creation (`bcs-session/src/launch.rs:256`);
  group members added later never enter older sessions, and session-invitees never enter the group.
  Explains why different views look internally consistent yet disagree. Not itself a defect.

## Related observations (outside this delivery)

- Session-bound WS connect maps **every** participant with `kind: ParticipantKind::Bot`, including
  Humans (`crates/adapters/ws/bcs-ws/src/web/dispatcher/connect.rs:165-173`). Builder-check verified
  no in-repo consumer reads `kind` from the connect ack (`groupChatProvider.ts:453-509` consumes
  only `speaking_mode`; member surfaces read REST), so this is a wire-truthfulness defect with no
  known observable defect today. Recorded for separate disposition; **not** fixed here.
- Roster freshness: a member joining while other viewers have the page open does not refresh their
  session roster (`useSessionMemberSync.ts:54-96` loads once per session; no `HumanJoined`
  system-message handler invalidates it). Reported scenario is explained by stale state at load
  boundaries; live invalidation is a frontend follow-up, not part of this fix (D1 "freshness").

## Goals, non-goals, anti-goals

Goals:

- G1: With a session selected, every member surface in the workspace main area that reports a
  count or renders members accounts for session-only invitees — the fifth member is visible and
  counted (S1). With no session selected, group surfaces keep today's group-roster statement.
- G2: The conversation is readable by every participant per the existing visibility contract
  (join-window spec `specs/2026-09-21-state-machine-message-history` §8.2 for Chat+session groups;
  ManagerWorker audience rules for those groups). In a Chat group, all members see the invitee's
  messages (S2-A); the invitee reads at minimum what the contract grants (S2-B).
- G3: Behavior stays byte-compatible for existing APIs, WS frames, group membership semantics, and
  legacy (`bcnproxy`) surfaces; S1 fixes are presentation-side only.

Non-goals:

- No change to the product decision that session invitations do not confer group membership
  (frontend-nextgen README :113-114; invite.rs asymmetry is preserved).
- No amendment of the 2026-09-21 join-window semantics, and no change to ManagerWorker audience
  rules, unless the requester explicitly waives (CF-2/CF-3).
- No schema migration; **no write-path changes in BCS** (this holds even if the reproduction finds
  a missing `participant_join_seq` for the report's invitee — that contingency becomes a separate
  follow-up work item, D3-M1).
- No live roster invalidation (follow-up, see Related observations); correctness at
  load/navigation boundaries is the freshness contract for this fix.
- No legacy frontend (`apps/frontend`) change; no fix for the connect `kind` observation.

Anti-goals (failure even if "it works"):

- N+1 reads or new server round trips on list/panel hot paths (S1 must be solved from data the
  client already holds: `SessionDetail.participants` and/or the session list's summaries).
- "Fixing" S2 by widening the join window or audience rules in code before the plan's reproduction
  task has identified the deployed cause.
- Mutating the group roster to satisfy a count label (roster mutation is non-goal, not a backdoor).
- Widening history-view authorization: any M2 canonicalization must not grant a caller any window
  they could not already open (D3-M2 rule).

## Design decisions

### D1 — Session-selected member surfaces render the session-roster union (executor's call; CF-1)

Definition of context (revision-2 change): when a session is selected in the workspace, the main
workspace area is **session context** — the members panel **and** the workspace header
(chips/avatar stack next to the group name + session pill) render the session roster; when no
session is selected, surfaces are **group context** and keep the group roster as today. Sidebar
rows and square cards are always group context. Rationale: the bug's reporter reads the screen in
front of them, which is the header plus the panel; fixing only the panel leaves the visible
symptom.

Union construction (client-side, from data already loaded):

- Source precedence: `SessionDetail.participants` when loaded (`useSessionMemberSync` fetches it
  once the session is selected); otherwise the session list item's `participantSummaries` (already
  session-roster-accurate, used for counts only). Rendering uses the detail roster; counts use the
  most accurate available roster. No new fetches, no new API fields (`SessionDetail` has no
  `participant_count`; `participants` is authoritative, matching `MemberList`'s existing
  derivation).
- Merge rule: union of `session.participants ∪ group.participants`, dedup by `actorId`; the
  session row wins for mode/state display (existing `MembersPanel` overlay behavior); session-only
  invitees render exactly like ordinary members (they are full session members —
  `actor_kind: Human`, `mode: Present`; proposed: no special badge).
- Header derivation: humans/bots chips counted from the union via the participant `kind`; total
  via the union size, keeping the existing "接口权威计数并保留显式 0" fallback semantics when only
  group summaries exist (no session selected or rosters not yet loaded — degrade to today's
  group-roster numbers during loading, never to a wrong nonzero claim).
- `MembersPanel` header count = union size.
- **Freshness**: count/member correctness is guaranteed at load and navigation boundaries
  (selecting the session, switching sessions/groups, full reload). A member joining while a viewer
  keeps the page open updates on the viewer's next such boundary — the same staleness the sidebar
  session list already exhibits. Live invalidation (handling the `HumanJoined` system message) is
  out of scope (Related observations) and is the recorded follow-up.

CF-1 asks the requester to confirm this context dichotomy (including "selected session → header is
session context"). If the requester wants *group-context* surfaces to also reflect session-only
invitees across sessions, that is a server-side aggregate with counted-endpoint cost — a separate
work item, not assumed here.

### D2 — S2 reproduction gate before any S2 code change (executor's call)

No S2 fix ships until the plan's reproduction task records, for the failing session: the deployed
`[message_history]` config; `bcs_group_sessions.participants` + `participant_join_seq`;
`bcs_session_participants` rows for the invitee; the invitee's browser `view_bot_id` (network
capture); the group's strategy; WS connect frames of an existing member. Evidence is written to
`2026-12-02-session-invite-member-visibility-reproduction.md` beside this spec and selects exactly
one of M1–M4 (or a recorded combination) as the deployed cause.

Ownership and degradation (executor's call): the reproduction is a task of the implementation
delivery, executed under the pipeline's credential policy by the assigned implementer (pre-env
read access is a pipeline/ops grant, not something this document can promise). If access cannot be
obtained within the delivery, the S2 phase of the plan **does not run**: the delivery ships S1
plus the evidence checklist as a blocked handoff, and the work item stays open on env access. S1
never depends on the env.

### D3 — fix per confirmed cause (executor's call, proposition per mechanism)

- **M1 confirmed**: pin `new_participant_visible_limit` in the pre/prod deployment config —
  proposed value `100000000` (parity with both repo TOMLs; the 2026-09-21 window semantics remain
  the contract, but no practical truncation); the implementation PR records the chosen value and
  who applied it (ops change, no code). Separately, the reproduction asserts the invitee's
  `participant_join_seq` row exists for the affected session (current code writes it,
  `operations_2.rs:274-288`); **if it is absent, that is a separate follow-up work item** (data
  repair / write-path investigation), not a fix in this delivery, per the non-goals.
  Full-history-for-Chat-invitees as a default would amend the 2026-09-21 spec and is CF-2, not
  assumed.
- **M2 confirmed**: make the history read identity canonical, without widening authorization
  (revision-2 rule):
  - Server (`bcs-app-session` history facade): when `view_bot_id` is a bare id, map it to
    `human_<id>` **if and only if it equals the authenticated caller's own resolved human id**
    (i.e., the caller asking to "view as myself"); any other bare id keeps today's Bot-id path
    (403). A canonical `human_<self>` behaves exactly as today. This grants no caller any window
    they could not already open; it only unbreaks the legitimate self-view.
  - Client: normalize the paginator's `identityId` at its single construction site
    (`groupChatProvider.ts:180`) with the existing `toHumanBotUuid` helper (`groupChatProviderHelpers.ts:8-11`).
    Belt and braces: server canonicalization protects every API consumer; client normalization
    keeps the wire self-consistent.
- **M3 confirmed**: no code change — the behavior is the documented ManagerWorker contract; the
  deliverable is a written explanation for the requester plus CF-3 (whether invite-accept scope
  inheritance should default differently for such groups is a product question, not a bug fix).
- **M4 confirmed**: verify the live channel subscribes under the selected `session_id`
  (`useGroupChatProvider`'s `liveEnabled` gating intends this) and fix the subscription key if a
  group-keyed subscription lingers for a selected session.

### D4 — Requester confirmations required before implementation

- **CF-1** — the D1 context dichotomy (session-selected header + panel = session roster; sidebar /
  cards / no-session header = group roster). Group-context union across sessions is a separate
  server-aggregate work item if requested.
- **CF-2** — Chat-group invitees and the history window: keep the 2026-09-21 join-window contract
  as the ceiling, with deployment `new_participant_visible_limit` pinned (proposed `100000000`);
  waiving the window for session-invited members re-opens this design.
- **CF-3** — ManagerWorker audience rules unchanged (proposed); invite-accept `message_view_scope`
  inheritance for such groups stays group-inherited-then-Full.

(The revision-1 CF-4 on fixing connect `kind: Bot` is withdrawn — see Related observations.)

## Left to the builder

- Exact union-merge order/rendering inside `MembersPanel` (append session-only rows after group
  rows; reuse `ParticipantRow`), and how the header counts its union while rosters stream in
  (loading-interim degradation per D1).
- Test file locations following each crate/suite's house style (frontend-nextgen
  `test/pages/Workspace/**` and `test/services/workspace/**`; BCS
  `crates/application/v1/bcs-app-session` suites).
- Reproduction-task tooling (read-only SQL, browser devtools capture), subject to the pipeline's
  credential policy.

## Access cost

S1: zero server changes, zero additional fetches — the union is computed in the client from
`SessionDetail`/session-list data already loaded. S2 per confirmed cause: M1 = no code (ops pin);
M2 adds one equality check + map lookup per history request in the session facade against a roster
it already loads — O(roster) is already paid; M3 = no code; M4 = client-side. No migrations, no
cache, no transaction changes. The reproduction task issues only bounded single-row SELECTs
against `bcs_group_sessions` / `bcs_session_participants` / `bcs_messages` on the pre environment.

## Rollout and compatibility

- S1 is presentation-only: server contracts (`SessionDetail`, summaries, counts) unchanged;
  legacy frontend untouched. Degradation during roster loading never invents counts.
- S2: M1 is a deployment-config pin (ops); M2 server canonicalization is backward compatible —
  canonical human ids behave exactly as today, bare-self ids begin to work, other bare ids keep
  today's 403 path (no grant enlargement, per D3-M2); M3/M4 are client-side or documentation.
- Wire schema unchanged everywhere; the structural-PR checklist has nothing to declare beyond the
  additive-none statement.
- Gate: implementation starts only after CF-1…CF-3 answers land in the doc-PR thread; S2 tasks run
  only after the D2 evidence selects a cause (or are skipped with the blocked handoff).

## Acceptance

- S1: with a session selected in the workspace, the members panel **and** the workspace header
  list/count the session-only invitee (5 in the report's scenario); with no session selected,
  group-context surfaces keep today's group-roster count. Existing group-only behavior (no
  invitee) is byte-identical, including explicit-zero handling.
- S1 freshness: counts are correct at load/navigation boundaries without requiring a manual full
  reload once the session is (re)selected.
- S2: the reproduction document names the confirmed cause(s) with evidence; after the matching D3
  remedies (a) in a Chat group every member sees the invitee's messages in history and via live
  echo (S2-A), verified by integration tests; (b) the invitee can read the history the 2026-09-21
  visibility contract grants under the pinned window (S2-B).
- M2 (if taken): a canonical `human_<self>` history view is byte-identical to today; a bare-self
  `view_bot_id` now returns the identical result as its canonical form; a bare id of **someone
  else** returns the same 403/empty outcome as today (security regression test).
- Focused suites pass; unavailable gates (renderoffice-pre live verification, full singlebox E2E)
  reported separately with reasons.
