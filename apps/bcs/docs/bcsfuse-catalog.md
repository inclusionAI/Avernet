# BCSFuse catalog integration

Select the catalog protocol for each BCS deployment:

```toml
[bcsfuse]
enabled = true
api_version = "v2"
url = "https://bcsfuse.example.com"
```

`api_version` accepts `v1` and `v2`; omission defaults to `v1`. Restart BCS
after changing it. `enabled = false` disables remote integration. The existing
credential reference and request timeout settings apply to both versions.

| Operation | v1 (existing deployments) | v2 (Card deployments) |
| --- | --- | --- |
| Register/update Agent | `POST /v1/workers/{id}/sync`, availability update | `PUT /api/v2/agent-cards/{id}` |
| Remove Agent | `DELETE /v1/workers/{id}` | `DELETE /api/v2/agent-cards/{id}` |
| Register/update/remove Group | No catalog publication | Same Card endpoints, `resource_type=group` |
| Bot search | Existing `POST /api/v1/recommend` | `POST /api/v2/search`, `resource_type=["agent"]` |
| Worker tags | Existing batch Worker query | Empty tags; no Worker API request |

The selector switches registration, deletion and discovery together. BCS never
falls back from a v2 HTTP error to a v1 endpoint. Existing local name-search
degradation remains available. The two remote catalogs are independent; this
setting does not migrate or dual-write their records.

The v2 adapter uses the Fuse search-core response
`items[].{id,name,summary,score,score_source}`. It maps IDs, scores and summaries
into BCS's existing discovery/actor response types, including the legacy
`context.recommend_response.recommendations` shape. The frontend and BCS API
paths/response fields are unchanged. Fuse owns relevance ordering; BCS retains
its local visibility/relationship checks. `recommend_min_score` applies to
`score_source=reranker`; RRF ranking scores use a different scale and are kept.

The agreed Card URL prefix is `/api/v2/agent-cards`. Deploy this mode with a
Fuse catalog application supporting the labels/filter contract below and
`/api/v2/search`. Group publication requires the generic Agent/Group Card
application; the TC-specific Card entry point currently accepts Agents only.
Card-only deployments use BCS's
local context fusion service, since their API has no legacy Group-fusion route.

## Published data

- Agent: BCS bot ID, control-plane display name, and the complete committed
  AgentCard business fields. At registration, update and refresh publication time,
  the sync worker re-reads the committed AgentCard and publishes it verbatim:
  `description`, `domains`, `skills` and `scopes` plus every other admitted Card
  field — `supportedInterfaces`, `capabilities`, input/output modes, security
  metadata and provider-supplied extensions — travels without a Fuse-specific
  allowlist. Only `name` keeps control-plane precedence: the Bot display name is
  published, falling back to the BCS bot ID when empty. The same capability
  projection still rebuilds `summary`, `domains`, `skills` and `scopes` in
  `bcs_bots.bot_info` on every Card write, so BCS-side reads and authorization
  are unchanged. Bots without a committed AgentCard keep the generic projection
  (name/summary/skills/domains/scopes). All three bot visibility values and all
  three user visibility values are synchronized.
  Human actors and deleted Agents are removed. BCS still enforces collaboration
  permission checks on search results, including allowing a private Agent that is
  already a friend.
- Group: the same HTTP Card as the public Gateway, including `documentationUrl`, plus
  `groupId`, `resource_type=group` and catalog labels. With `[group_publication]`
  enabled, normal public groups with `support_a2a=true`, an addressable ID and
  active record / active or completed lifecycle are eligible, including Chat.
  Disabling, privatizing or deleting a group withdraws it on the next notification.
- Agent publication sends the complete committed Card, so a listed Card field
  clears only when the committed Card itself carries the empty value.
  Group updates explicitly send empty descriptions and arrays when cleared,
  because Fuse recursively merges objects and preserves omitted fields. Runtime
  credentials, local context files and chat history are not part of the
  discovery projection.

### Group rollout and failure handling

Both resource types use the existing post-commit `CardChangeQueue`. The group
switch is authoritative in BCS; success of a management PATCH or DELETE is not a
Fuse acknowledgement. No startup scan, persistent queue, ownership ledger, admin
release or replay command is installed. A group snapshot read failure retries; it
never means DELETE. Even when `[group_publication].enabled=false`, a group notification still checks
and withdraws a proven local source on its configured v2 target; it never creates a
new card in this mode. Retain `public_base_url` until HTTP cards for that base have
been removed. Without a base only the known legacy LOCAL address proves ownership.
For Group cards the groupId and advertised interface must also match the local
legacy address or the configured public base;
object fields left over from a legacy group card require DELETE before PUT, since
Fuse merges objects recursively. No DB lock spans the HTTP call.

**One-time initialization of historical public groups.** SQLite 053 and MySQL
056 only add `bcs_groups.support_a2a` (`NOT NULL DEFAULT FALSE`). Neither
`bcs-admin db migrate` nor SQLite startup enables any groups. For each environment
upgrading from before the switch:

1. Pause group writes, including creation and administrator PATCHes. Apply the
   schema migration and review the candidate count with `SELECT COUNT(*) FROM
   bcs_groups WHERE env = ? AND group_kind = 'normal' AND visibility = 'public'
   AND support_a2a = 0`, binding the target environment.
2. Before reopening writes, run [the separate backfill SQL](../scripts/backfill_group_support_a2a.sql)
   **once** with the same bound `env`. In a SQL console without parameter binding,
   replace the single `?` with the reviewed, quoted environment name before executing.
   Verify the affected rows against the reviewed count and record completion in
   the rollout work order. Fresh databases need no
   backfill. Skip environments that already ran the original inline backfill
   (SQLite 052 or the earlier 053; MySQL 055 or the earlier 056). Their migration
   records are accepted unchanged; the script excludes these databases too.
3. Resume group writes. Do not repeat the blanket update afterward: a new group
   or an administrator's explicit opt-out is also `false`. If the cutover was
   missed, review individual historical IDs and use the management PATCH instead.

Use an exclusive catalog namespace and non-overlapping Agent/Group IDs. Reading the
source type can detect an existing conflict but is not a distributed CAS. Before
cutover, stop old LOCAL writers and verify provenance of historical IDs. The
manual backfill only sets local switches; it does not enqueue Fuse writes. To publish unchanged
historical rows, reissue a real group change and read the source card by ID. When
switching bases/targets, first disable and verify removal **on the old deployment**,
then re-enable on the new deployment. A card from another base is not auto-adopted. After a crash, exhausted retries or an ambiguous response, check
both BCS and Fuse; for a deleted group, an operator must remove the known leftover
ID after confirming its type/ownership. A delayed write may need another repair.

### Labels contract

Agent writes carry both current, committed control-plane visibility values:

```json
{
  "resource_type": "agent",
  "labels": {"visibility": ["private"], "user_visibility": ["protected"]},
  "card": {"name": "Billing", "description": "Invoices", "skills": []}
}
```

`labels` is a map of string keys to string arrays, suitable for additional
static classification tags without adding a top-level field for each category.
BCS owns and sends only these keys:

| Resource | Label | Values |
| --- | --- | --- |
| Agent | `visibility` | One of `public`, `protected`, `private` |
| Agent | `user_visibility` | One of `public`, `protected`, `private` |
| Group | `visibility` | `public` on every published Group |

The Card body has no duplicate visibility field. Groups have no
`user_visibility` label. `group_kind`, `record_status` and conversation status
determine publication eligibility locally; they are not labels. A Group's
`label` is its display name, not a classification label.

For `user_visibility`, `private` hides the Bot from user discovery, `public`
allows discovery and friendship applications, and `protected` still allows
discovery but restricts friendship applications to the configured organization
scope. `friend_ext.view_scope_user_friend_deps` and the bot-side organization
scope remain BCS friendship policy; they are not sent to Fuse. Pending approval
metadata likewise does not override committed visibility values. No department
field is required in Card registration, including for `protected`.

The agreed Fuse label update semantics preserve omitted keys, replace the
array of a supplied key, and remove an ordinary label when supplied as `[]`.
Required visibility labels cannot be removed. BCS sends the full current value
of both Agent visibility labels on every write, without clearing unrelated labels.

## Search parameters and defaults

BCS calls v1 `POST /api/v1/recommend` with `question`, `topK` and `min_score`,
without explicit filter parameters. Fuse v1 defaults restrict results to
`availability` in `public`/`protected` and `runtime_state=online`. V1 registers
private Agents too, but these defaults exclude them from semantic retrieval.
V1 `availability` corresponds to bot `visibility`; the user publication flow
maps to online/offline and does not retain the public/protected distinction.

The agreed v2 defaults apply to `/api/v2/search` and `/api/v2/recommend`:

| Parameter | When omitted | BCS search request |
| --- | --- | --- |
| `query` | Required, nonblank | Search text |
| `limit` | `5` | Requested candidate count, at least `1` |
| `filters` | `{}` | `{"resource_type":["agent"]}` |
| `filters.resource_type` | All resource types | Agents only |
| `filters["labels.visibility"]` | All visibility values, including private | Omitted |
| `filters["labels.user_visibility"]` | All visibility values | Omitted |
| Other label filters | Unrestricted on omitted keys | Omitted |

Within one filter key, values are ORed; different keys are ANDed. An explicit
empty array matches nothing. Omitting a key does not impose a public-only
default. Label filters use `labels.<key>` (for example, `labels.department`);
`resource_type` remains a separate filter key. These HTTP APIs currently serve BCN; external Spring/Sofa RPC entry
points apply their own discovery policy, without a caller visibility option.

BCS currently uses `/api/v2/search`. It retains self/friend/collaboration checks
on the returned candidates, without refilling after filtering. The legacy
`context.recommend_response` remains populated before these local checks;
no additional filtering is applied to that context in this change.

## Publication lifecycle

AgentCard management registration, update (including visibility-only writes),
explicit URL refresh and configuration notify through the same Core post-commit
hooks. Explicit refresh commits even for unchanged Card content; existing
background refresh no-ops remain no-write/no-notification operations. Embedding
hosts with independent A2A core instances must inject the same catalog port and
share its consumed queue with public bootstrap. Reusing public crates alone does
not inject that dependency.

The notification call site logs `agent_card.catalog_change_requested` with
available Bot/Provider/ref/revision identifiers. Actual Fuse PUT/DELETE operations
emit `fuse.card.write_started`, `fuse.card.write_succeeded` or
`fuse.card.write_failed` under `bcs_observation`. The summaries contain no complete
Card, credential or remote response body. A success includes the validated Fuse
acknowledgment; HTTP success alone is insufficient. Original trace/request IDs
are not carried by the identity-only queue; correlate via the resource ID and
time window without assuming a one-to-one mapping between mutations and attempts.
Agent publication does expose the complete stored A2A AgentCard JSON as the
catalog source, but additional Card fields remain descriptive data only; BCS
authorization, routing and credential behavior do not interpret them.


Successful core writes enqueue the resource identity after the storage commit.
The selected v2 lifecycle reads current BCS state immediately before each
publication. It coalesces repeated changes and serializes HTTP writes. Registration,
profile/capability changes, bot visibility changes, user-visibility-only patches,
deletion and Group mutations all use these existing change events. Agent
visibility changes send PUT; a Group becoming private or being deleted sends
DELETE. Fuse's accepted response confirms saving; indexing
and search visibility are asynchronous.

Like v1, the instance handling the change publishes asynchronously, without
master election or startup/master-acquisition scans. Each change gets at most
10 attempts, using `sync_retry_base_ms` exponential backoff capped at 8 seconds.
Exhaustion is logged; a subsequent change starts a new attempt budget. Every
attempt re-reads current state, so a retry after deletion sends DELETE instead
of replaying a stale PUT. Read failures are retried rather than treated as deletion.

Each drain takes at most 100 identities and permits one HTTP request in flight.
Each Agent attempt reads one control-plane row by bot ID and environment
(`LIMIT 1`), including both visibility fields. Each Group attempt uses one
indexed Group/labels snapshot query (`LIMIT 1`), with no participant or
definition reads. There are no page/count
queries or lease checks, and no database lock spans an HTTP request. When the group entry is enabled,
writers also read the source card before writing; the writer credential needs source
GET permission. A legacy replacement adds a DELETE and a fresh group read before
PUT. A newly committed change starts a new attempt budget.

Pending identities are held in process memory. Failed or interrupted changes
can be republished operationally using the same Card ID. Switching an existing
deployment between independent catalogs requires an explicit initial migration
and reconciliation before routing discovery traffic to the destination.

## Validation

```sh
cargo test --manifest-path apps/bcs/Cargo.toml -p bcs-config-api -p bcs-fuse-client -p bcs-fusion
cargo test --manifest-path apps/bcs/Cargo.toml -p bcs --test integration_fuse_cards
```

The Singlebox `stories` suite also runs `scripts/e2e-test/fuse_cards_story.py`
against an isolated production BCS process configured for v2. It uses a local
HTTP catalog peer to verify Agent/Group publication, all visibility values,
private-friend search and the existing response shape, failed acknowledgements,
bounded retries, deletion during retry, and restart without backfill. The process
inherits `LLVM_PROFILE_FILE`, so these requests contribute to the existing E2E
coverage gate alongside the shared stack's v1 scenarios. Run it directly with:

```sh
python3 apps/bcs/scripts/e2e-test/fuse_cards_story.py --binary apps/bcs/target/debug/bcs
```

## Configured catalog metadata

See [configured catalog labels](catalog-labels.md) for the shared dictionary,
operation-specific omission table, atomic persistence and complete custom-plus-system
labels. Payload completeness does not prove downstream stale-key removal.

The caller coverage companion also runs `scripts/e2e-test/group_publication_story.py`
with the ordinary `bcs` and sibling `bcs-caller-e2e` binaries. It verifies the
registered HTTP card, real Gateway negotiation and all six SDK calls against the
same instrumented processes used for coverage (without a nested Cargo build).
