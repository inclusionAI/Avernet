# `bcsPanel.UndercoverGamePanel`

A React side panel in `@avernet-assets/bcs-panel` for the existing BCS 谁是卧底 state-machine workflow. The exported component remains `bcsPanel.UndercoverGamePanel`.

## Stable game-session panel

The referee opens one non-closable tab per game session and reuses it for speech, vote, later rounds, and retries. Phase/round remain in the title, while every submission keeps its own run-specific parameter file:

```bash
bcs collaborate run ./phase.yaml \
  --session session-example \
  --panel-component bcsPanel.UndercoverGamePanel \
  --panel-params @phase-panel-params.json \
  --panel-tab-id undercover-game-session-example \
  --panel-tab-title '谁是卧底 · 第 1 轮发言' \
  --panel-tab-closable false
```

Public parameters include the complete original roster, explicit `seatNumber`, stable `seatOrder`, living `turnOrder`, referee node mappings, sanitized `publicHistory`, public rules, and eligible non-self vote candidates. They never include words, roles, raw speech, raw votes, or private reasoning.

## Vote opening announcement

`openingAnnouncement?: string` is an optional public, script-generated notice for
new vote runs. It contains only phase/round guidance and, on retry, invalidation
of earlier votes. The referee authorizes voting by submitting the run and ends
that activation without an extra opening speech.

The single entry `vote_start` is a neutral acknowledgement by a living player
Bot, followed by parallel `vote_N` nodes and the referee's `tally`. Keep
`vote_start` out of `nodeActorMap`: its output is neither speech nor a vote and
must not affect player completion counts. The panel displays the announcement
only for the matching running run after `vote_start` completes. Before that it
shows preparation; failed/aborted runs show failure rather than completion.
Existing runs without this optional field retain their previous presentation.
No BCS Service or Plugin API changes are required. Deploy the updated panel and
referee profile together for the new notice; old running graphs are unchanged.

## Private HumanInput context

The current viewer's pending HumanInput instruction may append a delimited `UNDERCOVER_UI_CONTEXT_V1` JSON block. The panel parses that authenticated, viewer-private boundary to show the owning player's word, speech limits, round/seat context, or vote action. Unsupported or malformed recognized blocks produce a safe recoverable error. Private values are not placed in public params, storage, URLs, console output, errors, or `onInteraction` records.

Pending speech nodes may also provide ordered `upstream_artifacts`; sanitized cross-round context comes from public params. The word is hidden by default and cleared whenever the run/action identity changes.

## Player actions

The persistent Action Dock is independent of actor details:

- speech: word reveal/hide, deadline, upstream speeches, public history, Unicode count, empty/length/own-word validation, and one HumanInput submission;
- vote: eligible seat/name cards, explicit abstain, confirmation, and canonical content:
  - `{"kind":"vote","target_actor_id":"player-b"}`
  - `{"kind":"vote","abstain":true}`
- recovery: confirmed `onAction({type:'send_message', content:'卡住了'})` through the existing host bridge.

Server-side HumanInput validation remains authoritative. Expired/conflicting submissions become stale and trigger refresh. Vote targets and raw structured vote output remain hidden during active collection.

## Runtime and accessibility

The panel polls non-terminal runs, preserves the last good room on refresh failure, keeps eliminated players in their original seats, maps multiple referee nodes to the host area, and shows neutral speech-to-vote and vote-to-tally/next-round bridge states. Layout follows the panel container using `ResizeObserver` with a resize fallback. Controls have accessible names/states, turn changes use `aria-live`, details restore focus, and reduced-motion mode removes nonessential motion.

## Existing contracts

Game-generated panel parameters omit `apiBaseUrl` and `baseUrl` so the host can
inject its deployment API base (currently `/api/v1/collaboration` in the UMD
host). Without host injection, the game component uses `/bcnproxy` for local
development. Explicit `apiBaseUrl` overrides remain supported. Do not pin a
deployment path in the referee's generated parameters: it prevents host injection.
Existing panel parameters containing the old explicit `/bcnproxy` must be
regenerated with the updated referee script and reopened. A successful HTTP
response containing HTML instead of JSON is reported as an API routing error.

The game panel uses only existing BCS state-machine endpoints:

- `GET /state-machine-runs/{run_id}/graph`
- `GET /state-machine-runs/{run_id}/pending-human-nodes`
- `GET /state-machine-runs/{run_id}/nodes/{node_id}`
- `POST /state-machine-runs/{run_id}/nodes/{node_id}/respond`

No backend endpoint, graph topology, generic frontend behavior, or runtime dependency is added.

## Real-run output and bounded-layout behavior

The panel does not assume that manager-worker one-shot node outputs are copied into ordinary session messages. For completed nodes explicitly listed in `nodeActorMap`, it incrementally reads the existing authenticated node-detail endpoint, caches by `(runId, nodeId, attempt)`, and uses those results as the sole source of current-phase public outputs. It does not request session messages: the deployed session-message API belongs to `/openapi/v1/collaboration`, while state-machine endpoints belong to `/api/v1/collaboration`. Output appears after node completion and the next successful refresh; in-progress message previews are not displayed. Sanitized cross-round history still comes from `publicHistory`. Node-detail failures surface a refresh error, preserve the last good room, and are retried on refresh instead of being silently discarded. Speech artifacts become phase-local player bubbles; vote artifacts become only `已投票` until an authorized host tally/result is public. Host and unknown artifacts are never inferred as player speech.

The panel root is its own bounded viewport. The room scrolls inside the scene region, while the Action Dock uses a fixed header, internally scrollable context body, and non-scrolling footer for submit/confirmation and recovery controls. Actor details use an absolute panel-local overlay, close with Escape, and restore focus to the invoking seat or bubble. Automatic refresh is run-owned and continues after unchanged non-terminal snapshots; it stops on terminal state, run replacement, disabled refresh, or unmount.

## Asset-backed pixel room

The component renders a local, atlas-backed indoor game room. The wall/floor, rug, oval table, directional chairs, host podium, window, lamp, shelf, plant, frames, clock, character variants, portraits, bubbles, cards, and lifecycle markers are embedded into the single UMD bundle; the panel makes no runtime image request to an asset host.

The room has three container-driven compositions:

- **wide (≥680px):** landscape room, host, full oval table, and six depth-sorted seats;
- **medium (460–679px):** portrait room retaining the host, table, all seats, labels, and current action;
- **narrow (<460px):** indoor vignette followed by a sprite-backed participant roster.

Crossing a threshold changes presentation only. Speech drafts, vote selection and confirmation, focus restoration, polling, and the fixed Action Dock footer remain owned by the persistent panel component.

### Public state legend

- `（你）` plus the framed portrait: current viewer identity;
- `!` triangle: Human action required;
- waveform: Bot speaking;
- clickable small speech bubble: completed public speech; no separate check marker;
- sealed envelope: private vote submitted (never a target);
- cross: eliminated, with the original seat retained;
- circular arrow / warning: retry or error.

Every state includes readable text or a distinct shape and remains understandable with color removed. `prefers-reduced-motion: reduce` stops attention animation while retaining the static marker.

### Provenance and visual verification

Selected CC0 source pixels and retained licenses are under `assets/source/`. Exact source files/cells, transformations, rejected references, and bridge-art rules are documented in `assets/THIRD_PARTY_NOTICES.md`, `assets/SELECTION.md`, and `assets/ASSET_GUIDE.md`.

```bash
node scripts/generate-atlases.mjs
npm run test:visual
npm run scan:public
npm run verify
```

The scan enforces complete provenance, no tracked source-pack archives, a 120 KiB combined atlas budget, no third-party runtime image URLs, and a 250 KiB minified UMD budget.

### Local design preview

Run `npm exec vite -- --host 127.0.0.1 --port 4178`, then open
`http://127.0.0.1:4178/test/undercover-game/visual-preview.html`. The preview uses synthetic
players and local mock responses; submissions do not affect a real game.
Use `width=320&height=600&mode=speech` or `width=560&height=600&mode=vote`
in the query string to inspect input layouts; `mode=observe` shows the waiting
state. The panel preserves pixel room art while using readable typography,
a round progress bar, independent host broadcasts, and a persistent action footer.

### Club room and game finale

The room uses original paneled walls, parquet, brass-trimmed green felt, a geometric rug and warm window lighting with the existing CC0 characters. All art remains embedded in the UMD bundle.

New vote panels may specify `resultFile: "undercover-result-v1-r<round>-a<attempt>.json"`.
The referee's `reveal` command generates and uploads that immutable public JSON
using the existing Session File API. This is a versioned game-to-panel payload,
not a new BCS Service API or Plugin API. BCS owns file storage and membership;
the game script owns verdicts and disclosure, and the panel owns presentation.

The V1 payload has these required fields:

```json
{
  "kind": "undercover.game-result",
  "version": 1,
  "status": "finished",
  "gameSessionId": "example-session",
  "hostActorId": "example-host",
  "round": 1,
  "attempt": 1,
  "winner": "civilian",
  "reason": "卧底已经全部出局",
  "summary": "游戏结束！平民阵营获胜。\n公开的词对和身份清单……"
}
```

Only an exact-name, ready file owned by the current host Bot in the current
session is consumed. Session, host, round and vote-render attempt must match
panel params. The filename is scoped by the authenticated session and changes
on every new round or re-render; no result filename or private result is carried
by speech panels. Legacy `Bot`/`Ready` and V1 `bot`/`ready` metadata are supported.
Other owners and other sessions are ignored before reading content. Malformed,
unsupported, mismatched or conflicting results show a recoverable error, without
falling back to prose. Files are limited to 64 KiB. Duplicate identical results
are accepted for upload-response recovery.

Both list and content use the configured `apiBaseUrl` and existing
`/sessions/{sessionId}/files` routes. Content is read with same-origin credentials:
BCS receives the current login, while redirected presigned storage reads do not
send cookies. Presign backends must allow browser reads from the application's
origin via their existing CORS configuration; no new proxy endpoint is assumed.
Transient network failures display an error and retain conservative prose
compatibility. A successfully parsed structured result takes precedence.

A published result represents a finished game independently of the run and chat
session closing. A failed `finish` does not remove it. Polling continues for up
to five terminal snapshots when a result file is absent or unavailable, then
stops; manual refresh can recover a later publication. Completed outputs and a
successfully loaded immutable result are cached per mounted run. Panels without
`resultFile` make no file requests.

For old games, a completed run still needs an explicit final phase or a
non-pending mapped host output containing both an end declaration and a victory
verdict. Compatibility includes `终局揭晓`, `本局结束——平民赢了`, and verdicts
followed by a separate explanatory sentence, such as
`平民胜利！卧底在第一轮就被精准揪出。`. Ordinary phase completion, player claims,
unmapped artifacts, conditional rules, quoted verdicts and contradictory winners
do not trigger the dialog.

The dialog honors `showPublicReveal` and `showHostOutput`, traps focus, supports
Escape and “回到圆桌”, and can be reopened via “查看终局”. Dismissal is scoped to
the mounted game session and survives refreshes and phase updates.

Release the compatible panel first, then activate the updated referee profile
for new games. Existing games keep using prose compatibility. This change does
not require a BCS server or database migration. The final review can still be
read in the host broadcast; the structured dialog summary comes directly from
script facts, independently of the model's prose.

Preview `?width=760&height=660&mode=finished` for the finale fixture, or `?width=900&height=950&mode=observe` for the club room.

### Character speech bubbles

The table has no text overlay. A single expanded pixel speech bubble follows its
speaker, using original nine-slice frame and directional tail SVG assets. Placement
uses measured player/host bounds and chooses a nearby clear position, shrinking
the frame when needed. Latest output expands automatically; older output stays in
small speech markers that can be clicked to review in place. Clicking the expanded
bubble opens the full public speech. Text previews are limited to two lines. A new
latest output resets manual review; unchanged refreshes retain it. Voting continues
to hide player speech bubbles and vote targets. Narrow panels retain the labeled
roster, and reduced-motion preferences suppress bubble entrance animation.

Use `?width=560&height=950&mode=bubbles&bubbleSeat=5` to preview all speech
markers; `bubbleSeat=1` through `6` selects the newest speaker for layout checks.

### Host sculpture and speech status

The host is an original stone knight centered against the north wall, with a
pedestal and a compact plaque beneath the club sign. Narrow layouts use a smaller
sculpture alongside the plaque. The host still opens the same public detail view.

During speech collection, a running player has only the waveform marker, even if
partial public text is already available. Completed, non-pending public speech can
expand into a bubble; other completed speakers have clickable small bubbles. The
completed-speech check sprite and check prefix are removed. Other lifecycle markers
(vote, eliminated, retry, action required) remain distinct. Preview `mode=markers`
to inspect a running speaker alongside completed speeches.

### Tie-break PK contract

`pk_speaking` and `pk_voting` are subphases of the existing `round`.
`attempt` remains a retry counter within the current subphase. PK is never a retry
of the ordinary vote and does not invalidate the first ballot.

- `pkCandidates?: string[]` contains the tied players' actor IDs. PK phases require
  at least two distinct living candidates. The original `seatOrder` is unchanged.
- In PK speech, `turnOrder` and player `nodeActorMap` entries contain only PK
  speakers. A non-PK Human watches without an input task. PK voting uses all living
  players; `voteCandidates` contains only PK candidates other than the voter.
- The private vote context has `allowAbstain: false`; PK never displays an
  abstention option. The referee independently rejects abstention, self-votes and
  non-PK targets, without requesting replacement votes.
- `publicHistory[].stage?: 'regular' | 'pk'` distinguishes two speech groups in
  the same round. Omitted stage means regular. Both histories remain inspectable.
- `voteHistory?: Array<{ round, stage, votes, counts }>` carries **already tallied**
  ballots only. `stage` is `regular` or `pk`; each vote is
  `{ seatNumber, displayName, text }`, where text is the referee's normalized
  ballot, and each count is `{ seatNumber, votes }`. These records contain no raw
  vote reasoning, words or roles. The next phase carries previous tallies; the
  current tally is visible through the host broadcast. Terminal summaries include
  both ballots. In-flight player artifacts still display only “已投票”.

PK final files use `undercover-result-v1-r<round>-pk-a<attempt>.json` and include
`stage: 'pk'`. The parser matches stage as well as session, host, round and attempt;
a missing stage means regular for existing results. The ordinary file name and
existing v1 fields stay compatible. Publish the updated panel before activating
this profile for new games; hot migration of an in-flight old collaboration is
not validated. No BCS server, shared collaboration protocol or database change
is required.

Preview PK with `?width=560&height=800&mode=pk-vote` or
`?width=360&height=600&mode=pk-speech`; these fixtures use simulated API responses.

## 夹页手记 / Seat Notebook

In a running Undercover game, open the side panel and select **夹页手记**. The
two clips select seats for reading. Changing a clip never casts or preselects
a vote. Select a round to compare the referee's public records, including
tie-break speeches. A missing record stays empty. Switching back to the room
uses the same toggle. On narrow panels, the two entries stack in reading order.

The current speech page can display a completed player's public output from the
active run. Voting pages use the referee's sanitized history. The workflow
reads node statuses and dependencies from the current BCS run graph. Normal
speech progresses in sequence; ballots fan out after the opener and join at the
referee's tally. The host announces tied candidates, eliminated seats and the
final result. The existing action dock handles HumanInput submissions.

### Try the five states locally

From the repository root, with Node.js 22.12+ and npm installed:

```sh
cd apps/bcs/assets/panel
npm ci
npm exec vite -- --host 127.0.0.1 --port 4178
```

Open <http://127.0.0.1:4178/test/undercover-game/notebook-preview.html>, select
**夹页手记**, and use the scene selector above the panel. This preview uses
synthetic data. Choose **投票** and then the first round under **阅读轮次** to
compare published clues while a ballot is open. Append `?width=320&height=730`
to try the stacked layout. Run `npm run verify` in the same directory to check
the production bundle, the five states, and phase privacy.

[Speech](test/undercover-game/screenshots/seat-notebook/speech.png) ·
[Voting](test/undercover-game/screenshots/seat-notebook/vote.png) ·
[Tie-break](test/undercover-game/screenshots/seat-notebook/pk.png) ·
[Elimination](test/undercover-game/screenshots/seat-notebook/out.png) ·
[Final verdict](test/undercover-game/screenshots/seat-notebook/finished.png)

### Recorded game

The [44-second game recording](test/undercover-game/recordings/seat-notebook.mp4)
follows one local BCS session in the Avernet client. The referee used the
repository's game commands, five rule-based players supplied scripted replies,
and a browser operated seat 5 through the panel's speech and vote forms.
The first ballot tied 3–3. The tie-break eliminated seat 5, who watched round
two from the same notebook. The referee then published the civilian victory.

Across six runs, all 39 displayed node states checked against the server
matched. The six first-round ballot nodes overlapped in time, and the tally
started after the last ballot completed.

## 无障碍高对比大字版 / Accessible High Contrast

In a running Undercover game, open the side panel and select **无障碍大字** in the top toolbar (`data-panel-theme="accessible-high-contrast"`). The theme reuses the existing `api.ts`, `viewModel.ts`, `actionContext.ts`, and persistent Action Dock without altering data contracts, referee scripts, or BCS APIs.

### Accessibility and interaction highlights

- **WCAG AAA Swiss-signage high-contrast palette & large typography**: warm-ivory `#F6F5F0` canvas and crisp `#FFFFFF` cards with `#111111` deep-ink text (18.8:1), `#333333` secondary ink (12.6:1), restrained AAA semantic accents (`#0033AA` cobalt, `#005566` deep teal, `#006633` forest green, `#991111` crimson), `16px–24px` typography, `44px` minimum interactive target height, 5px left semantic stripes, and a GOV.UK-style dual focus ring (`3px solid #111111` + `#FFBB00` outer halo) that avoids dark-mode halation. Respects `prefers-reduced-motion: reduce`.
- **Dual-coded icon + text badges**: every seat status (`★ 轮到你`, `▶ 发言中` / `▶ 投票中`, `✓ 已发言`, `○ 等待发言`, `◇ 待投票`, `■ 已投票`, `✕ 已出局`, `↻ 待重试`, `▲ 异常`, `⚡ PK`) and workflow node status (`✓ 已完成`, `▶ 进行中`, `★ 待行动`, `○ 等待`, `▲ 失败`, `↻ 重试中`) pairs an explicit symbol with plain Chinese text and distinct border styles (solid vs. dashed) so states remain clear without color or engineering jargon.
- **Full keyboard navigation & ARIA semantics**:
  - `Tab` / `Shift+Tab`: move across toolbar, workflow, seat grid, and Action Dock;
  - `ArrowUp` / `ArrowDown` / `ArrowLeft` / `ArrowRight` / `Home` / `End`: move focus directly across player seat cards;
  - `Enter` / `Space`: open a seat's public detail dialog or confirm focused controls;
  - `Esc`: close open detail or game-over dialogs (restoring focus to the trigger) or cancel an unsubmitted vote/abstain choice with an `aria-live="polite"` announcement.
- **Real-running transit-style workflow & strict privacy**: the top **本轮流程** card reads the active BCS run's actual `nodes` and `edges` via `nodeActorMap`, showing plain-language turn progression (`按顺序发言`, `开启投票` → `同时投票（N人）` → `主持人计票`) with an expandable **查看先后顺序** view of the underlying DAG edges. Private words stay strictly inside the viewer's own HumanInput Action Dock (masked as `••••` by default and never written to `localStorage`, URLs, or `console`); during active voting, neither seat cards nor the workflow display vote targets or unredacted speeches. Abstaining requires explicit two-step confirmation (`弃权` + `确认：本轮弃权`), and PK voting disables abstention.
- **Responsive layout**: renders a 2-column seat grid and 3-column ballot grid on wide screens, and automatically stacks into a single-column zero-overflow layout on narrow panels (`≤360px`).

### Try all five states locally (under 15 minutes)

From the repository root, with Node.js 22.12+ and npm installed:

```sh
cd apps/bcs/assets/panel
npm ci
npm exec vite -- --host 127.0.0.1 --port 4178
```

Open <http://127.0.0.1:4178/test/undercover-game/accessible-preview.html> (also linked from `visual-preview.html`). The preview automatically activates **无障碍大字** with synthetic data and lets you switch across all five states (**发言** / **投票** / **平票加赛** / **加赛投票** / **出局** / **终局**) via the top selector. Append `?width=360&height=800&mode=vote` to inspect the narrow layout. Run `npm run verify` in `apps/bcs/assets/panel` to execute `typecheck`, `build`, UMD contract, focused (including `test/undercover-game/accessible.mjs`), integration, visual regression, and public/asset scans.

[Speech](test/undercover-game/screenshots/accessible-high-contrast/speech.png) ·
[Voting](test/undercover-game/screenshots/accessible-high-contrast/vote.png) ·
[Tie-break PK](test/undercover-game/screenshots/accessible-high-contrast/pk.png) ·
[Eliminated](test/undercover-game/screenshots/accessible-high-contrast/out.png) ·
[Game Over](test/undercover-game/screenshots/accessible-high-contrast/finished.png)

### Recorded game

The [111-second game recording](test/undercover-game/recordings/accessible-high-contrast.mp4) follows a full six-player live session (1 referee Bot + 5 LLM player Bots + 1 human player at seat 1) running in the local Avernet client against a standalone BCS server. After switching the side panel to **无障碍大字**, all 15 node states across the speech run (7 nodes) and voting run (8 nodes) matched the BCS server: seats 1–6 spoke strictly in serial order before `collect`, all six `vote_N` nodes fanned out concurrently within 70 ms after `vote_start` while keeping ballots hidden, and `tally` started 4 ms after the final ballot to publish the civilian victory (`undercover-result-v1-r1-a1.json`) in the high-contrast finale dialog.
