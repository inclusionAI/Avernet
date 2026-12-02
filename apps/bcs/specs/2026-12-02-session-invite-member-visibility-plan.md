# Session invite (share-link) members: wrong count and invisible chat content — implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** With a session selected, make every workspace member surface count and render session-only invitees (S1, 实际5个展示4个), and — gated on reproduction evidence — restore readable conversation for the confirmed S2 cause (join window, view identity, live subscription, or a documented ManagerWorker contract), without touching BCS write paths, schemas, group-roster semantics, or any wire contract.

**Architecture:** S1 is presentation-only in `apps/frontend-nextgen`: a pure union helper over `GroupView.participants` and `SessionView.participants` (session row wins by `actorId`) consumed by `MembersPanel` and `GroupHeader` when a session is selected; zero new fetches, zero API fields. S2 has one primary in-repo fix when M2 confirms: self-only canonicalization of a bare `view_bot_id` in the V1 session history facade (`bcs-app-session::resolve_view_actor`, maps only when the bare id equals the authenticated caller's own user id), plus the matching client normalization hygiene. M1 is an ops config pin; M4 is a client subscription-key fix; M3 is documentation.

**Tech Stack:** TypeScript/React + Jest (frontend-nextgen house tooling); Rust, Tokio, async-trait (defaulted methods not needed — no trait changes); the plan's conditional tasks each compile standalone against the branch base.

**Spec:** [2026-12-02-session-invite-member-visibility-design.md](2026-12-02-session-invite-member-visibility-design.md) (decisions D1–D4/CF-1…CF-3; the plan argues from it).

## Global Constraints

- Work item: 2026120100121130525. Branch/lifecycle (commit, push, PR) is owned by the dispatching pipeline task, not by this plan — no `git` mutation steps appear below.
- **Do not start Tasks 1–2 before the requester answers CF-1…CF-3 in the doc-PR thread.** Tasks encode the proposed defaults (session-selected surfaces = session roster; join-window contract kept with deployment pin `100000000`; ManagerWorker audience unchanged); a veto re-opens the design, not this plan.
- **Tasks 4–7 run only after Task 3 records its M-cause selection** in the reproduction document; each conditional task runs only if its branch was selected. If Task 3 cannot obtain env access, Tasks 4–7 skip and the delivery ships Tasks 1–2 plus the blocked handoff (Task 3 Step 6).
- No schema migration, no BCS write-path change, no cache/transaction change (D3; the missing-`participant_join_seq` contingency is a separate follow-up work item, never fixed in this delivery).
- No group-roster mutation anywhere in this delivery (product contract preserved); S1 uses only data already held by the client — no new fetches.
- Layered call direction (BCS): adapters → `service-api::application` → `core` → `port`; the M2 fix is an application-facade-local authorization refinement, not a contract change.
- No `cargo fmt` / global formatting in BCS; only touched lines change style (app rule).
- Cargo discipline (workspace rule): build via the worktree `.cargo/config.toml` target-dir (`/tmp/cargo/Avernet-target`); `df -h /tmp` before heavy runs; focused `cargo test -p <pkg>` only, no workspace-wide regression until final verification.
- Legacy surfaces untouched: `apps/frontend`, legacy `bcnproxy` routes, `POST /sessions/{id}/messages` legacy behavior.
- M2 security invariant: the canonicalization must not grant any caller a history window they could not already open — bare-self-only mapping, all other bare ids keep today's outcome (design D3-M2).

## Review Focus

Inputs/conditions the spec implies that the happy-path tests must not miss (each pinned in the owning task):

1. Session roster arrives after the surface mounted (async detail load): union re-renders with the invitee, and during loading no fabricated count is shown (Tasks 1–2).
2. Degenerate rosters: empty group roster with session-only invitees (explicit-zero group count preserved), and `session.participants` absent/`participantDetailsLoaded` false → group numbers degrade exactly to today's (Tasks 1–2).
3. M2 security regression: a bare id of **someone else** returns the identical outcome as today (403 path); a canonical `human_<self>` is byte-identical to today; only bare-**self** changes (Task 4).
4. Bot-view identity ids (viewer authorized to read as a controlled Bot) must NOT receive a `human_` prefix at the client normalization site (Task 4).
5. Task 3 without env access: the plan still completes — S1 ships, the reproduction document records the blocked state and the exact evidence checklist for the handoff (Task 3).

## Tasks

### Task 1: Frontend — session-roster union helper + MembersPanel session context

**Files:**
- Modify: `apps/frontend-nextgen/src/domain/collaboration/participantPresentation.ts` (add exported pure `unionSessionRoster`)
- Modify: `apps/frontend-nextgen/src/pages/Workspace/components/MembersPanel.tsx` (`renderedParticipants` `:112-117` and panel header count `:124`)
- Test: `apps/frontend-nextgen/test/pages/Workspace/components/MembersPanel.test.tsx` (extend existing suite)

**Interfaces:**
- Produces: `export function unionSessionRoster(groupParticipants: readonly ParticipantView[], sessionParticipants: readonly ParticipantView[] | undefined | null): ParticipantView[]` in `participantPresentation.ts` — dedupes by `actorId` with the session row winning (it carries live `mode`); deterministic order: current group order first (rows replaced by winning session rows in place), then session-only rows appended in session order. `undefined`/`null` session roster → group roster returned as-is. Consumed by Task 2.
- Consumes: existing `ParticipantView` (`src/domain/collaboration/types.ts:37`); `MembersPanelProps { group, session, … }` (unchanged prop shape).

- [ ] **Step 1: Write failing helper tests** (in the domain test file matching house layout, e.g. `test/domain/collaboration/participantPresentation.test.ts` — create only if missing; check for an existing home first): overlapping rosters dedupe with the session row winning (different `mode` proves precedence); session-only invitee appended; `undefined` session roster → input group array identity preserved; both inputs empty → `[]` and no throw.
- [ ] **Step 2: Write failing panel tests** in `MembersPanel.test.tsx`: session-selected with one session-only `human_/Present` invitee → row rendered via `ParticipantRow` and header shows `union size 个成员` (5 vs 4 scenario: group 4 + invitee 1); `session={null}` → today's group-only list and count byte-identical; session roster loading interim (panel renders with `sessionParticipants` empty and no fabricated rows).
- [ ] **Step 3: Run RED:** `cd apps/frontend-nextgen && npx jest test/pages/Workspace/components/MembersPanel.test.tsx` (+ the domain test file) — new cases fail.
- [ ] **Step 4: Implement** the helper and switch `MembersPanel`'s `renderedParticipants`/header count to `unionSessionRoster(group.participants, session?.participants)`; no other panel behavior changes (manage callbacks, avatar stack row rendering).
- [ ] **Step 5: Run GREEN:** same focused files; then `npx jest test/pages/Workspace/components/` to catch neighbors, plus `npm run typecheck`.

### Task 2: Frontend — GroupHeader session-context counts and avatar stack

**Files:**
- Modify: `apps/frontend-nextgen/src/pages/Workspace/components/GroupHeader.tsx` (derivation block `:109-114` and chip/avatar usage `:157-171`)
- Test: `apps/frontend-nextgen/test/pages/Workspace/components/GroupHeader.test.tsx` (extend existing suite)

**Interfaces:**
- Consumes: Task 1's `unionSessionRoster`; existing props `selectedGroup: GroupView | null`, `selectedSession: SessionView | null`; existing `getDisplayParticipants` / `getParticipantDisplayCount` (kept for the group-context path).
- Produces (per D1):
  - `selectedSession == null` (group context): today's derivation verbatim — no behavioral change.
  - session selected: `participants = unionSessionRoster(selectedGroup?.participants ?? [], selectedSession.participants)`; `humans`/`bots` counted from the union (participant `kind`); `totalCount = participants.length` when the session roster is present, else `getParticipantDisplayCount(selectedGroup?.participantCount, participants)` while the session roster streams in — the interim never claims a union number it cannot support.
  - Session-list-authoritative fallback (design D1): when `selectedSession.participants` is empty but `selectedSession.participantSummaries` (or `participantCount`) says the roster is non-empty (detail not yet loaded), counts degrade to today's group-context numbers rather than inventing members.

- [ ] **Step 1: Write failing tests**: session selected with invitee → users chip counts the invitee, avatar stack passes the union (`GroupAvatarStack` props), total = 5 in the scenario; no session selected → identical to today (regression guard, including a group with `participantCount: 0` — explicit zero preserved); session roster loading interim → group-context numbers, never a union claim (Review Focus #2).
- [ ] **Step 2: Run RED:** `npx jest test/pages/Workspace/components/GroupHeader.test.tsx`.
- [ ] **Step 3: Implement** the two-branch derivation; keep the chips' existing fallback rendering (`humans || totalCount`) intact.
- [ ] **Step 4: Run GREEN** on the file, then the Workspace component suite (`npx jest test/pages/Workspace/components`) and `npm run typecheck`.

### Task 3: S2 reproduction and cause selection (gate; env-dependent)

**Files:**
- Create: `apps/bcs/specs/2026-12-02-session-invite-member-visibility-reproduction.md`
- Read-only evidence: renderoffice-pre environment (access per pipeline credential policy).

**Interfaces:**
- Consumes: the failing session/share link from the work item; the design's M1–M4 evidence list (D2).
- Produces: the reproduction document recording, for the affected session: deployed `[message_history].new_participant_visible_limit`; `bcs_group_sessions.participants` + `participant_join_seq`; `bcs_session_participants` rows for the invitee; the invitee's browser `view_bot_id` (network capture) and roster key (`human_<staff>`); group strategy; one existing member's WS connect frame (session binding); `bcs_messages.audience` sample rows; and the concluding **cause selection line** (`Selected: M1|M2|M3|M4|combination`, one sentence of evidence each).

- [ ] **Step 1:** Record environment access: which credential/grant was used, date, operator. If none available, go directly to Step 6.
- [ ] **Step 2:** DB evidence (read-only, bounded single-row SELECTs): the affected session id from the work-item token — `participants`, `participant_join_seq` from `bcs_group_sessions`; invitee row(s) in `bcs_session_participants`; recent `bcs_messages` rows (`audience`, `visibility_domain`, `session_seq`) for the session; the group's strategy column.
- [ ] **Step 3:** Config evidence: effective `[message_history]` of the deployed BCS (config file or admin introspection available in that env).
- [ ] **Step 4:** Client evidence (re-join with a test account on pre): browser network capture of `GET …/sessions/{sid}/messages?view_bot_id=…`; WS connect frame of an existing member; screenshots of the two symptom surfaces.
- [ ] **Step 5:** Write the cause selection + paste the decisive evidence into the reproduction document; append to the spec's Record a one-line pointer. Commit via the doc branch owner (pipeline), not this plan.
- [ ] **Step 6 (blocked path):** if env access cannot be obtained, the document records `Blocked: env access` + the exact evidence checklist from the design D2; Tasks 4–7 are skipped and the work item stays open on access with this handoff.

### Task 4: M2 branch — view-identity canonicalization (server + client hygiene)

**Run only if Task 3 selects M2 (alone or in combination).**

**Files:**
- Modify: `apps/bcs/crates/application/v1/bcs-app-session/src/authorization.rs` (`resolve_view_actor` `:274-310` — insert the bare-self mapping between the `starts_with("human_")` rejection and the `load_bot` fallthrough)
- Test: `apps/bcs/crates/application/v1/bcs-app-session/tests/` (the existing suite covering `list_with_options`/authorization, e.g. `v1_session_service/` modules — follow house layout; `message_views.rs` neighbors)
- Modify: `apps/frontend-nextgen/src/services/workspace/groupChatProvider.ts` (`:180` — paginator construction)
- Test: `apps/frontend-nextgen/test/services/workspace/` (the suite covering `groupChatProvider` construction/paginator identity — follow house layout)

**Interfaces:**
- Server rule (exact): inside `resolve_view_actor`, after the `requested.starts_with("human_")` forbidden branch and **before** `load_bot`, add: `if requested == user.id { return Ok(human_actor_id); }`. Semantics: a bare id equal to the authenticated caller's own user id resolves to `human_<self>` and flows through the existing session-participant membership check in `list_with_options` (`message.rs:28-36`) unchanged. Every other bare id keeps today's `load_bot` → bot-control-or-forbidden path; every canonical `human_<self>` is byte-identical to today. Known epsilon, recorded in the PR: a caller whose own user id collides with a distinct registered Bot id previously received that Bot's view — after this change they receive their own human view.
- Client rule (exact): at the paginator construction site, pass `toHumanBotUuid(options.identityId)` **unless** the id denotes a non-human view identity the caller is authorized to read as (a controlled Bot id reaching this call site — confirm with the provider's call graph; if the prove-out shows only human ids ever reach this site, record that and apply the unconditional call). Reuse `groupChatProviderHelpers.ts:8-11`; add no new helper.

- [ ] **Step 1: Write failing server tests**: bare-self `view_bot_id` → 200 and the same history payload as canonical `human_<self>` (equivalence case); bare id of another user → the identical forbidden outcome as the pre-change baseline (Review Focus #3); canonical `human_<self>` unchanged (regression); a session where the bare-self caller is NOT a participant → still 403 at the existing membership check (no grant enlargement).
- [ ] **Step 2: Run RED:** `cargo test -p bcs-app-session --test <suite> view_actor` (focused filter) — fails.
- [ ] **Step 3: Implement** the three-line mapping in `resolve_view_actor` (house style, no formatting churn).
- [ ] **Step 4: Run GREEN:** the focused filter, then `cargo test -p bcs-app-session`.
- [ ] **Step 5: Client hygiene tests:** paginator receives a canonical `human_`-prefixed id for a human caller identity; a controlled-bot view id passes through unprefixed (Review Focus #4). RED → implement → GREEN via `npx jest test/services/workspace/` (focused file), then `npm run typecheck`.

### Task 5: M1 branch — deployment window pin + window semantics guard test

**Run only if Task 3 selects M1 (alone or in combination).**

**Files:**
- Modify: `apps/bcs/crates/services/bcs-message` tests only (`crates/services/bcs-message/src/` test module covering `compute_visible_from_seq` — extend; no production change)
- Modify: `apps/bcs/specs/2026-12-02-session-invite-member-visibility-reproduction.md` (append the pin record)
- Ops (outside repo, recorded as evidence): `[message_history].new_participant_visible_limit = 100000000` in the pre/prod BCS config; applier + date recorded in the reproduction document.

**Interfaces:**
- Consumes: `MessageService::compute_visible_from_seq` (`crates/services/bcs-message/src/lib.rs:167-195`) — unchanged production code.
- Produces: an in-repo guard test fixing the window math at the pinned value so later default changes cannot silently regress the deployment assumption: with `new_participant_visible_limit = 100000000`, any `join_seq ≥ 1` yields `visible_from == 1` (full contract window); the no-join-entry fallback with the same N yields 1; with the code default `100`, `join_seq=225` yields `visible_from == 126` (documents the truncation the pin avoids). Zero production-code edits in this task — if a test of the current code fails, stop: the design's M1 reading was wrong, re-open via the doc-PR thread.

- [ ] **Step 1: Write the guard tests** (three cases above, exact numbers).
- [ ] **Step 2: Run:** `cargo test -p bcs-message --lib compute_visible_from_seq` — expect PASS immediately (they pin existing behavior).
- [ ] **Step 3:** Apply/verify the config pin (ops) and replay the affected session's history for the invitee per fixation: `visible_from` now admits the granted window; record request/response evidence in the reproduction document.
- [ ] **Step 4:** If the production `participant_join_seq` entry was absent in Task 3's evidence, record the follow-up work item (data-repair/write-path investigation) in the reproduction document — **no code or data change in this delivery** (non-goals).

### Task 6: M4 branch — live subscription key verification/fix

**Run only if Task 3 selects M4.**

**Files:**
- Modify (only if verification finds a keying defect): `apps/frontend-nextgen/src/pages/Workspace/hooks/useGroupChatProvider.ts` (`liveEnabled` / subscription construction)
- Test: `apps/frontend-nextgen/test/pages/Workspace/hooks/` (existing hook suite layout)

**Interfaces:**
- Consumes: Task 3's WS connect-frame evidence showing a group-keyed subscription while a session was selected.
- Produces: the live channel subscribes under the selected `session_id` whenever one is selected (matching server `FrontendDeliveryTarget::Session` fan-out); regression test: echo of a session message reaches the subscribed client in-session; group-context browsing (no session selected) behavior unchanged.

- [ ] **Step 1:** Locate the subscription key construction; write a failing test asserting `session_id` keying when `selectedSession` is set (skip to Step 4 if evidence shows the key was already session-scoped — then the M4 selection was wrong and this task records that in the reproduction document and closes).
- [ ] **Step 2/3:** RED (`npx jest` focused hook suite) → implement the keying fix → GREEN.

### Task 7: M3 branch — ManagerWorker contract explanation (documentation only)

**Run only if Task 3 selects M3.**

**Files:**
- Modify: `apps/bcs/specs/2026-12-02-session-invite-member-visibility-reproduction.md`

**Interfaces:**
- Produces: a section addressed to the requester: the group's ManagerWorker audience contract
  (`persistence.rs:277-310` directed-sender rule; `delivery.rs:221-300` manager-echo rule; the
  invite-accept `message_view_scope` inheritance), why the reported invisibility follows from it,
  and the CF-3 product question (keep contract vs revisit inheritance) — no code change.

- [ ] **Step 1:** Write the section with the evidence links from Task 3; mark the work item awaiting the requester's CF-3 answer.

### Task 8: Verification sweep and spec status update

- [ ] **Step 1:** `df -h /tmp` before Rust runs. Focused suites, record real output: `npx jest test/pages/Workspace/components/MembersPanel.test.tsx test/pages/Workspace/components/GroupHeader.test.tsx` (+ Task-4 client file if run); `npm run typecheck`; `cargo test -p bcs-message --lib compute_visible_from_seq` (always); `cargo test -p bcs-app-session` (only if Task 4 ran).
- [ ] **Step 2:** `git diff --check`; confirm zero changes under `migrations/`, zero BCS write-path edits, zero new frontend fetch calls in the S1 diff (`grep -R "fetch\|apiClient" apps/frontend-nextgen/src/pages/Workspace/components/{MembersPanel,GroupHeader}.tsx`).
- [ ] **Step 3:** Append the delivery outcome (shipped tasks, skipped branches with reasons) to the reproduction document, and — if delivery state changed — a one-line status edit on this pair's entry in `apps/bcs/specs/README.md` (the entry itself is registered by the doc PR, not this task).
- [ ] **Step 4:** Report genuinely-unavailable gates (renderoffice-pre live verification, full singlebox E2E, workspace-wide cargo regression) as not run, with reasons — mirror the verification-report style of existing specs.

## Verification commands

```sh
df -h /tmp
cd apps/frontend-nextgen && npx jest test/pages/Workspace/components/MembersPanel.test.tsx test/pages/Workspace/components/GroupHeader.test.tsx
cd apps/frontend-nextgen && npm run typecheck
cd apps/bcs && cargo test -p bcs-message --lib compute_visible_from_seq     # always
cd apps/bcs && cargo test -p bcs-app-session                                # only when Task 4 ran
git diff --check
```

## Contract (acceptance pinned by tests above)

With a session selected, `MembersPanel` and the workspace header render/count the session-roster union — the fifth invitee is visible and counted (the report's 5-vs-4 scenario); with no session selected, every surface is byte-identical to today, explicit zeros preserved, and loading interims never fabricate counts. S1 costs no new server round trips. S2: the reproduction document names the confirmed deployed cause(s) with evidence or records the blocked handoff; on the M2 branch, a bare-self `view_bot_id` returns exactly what canonical `human_<self>` returns while every other identity outcome is unchanged (no grant enlargement), and the client paginator carries the canonical id; on the M1 branch, the deployment pin is recorded and the window-math guard tests pin the in-repo assumption; on the M4 branch, the live channel is session-keyed; on the M3 branch, the deliverable is the written contract explanation. No migrations, no BCS write-path changes, no wire-contract changes, legacy surfaces untouched throughout.
