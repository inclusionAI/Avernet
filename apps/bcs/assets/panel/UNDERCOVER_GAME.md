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

Pending speech nodes may also provide ordered `upstream_artifacts`; sanitized cross-round context comes from public params. The word is hidden by default. An unchanged poll preserves the player's choice to reveal it. Switching themes or replacing the private instruction masks it again. The panel accepts a speech word only for the current viewer and seat, round, run and pending action, with a matching ready or running graph node. The graph attempt distinguishes retries even when the pending response omits its attempt.

Changing the viewer, game, run or action invalidates the previous reveal. A failed refresh keeps the public room visible and removes private controls until a successful refresh. A missing or malformed input, active vote, terminal run, expired deadline, conflicting submission or successful submission cannot reopen the old word. Server validation still determines whether a response is accepted.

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

## 裁决台账 / Tribunal Ledger

In a running Undercover game, open the side panel and select **裁决台账**. The
six-seat ledger grid displays verified public speeches and round history using
a slate-and-gold visual theme without modifying data-layer contracts (`api.ts`,
`viewModel.ts`, `actionContext.ts`, `contracts.ts`, `types.ts`).

- **Memory-only suspicion marks**: Players can navigate seats with keyboard
  arrow keys / `Tab` / `Escape` and cycle read-only marks (`标注疑点` → `可疑` →
  `可信` → `标注疑点`). Marks live strictly in React component state — never
  written to `localStorage`, `URL`, or `console`, and never affect ballot selection.
- **Phase privacy & PK rules**: Current-round speech reads only completed,
  attempt-matched player nodes; during voting, only published history is shown.
  Tie-break headers distinguish `pk_speaking` (tied candidates only) from
  `pk_voting` (all living players voting, targets restricted to tied candidates).
- **Workflow display**: Reuses the shared `Workflow` component backed by the
  live BCS run graph (serial transitive-closure speech, parallel voting fan-out,
  and sink tally node) with collapsible dependency inspection.

### Try Tribunal Ledger locally

```sh
cd apps/bcs/assets/panel
npm ci
npm exec vite -- --host 127.0.0.1 --port 4178
```

Open <http://127.0.0.1:4178/test/undercover-game/tribunal-ledger-preview.html>,
click **裁决台账**, and switch scenes via the top selector (synthetic data).
Append `?width=320&height=730` to inspect the single-column narrow layout. Run
`npm run verify` to check the production UMD bundle, privacy guards, PK rules,
and theme switching.

[Speech](test/undercover-game/screenshots/tribunal-ledger/speech.png) ·
[Voting](test/undercover-game/screenshots/tribunal-ledger/vote.png) ·
[Tie-break](test/undercover-game/screenshots/tribunal-ledger/pk.png) ·
[Elimination](test/undercover-game/screenshots/tribunal-ledger/out.png) ·
[Final verdict](test/undercover-game/screenshots/tribunal-ledger/finished.png)

## 回到现场 / Return Line

Choose **回到现场** in the room toolbar. Mark **标记离席** before
stepping away. The input closes, the clock keeps running and the timeline
shows newly observed public items. The numbered seats stay in place even
after elimination. Use **看全部** to check earlier clues and **只看新增**
to return to the changes. Leave the recap with **回到当前**, **夹页手记**,
**裁决台账** or **返回圆桌**. For a live stage or a failed refresh, each action
checks the graph and the pending input before opening the form. This is
one explicit check even in manual mode. It does not start polling.
While waiting, pressing the buttons again cannot send a second check.
A failed read or a graph for another run keeps the mark and the form
closed. Retry with the same key after reconnecting. On success the mark
clears and an available input gets focus.

## 证据拼图 / Evidence Mosaic

In a running Undercover game, open the side panel and select **证据拼图**. The
six evidence tiles turn the public record into a readable mosaic. Each tile
shows only a published clue or a completed, attempt-matched speech from the
current speech run. A three-step strip and the shared workflow graph make the
current phase explicit: transitive-closure speech, parallel ballots, and the
referee's final tally.

- **Keyboard-first reading**: Focus a tile and use arrow keys to move between
  seats. `Enter` or `Space` cycles a read-only marker (`留白` → `待核` → `已核`)
  and `Escape` returns focus to the first seat. Markers are React state only,
  so they never reach localStorage, the URL, console output, or vote controls.
- **Privacy during collection**: Voting shows only sanitized public history and
  never renders current-run raw speech or ballot text. The private word remains
  in the authenticated HumanInput action context and is not consumed by this
  view.
- **Tie-break clarity**: `pk_speaking` identifies only the tied speakers,
  while `pk_voting` keeps every living voter in the workflow and limits targets
  to the tied candidates. Eliminated seats stay in their original tile.

### Try Evidence Mosaic locally

```sh
cd apps/bcs/assets/panel
npm ci
npm exec vite -- --host 127.0.0.1 --port 4178
```

Open <http://127.0.0.1:4178/test/undercover-game/evidence-mosaic-preview.html>,
select **证据拼图**, and switch the synthetic scene selector through speech,
vote, PK, elimination, and finale. Append `?width=320&height=730` to inspect
the one-column layout. Run `npm run verify` to check type safety, the bundle,
privacy tests, integration tests, visual checks, and public-asset scans.

[Speech](test/undercover-game/screenshots/evidence-mosaic/speech.png) ·
[Voting](test/undercover-game/screenshots/evidence-mosaic/vote.png) ·
[Tie-break](test/undercover-game/screenshots/evidence-mosaic/pk.png) ·
[Elimination](test/undercover-game/screenshots/evidence-mosaic/out.png) ·
[Final verdict](test/undercover-game/screenshots/evidence-mosaic/finished.png)

The [Evidence Mosaic preview recording](test/undercover-game/recordings/evidence-mosaic.mp4)
shows the five synthetic states and the keyboard marker interaction in under
two minutes. The Edge walkthrough is at
[test/undercover-game/recordings/evidence-mosaic-real.webm](test/undercover-game/recordings/evidence-mosaic-real.webm).
It is a local visual-preview recording and does not send a real vote.

### 真实 Run 验证记录

Edge 录屏用于核对主题恢复、共享组件、键盘操作和副屏布局。该录屏打开的是
`visual-preview` 本地 fixture，因此不把录屏中的模拟点击描述为真实牌局。
副屏容器在 Edge 中分别收窄到 320px 和 360px 后，页面的
`scrollWidth` 与 `clientWidth` 相等，证据卡在 320px 下改为单列，投票操作和
工作流仍在同一滚动面内可达。
Windows Edge 的 CDP 复核在 320px 视口下测得页面 `305/305`、Evidence Mosaic
`252/252`，在 360px 视口下测得页面 `345/345`、Evidence Mosaic `292/292`，
两种宽度下六张证据卡和 Workflow 的 `scrollWidth/clientWidth` 也都相等。

真实对局流程取自同一套 BCS 的
`singlebox/.dependencies/logs/bcs.log`。以下记录保留了 Run ID 和服务端日志的
UTC 秒级时间戳，便于和面板显示的 `StateMachineRunGraph` 对照。

| Run / 阶段 | 服务端证据 | 结论 |
| --- | --- | --- |
| `sm-3e038d51-a4b6-4644-8a6e-5635e1c4781c` 发言 | `speak_1` 22:40:18 派发并于 22:40:26 完成，`speak_2` 22:40:26–22:40:27，`speak_3` 于 22:48:24 完成并派发 `speak_4`，随后 `speak_4` 22:48:24–22:48:29、`speak_5` 22:48:29–22:48:35、`speak_6` 22:48:35–22:48:41，`collect` 22:48:41–22:48:48，Run 于 22:48:48 `run_complete` | 发言节点按前一节点完成后再推进，最终先收集再结束，面板展示为串行发言流程 |
| `sm-2282fd6e-475e-4b7b-b9fd-65cc6aff9cb8` 投票 | `vote_start` 22:48:50–22:48:51 的 transition 明确派发 `vote_1`–`vote_6`。`vote_1` 22:48:51–22:49:00、`vote_2` 22:48:52–22:48:53、`vote_4` 22:48:52–22:48:54、`vote_5` 22:48:52–22:48:55、`vote_6` 22:48:52–22:49:00 同时在途，`vote_3` 于 22:49:34 完成 | 六个投票节点在 `vote_start` 后扇出，其中五个 Bot 投票节点有重叠区间，面板展示为并行投票列 |
| 同一投票 Run 的计票 | `tally` 于 22:49:34 派发，22:49:44 完成并发出 `run_complete` | `tally` 等待最后一个投票节点完成后启动，面板的最终计票与真实 Run 汇合一致 |

因此，真实 Run 证据由 BCS 日志提供，Edge 录屏只承担浏览器交互和响应式布局证据，两者没有互相冒充。

Choose **回到现场** in the room toolbar. Mark **标记离席** before
stepping away. The input closes, the clock keeps running and the timeline
shows newly observed public items. The numbered seats stay in place even
after elimination. Use **看全部** to check earlier clues and **只看新增**
to return to the changes. Leave the recap with **回到当前**, **夹页手记**,
**裁决台账** or **返回圆桌**. For a live stage or a failed refresh, each action
checks the graph and the pending input before opening the form. This is
one explicit check even in manual mode. It does not start polling.
While waiting, pressing the buttons again cannot send a second check.
A failed read or a graph for another run keeps the mark and the form
closed. Retry with the same key after reconnecting. On success the mark
clears and an available input gets focus.

Use **回看新增** to reread those clues while choosing a vote. **看全部**
restores context. Both keep your draft and confirmation in the form.
This second look uses only the read position in memory for the same
mounted run and attempt. It disappears on a theme change or reload.
On narrow panels **看协作 ↓** jumps to the workflow and
**回到进度 ↑** brings the seats back into view. Short panes under 520 px
use one scrolling surface to keep the action reachable.

### Try it locally

Use Node 22.12+ and npm in a checkout that includes `apps/bcs/tests/fixtures`.

```sh
cd apps/bcs/assets/panel
npm ci
npm exec vite -- --host 127.0.0.1 --port 4178
```

Open the [wide preview](http://127.0.0.1:4178/test/undercover-game/visual-preview.html?theme=line&width=760&height=940)
or [320 px preview](http://127.0.0.1:4178/test/undercover-game/visual-preview.html?theme=line&width=320&height=640).
Use **回到现场**, then **标记离席** during speech. Change the selector
to **投票**. Expect four additions (one stage, two submitted ballots and
seat 6's published clue). Return, select a seat, use **回看新增** and
**看全部**, check your choice is still selected, then try **重新投票**.
The previous selection and confirmation clear. Use Tab to move, arrows
to select a radio option, Space to confirm and Enter to submit. Escape
dismisses the verdict. Run `npm run verify` in the panel directory.

These screenshots use the preview fixture, with no running bots.

[Speech](test/undercover-game/screenshots/return-line/speech.png) ·
[Vote](test/undercover-game/screenshots/return-line/vote.png) ·
[PK](test/undercover-game/screenshots/return-line/pk.png) ·
[Eliminated](test/undercover-game/screenshots/return-line/out.png) ·
[Final](test/undercover-game/screenshots/return-line/finished.png) ·
[Narrow catch-up](test/undercover-game/screenshots/return-line/away-360.png)

### Review the shared build separately

Run `npm run build` and `npm run test:umd`. The latter rebuilds the same
entry in memory without [literal sharing](scripts/panelLiterals.ts).
It compares all exported names and types across global, CommonJS and AMD
loaders. A small component exercises quoted CSS, dynamic values and
optional method calls. The gate in `npm run scan:public` measures the raw
UMD, independently of transfer compression.

### What survives a reload

Singlebox remounts a UMD panel when the phase payload changes. A tab-local
`sessionStorage` entry remembers an explicit theme selection for this
group, game and viewer under a hashed key. Only Return Line can also keep
numeric positions of public facts. Switching views conceals a revealed card.
The room clears the preference. A separate flag keyed
by the hashed scope and input identity blocks a rejected input across
remounts, including after switching back to the room. These records contain
no words, clues, drafts, choices or instructions. Without storage or Web
Crypto the view still works within one mount. Refresh failures hide the
action and label any older snapshot. All themes keep transport error
bodies out of the UI, including after a theme change.

During speech, only a matching completed node and attempt can supply a
live clue. During a vote, the timeline uses published speech history,
prior tallies and current completion states. It never displays live ballot
targets. The referee's attempt starts at 1. An observed reopening invalidates
that stage's read markers. A node retry starts from execution 0 and affects
only that seat. A completion without a readable clue is only a placeholder.
When the text arrives, it appears as new. Published history has no field
for the speech attempt. If the panel misses an entire reopening, use
**看全部** to check the folded seats.
Absent runs and elimination timestamps cannot be reconstructed.

The workflow shares Seat Notebook's topology and status logic in
`Workflow.tsx`. Tied seats speak in PK. All survivors then vote among the
tied players, excluding themselves, without abstaining. The host's explicit
polling interval and manual mode take precedence. With defaults, a visible
Return Line probes the graph every second for eight seconds after a change.
When more ballots arrive, it can fit one extra graph check halfway to
the next poll. Only a new peak in completed seats can trigger this check.
A stable count, a retry of an already counted seat or a hidden tab earns
no extra checks. Unchanged graphs reuse the last projection between full
reads. Stalled and terminal views keep the normal backoff and stop rules.

All themes use graph status for individual ballot receipts. Even opening
a seat reads its voting start time from the graph, so the panel never
needs a player's ballot detail to display receipt status. Speech and
referee outputs still use their detail endpoints. On a successful return
to the same pending ballot, keyboard focus resumes at the checked option,
including abstention. A new attempt clears the vote and its confirmation.

### Checking theme changes from the recap

The merged panel checks all four return buttons. The offline tests in
`npm run verify` cover switching to the ledger while a ballot is withdrawn.
They also check that a verified public result remains available across
themes, even if the last graph still reports a running vote.

The following comparison covers two exits before the ledger was added.
In four independent local BCS sessions, seat 4 confirmed a vote without
submitting it and marked the timeline. Browser reads were delayed until
another vote node failed and the observer saw the run stop. Pressing Enter
on **夹页手记** or **返回圆桌** in `d5a63d83` showed an enabled submit button
before the new response arrived. Nobody pressed it. Build `94f15cd9`
kept the mark and hid the form in both cases. Both versions started the
reopened vote with an empty choice. The room pair ran in reverse order.

The `exits` records below use separate singlebox sessions, five scripted
WebSocket players and a browser player. `during` and `after` describe the
form while reads were delayed and after synchronization. `submissions`
counts requests before, during and after the switch. Each failure tuple
contains the interrupted read, hidden form, retained mark and extra posts.
The 15 checkpoints per game record the displayed, requested and returned
run numbers, then the observer, response and visible status vectors in
sorted node order. As in the earlier tests, checkpoints wait for agreement.

### Recorded game and follow-up checks

The film and the two pairs of games below use the build from `d5a63d83`.
They predate the additional checks on theme changes and manual returns.
Run `npm run verify` on the current checkout for those regression cases.

[Watch one game in 106 seconds](test/undercover-game/recordings/return-line.mp4).
The official singlebox client serves the panel from a local BCS. Five scripted
WebSocket players and a browser at seat 4 play against the repository referee.
At 1.5× speed, the right side shows the panel with local choices covered.
The left side holds the most recent synchronized public checkpoint.

| Time | What to check |
| --- | --- |
| 0:08 | A failed return keeps the mark and the input closed. |
| 0:24 | After a reload the player can still catch up on two clues. |
| 0:31 | A retry on the same ballot restores focus to the checked option. |
| 0:41 | A controlled failure reopens voting with nothing selected. |
| 0:53 | A separate 3–3 tie leads to two speakers and six voters. |
| 1:25 | A reopened speech stage replaces the earlier clues. |

From this panel directory, run
`node test/undercover-game/recordings/return-line/recheck.mjs`.
The [offline data](test/undercover-game/recordings/return-line/recheck.json)
needs only Node. The check validates the film digest, graph timing, submissions,
failed returns and public node comparisons, including both exits above.
For byte comparison only, check out `94f15cd9` separately, run `npm ci`
and `npm run verify` there, then add `--check-build` to the command above.
That flag matches the two recorded exit checks at that revision. The merged
four-theme bundle has different bytes. The movie retains its own separate
build digest. No human usability timing was collected.

Each build played two games. A vote and a speech stage were interrupted
and reopened in each. Seat 4 had either withheld or submitted its first vote.
Each game also included five simulated read failures and a separate tie.
The film is a fifth game, excluded from the two pairs.

| Observation | Earlier build | Recorded build |
| --- | ---: | ---: |
| Checks aligned with BCS, response and screen | 30/30 | 30/30 |
| Matching node states at those checks | 208/208 | 208/208 |
| Extra submissions during failed returns | 0 | 0 |
| Reopened ballots with no selection or confirmation | 2/2 | 2/2 |
| Focus restored to checked option on the same ballot | 0/4 | 4/4 |
| Individual ballot detail reads | 43 | 0 |
| Matching voting vectors in periodic sampling | 405/509 | 429/499 |
| All phases, matches / comparable samples | 869/1,049 | 832/965 |
| Gaps | 132 | 120 |
| Graph, pending and detail GET attempts, including failures | 498 | 474 |
| GET attempts per minute | 96.38 | 99.74 |
| Median manual retry to visible input (ms) | 84.5 | 121.5 |

The two pairs ran sequentially, with different elapsed times. Browser GET
attempts do not measure database calls. Aligned checkpoints wait for the
display. Independent samples at roughly 250 ms can catch the UI between
polls. A sample requires the same node set and a stable observer reading.
Its run number comes from the observer. Gaps cover other themes, missing
or different node sets and observer transitions.

Node times are relative milliseconds within the run. A missing time is
null. Posts list browser and server run ordinals, node and HTTP status.
Checkpoint rows hold label, theme, display and response times, three run
ordinals and three state vectors. Samples use repeat count, run number,
observer and displayed vectors. Run zero carries a gap reason. States
follow sorted node names (P pending, R running, C completed, F failed).

`replay` contains summary pairs of milliseconds with different vectors in
a separate zero-latency JSDOM experiment. Both UMDs used the same 16 observed
voting sequences at four starting offsets. These repeat the paired games.
The offline check recomputes the aggregate from saved pairs. It cannot
independently establish the origin of a recording or recreate the network.

The [older film](https://github.com/cai-56/Avernet/blob/ebda47b931f6dde5e56c9bb4c89de02b37c44721/apps/bcs/assets/panel/test/undercover-game/recordings/return-line.mp4)
and its [four-game check](https://github.com/cai-56/Avernet/blob/ebda47b931f6dde5e56c9bb4c89de02b37c44721/apps/bcs/assets/panel/test/undercover-game/recordings/return-line/recheck.mjs)
remain pinned to the build before graph-only receipts and focus restoration.

### Earlier recording and workflow check

The earlier recording and its audit predate **回看新增** and the reconnect
fix. They document the original catch-up and tie-break flow.

The [115-second recording](https://github.com/cai-56/Avernet/blob/7b17b6a6d9abc5db1bbdf65a25b9c5bb956dfbcf/apps/bcs/assets/panel/test/undercover-game/recordings/return-line.mp4)
shows the official singlebox web frontend serving the production UMD from
local BCS 0.1.4-beta.3. The driver used the repository referee commands,
five rule-based WebSocket bots and a browser operating seat 4. No external
model was used. After the opening view, the video crops to the sidebar,
masks personal selections and adds a separate comparison on the left.
Playback is 1.5×. The player reloads the page, returns to a vote, speaks
in the 2–4 tie-break and watches round two after elimination.

Run `node test/undercover-game/recordings/return-line/audit.mjs` offline.
The [sampler](test/undercover-game/recordings/return-line/sample.mjs)
attempted a separate graph read followed by a DOM read every 250 ms.
The last visible graph matched BCS in all six runs. The panel showed
all 39 nodes running and then completed. All 73 dependency edges respected execution
order. The three groups of ballots overlapped for 5980, 5249 and 7241 ms.

Of 688 paired samples, 591 matched in full, 69 differed within a run,
3 crossed runs and 25 had no visible workflow. These sequential reads
can straddle a transition. Among 4,402 comparable node pairs, 4,264
matched. The panel lagged in 138 pairs and never led in this sample.
The gap between first observations of completion had a median of 266 ms,
a 95th percentile of 1246 ms and a maximum of 2487 ms.

In `snapshots.json`, each row gives the start offset in ms, graph read
duration, total pair duration and both run/state pairs in the recorded ID
orders. A missing panel, the room and a navigation gap use −1, 0 and −2.
`run-timing.json` shifts BCS times to the first node start. Client graph
read offsets use the observer clock.

A [separate recovery game](test/undercover-game/recordings/return-line/recovery.json)
used the same client and UMD. Briefly taking the browser offline hid the
input until a fresh read. Test bots then reported errors on `vote_6` in
round one and `speak_5` in round two. The referee reopened those phases
with `open-vote --retry` and `open-round --retry`. The old ballot stayed
unsent. The player saw all five replacement clues in the next vote as a
spectator. Both new runs used referee attempt 2. The tie-break was a
separate phase and no node needed an execution retry. HTTP 409 responses
are covered separately by injected test fixtures.

## 夜航电台 / Night Radio

“夜航电台” is a second view-layer theme for the same panel, available from the
existing toolbar next to **夹页手记**. It reuses `api.ts`, `viewModel.ts`,
`actionContext.ts` and the shared `Workflow` component without changing
the data layer, referee scripts, or BCS interfaces. The six seats are shown as
tunable radio channels; the selected channel is the receiver, and the action
dock keeps all speech/vote validation and HumanInput submissions unchanged.

- **Keyboard:** focus a channel and press `1`–`6` to jump to a seat, `←`/`→`
  or `↑`/`↓` to step through channels, `Enter` to activate a channel button,
  and `Esc` to close the shared detail/game-over dialogs.
- **Five states:** speech (word hidden in the dock until revealed), voting
  (including explicit abstain with its secondary confirmation), tie-break PK
  speech and ballot (no abstain), elimination, and the final verdict.
- **Real workflow:** every state renders the current run's `StateMachineRunGraph`
  through the shared `Workflow` (`data-region="radio-workflow"`). Speech
  nodes appear in serial columns and voting nodes fan out under one parallel
  column before the host tally, using the statuses reported by the server.
- **Privacy:** private words are rendered only by the existing action dock.
  During voting the receiver shows only host-published public history and
  `已投票`/state labels — no raw speech, vote targets, or unmasked artifacts.
- **Narrow screens:** at ≤360px wide the channel list stacks into one column
  above the receiver; controls remain native buttons/radios/checkboxes.

### Try the five states locally

From the repository root, with Node.js 22.12+ and npm installed:

```sh
cd apps/bcs/assets/panel
npm ci
npm exec vite -- --host 127.0.0.1 --port 4178
```

Open <http://127.0.0.1:4178/test/undercover-game/visual-preview.html> and
choose **夜航电台** in the panel toolbar, or open the dedicated
<http://127.0.0.1:4178/test/undercover-game/night-radio-preview.html> and use
the scene selector for **发言 / 投票 / 平票加赛 / 出局 / 终局**. Append
`?width=360&height=920` (or `320`) to preview the stacked narrow layout. Run
`npm run verify` in `apps/bcs/assets/panel` to run typecheck, build, focused
lifecycle tests (including `test/undercover-game/night-radio.mjs`), integration,
visual and public scans.

[Speech](test/undercover-game/screenshots/night-radio/speech.png) ·
[Voting](test/undercover-game/screenshots/night-radio/vote.png) ·
[Tie-break](test/undercover-game/screenshots/night-radio/pk.png) ·
[Elimination](test/undercover-game/screenshots/night-radio/out.png) ·
[Final verdict](test/undercover-game/screenshots/night-radio/finished.png) ·
[Narrow speech](test/undercover-game/screenshots/night-radio/narrow-speech.png)

### Recorded demo

The [30-second Night Radio recording](test/undercover-game/recordings/night-radio.mp4)
is an automated preview recording (synthetic fixture) that switches channels
by keyboard, reveals the private word only in the dock, types a speech, opens
voting with abstain confirmation, and walks through PK, elimination and the
finale while showing the graph-derived workflow statuses. Run `npm run verify`
to verify the same five states, privacy boundaries, workflow ordering and
keyboard behavior against the built UMD bundle.

### Real BCS run verification

On 2026-12-17 the theme was checked against a live local BCS server rather
than only the preview fixture. A real `manager_worker` session was created with
one referee bot, five player bots and one present human (seat 4, viewer
`human_001`). The referee bot used the repository's `undercover.py` flow
(`init`, `open-round`, `speeches-set`, `open-vote`) and the five player bots
answered their real `[State Machine Task]` deliveries over the BCS bot
WebSocket; the human spoke and voted through the Night Radio panel's own
forms. The panel loaded the generated `speak-r1` / `vote-r1` panel parameters
and polled BCS graph endpoints through the proxy.

| Phase | Server graph (checked against panel) | Result |
| --- | --- | --- |
| Speech | 7 nodes, 21 transitive-closure edges; `speak_1`–`speak_6` completed in seat order, then `collect`; node timestamps do not overlap | 7 serial single-node workflow steps; 4/4 panel refreshes matched every server node status |
| Vote | `vote_start` → six `vote_N` nodes in parallel → `tally`; 12 edges; all six vote intervals overlapped (five Bot votes started within 52 ms), `tally` started 5 ms after the last vote completed | 3 workflow steps with a `并行` middle column of six nodes; `主持人计票` last; 3/3 panel refreshes matched every server node status |

Server timestamp evidence (epoch ms): speech `speak_1` 1797518831762–1797518832975,
`speak_2` 1797518832979–1797518834189, `speak_3` 1797518834195–1797518835409,
`speak_4` (human) 1797518835414–1797518875461, `speak_5` 1797518875466–1797518876666,
`speak_6` 1797518876672–1797518877875, `collect` 1797518877881–1797518879078.
Vote `vote_start` 1797518912515–1797518913718, `vote_1`–`vote_6` started
1797518913720–1797518913772, the five Bot votes completed 1797518914920–1797518914972,
`vote_4` (human) completed 1797518940786, and `tally` ran 1797518940791–1797518941990.
The run IDs were `sm-e767ac7b-e676-4681-93c9-d5efc7be44cd` (speech) and
`sm-a72afd7d-c6ec-49c0-9e24-519b37bcb3ca` (vote).

[Real run — speech at human turn](test/undercover-game/screenshots/night-radio/real-run-speech.png) ·
[Real run — parallel vote with host tally pending](test/undercover-game/screenshots/night-radio/real-run-vote.png)

## 无障碍高对比大字版 / Accessible High Contrast

In a running Undercover game, open the side panel and select **无障碍大字** in the top toolbar (`data-panel-theme="accessible-high-contrast"`). The theme reuses the existing `api.ts`, `viewModel.ts`, `actionContext.ts`, the shared `Workflow.tsx` component, and the persistent Action Dock without altering data contracts, referee scripts, or BCS APIs, while preserving the default pixel room and all existing themes (**夹页手记**, **裁决台账**, **夜航电台**, **回到现场**).

### Accessibility and interaction highlights

- **WCAG AAA Swiss-signage high-contrast palette & large typography**: warm-ivory `#F6F5F0` canvas and crisp `#FFFFFF` cards with `#111111` deep-ink text (18.8:1), `#333333` secondary ink (12.6:1), restrained AAA semantic accents (`#0033AA` cobalt, `#005566` deep teal, `#006633` forest green, `#991111` crimson), `16px–24px` typography, `44px` minimum interactive target height, 5px left semantic stripes, and a GOV.UK-style dual focus ring (`3px solid #111111` + `#FFBB00` outer halo) that avoids dark-mode halation. Respects `prefers-reduced-motion: reduce`.
- **Dual-coded icon + text badges**: every seat status (`★ 轮到你`, `▶ 发言中` / `▶ 投票中`, `✓ 已发言`, `○ 等待发言`, `◇ 待投票`, `■ 已投票`, `✕ 已出局`, `↻ 待重试`, `▲ 异常`, `⚡ PK`) and shared workflow node status pairs an explicit symbol with readable Chinese text and distinct border styles (solid vs. dashed) so states remain clear without color.
- **Full keyboard navigation & ARIA semantics**:
  - `Tab` / `Shift+Tab`: move across toolbar, workflow, seat grid, and Action Dock;
  - `ArrowUp` / `ArrowDown` / `ArrowLeft` / `ArrowRight` / `Home` / `End`: move focus directly across player seat cards;
  - `Enter` / `Space`: open a seat's public detail dialog or confirm focused controls;
  - `Esc`: close open detail or game-over dialogs (restoring focus to the trigger) or cancel an unsubmitted vote/abstain choice with an `aria-live="polite"` announcement (automatically reset when switching phases or selecting another option).
- **Shared real-running workflow & strict privacy**: reuses the shared `Workflow` component (`src/undercover-game/Workflow.tsx`) directly above the seat grid to reflect the active BCS run's actual `nodes` and `edges` via `nodeActorMap` (serial speaking progression, parallel voting fan-out after `vote_start`, and terminal host convergence, with expandable dependencies and retry/interruption markers). Private words stay strictly inside the viewer's own HumanInput Action Dock (masked as `••••` by default and never written to storage, URLs, or `console`); during active voting, neither seat cards nor the workflow display vote targets or unredacted speeches. Abstaining requires explicit two-step confirmation (`弃权` + `确认：本轮弃权`), and PK voting disables abstention.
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

## 夜宴 · Night Banquet

在面板工具栏选择「夜宴」，再次选择可回到默认房间。切换至夹页手记、裁决台账、夜航电台、无障碍大字或回到现场后，当前操作的发言草稿和投票选择保持不变。切换主题不会提交操作。

六席对局按公开座序围桌。点击立绘可查看公开详情，点击气泡可阅读发言。「查看六席状态」列出姓名、座位和状态。投票期间不展示发言气泡。非六席对局沿用公共房间布局。终局弹窗展示公共面板提供的结果，不据节点完成状态推断获胜方。

展开「本轮协作流程」可查看本轮节点、状态及依赖。发言图用传递闭包让后发言者直接收到所有前序发言。投票图先准备，再并行收票，最后由主持人计票。主持人的 collect 或 tally 是当前运行的末节点。它返回后才会释放协作槽位。若在 collect 内等待投票运行启动，投票将一直等待当前节点占用的槽位。因此发言和投票分两次运行，面板只展示当前运行的真实依赖。

在面板目录安装锁定依赖后运行 `npx vite --host 127.0.0.1`，在本地服务打开
`/test/undercover-game/visual-preview.html?mode=speech&width=320&height=600#night`。
将 mode 改为 vote 可检查投票选择。预览使用本地模拟数据，无需启动 Bot。

背景及立绘的来源见 [素材说明](assets/source/night-banquet/README.md)。WebP 图集内嵌到 UMD，无需额外图片服务。生产构建通过 `scripts/pack-styles.mjs` 将静态样式片段与六个 SVG 文件的原文合并压缩，模块初始化时同步还原一次。动态样式仍由组件求值。开发预览使用原始样式。运行 `npm run verify` 检查生产包和图集，体积上限分别为 250 KiB 和 120 KiB。

### 模拟对局演示

[35 秒操作录屏](test/undercover-game/recordings/night-banquet.mp4)使用本地生产包和模拟输入，展示工作流、发言、弃权确认、PK、旁观与终局。以下截图使用相同数据，未展示私有词。

[发言](test/undercover-game/screenshots/night-banquet/speech.png) · [投票](test/undercover-game/screenshots/night-banquet/vote.png) · [PK发言](test/undercover-game/screenshots/night-banquet/pk.png) · [PK投票](test/undercover-game/screenshots/night-banquet/pk-vote.png) · [出局](test/undercover-game/screenshots/night-banquet/out.png) · [终局](test/undercover-game/screenshots/night-banquet/finished.png)
