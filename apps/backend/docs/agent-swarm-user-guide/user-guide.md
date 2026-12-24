# Agent Swarm — User Guide

> **Surface:** HTTP API under `/openapi/v1/agentswarm` (version `v1`, additive-only).
> **Code authority:** [`agentswarm/router.py`](../../src/agentclaw/community/adapters/http/agentswarm/router.py) + [`schemas.py`](../../src/agentclaw/community/adapters/http/agentswarm/schemas.py) in the community backend.
> **Manifest authority:** [`bot-config-manifest/manifest-schema.zh-CN.md`](../bot-config-manifest/manifest-schema.zh-CN.md) (schema v1 grammar) and [`examples.zh-CN.md`](../bot-config-manifest/examples.zh-CN.md).
> **Source of truth:** this English version; [`user-guide.zh-CN.md`](./user-guide.zh-CN.md) is its paired translation.
> **Last verified against code:** 2026-10-21.

This guide shows how to use the Agent Swarm API: submit a run, watch it
provision and execute, and read its result. It also explains the per-agent
`config_manifest` — a full bot configuration document inside every agent
entry — and the create-with-manifest surface that document grammar belongs to.

---

## 1. What an Agent Swarm run is

A **run** pursues a `goal` with a set of **agents** you declare up front:

- `kind: "llm"` — an in-process completion persona. Fast (seconds), no
  container.
- `kind: "bot"` — a real provisioned bot persona: the platform creates a bot
  on the fly (optionally from your `config_manifest`), the agent runs as that
  bot, and the run's teardown deletes the bot when the run ends.

  A bot agent runs under the passport identity of the Bot you name in
  `identity_bot_id` (§5.1) — it inherits that Bot's issued AgentPass rather
  than waiting to be approved on its own, so a run reaches its agents without a
  human in the loop. Naming the source is therefore **required** for any
  bot-kind run.

The orchestrator decomposes the goal, spawns/executes agents in rounds
(parallel waves or sequential dependencies, decided by the goal text), and
finishes with a `final_answer`. A run ends in one of the terminal statuses
(§6); everything before that is observable through polling or a live SSE
stream.

Key facts before the first call:

| Topic | Rule |
| --- | --- |
| Authentication | Every route resolves an **authenticated end-user** — an anonymous caller gets `401`. Only `/health` and `/ready` are probe-open. |
| Tenancy | The tenant is an **explicit per-request parameter**: body field `tenant` on submit, query parameter `?tenant=` everywhere else. Blank is refused at validation (`422`). Cross-tenant access is refused at the data layer and is indistinguishable from an unknown run (`404` either way). |
| Versioning | The surface is `/openapi/v1/agentswarm`, additive-only within `v1`. Renames or removals require a new `/v2/` prefix. |
| Idempotency | An identical `idempotency_key` (with an identical submission) joins the **same run** rather than starting a second one. |

## 2. Base URL and credentials

All examples use a `BASE` variable:

```bash
# Local singlebox stack
BASE=http://127.0.0.1:8000/openapi/v1/agentswarm

# …or through your deployment's gateway host
BASE=http://<gateway-host>/openapi/v1/agentswarm
```

Authentication is deployment-specific: gateway deployments resolve the
end-user from the request principal (for example a browser session cookie,
with matching `Referer`/`Origin` if your auth provider checks it), while
local singlebox profiles resolve an anonymous or dev principal. Whatever the
profile, unauthenticated callers receive `401` from every route except
`/health` and `/ready`.

## 3. Five-minute quickstart

Submit one `llm` agent, then poll to terminal:

```bash
# 1. submit — returns {"run_id": "..."}
curl -sS -X POST "$BASE/runs" -H 'Content-Type: application/json' -d '{
  "tenant": "teamclaw",
  "goal": "Say hello world",
  "agents": [
    {"name": "greeter_bot", "role": "hello world producer", "kind": "llm",
     "instructions": "Respond with exactly the single word: hello world"}
  ],
  "options": {"model_name": "DeepSeek-V4.1-Flash"}
}'
# → {"run_id":"a1b2c3…"}

# 2. poll until the status is terminal (§6)
curl -sS "$BASE/runs/$RUN_ID?tenant=teamclaw"
# → {"run_id":"a1b2c3…","status":"COMPLETED","termination_reason":"finish",
#    "final_answer":"hello world","error":null,"started_at":…,"ended_at":…}
```

Prefer to block? Add `?wait=true` and the same call answers the full summary
only after the run is terminal (`llm` runs typically complete in seconds).

To run a **bot** agent instead, name the Bot whose passport it inherits —
required, and the one field people most often miss:

```bash
curl -sS -X POST "$BASE/runs" -H 'Content-Type: application/json' -d '{
  "tenant": "teamclaw",
  "goal": "Write one sentence about the sea",
  "identity_bot_id": "<a Bot you own, with an issued passport>",
  "agents": [
    {"name": "writer", "role": "prose", "kind": "bot",
     "instructions": "Write exactly one sentence."}
  ]
}'
```

That Bot must be yours and hold an issued passport; otherwise the submit is
refused with `422` and a message saying which of the two it is (§5.1). The
run's bot agents inherit it, so none of them waits for approval.

## 4. Interface index

| # | Method | Path | Purpose |
| --- | --- | --- | --- |
| 1 | POST | `/runs` | Submit a run (async; `?wait=true` for sync) |
| 2 | POST | `/runs/{run_id}/cancel` | Request cancellation |
| 3 | GET | `/runs/{run_id}` | Run summary |
| 4 | GET | `/runs` | List runs (paged, filterable) |
| 5 | GET | `/runs/{run_id}/detail` | Full detail: agents, rounds, guards, messages |
| 6 | GET | `/runs/{run_id}/events` | Live SSE stream |
| 7 | GET | `/runs/{run_id}/report` | HTML report page |
| 8 | GET | `/health` | Liveness probe (auth-free) |
| 9 | GET | `/ready` | Readiness probe (auth-free) |
| 10 | POST | `/agent/definitions/add` | Create an agent definition |
| 11 | POST | `/agent/definitions/list` | List *your* definitions (paged, filterable) |
| 12 | POST | `/agent/definitions/get` | Read your live definition |
| 13 | POST | `/agent/definitions/versions` | Your definition's version history |
| 14 | POST | `/agent/definitions/update` | Revise it (new version, same id) |
| 15 | POST | `/agent/definitions/delete` | Retire it |

## 5. Endpoint reference

### 5.1 Submitting a run — `POST /runs`

Request body (`SubmitRunDTO`, strict — unknown keys are `422`). At least one
roster field is required; the three reference forms compose, inline `agents`
does not:

| Field | Type | Required | Constraints |
| --- | --- | --- | --- |
| `tenant` | string | ✅ | 1–64 chars |
| `goal` | string | ✅ | ≤ 8,000 chars; what the orchestrator decomposes |
| `agents` | array | one roster form | 1–64 entries (table below); exclusive with `agent_refs` |
| `agent_refs` | array | one roster form | Roster as stored-definition references; composes with `bot_refs` and `expert_refs` |
| `bot_refs` | array | one roster form | Roster as existing-Bot references; composes with `expert_refs` and `agent_refs` |
| `expert_refs` | array | one roster form | Roster as collaboration-square expert references; composes with `bot_refs` and `agent_refs` |
| `provider` | enum | — | `default` \| `stub` \| `avernet` |
| `model` | string | — | Run-level model override; **outranks** `options.model_name` |
| `idempotency_key` | string | — | ≤ 190 chars; same key joins the same run |
| `identity_bot_id` | string | — | ≤ 64 chars. The Bot whose AgentPass identity the run's Bot agents run under — see below |
| `options` | object | — | Operational overrides (table below) |

**`identity_bot_id` — the identity a run's Bot agents inherit.** A run whose
`bot`-kind agents include any entry with no source of its own — inline `agents`,
`agent_refs`, or `expert_refs` — **must** name it: such an agent cannot wait for
its own approval, so it runs under an existing Bot's passport instead. An
`llm`-only run needs none, and a value supplied there is ignored. In a mixed
roster this applies as soon as one unsourced entry is present, even when
`bot_refs` entries are also on the roster.

An agent taken from an existing Bot (a `bot_refs` entry) needs no run-level
value: it runs as the Bot it was exported from. A `bot_refs` entry may carry
its own `identity_bot_id` (≤ 64 chars) to point that agent at a different Bot;
omitting it means "use the source Bot". Every distinct source a run would use is
validated by the rules below, and a refusal names the agent it came from.

An agent taken from an expert (an `expert_refs` entry) **does** need the
run-level value: an expert has no source Bot, so there is nothing to inherit an
identity from. An `expert_refs` entry never carries `identity_bot_id`.

| Situation | Answer |
| --- | --- |
| A bot-kind run omits it and has no other source (inline, `agent_refs`, or `expert_refs`) | `400` — the field is required |
| It names a Bot the caller does not own (including one that does not exist) | `422` — refused, and the Bot's passport is not consulted |
| It names a Bot with no issued passport | `422` — issue a passport for it, or name another Bot |
| The Bot's passport could not be resolved | `422` — retry; this is never a verdict on the Bot |

The three refusals share the `{"error": …}` envelope, but the message says
which case it is, because the next step differs. Each is also recorded in the
audit trail as `identity_source_invalid_<reason>`, where `<reason>` is
`not_owned`, `no_passport` or `unverified`.

A Bot is accepted when it holds an issued passport, whether that is recorded on
the Bot itself or held only by the passport provider — a Bot is not made
unusable just because an older creation never cached that record. A passport
still awaiting approval is refused; it cannot serve as an identity yet.

The same identity is re-checked when each Bot agent is actually created, so a
source accepted at submit is one the run can really spawn under.

Each `agents[]` entry (`AgentSpecDTO`, strict):

| Field | Type | Required | Constraints / defaults |
| --- | --- | --- | --- |
| `name` | string | ✅ | ≤ 128 chars |
| `role` | string | ✅ | ≤ 256 chars |
| `instructions` | string | — | ≤ 20,000 chars; the persona text |
| `kind` | enum | — | `llm` (default) \| `bot` |
| `model` | string | — | Per-agent model |
| `engine` | string | — | Serving engine for a bot agent |
| `bot_type` | string | — | Defaults to `personal` |
| `identity_file` | string | — | Defaults to `SOUL.md` |
| `metadata` | object | — | ≤ 32 entries; key ≤ 200 chars, value ≤ 2,000 chars |
| `config_manifest` | string | — | **≤ 200,000 chars.** A full bot config manifest YAML document — see §8 |

`options` (`RunOptionsDTO`, strict) — every value falls back to the
deployment's `agentswarm.orchestration.*` configuration when omitted, and
the deployment stays the authority in one of three ways:

- **fallback** — `model_name` names the model for agents that don't set
  their own; the deployment default serves when omitted.
- **tighten-only** — `max_width`, `max_attempts`, `slice_max_seconds`, and
  `per_attempt_timeout_seconds` are honored but clamped by the
  deployment's configured value.
- **raise-to-slice-room** — `setup_timeout_seconds` re-budgets one
  agent's provisioning phase (spawn + authorization park + READY): the
  deployment's `setup_timeout` is the fallback while a requested value
  wins **up to the slice room the deployment leaves**
  (`slice_max_seconds − per_attempt_timeout`). Parked time waiting on
  human consent never counts against it.

`max_turns`, `max_total_agents` and `max_tokens` replace the deployment's
budget for that run, bounded by the wire cap in the table.

| Field | Range | Meaning |
| --- | --- | --- |
| `model_name` | ≤ 128 chars | Model for agents that don't set their own |
| `slice_max_seconds` | (0, 3600] | Slice deadline per-run (tighten-only) |
| `per_attempt_timeout_seconds` | (0, 600] | One agent-attempt bound (tighten-only) |
| `setup_timeout_seconds` | (0, 900] | Agent provisioning budget (raise up to the deployment's slice room) |
| `max_turns` | [1, 2048] | Orchestrator decision-turn budget |
| `max_total_agents` | [1, 512] | Total spawn ceiling |
| `max_tokens` | [1, 131072] | Output budget for one swarm LLM reply; the orchestrator's whole decision (analysis + JSON) must fit in it |
| `max_width` | [1, 16] | Max in-flight agents at once (tighten-only) |
| `max_attempts` | [1, 3] | Per-agent fresh-context retry cap (tighten-only) |
| `answer_judge_enabled` | bool | Grade each bot answer at all (default true; false accepts the first answer with no judge call) |
| `answer_judge_max_retries` | [0, 64] | How many times a rejected answer may be re-prompted (0 means no retry, not "no judge") |
| `answer_judge_retry_timeout_seconds` | (0, 3600] | Deadline for one re-prompt leg (default 600, shorter than a first attempt; a run that narrows `bot_chat_timeout_seconds` narrows this leg with it) |
| `bot_chat_timeout_seconds` | (0, 3600] | Deadline for one engine chat round trip |
| `agent_failure_policy` | `fail_run` \| `continue` | What one subagent's terminal failure does to the run (default `continue`; an unrecognised value resolves to `fail_run`) |

**The answer judge and its retry.** A bot agent's answer is graded before it is
accepted, unless the run sets `answer_judge_enabled: false` — then the first
answer ships with no judge call. The judge receives only the objective and the
answer and replies usable or not, with a reason. An answer it rejects is re-prompted to the **same Bot in
the same conversation**, with that reason stated as feedback, so the Bot
revises rather than starts over — no second Bot is provisioned. The loop stops
before a retry once `answer_judge_max_retries` is spent *or* the attempt's deadline
(`per_attempt_timeout_seconds`) has passed; either ends the agent's turn as a
failure whose recorded error carries the judge's reason. A retry is a message,
not a spawn, so it consumes no agent or decision budget — only wall time.

An **empty answer** is not sent to the judge at all: nothing came back, so there
is nothing to grade and no model call is spent on it. It is rejected with a
fixed reason ("the answer was empty…") and retried in a **fresh conversation**
on the same Bot — not the conversation that returned nothing. A session that has
just produced an empty final tends to produce another one: on the simulator the
continuation leg answered 0 times out of 8 (4 of them returning nothing in
~20 s), while a fresh conversation on the same item answered in 36 s. The retry
stays inside the same bounded loop, so a Bot that keeps returning nothing is
retried `answer_judge_max_retries` times and then fails the attempt, exactly
like a judge-rejected answer. With `answer_judge_enabled: false` the no-gate
contract still applies: the first answer ships as-is, empty or not, in one leg.

Both legs of one attempt share the deadline the run asked for: when a run sets
`bot_chat_timeout_seconds` below the retry default, the re-prompt leg is
narrowed to the same value instead of keeping 600 s. A 300 s chat cap with a
600 s re-prompt behind it is 900 s of wall time for one subtask, and a run
that set 300 s did not ask for that.

**When one agent fails.** `agent_failure_policy` decides what a subagent's
terminal failure does to the run that spawned it:

- `continue` (**default**) — the dead agent is dropped from the wait and
  reported to the orchestrator as `failed_agents` in its next prompt, together
  with its objective and error. The run then finishes with the results it does
  have, or re-dispatches the failed objective, whose dedup entry is retired with
  the agent (a failed agent is not work in flight). This is the default because
  batch work loses more from discarding nine computed items than from shipping
  them: measured on the simulator, one item that could not be answered inside
  the chat cap ended a `fail_run` (default at the time) run already holding two
  correct answers, while `continue` finished the same body with every item
  answered.
- `fail_run` — as soon as an awaited agent can never deliver a result, the run
  fails with `termination_reason: error`, carrying that agent's name, attempt
  count and error. The right setting when the run's output is meaningless
  unless every part of it is present.

The policy is read from the run's own options, falling back to
`agentswarm.executor.agent_failure_policy`; an unrecognised value never means
`continue`, so a typo cannot widen a run's tolerance.

Because a `continue` run can finish with a dispatch that failed, a terminal run
reports both facts separately: `status` says the run ended, and §5.4's
`failed_agents` says what died along the way.

Responses:

- **`200`** — `{"run_id": "…"}` (async submit, the default).
- **`200` with `?wait=true`** — the full run summary (§5.3's shape), answered
  only after the run is terminal or its deadline hits.
- **`429`** — admission refused (§7). **`422`** — shape or validation error.
  Submits — accepted and rejected — land in the append-only audit trail
  (`ac_agent_swarm_audit`).

### 5.2 Listing runs — `GET /runs?tenant=…`

Query parameters: `page` (≥ 1), `page_size` (1–100, default 20), optional
`status` (a `RunStatus` value). Returns
`{"items":[summary…], "total":…, "page":…, "page_size":…}`.

### 5.3 One run — `GET /runs/{run_id}?tenant=…`

Returns the run summary:

```json
{"run_id":"…", "status":"COMPLETED", "termination_reason":"finish",
 "final_answer":"hello brave new wide world", "error":null,
 "started_at":1760000000, "ended_at":1760000012}
```

Unknown run (or another tenant's run): `404 {"detail":"run not found"}`.

### 5.4 Full detail — `GET /runs/{run_id}/detail?tenant=…`

The summary plus everything the run recorded: `goal`, `provider`, the
declared `agent_catalog`, every spawned agent (with `bot_id` / `bot_state`
for bot kind, its `attempts`, the full `attempt_ledger`, and `messages`
including orchestrator decisions and `token_usage`), the `rounds` (stage
index, cohort), and `guards` events.

Two fields answer "what did this run lose?" — a `COMPLETED` run is not the
same thing as a run whose every dispatch produced a result:

```json
{"status":"COMPLETED",
 "failed_agents":[{"agent_id":"…","name":"worker_t02_03",
                   "objective":"count the divisors…","status":"FAILED",
                   "error":"EvalExhausted: …"}]}
```

- `failed_agents` — one entry per agent that ended without a result
  (`FAILED`, or `KILLED`), with what it was asked and why it stopped, in spawn
  order. Agents are listed per dispatch, not per item.
- A failed dispatch may have been replaced: the orchestrator can re-spawn the
  objective after a failure, and it rewords the objective when it does
  (measured similarity 0.49–0.59), so this surface does **not** try to decide
  whether the item was covered afterwards. It reports the failures; the caller
  decides what they cost.

Gate on `failed_agents` (not on `status` alone) when `final_answer` is consumed
automatically, and treat a non-empty list as "look before you ship".

### 5.5 Cancelling — `POST /runs/{run_id}/cancel?tenant=…`

`200 {"run_id":"…","status":"RUNNING"}` — `status` is the run's status
immediately after the cancel request (the orchestrator observes the request
and ends the run; it settles as `CANCELLED`). Unknown run: `404`.

### 5.6 Live stream — `GET /runs/{run_id}/events?tenant=…`

Server-Sent Events; each `data:` line is
`{"event":…, "run_id":…, "data":…}`:

| Event | `data` payload | Meaning |
| --- | --- | --- |
| `status` | `{"status":"RUNNING"}` | Emitted once at stream start |
| `agent` | `{agent_id, name, status, kind, spawn_round}` | One per received agent cursor (replays from 0 on each new stream) |
| `round` | `{round_id, stage_index, cohort_size}` | Round cohort |
| `guard` | `{"kind":"width_exceeded"}` | A guard fired (see §6) |
| `progress` | `{"status":"RUNNING"}` | ~1 Hz heartbeat between deltas |
| `terminal` | `{"status":"COMPLETED"}` | Terminal — the stream closes; the `id: terminal` frame also asks a reader to reconnect every 5 s while the run was live |

```bash
curl -sS -N "$BASE/runs/$RUN_ID/events?tenant=teamclaw"
event: status
data: {"event":"status","run_id":"…","data":{"status":"RUNNING"}}
…
event: terminal
id: terminal
data: {"event":"terminal","run_id":"…","data":{"status":"COMPLETED"}}
```

Each agent/round/guard event is emitted once per stream (ordered by durable
row cursors) — a fresh connection replays the whole run to date, then tails.

### 5.7 Report and probes — `/report`, `/health`, `/ready`

- `GET /runs/{run_id}/report?tenant=…` — a small HTML page (run id, goal,
  status, termination, agent count) suitable for linking into a ticket,
  served with `Cache-Control: no-store`.
- `GET /health` — auth-free `{"status":"ok","version":"v1"}`; `version` is
  the machine-read keyword for fleet pinning.
- `GET /ready` — auth-free `{"ready":true}`.

### 5.8 Agent definitions — `/agent/definitions`

A definition is a **named, user-owned agent** you write once and reference by id
instead of re-sending its whole manifest on every submit.

**Every route is POST.** The action is named in the path rather than carried by
the HTTP verb, so the target id travels in the request body:

| Path | Body | Behaviour |
| --- | --- | --- |
| `POST /agent/definitions/add` | `{name, role?, instructions?, kind?, model?, engine?, bot_type?, manifest_document?}` | Create. `409` when you already own a live definition with that name |
| `POST /agent/definitions/list` | `{name?, page?, page_size?}` | Your own live definitions, paged |
| `POST /agent/definitions/get` | `{definition_id}` | Your live version. `404` when absent, deleted, or someone else's |
| `POST /agent/definitions/versions` | `{definition_id}` | Every version, newest first, including retired ones, plus `deleted` |
| `POST /agent/definitions/update` | `{definition_id, definition_row_id, ...}` | Revise: writes a **new version** under the same `definition_id` |
| `POST /agent/definitions/delete` | `{definition_id}` | Retire the live version; idempotent |

**They are private.** Every definition belongs to exactly one user. Another
user — even in the same tenant — cannot read, revise, delete, or reference it,
and every such call answers `404` (never `403`, which would confirm the id
exists).

**A revision is a new row, not an edit.** `update` takes the version you read
(`definition_row_id`) and writes a successor under the same `definition_id`
while retiring the predecessor. Revisions are therefore all retrievable, and a
run keeps the version it actually used.

- Send a `definition_row_id` that is no longer live and you get `409`: someone
  revised it first. Nothing is written and no version is created.
- `creator_id` (who authored the definition) is copied forward; `modifier_id`
  (who produced this version) is the caller. Both, and `owner_id`, come from
  your session — never from the request body.
- A manifest is **validated when you write it**, not on every run, and stored
  byte for byte. A rejected document answers `422` with the platform's own
  diagnostic and nothing is persisted.
- `versions` returns retired versions too, because that history is the point.
  It also states `deleted` explicitly: a deleted definition and a superseded
  version retire a row identically, so "no live version" is otherwise the only
  signal. A definition id with no row at all answers `404`.

Submit a run by reference with `agent_refs`, with `bot_refs`, with
`expert_refs`, or inline with `agents`. The three reference forms are
independent roster *sources* and **may be combined in one submit**; inline
`agents` is the one form that stands alone:

```json
{
  "tenant": "teamclaw",
  "goal": "write a greeting",
  "agent_refs": [{"definition_id": "7c1e4b9a…", "alias": "greeter"}]
}
```

`alias` is optional and becomes the catalog name the orchestrator spawns under.
A reference to a definition that is missing, deleted, or owned by someone else
refuses the **whole** submission before any run is created.

A submit carrying both `agents` and `agent_refs` is refused: both are documents
the caller authors directly, and merging them would raise a naming question this
surface does not answer. Supplying none of the four is also refused.

The inline `agents` form is unchanged, field for field.

### 5.2a Rosters from Bots and experts

`bot_refs` and `expert_refs` are roster *sources*: they name an existing object,
and the gateway produces that agent's configuration at submit. Both are
snapshotted onto the run, so editing the source afterwards does not change a
run already submitted.

**Sources compose.** A run may name a Bot *and* an expert *and* stored
definitions in the same submit; every referenced entry lands in one catalog:

```json
{
  "tenant": "teamclaw",
  "goal": "ship the release notes",
  "bot_refs":    [{"bot_id": "…", "owner_id": "…", "alias": "executor"}],
  "expert_refs": [{"expert_id": "code-reviewer", "alias": "reviewer"}],
  "agent_refs":  [{"definition_id": "7c1e4b9a…", "alias": "writer"}]
}
```

Catalog names must be distinct **across** the whole roster, not just within one
source: a repeated name is refused before any run is created, because the
orchestrator resolves spawns to catalog entries by name.

```json
{ "tenant": "teamclaw", "goal": "review this PR",
  "expert_refs": [{"expert_id": "code-reviewer", "alias": "reviewer"}] }
```

An entry carries `expert_id` plus the usual `alias` / `role` / `instructions` /
`engine` / `bot_type`. There is no `owner_id` — the expert catalogue is scoped
by tenant, not by person — and no `identity_bot_id`, as above.

**What an expert contributes.** Its identity files (`SOUL.md`, `IDENTITY.md`,
`AGENTS.md` …) are folded, in the author's declared order, into one identity
file named `AGENTS.md`, carried as **inline content**; the document declares no
source at all. A bot created from it therefore fetches nothing: no repository,
no object store, no source Bot. That differs from a `bot_refs` document, which
is a *reference* to the source Bot and does depend on it.

To see exactly what an expert would contribute before submitting, call
`POST /openapi/v1/experts/{expert_id}/config-manifest/export`. It returns
`{expert_id, document, warnings}` and writes nothing — the same contract as
`POST /openapi/v1/bots/{bot_id}/config-manifest/export`, except the document is
self-contained. The warnings name the expert's declared skills, MCP servers and
workspace resources, none of which are carried.

An expert reference is refused at submit, before any run exists, when the expert
is not in the caller's scope (`404`), declares no identity, or exports past the
manifest document limit (`422`).

## 6. Vocabulary

**Run status (`status`)** — the first is non-terminal, the rest terminal:

| Status | Meaning |
| --- | --- |
| `RUNNING` | In flight |
| `COMPLETED` | Finished; `final_answer` carries the answer |
| `FAILED` | An error ended the run |
| `CANCELLED` | A cancel was observed |
| `TIMED_OUT` | A deadline ended the run |
| `GUARD_KILLED` | A guard (e.g. width/depth) ended the run |
| `STUCK` | No observed progress; shut down |

**Termination reason (`termination_reason`)**: `finish`, `no_decision`,
`no_progress`, `turn_budget`, `max_agents`, `wall_clock`, `cancelled`,
`stuck`, `error`, `guard`.

**Agent status** (in detail + SSE): `QUEUED`, `RUNNING`, `COMPLETED`,
`FAILED`, `KILLED`. An agent is `QUEUED` from spawn until its executor exists —
for a bot-kind agent, until its persona is provisioned and `bot_state` reads
`READY` — and `RUNNING` from then on, with `started_at` stamped once, at the
first attempt. So a bot that has finished starting is never still reported as
`QUEUED`; use `bot_state` for the provisioning detail and `status` for whether
the agent is working.

**Bot state** (bot-kind agents, in detail's `agents[].bot_state`):
`PROVISIONING`, `AWAITING_AUTHORIZATION`, `READY`, `AUTHORIZATION_REJECTED`,
`AUTHORIZATION_EXPIRED`, `CREATE_FAILED`, `APPLY_FAILED` — the persona bot's
own creation lifecycle (§8.5).

A bot agent that runs under `identity_bot_id` (§5.1) skips the authorization
gate entirely: it inherits that Bot's issued passport, so no application is
made and no consent page exists for it. `AWAITING_AUTHORIZATION` therefore
appears only on creations that do apply for a passport of their own.

While a bot sits at that gate, its agent carries an additive `authorization`
descriptor alongside `bot_state`, so a consumer can address the decision from
the run read alone without joining the creation job:

```json
{
  "agent_id": "1d21ffaf…", "name": "hello_writer", "status": "RUNNING",
  "bot_id": "agent_swarm_9f31c0e2a7b4d6f1",
  "bot_state": "AWAITING_AUTHORIZATION",
  "authorization": {
    "state": "AWAITING_AUTHORIZATION",
    "iframe_url": "https://…/consent?app=passport",
    "redirect_url": "https://…/done",
    "deadline": "2026-11-20T10:10:00",
    "application_id": "sim-passport-3d2f0a1b2c04"
  }
}
```

`iframe_url` / `redirect_url` are the consent surfaces (whichever is non-empty
identifies the page; empty strings mean the payload cannot answer that fact),
`deadline` is the window's ISO-8601 horizon, and `application_id` names the
passport application. Presence keys off the passport provider's **live**
application status, not the agent row's `bot_state`, so a parallel cohort agent
can carry the gate before the provisioning pool has written its state.

**Guard kinds**: `serial_collapse`, `spurious_parallelism`, `dedupe_reject`,
`depth_exceeded`, `width_exceeded`, `timeout`, `kill`, `stuck`,
`prompt_injection`. Example: submit 10 agents with
`options.max_width = 3` and the stream shows `width_exceeded` guards as the
orchestrator tries a wider wave and is capped.

## 7. Error model

| HTTP | Body (error key) | Cause |
| --- | --- | --- |
| 401 | — | Anonymous caller on a non-probe route |
| 404 | `{"detail":"run not found"}` | Unknown run id **or** cross-tenant access (same answer by design) |
| 400 | `{"error":"…"}` | Missing serving configuration for the requested model/provider; **or** a bot-kind run naming no `identity_bot_id` |
| 422 | validation detail | Shape errors: unknown field, over-limit, blank tenant |
| 422 | `{"error":"…"}` | A named `identity_bot_id` the caller cannot use — not their Bot, no issued passport, or a passport that could not be resolved (§5.1) |
| 429 | `{"error":"tenant_run_limit_exceeded","tenant":…,"limit":…}` | Too many concurrent runs for this tenant |
| 429 | `{"error":"global_run_limit_exceeded","limit":…}` | Fleet-wide concurrent run ceiling |
| 429 | `{"error":"queue_depth_exceeded","limit":…}` | Dispatch queue at capacity |

## 8. Bot agents: provisioning from a `config_manifest`

### 8.1 What the field is

`agents[].config_manifest` accepts a **full bot configuration manifest**
(schema v1): the five content categories `mcp`, `resources`, `skills`,
`cli_tools`, `identity` under a `manifest:` block, plus named `sources:` and
the imperative `script:` — the same document
`POST /openapi/v1/bots/with-manifest` accepts (§8.5).

Behavior on the submit path:

- **Present** — the platform validates the document at submit ("preflight",
  the same validation and the same all-violations `422` list as the
  with-manifest surface) and provisions the persona bot from it **verbatim**:
  `role` / `instructions` / `identity_file` still ride along as normal spec
  fields, but the manifest's own `identity` category is what the bot carries.
  The accepted document is durably stored at submit time (receipt in
  `ac_bot_config_manifest`).
- **Blank (default)** — the platform synthesizes an identity-only document
  from `identity_file` + `instructions`.
- Persona bots are provisioned through the shared background queue — allow
  **minutes**, and prefer streaming or polling over tight client deadlines.
  In listings the persona appears named after its agent, and the run's
  terminal teardown soft-deletes it.

### 8.2 The document at a glance

```yaml
schema_version: 1

sources:                      # named sources, declared once, referenced often
  content:
    protocol: git             # git | oss
    url: https://code.example-corp.com/team/content.git
    ref: v1.2.0
    auth: corp-git-content    # a named credential — never a secret inline

manifest:                     # declarative categories — every engine
  mcp: [ … ]                  # MCP servers (server_code + optional config)
  resources: [ … ]            # workspace files and directory trees
  skills: [ … ]               # local skill packages
  identity: [ … ]             # persona/rule files (SOUL.md, SAFETY.md, …)
  cli_tools: [ … ]            # platform-installed command-line tools

script:                       # imperative part (top level, not under manifest)
  body: |
    echo provisioned
```

**Convergence is category-level overwrite** — the section of the grammar
that catches everyone once:

| Declaration | Apply does |
| --- | --- |
| Category absent | Leaves that category completely untouched |
| Category non-empty | Converges the category's area to exactly the declaration (**removes** undeclared entries in the area) |
| Category present but `[]` | The empty set is a declaration — removes everything in the category's area |
| Whole document deleted | Removes nothing — prior deliveries stay on the bot |

A category is **all-or-nothing**: if any declared entry in it cannot be
materialized, that category is not overwritten at all (its siblings still
apply). A partially-landed apply reports `APPLY_FAILED`, never a "success
with a footnote" — under overwrite semantics a partial set would be
destructive.

### 8.3 Entries — the shared source machine

Every content entry names **exactly one** of `from` / `source` / `content`
(mutually exclusive), plus shared optional fields:

| Field | Rules |
| --- | --- |
| `from: <name>` | Names a top-level `sources` entry; the credential lives on the source, not the entry |
| `source: {protocol: git …}` | Inline source object: `git` takes `url` + `ref` (+ `mode`, own `subpath`, `auth`); `oss` takes `bucket` + `key` (+ `auth`). Bare URL strings are refused with the replacement spelling |
| `content: \|…` | Inline UTF-8 text, ≤ 64 KiB. `auth` / `digest` / `on_fetch_failure` are illegal on it (nothing is fetched) |
| `subpath` | `git`: a path in the delivered tree; `oss`: **a member of an unpacked archive** — refused where the entry unpacks nothing |
| `digest: sha256:…` | **oss only** — fetched bytes must match or the fetch fails. **Mandatory** for `skills` and `cli_tools` over oss; illegal on git (the commit SHA is the pin) |
| `auth: <name>` | A named tenant credential, presented during fetch within its stored prefixes |
| `on_fetch_failure` | `keep_last` (default — reuse the platform's last good copy) \| `fail` (the category aborts before writing) |
| `unpack` / `strip_components` | oss archives (`zip` \| `tar.gz`); illegal on git; mandatory for oss directory resources and skill packages |
| `apply_once` | v1 reserved word — refused wherever it appears |

Per-category keys (anything else is refused as `unknown_field`):

- **`mcp`** — `server_code` (MCP Center registry id) + optional `config`
  (`url`, non-sensitive `headers`, `endpoint_env` `PROD|PRE`,
  `transport_protocol` `SSE|STREAMABLE_HTTP`). Registering brand-new MCP
  identities is outside the manifest contract.
- **`resources`** — `path` (workspace-relative; a trailing `/` makes it a
  directory entry owning that subtree).
- **`skills`** — `name`.
- **`identity`** — `type` (e.g. `SOUL.md`, `SAFETY.md`, `RULES.md`, …);
  `MEMORY.md` and `IDENTITY.md` are **refused at write** (engine-generated
  runtime state — apply must stay convergent).
- **`cli_tools`** — `name` + optional `version`: one entry = one command =
  one file (a `subpath` selects it inside a fetched archive).
- **`script.body`** — the start command, bounded by the startup-script cap
  (24 KiB). Per-construct support follows the same capability resolver the
  with-manifest surface publishes — e.g. `script` on teclaw-class engines is
  refused as `unsupported_script`, and a category no materializer can apply
  (today: `engine_config`) is refused at submit rather than landing inert.

**`${BOT_*}` substitution** (whitelist, resolved before fetch and before
credential prefix checks): `${BOT_ENGINE_TYPE}`, `${BOT_ENV}`,
`${BOT_TENANT}`, `${BOT_ARCH}` (today: `amd64`). There is deliberately no
`${BOT_ID}`.

### 8.4 Limits and provenance

| Limit | Value |
| --- | --- |
| Whole manifest document | 64 KiB (UTF-8) |
| Entries per category | 50 |
| One inline `content` block | 64 KiB |
| Source URL | 2,048 chars |
| `script.body` | 24 KiB |
| `config_manifest` field itself (swarm submit DTO) | 200,000 chars |
| Fetch-time caps (per entry / per apply) | enforced by the fetcher, not the submitter — byte ceilings on fetched objects, unpacked trees, and per-hop timeouts belong to the fetch side |

> **Verified against** `docs/bot-config-manifest/manifest-schema.zh-CN.md`
> (§1–§5), `adapters/http/agentswarm/router.py`, and
> `adapters/http/agentswarm/schemas.py`, 2026-10. The grammar document is
> the authority for anything this condensed reference does not cover.

### 8.5 The sibling surface: create one bot with a manifest

The swarm's manifest travels through the same contract the single-bot create
surface defines — worth knowing both, because the lifecycle states in
`agents[].bot_state` are exactly these.

The difference matters: a standalone create applies for a passport of its own,
so it can land `AWAITING_AUTHORIZATION` and wait for a human. A swarm bot agent
instead inherits the passport named by `identity_bot_id` and never applies for
one, which is why an agentswarm run does not stop at a consent page. If you are
creating a Bot **to be** an identity source for runs, this is the endpoint that
issues its passport.

**`POST /openapi/v1/bots/with-manifest`** — one request creating a bot and
its configuration. Body: the ordinary create fields (`bot_name`, `bot_desc`,
`engine` (e.g. `openclaw`), `cluster_name` (e.g. `ACRA`), `bot_type` (e.g.
`personal`)) plus `config_manifest`. The manifest is validated **before
anything is spent**: an invalid document is a `422` naming every violation,
with no bot id minted and nothing stored. It always answers `202` with an
envelope:

```json
{"code": 202000, "message": "OK",
 "data": {"bot_id": "20260813_a7k2m9p1",
          "iframe_url": "https://auth.example.com/passport/consent?flow=f-1",
          "redirect_url": ""},
 "request_id": "…"}
```

Direct the user to whichever authorization URL is non-empty (the auth
provider returns one or the other, unpredictably). Then poll:

**`GET /openapi/v1/bots/{bot_id}/with-manifest/status`** →
`{"state": …, "bot_id": …, "bot": …?, "apply": …?, "message": …}` where:

| State | Meaning |
| --- | --- |
| `AWAITING_AUTHORIZATION` | Nothing exists yet — send the user to the URL |
| `AUTHORIZATION_REJECTED` / `AUTHORIZATION_EXPIRED` | Terminal — **no bot was created**; the stored manifest is deleted with the creation |
| `CREATING` | Authorized; the bot record exists and its container is being provisioned |
| `CREATE_FAILED` | Terminal — no usable bot (nothing to do with the manifest) |
| `APPLYING` | The bot is up; the post-container manifest phase is running |
| `READY` | Terminal — the bot is up and the whole manifest landed |
| `APPLY_FAILED` | Terminal — **bot is up and running**; part of the configuration did not land. The response carries the bot as well as the per-entry apply report; fix the manifest and apply it again — nothing needs recreating |

The terminal states return both the bot and the per-entry apply report
(categories, entries, actions `created`/`updated`/`unchanged`/`skipped`/
`failed`, plus any `removed` entries). Unlike the ordinary `PUT
…/config-manifest` — which may store a construct nothing can apply yet —
this create surface **refuses** such a construct outright: accepting it
would mean authorizing, creating, and only then failing to configure.

### 8.6 A complete manifest sample

A full worked sample (from the platform's own contract examples,
`api-contracts/genome/v1/examples/manifest-v1/01-complete/` — the
`engine_config` category is omitted because v1 refuses it):

```yaml
schema_version: 1

sources:
  content:
    protocol: git
    url: https://code.example-corp.com/team/content.git
    ref: v1.2.0
    auth: corp-git-content
  order-lookup:
    protocol: oss
    bucket: artifacts
    key: tools/skills/order-lookup-1.4.0.zip
    auth: oss-artifacts
  shopctl:
    protocol: oss
    bucket: artifacts
    key: tools/shopctl/2.3.0/shopctl-linux-amd64
    auth: oss-artifacts

manifest:
  identity:
    - type: SOUL.md
      from: content
      subpath: bots/support-agent/soul.md
    - type: RULES.md
      from: content
      subpath: kb/service-rules.md
    - type: SAFETY.md
      content: |
        Support safety boundaries: never promise refund amounts;
        escalate money-loss cases to a human.

  resources:
    - path: data/faq.csv
      from: content
      subpath: kb/faq.csv
      on_fetch_failure: keep_last
    - path: data/kb/
      from: content
      subpath: kb/
      on_fetch_failure: keep_last

  skills:
    - name: quality-check
      from: content
      subpath: skills/quality-check/
    - name: order-lookup
      from: order-lookup
      digest: "sha256:896e1cb125db379d13790e045213f16bb8c936b29ff0b0d6ca33b1ea037c359f"
      unpack: zip

  cli_tools:
    - name: shopctl
      from: shopctl
      digest: "sha256:d89a79825b1468374f2d0a5cdc5c856694730e6355624d0b2f925db5202a68a0"
      version: "2.3.0"

  mcp:
    - server_code: mcp.ant.homistudio.meetmcp

script:
  body: |
    #!/bin/bash
    set -euo pipefail
    curl -fsSL http://inner-ops.example.com/whitelist/today.json \
      -o "$HOME/workspace/data/whitelist.json"
```

## 9. End-to-end walkthrough

A complete two-agent run — one `llm`, one **bot whose configuration travels
in the request** — from submit to report:

```bash
BASE=http://<gateway-host>/openapi/v1/agentswarm

# 1. submit; agent[1] carries a full config manifest (§8.6)
curl -sS -X POST "$BASE/runs" -H 'Content-Type: application/json' -d '{
  "tenant": "teamclaw",
  "goal": "Greet the user politely and confirm the greeting was logged.",
  "identity_bot_id": "<a Bot you own, with an issued passport>",
  "agents": [
    {"name": "s1", "role": "greeting reviewer", "kind": "llm",
     "instructions": "Reply with exactly: greeting ok"},
    {"name": "s2", "role": "manifest-configured greeter", "kind": "bot",
     "instructions": "Greet the user politely.",
     "identity_file": "SOUL.md",
     "config_manifest": "schema_version: 1\nmanifest:\n  identity:\n    - type: SOUL.md\n      content: \"You are a meticulous greeter.\"\n  mcp: []\n  resources: []\n  skills: []\n  cli_tools: []\nscript:\n  body: \"echo provisioned\"\n"}
  ],
  "options": {"model_name": "DeepSeek-V4.1-Flash"}
}'
# → {"run_id":"a1b2c3…"}; keep it in RUN_ID

# 2. poll — GET /runs/{run_id}?tenant=…  until status ∈ §6 terminal set
curl -sS "$BASE/runs/$RUN_ID?tenant=teamclaw"

# 3. watch: every agent event replays over SSE, guarded width caps included
curl -sS -N "$BASE/runs/$RUN_ID/events?tenant=teamclaw"

# 4. inspect the ledger — decisions/messages/rounds, the bot agent's
#    bot_id and bot_state, orchestrator decision turns
curl -sS "$BASE/runs/$RUN_ID/detail?tenant=teamclaw"

# 5. human-readable report
curl -sS "$BASE/runs/$RUN_ID/report?tenant=teamclaw"
```

Notes for the bot agent: it runs under the passport identity of the Bot named
by `identity_bot_id`, which is why it needs no approval of its own; its persona
bot then provisions through the shared background queue (minutes, not seconds —
§8.1); the durable manifest receipt exists from the moment submit answered, so
a slow persona never invalidates the document; and when the run ends, the
platform's teardown deletes the persona bot.

## 10. Related documents

- Module internals, tables, configuration knobs, operational runbook:
  [`core/agentswarm/README.md`](../../src/agentclaw/community/core/agentswarm/README.md)
- Manifest grammar (authoritative) + worked examples:
  [`bot-config-manifest/manifest-schema.zh-CN.md`](../bot-config-manifest/manifest-schema.zh-CN.md),
  [`examples.zh-CN.md`](../bot-config-manifest/examples.zh-CN.md)
- Create-with-manifest contract (the sibling surface in §8.5):
  [`openapi_v1/bots/create_with_manifest.py`](../../src/agentclaw/community/adapters/http/openapi_v1/bots/create_with_manifest.py)
- Bot creation guide (ordinary create, engines, clusters, templates):
  `docs/bot-create-api-guide.zh-CN.md` in the Avernet repo docs.