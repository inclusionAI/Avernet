# Bot diagnosis and recovery configuration

This change owns ClawWeb configuration, recovery admission/notification, and the
existing Insight page. The optional hourly worker and the internal roster API are described below.

## Storage and identity

`ce_bot_diagnosis_recovery_config` has one row per exact
`bot_id + entity_id + env`. `entity_id` is the existing Bot directory entity;
`env` is the target Bot environment. ClawWeb instances share these records and
must not partition/filter them by their own control-plane environment.

Columns: auto-increment `id`, the three identity columns, independent numeric
`diagnosis_enabled` and `recovery_enabled` (default 0), `config_json` TEXT NOT
NULL, `version` (starts at 1), `updated_by`, `gmt_create`, `gmt_modified`.
The identity index uses the monitoring schema's case-sensitive collations and
fits the 767-byte index limit. Owner enrollment initializes the default team, both notification flags, engine, Bot type and low protection.
Every administrator PUT derives `active_engine` and `bot_type` from the directory and `high_protection` from the effective recovery team. The final JSON must fit in 8 KiB.
If `team_key` is absent, leave it absent. Use the legacy handbook lookup by current Owner and store the resolved name (or `default` for no match) in the reserved `diagnosis_team_key` for collectors only. This preserves handbook, model and quota selection. An explicit `team_key` supersedes this field and clears it on write.
As before, raw repository callers can still supply `{}`.
Switch updates use compare-and-swap on `version` and never overwrite JSON.

Recovery requests identify the Owner. Current `ac_bots` ownership resolves the
directory entity before reading configuration; service entities are not assumed
to equal their Owner, and leading zeros/environment boundaries are preserved.

```json
{
  "notifications": {
    "owner": { "enabled": true },
    "group": { "enabled": true, "route_id": "group_a" }
  }
}
```

Only explicit boolean `true` enables a channel. Missing settings, malformed
JSON, invalid notification fields, ambiguous ownership or failed configuration
reads skip notifications. Unknown top-level properties remain available for
future features. No per-Bot webhook is stored and no global notification default
is inherited for a Bot with a new-table record.

Group destinations stay in **`ce_app_config`**, under
`session_recovery_notification_routes`:

```json
{"routes":{"group_a":{"name":"A 群","webhook":"https://example.invalid/robot","timeout_seconds":10}}}
```

The registry row must have `enabled = 1`. A missing/invalid referenced route or
failed send never selects another route/channel. Existing claims and delivery
audit remain in use. Owner card templates/callback routes are shared resources
in `ce_app_config.session_recovery_cards`, keyed by **ClawWeb control-plane**
environment, never by Bot environment or team:

```json
{"pre":{"template_id":"existing-published-template","callback_route_key":"existing-registered-route"}}
```

The new row must have `enabled = 1`. Only absence of the entire row allows the
configuration boundary to use legacy `session_recovery_owner_notifications.card`.
A disabled/invalid row, missing environment/template, or read failure skips cards
without fallback. Permission cards additionally require `callback_route_key`;
noninteractive handoff cards only require the template. Markdown plan notices
do not depend on card resources. Owner enablement still comes from Bot policy;
old `enabled`/`bot_overrides` apply only to Bots without a new-table record.
The legacy row must have `enabled = 1` before either Owner overrides or legacy
card resources can be used. Setting it to `0` disables the entire legacy row;
it does not disable independent new Bot policy or `session_recovery_cards`.
Existing paused ordinary Owner notices remain paused.

## Behavior and HTTP contracts

- All production recovery admission resolves policy in the recovery service,
  before persistence or execution. Automatic diagnosis-triggered requests use
  that same service. A new row is authoritative, including explicit false;
  only a missing row consults the enabled legacy allowlist. Missing both denies
  admission; unavailable storage is retryable. Existing idempotent requests
  return their original Task without requiring admission again.
- `bot-configuration.ts` owns new/legacy source selection for admission, visible
  switches, notifications, card resources, team ownership and model credential selection.
  `legacy-configuration.ts` alone reads and adapts old keys/identity formats;
  the dedicated migration service also imports its parsers. Neutral types and
  the shared card schema live in `configuration-contracts.ts`. Consumers receive
  effective values and do not import the legacy adapter. Only an unambiguous current Owner/directory lookup
  permits recovery admission or notifications. Read failures are never absence.
- `createMonitoringRecoveryTrigger` still accepts the old host's `config`
  argument (`findByKey`), as well as the intermediate `find` argument. They are
  deprecated and are not read: the supplied recovery service must enforce
  admission. `recovery_disabled` is a successful skip; unavailable service or
  configuration returns a retryable error. OCB's existing production assembly
  therefore remains compatible with this Avernet version.
- Closing the switches stops new admission. Existing tasks, feedback, results,
  observation/verification and termination keep their established lifecycle.
  Debug/simulation retain their existing explicit paths.
- `POST /api/insight/v1/monitoring/configurations` accepts either
  `{ "botRef": "opaque reference", "enabled": true, "version": 0 }` or
  `{ "all": true, "enabled": false }`. The one visible switch writes both
  flags; 0 is the expected version for a missing row. The current owner may
  configure a production (`env = prod`) personal Bot using OpenClaw or TE.
  Eligibility uses the existing directory's `bot_type` and `active_engine` fields.
  Service Bots using either supported engine require platform evaluation before
  enablement. Desktop Bots and engines other than OpenClaw/TE are unsupported. Single-Bot owner writes to these Bots return 403.
- TeamClaw settings can supply a canonical numeric `spaceId` string on
  `GET /api/insight/v1/monitoring/bot-options` or in the existing
  `POST /api/insight/v1/monitoring/configurations` single/bulk bodies.
  The Host validates live space membership and exact Bot assignment.
  Space options include `canConfigure` and a disabled reason where applicable.
  Hosts may also supply optional `isCollaborator` and `ownerVerified` display
  metadata. Only an explicitly verified collaboration sets `isCollaborator: true`;
  another Owner or space membership is insufficient. `ownerVerified: false`
  identifies a legacy entity fallback that must not be labelled as a verified
  Owner staff ID. Omitted metadata keeps older hosts compatible. These fields
  never grant configuration authority. Space options first verify the live
  configuration permission. A missing grant shows the permission restriction,
  including for non-production, service and desktop Bots. For authorized users,
  the environment restriction takes priority over Bot-type or engine restrictions.
  This settings scope does not include diagnosis history or monitoring counters.
  Only the Bot Owner and explicit Bot collaborators who currently belong
  to the space can change a supported Bot's switches. Membership alone,
  including a space administrator role, does not grant Bot edits.
  A scoped bulk write covers the configurable production Bots in that space,
  regardless of search or pagination. The Host checks assignment and
  collaborator standing again before each write. The same per-Bot record,
  switch restrictions and version checks apply. Without `spaceId` the
  existing owner-only scope remains in effect. Hosts without a space
  provider reject scoped requests and keep serving the original endpoints.
- An authenticated ClawInsight or global administrator can read or replace a single Bot's
  full configuration within the existing tenant and target-environment scope via `GET` or `PUT`
  `/api/insight/v1/monitoring/configurations/:botRef`. Both return
  `{ configuration }`; a GET with no stored row returns `{ configuration: null }`.
  The PUT body contains independent booleans `diagnosisEnabled` and
  `recoveryEnabled`, the expected `version` (0 for insert), and `configJson`
  (a JSON object encoded as a string, at most 8 KiB). PUT replaces both switches
  and the JSON in one write. To omit notification settings, send `"{}"`.
  Notification channels accept route references and booleans as above.
  Stale versions return 409. Group URLs still come from the shared registry.
- Bulk operations use the existing owner directory and traverse all keyset
  pages, irrespective of UI search/page. Bulk writes select only production Bots,
  skip service/desktop Bots and engines other than OpenClaw/TE and
  cover the current owner's eligible Bots. `{updated, failed}` reports partial
  success; retries reload versions and apply compare-and-swap to switch writes.
- Bot options/status return the effective recovery switch and mark service Bots
  with `isServiceBot: true`. Options/status expose `configurationDisabledReason`
  for service, desktop and unsupported-engine Bots. `activeEngine` and `botType`
  identify the independent engine and Bot-type dimensions for display. The same centralized rule
  controls single and bulk owner writes, rechecking live metadata before mutation. Legacy-only
  Bots have `diagnosisEnabled: false`, their legacy recovery state, and version 0.
  The first UI write creates a new row with `team_key: "default"` and explicit
  Owner/group notification flags set to true. This takes complete ownership
  without copying or modifying legacy preferences. An unconfigured default group
  destination skips group delivery. Existing rows, including `{}`, keep their JSON. Historical
  check/diagnosis data remains separate and readable after disabling.
- `GET /api/insight/v1/monitoring/session-recoveries/tasks` lists the authenticated
  user's tasks using `page`, `pageSize` (1–50), optional exact `botId`, `env`, and
  task `status`. It reads only page-sized detail artifacts, not execution audit
  histories. Task state and recovery effect are independent columns.

The **诊断自愈** sidebar entry contains **诊断** and **自愈**. The recovery
list shows task state and recovery result in separate columns and preserves
filters and pagination when opening an existing detail.

**诊断监控设置** requests `env=prod` from the existing Bot options endpoint,
which filters the current owner's production Bots before pagination. The optional
`env` filter must be within the authenticated principal's allowed environments.
The switch appears on when both flags are true. Unsupported Bot switches remain
visible, gray and read-only, including when their saved switches are enabled.
Each row shows its reason, and the notice explains unsupported types/engines
and the service Bot platform contacts. Existing settings are preserved. Platform staff use the administrator
configuration endpoint to configure those Bots.

Use `/insight?module=monitoring&openMonitoringSettings=1` as the invitation
path. Opening it after ClawWeb sign-in shows the settings dialog. The user
chooses which switches to save.

## Migration and deployment

1. Provision `apps/evolverun/docs/clawweb/bot-diagnosis-recovery.mysql.sql` through
   the existing managed DDL process. SQLite development databases use migration
   154. No production DDL/data changes are performed by this feature's UI.
2. In the existing authenticated maintenance host, call exported
   `migrateBotDiagnosisRecoveryConfigs(db, directory, scope, {updatedBy})` from
   `@avernet/clawinsight/server/services/monitoring/bot-config-migration`.
   Supply the existing shared DB, monitoring directory and trusted scope.
   **The default is dry-run**; inspect `planned`, `warnings`, `skipped`, and
   `routeCount`. Reports contain route references, never webhook addresses.
3. **Only enabled legacy recovery allowlist identities are candidates.** No
   diagnosis checks, notification-only overrides or historical Task targets are
   scanned. Resolve current directory ownership; deleted/unresolvable targets
   are reported and skipped. New rows start with diagnosis disabled and recovery
   enabled. This migration does not configure upstream diagnosis.
4. For those candidates only, materialize exact Bot/Owner/environment overrides
   only when the legacy Owner row is enabled. A disabled row always migrates
   Owner notifications as off, including true Bot overrides. Group overrides precede the old default. Identical webhook/timeout
   pairs share a deterministic route ID. Invalid settings stay off and are
   reported. Existing new-table rows, including explicit disabled rows, are skipped.
5. Apply the reviewed plan with `{updatedBy, apply: true}`. Source versions are
   rechecked/locked in the transaction. Insertion conflicts roll back; rerun
   dry-run instead of overwriting. **Migration is explicit, never startup work.**
   Legacy policy keys are not rewritten by migration, runtime or the UI.
6. Deploy the compatible Avernet implementation first. Its unchanged OCB
   production caller can still use legacy configuration while the new table is
   empty. Provision the table before deployment: missing table/read errors stop
   admission rather than falling back. Do not mix switch writes with older,
   non-compatible consumers that cannot honor new-row precedence.
7. Pilot one current-owner Bot by writing its complete new row and referenced
   group route. Initially retain its legacy entry. Verify admission, notification
   destination, disabling new admission and existing Task lifecycle. Only then
   remove that Bot's legacy allowlist entry through the reviewed data-change
   process. Other Bots continue to use their existing configuration.

## Removing compatibility later

Before retiring legacy entries:

1. Copy the existing Owner entry's `.card` object unchanged into the root JSON
   of `session_recovery_cards`, enabled, using the existing shared-config admin
   API and its version check. Preserve only environments actually configured;
   do not invent a production template or callback route. Read back and compare.
   Creating this entry before deployment is safe: old hosts ignore it.
2. Deploy the compatible reader and verify an own-Bot permission card, its
   callback continuation/update, a noninteractive handoff, and group delivery.
   Keep template/route values unchanged so outstanding cards retain their IDs
   and registered callback destination. No Base or Skill update is needed for
   this card-config split.
3. Migrate remaining Bot switches, notification policies and explicit team
   ownership. Check legacy-only current Bots **and in-flight Task notification
   targets** before removing the three old entries. Keep the separate shared
   handbook chapter routes and group destination registry.
4. After verification, all of `session_recovery_allowlist`,
   `session_recovery_notifications`, and `session_recovery_owner_notifications`
   may be retired. There is no remaining card dependency on these entries.

Code cleanup is localized: remove `legacy-configuration.ts` and its calls from
`bot-configuration.ts`, plus retire the dedicated `bot-config-migration.ts`
service/HTTP endpoint and compatibility tests. The obsolete trigger argument can
be retired after old hosts stop supplying it. Admission consumers, execution,
notifiers, callback handlers, claims/audits and UI require no new/old branches.

Rollback to a pre-compatible implementation can ignore new-table disables and
send using old destinations. Preserved legacy keys are **not** a synchronized
rollback policy: reconcile post-migration switches/routes and retire old
consumers before allowing writes. Preserve the new table and Task/Step/audit
history. No deployment, live Bot operation, upstream diagnosis change or
production migration is performed merely by installing this code.

## Team resources and gradual ownership migration

The existing Bot JSON supports an explicit `team_key` (a string, including
numeric names such as `"97"`). Only the per-Bot administrator PUT can replace
this JSON. Owner single/bulk switch writes preserve it. The global role is
resolved from trusted host membership; it grants this configuration API only,
not other administrators' monitoring views or owner-only bulk operations.

```json
{
  "team_key": "97",
  "notifications": {
    "owner": { "enabled": true },
    "group": { "enabled": true }
  }
}
```

Team resources live in the existing **`ce_app_config`** under
`session_recovery_teams` with `enabled = 1`:

```json
{
  "teams": {
    "default": {},
    "97": {
      "name": "97",
      "high_protection": true,
      "notification_route_id": "team_97",
      "llm": { "api_key_mist_key": "team-97-model-key" }
    }
  }
}
```

`default` is built in and has no optional resources unless configured. Other
team references require an enabled, valid definition. Invalid or unavailable
team configuration rejects new execution; it is not treated as legacy absence.
The administrator PUT validates the team before writing any switches or JSON.

- **Quota:** `high_protection` is an optional boolean, default false. Task creation freezes
  the effective `teamKey` and `quotaPool` (`high`/`normal`); subsequent team changes do not move existing tasks.
  Capacity limits are shared by control-plane pre/prod and stored separately under `session_recovery_quota`.
  A missing/disabled capacity row preserves existing admission and bypasses the new queue.
  An enabled row requires `normal.bot`, `normal.total`, `high.bot`, `high.total`,
  `admission.max_waiting` and `admission.wait_timeout_ms` in its JSON. Task limits and
  waiting length are nonnegative integers; waiting length excludes the active request.
  Zero waiting length still permits an idle worker to start immediately. The waiting
  deadline is a positive integer in milliseconds, up to the platform timer limit
  (2147483647 ms). No deployment defaults are supplied: choose values from measured load.
  Each process shares one FIFO creation worker. It checks primary-database capacity
  before runtime lookup/OSS, then writes Task/Step atomically. High tasks use only the
  high pool; normal tasks use only the normal pool. Concurrent processes may overshoot;
  this is capacity protection, not strict per-Bot exclusion. The spec defines the N-1 bound
  and its assumptions. Existing frozen pools are preserved. Tasks with an absent/JSON-null pool resolve the current trusted Bot team during quota checks; no Task backfill is required.
  Owner/effect/retry waits retain their task occupancy.
  See the [quota and HTTP observation spec](../../../../../docs/clawweb/specs/clawinsight-session-recovery-quota.md)
  from the Evolverun root, or the API contract for rejection/logging details.
- **Group:** an explicit Bot `notifications.group.route_id` wins over the team
  `notification_route_id`. Both reference the existing notification-route
  registry. A missing team group destination skips group delivery while a valid
  Owner setting can still send. A broken explicit route does not fall back to
  the team/default/legacy group. Missing or invalid notification settings still
  disable notifications; introducing teams does not implicitly enable old JSON.
- **Handbooks:** `session_recovery_handbooks.team_routes` remains the catalog of
  chapters. Explicit Bot ownership replaces only the old `bot_teams` lookup.
  A team without a handbook route (including `default`) uses common chapters
  with no custom handbook scope. A team with routes retains its custom scope
  even when the current fault category has no preferred custom chapter.
- **Model:** no configured MIST reference means AIS Base deployment defaults.
  A configured reference is read by the OCB host using its existing MIST
  provider/cache. CW sends the retrieved value only as
  `input.credentials.modelApiKey`. Base overlays `llm.api_key` for this invocation;
  model, endpoint and other defaults stay in the deployment configuration.
  Empty/invalid values or a failed lookup stop dispatch and use the existing
  retryable execution-failure path, never another team's/default key.

`bot-configuration.ts` is the single compatibility boundary. A missing new row
retains the existing legacy switch/notification behavior. A new row without
`team_key` retains historical handbook membership and the Base default key;
its notification behavior remains the existing new-row behavior. An explicit
`team_key` resolves new team resources and does not consult the obsolete Bot
roster. Repositories, task execution, notification transports and AIS Base do
not select between legacy and new ownership.

The optional admin setting `recovery_release` selects one Bot's session recovery
package by its full ID, for example `clawevolve-session-recovery-gray-20261216152030`.
Use the fixed prefix and 14 timestamp digits without a path or file extension.
The setting is never inherited from a team. Real tasks retain their normal
permissions and simulation tasks stay read-only. Deploy support in the execution
runtime and all dispatchers before enabling it. Each task records the selection
at creation, including for retries and effect checks. Removing the setting
restores the default for new tasks. Retain the immutable package until all
tasks referencing it have finished. Unconfigured and historical tasks keep
the existing deployment default.

Task creation freezes handbook references and the optional `modelApiKeyRef`
in existing task state; no new table/column is required. Actual keys are never
stored in Task/Step artifacts. Each dispatch resolves the frozen reference,
so secret rotation remains possible without reassigning a running task to a
new team. Historical tasks without this field keep Base defaults. Base removes
credentials before task persistence and uses an invocation-private temporary
config outside archives; cleanup also runs after failure.

### Pilot and cutover

1. Deploy the compatible CW public/internal changes and the updated AIS Base
   before enabling any team MIST reference. Existing records need no rewrite.
   An old Base cannot consume the new per-invocation model credential.
2. First verify the current Owner on the user's selected production Bot.
   Establish an actual team `97` legacy baseline, then use the existing admin
   PUT to set that same Bot's `team_key = "97"` and explicit notifications.
   Reuse the existing 97 handbook routes. An explicit personal test-group route
   can isolate notifications without changing shared 97 settings.
3. Verify frozen 97 chapters, end-to-end recovery, configured personal/group
   notification destinations, and (when a MIST reference is configured) actual
   model consumption. Check real tasks independently; unit tests do not prove
   production MIST permission or runtime package deployment.
4. Only after the own-Bot pilot succeeds, migrate remaining Bots explicitly
   through the administrator API. Do not rewrite legacy keys at startup or
   synchronize two writable sources. Switch changes preserve the rest of JSON.
5. Owner single/bulk switch operations initialize new rows with
   `team_key: "default"` and explicit Owner/group `enabled: true`. Existing rows
   keep their JSON, including historical `{}` and explicit administrator settings.
   This initialization does not migrate other Bots. A default team with no route
   sends no group notice.
6. After all relevant Bots have explicit team ownership, remove the legacy
   roster-selection adapter call at the single boundary. Keep shared chapter
   routes and the new `session_recovery_cards` resource; the old Owner entry
   can be removed after the card cutover described above.

No new configuration page, migration marker, dual-write mechanism or upstream
diagnosis integration is introduced. Deployment and production migration remain
separate operations from installing this change.

## Configuration source logs

The existing `clawweb-session-recovery.log` records metadata-only
`job=session_recovery_configuration`, `event=resolution` events at the shared
configuration boundary. `configuration` identifies `admission`, `notifications`,
`cards`, `execution`, or `model_credentials`. `source=new|legacy` records the
selected policy/resource path, including a selected but unusable new config;
it does not imply a notification was sent. `none|unresolved` identifies a missing
target/store or a failed read before source selection. Admission/execution carry
`eventId`; notification/card resolution carries `taskId`, Bot/Owner and target
environment. Card `environment` is the control-plane environment.

Notification logs include effective channel flags and `routeSource=bot|team|legacy|none`.
Card logs include availability and a bounded reason such as `disabled`,
`environment_unconfigured`, or `read_or_parse_failed`; no raw exception is logged.
`model_credentials` records `source=default` when the frozen task has no override.
For a specified MIST reference it records the `mistKey` name and `status=resolved`
only after a nonempty credential is obtained, or `status=unavailable` on failure.
This proves credential resolution, not completion of the later model invocation.
API key values, webhook URLs, template/callback values and config bodies are never
logged. Use the existing notification audit to confirm actual delivery.

## Legacy Task pools during quota checks

Tasks with valid frozen `quotaPool` retain that assignment. An absent field or
JSON null is resolved read-only from the target Bot's current trusted team,
using the same new/legacy/default configuration precedence as task creation.
There is no Task rewrite, version change, OSS hydration or required backfill.

The aggregate groups legacy Tasks by Owner, Bot and target environment. Current
Owner-to-directory resolution and Bot configuration reads are batched in groups
of at most 100 distinct targets; each shared team/legacy policy is read once per
check. With no missing pools, no Bot/team lookup is added. Legacy pool counts
may change when Bot teams change; frozen assignments remain unchanged.

Invalid stored pool values, missing target identities and configuration/read
failures still reject new creation rather than discard occupancy. An absent
optional team configuration follows the existing built-in default-team policy;
it is distinct from a failed or malformed configuration read.

## Hourly reconciliation and per-shard diagnosis scope

Trusted TeamClaw hosts in pre-production (`pre`) and production (`prod`) can serve the same production roster. The host must isolate TeamClaw storage and allow production targets. The shared environment resolver maps `prepub` to `pre` and `gray` to `prod`. Both hosts require the existing collector credential, even when synchronization is paused. Keep `env=prod` on requests to either host.

**A pre-production run writes production Bot settings.** Each instance reads `ce_app_config` at startup and 60 seconds after each poll completes. The worker stays off until the `diagnosis_scope_runtime` row has `enabled = 1` and its JSON contains the boolean `enabled: true`. The JSON field `execution_env` selects the host that can attempt the lease. Its only accepted values are `"pre"` and `"prod"`. An omitted field defaults to `"pre"`. An explicit null, an unknown value or malformed or unreadable configuration skips the scan on both hosts. All checks precede lease acquisition.

An administrator can check `GET /api/evolve/app-config/diagnosis_scope_runtime`. Use JSON content type and send `config_json` as a JSON-encoded string. PUT replaces the entire string, so include the desired environment on each update.

- For a missing row, enable on pre-production with `POST /api/evolve/app-config` and `{"config_key":"diagnosis_scope_runtime","config_json":"{\"enabled\":true,\"execution_env\":\"pre\"}"}`. Creation automatically sets the outer `enabled` to 1.
- To select production, use `PUT /api/evolve/app-config/diagnosis_scope_runtime` with `{"enabled":1,"config_json":"{\"enabled\":true,\"execution_env\":\"prod\"}"}`. To switch back, set `execution_env` to `"pre"` in that request.
- To pause while retaining the selected environment, send the same PUT with `{"enabled":0}`. To resume the unchanged JSON configuration, use `{"enabled":1}`. A poll that already read the previous setting can finish. No restart is required.

Both environments use the same v158 lease identified by `prod`, `diagnosis-scope`, `teamclaw` and `hourly`. Only the holder scans `ac_bots`. The database enforces at least one hour between starts, including failed attempts, pauses and changes of executor. Check `[diagnosis-scope]` logs for `hostEnv`, failures, elapsed time and row counts. Changes commit in batches of up to 100 with up to three retries on a version conflict.

Only `prod` targets participate. Match `(bot_id, entity_id, env)` exactly. Apply these rules in order.

1. Only confirmed deletion (`is_delete = 1`) turns off both diagnosis and recovery on an existing row. A `RECYCLED` or `RELEASED` Bot without confirmed deletion leaves the diagnosis roster and retains its recovery setting. These states never create a configuration.
2. Support OpenClaw personal and service Bots and TeClaw personal Bots by default. An existing TeClaw service Bot requires an explicit current-turn input filter to qualify. For unsupported pairs, turn off diagnosis and preserve recovery even if the status is `FAILED`. Do not create new rows for them.
3. Enroll eligible `ACTIVE` Bots with diagnosis on, recovery off and the default team. Existing eligible rows regain diagnosis and retain their current recovery flag. For example, a recycled Bot with recovery enabled keeps that setting when it becomes active again. An existing disabled recovery setting stays disabled. The worker cannot reconstruct settings cleared by earlier releases. Leave unconfigured legacy recovery allowlist entries and handbook assignments for explicit migration. Only legacy handbook lookup uses `owner_id`. Directory identity and hashing always use `entity_id`.
4. Keep the switches of supported Bots in other states unchanged. Repair missing roster metadata on existing valid configurations, including `{}`. Report missing or ambiguous identities without inferring a deletion. Preserve existing notification policy, unknown JSON fields and the last valid protection flag on team-policy errors.

### Per-Bot input filter

An administrator can add `diagnosis_user_input_contains` to the existing TeClaw Bot configuration JSON. It must be a nonblank literal of at most 1,024 UTF-16 code units. Keep the other configuration fields and the recovery switch intact. Configure the rule only after the collector supports it. An eligible active Bot with this setting regains diagnosis on the next reconciliation. A service Bot without a valid rule is excluded, including when the rule is removed. The worker never creates an unconfigured TeClaw service Bot. A stopped or deleted Bot follows the lifecycle rules above even when it has a filter.

Full and delta reads include the configured literal only for enabled entries. The collector matches the current user request, independently of the trace source. It must reject unfiltered TeClaw services and treat a filter change as a new admission boundary. A malformed rule results in omission from the full list and a disabled delta entry. Existing notifications and recovery settings are not exposed in the roster.

### Read contract

`GET /api/insight/v1/internal/monitoring/diagnosis-scope?env=prod&shardId=03&mode=full` returns `shardId`, `env`, `mode`, `nextSince`, `count` and `items`. For `mode=delta`, pass the last successfully applied `nextSince` as the URL-encoded `since`. Use HTTPS and restrict this path to collector networks. The GET requires a dedicated shared Bearer token even when the hourly worker is off. An authorized collector can read any shard. `shardId` partitions work. The token grants no write permissions. Existing monitoring POSTs and governance APIs are unchanged.

1. Generate 32 random bytes and encode them as a hex string. Inject that string into each collector as `CLAW_DIAGNOSIS_SCOPE_TOKEN` using its private environment. Keep it out of source, query parameters, logs and the database.
2. Hash the exact UTF-8 token string with SHA-256, without a trailing newline. An administrator creates `diagnosis_scope_auth` with `POST /api/evolve/app-config`. Its `config_json` is a JSON-encoded string containing the single field `token_sha256` with the 64-character hex digest. Use `PUT /api/evolve/app-config/diagnosis_scope_auth` to rotate the digest. Coordinate rotation with collector restarts.
3. Forward the `Authorization: Bearer` header over HTTPS without logging it. Each host checks the enabled configuration on every authenticated request before reading the roster. Missing or incorrect credentials return 401. Missing, disabled, malformed or unreadable configuration returns 503 for requests with a well-formed Bearer header. No separate GET switch or host restart is needed.

A repeatable-read transaction uses the database clock for the exclusive upper bound. Delta reads `gmt_modified` starting one second before the last cursor. Hash the compact UTF-8 JSON array `[bot_id,entity_id]` with SHA-256. Interpret the full digest as a big-endian unsigned integer modulo ten plus one. Read only matching primary keys in batches of 100. Full omits unsupported pairs and rows with malformed or missing roster metadata. Delta emits these as disabled to withdraw only the affected Bot. The GET logs an aggregate count for malformed metadata and never changes the stored switches. A subsequent repair makes the Bot eligible again. Disabled rows need no JSON. Identity, version, database or incomplete batch errors fail the request so the client retains the previous roster and cursor. A fresh full read on each daily launch corrects late commits beyond the overlap window.

Verify all enabled rows and the ten disjoint response sets after the first reconciliation. Check the private route from an allowed collector and confirm ingress denies untrusted sources. Before rollout, check for an existing enabled row without `execution_env`. Set it explicitly to `"prod"` if production should continue executing. Versions that only check `enabled` ignore the new selector and can still claim the shared lease. Pause synchronization during mixed-version deployment if those workers are active. Keep `DIAGNOSIS_SCOPE_HOURLY` unset on earlier environment-variable-based workers.
