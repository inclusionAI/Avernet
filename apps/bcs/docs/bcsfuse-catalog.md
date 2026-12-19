# BCSFuse catalog integration

Select the catalog protocol for each BCS deployment:

```toml
[bcsfuse]
enabled = true
api_version = "v2"
url = "https://bcsfuse.example.com"
```

BCS uses deployment-wide v2 for publication and discovery. Omission of
`api_version` defaults to `v2`; an enabled integration explicitly configured as
`v1` fails configuration validation. `enabled = false` disables remote
integration (including a dormant legacy `v1` value). Restart after changing
configuration. Credential references and request timeouts remain unchanged.

| Operation | v2 endpoint / behavior |
| --- | --- |
| Register/update Agent | `PUT /api/v2/agent-cards/{id}` |
| Remove Agent | `DELETE /api/v2/agent-cards/{id}` |
| Register/update/remove Group | Same Card endpoints, `resource_type=group` |
| Bot search | `POST /api/v2/search`, `resource_type=["agent"]` |
| Worker tags | Empty tags; no legacy Worker API request |

BCS never falls back to v1 on a v2 error and does not mix versions by Bot.
Existing local name-search degradation remains available. The two remote
catalogs are independent; this change does not migrate or dual-write their
records. Opt-in AgentCard generation and Provider backfill are described below.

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

## Opt-in profile AgentCard generation

`POST /providers/{provider_id}/bots` and `POST /admin/bots/onboard` accept
an optional strict boolean `a2a_supported` (default `false`). Omission or
`false` does not generate a Card or delete an existing one. Ordinary same-name
onboarding and capability/profile updates can still read generated Cards on
Bots without canonical Provider metadata; they do not repair affiliation or
rewrite the Card/revision. Card-name and Provider-parent identity protection
remain in force. On Provider
registration, an explicit `agent_card` or `agent_card_url` takes precedence:
the flag is ignored, and invalid explicit input does not fall back to generation.
Admin onboarding remains an existing-Bot operation, not a registration fallback.
Generated Card replacement uses the requested Bot identity and adds no display-name
uniqueness check; existing registration and restoration name checks are unchanged.
First attachment of an already initialized Plugin Bot
persists Provider membership while preserving its token and authority; no
Gateway binding is created. The existing attachment and profile/Card writes are
separate operations: a later profile failure returns an error, retains committed
membership, and can be retried without resetting authority.
Backend engine capability selection and `switch-bot` are outside this contract.

For an opted-in profile write, BCS rebuilds the Card each time, replacing any
existing Card and committing it atomically with the profile fields. Generation
uses the effective profile name and `summary` as Card `description`; missing/null
summary becomes `""`, and empty or whitespace descriptions are valid. Historical
backfill accepts both a JSON-object `bot_info` and one JSON-string wrapper around
that object, without rewriting the source. Malformed or deeper encodings fail.

Generated Cards use software `version="1.0.0"`, `capabilities.streaming=true`,
input/output modes `["text/plain"]` and `skills=[]`. Before any independently
configured BCS-interface policy, the template produces two ordered JSONRPC 1.0
interfaces. For Bot `default:39464` with the example template below:

```json
{
  "supportedInterfaces": [
    {"url":"https://runtime.example.com/a2a/agents/default%3A39464","protocolBinding":"JSONRPC","protocolVersion":"1.0"},
    {"url":"https://business.example.com/a2a/rpc","protocolBinding":"JSONRPC","protocolVersion":"1.0","tenant":"default:39464"}
  ]
}
```

The runtime interface has **no tenant**. Its `{bot_id}` segment is the complete
BCS `bot_uuid` encoded once as one path segment using the chat gateway's
encoder: ASCII letters, digits, `-`, `_` and `~` stay literal; all other UTF-8
bytes are percent-encoded (`:` becomes `%3A`, `.` becomes `%2E`, `%` becomes
`%25`). The business RPC `tenant` remains the unmodified UUID. Gateway matching
stays exact; it does not decode or normalize Card-supplied URLs.

Bootstrap reads only `agent-card-template-<env>.toml` beside the selected BCS
config. Suffixes are `local`, `dev`, `pre`, `prod` and `gray`, resolved as for
main-config overlays, including when given an explicit main file. Example:

```toml
bcn_url = "https://runtime.example.com/a2a/agents/{bot_id}"
baas_url = "https://business.example.com/a2a/rpc"
```

Both keys are required in a present file. `bcn_url` is a complete HTTP(S) URL
with exactly one `{bot_id}` placeholder occupying a whole path segment. Do not
include credentials, query or fragment. Bootstrap validates the template; Card
generation substitutes the encoded ID without adding a path prefix. `baas_url`
is the complete business endpoint and is used verbatim. Changing the template
does not change the chat gateway route; its exact-match requirement still applies.
A missing file or two empty strings disable template generation. Partial pairs,
malformed files, unknown keys, invalid URLs and non-not-found read errors fail
loading. There is no environment-variable interpolation, main-config template
section, implicit production URL or fallback to another file. Hosts
may explicitly supply the same pair in multiple environments. Public defaults
remain unconfigured. Without a template, generation requests fail; ordinary
profile writes and explicit Card registration do not require a template.

Generation and backfill neither write nor clear `catalog_labels`. Existing
values remain intact; readers expand SQL NULL to an empty object, while invalid
non-null values remain errors. State-only changes (`visibility`,
`user_visibility`, `status`) still enqueue Fuse synchronization without generating
a replacement Card.

## Provider-scoped historical backfill

`POST /providers/{provider_id}/bots:backfill` is a Provider Bot profile operation,
separate from explicit AgentCard registration/update. It uses Provider-admin
Bearer authentication and the existing V1 response envelope. Its JSON body is
`{"bot_ids":["default:39464"]}`: 1–1000 complete BCS UUIDs. The authenticated token
must belong to the path's `provider_id`; a mismatch returns HTTP 403 before any
Bot is read or written. The former
`/api/v1/collaboration/a2a/agents/agent-card:backfill` path is not registered.
Each target must be a live Bot
belonging to that Provider in the server environment. A nonempty
`bcs_bots.provider_id` remains authoritative. If it is SQL NULL, empty or
whitespace-only, an active `bcs_provider_bot_bindings` row for the same Bot and
environment may supply the Provider identity and reference. A nonempty stored
Bot reference must still match; contradictory metadata is not merged. Missing,
disabled, foreign-Provider or other-environment bindings never authorize backfill.

Canonical Plugin mode does not require a Gateway binding; Gateway mode does.
Binding-only historical rows may also have a null/empty delivery mode: backfill
accepts that legacy absence without persisting a mode or changing runtime
admission. Unknown nonempty modes remain rejected. The write rechecks the active
binding when it supplied affiliation, plus the exact raw nullable Bot Provider
and mode fields. Concurrent binding removal/reassignment or canonical metadata
changes fail the item rather than writing a Card using stale authority.
Existing Gateway-only single-Card management admission is unchanged.

Items are processed serially in input order, with 500 ms sleep after every ten
inputs, including failures and duplicate IDs. There is no cross-replica limiter.
A 1000-item request therefore includes 50 seconds of sleep in addition to DB work;
configure client and ingress timeouts accordingly. No transaction is held during
sleep or downstream delivery.

Each successful item replaces only `agent_card`, increments its revision and
allows automatic database timestamps to update. It does not change `bot_info`,
name, labels, source URL, status, visibility, Provider identity or bindings.
A guarded update rejects concurrent profile/revision/Provider/mode/lifecycle
changes rather than overwriting them. A failed item does not roll back earlier
commits, and a retry regenerates the Card again.

The response `data` contains `total`, `succeeded`, `failed`, and ordered `items`.
Each item has `bot_id`, `success`, and an error `code` only on failure. Results
report DB writes, not Fuse receipt or indexing. Successful writes notify the
existing consumed Card-change queue; Fuse publication remains asynchronous.

## Published data

- Agent: BCS bot ID, control-plane display name, and the complete committed
  AgentCard business fields. At registration, update and refresh publication time,
  the sync worker re-reads the committed AgentCard and publishes it verbatim:
  `description`, `domains`, `skills` and `scopes` plus every other admitted Card
  field — `supportedInterfaces`, `capabilities`, input/output modes, security
  metadata and provider-supplied extensions — travels without a Fuse-specific
  allowlist. Only `name` keeps control-plane precedence: the Bot display name is
  published, falling back to the BCS bot ID when empty. Native Card management writes retain their capability projection into
  `bcs_bots.bot_info`. Opt-in profile generation instead uses the normal
  profile as source, while historical backfill changes only the Card and its
  revision: it never rewrites `bot_info`, labels, source URL or bindings. Bots without a committed AgentCard keep the generic projection
  (name/summary/skills/domains/scopes). All three bot visibility values and all
  three user visibility values are synchronized.
  Human actors and deleted Agents are removed. BCS still enforces collaboration
  permission checks on search results, including allowing a private Agent that is
  already a friend.
- Group: the stored Group Card template, with `groupId` added to the Card and
  `resource_type=group` / visibility labels supplied by the catalog adapter.
  Names, descriptions, skills, supported interfaces and extensions come from
  the Group store's template projection, not a second Fuse-specific builder.
  Only normal Manager–Worker and State Machine Groups with a template,
  `record_status=active` and `visibility=public` are published. Chat, DM,
  private Groups and Groups without templates are removed. Publishing does not change
  Group visibility or member visibility. Conversation completion does not
  remove a still-public Group resource.
- Agent publication sends the complete committed Card, so a listed Card field
  clears only when the committed Card itself carries the empty value.
  Group updates explicitly send empty descriptions and arrays when cleared,
  because Fuse recursively merges objects and preserves omitted fields. Runtime
  credentials, local context files and chat history are not part of the
  discovery projection.

### Group template ownership

`bcs-group-store` owns `bcs_group_agent_cards.card_template`. Creation/upsert,
renaming and patches containing `label` or `context` maintain it in the same
transaction as the Group. This includes eventful mutations. Both the Card
description and the `group.execute` skill description use the Group's
`context` (the collaboration goal/background), or `""` when absent/cleared.
Names use `label`, falling back to the Group ID when absent/empty. Changes to
these display fields preserve other template interfaces and extensions.

`GroupRepoPort::read_card_snapshot` and `GroupCoreService::read_card_snapshot`
return one current Group/template snapshot. SQL uses one environment-scoped
LEFT JOIN with at most one row and bypasses the ordinary Group cache; Memory
holds the Group and template read locks together. Read/decode failures are
errors, not absent Groups. An absent template remains explicit and is never
generated as a side effect of reading or publication.

For templates stored before the context-description rule, the read projection
refreshes name/description from the same Group snapshot while preserving the
stored template's remaining fields. It does not write back; the next upsert,
name patch or context patch persists the new display values. There is no
database migration or deployment-wide backfill. Existing remote Chat Cards
are removed on their next change notification; no startup sweep is added.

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
indexed Group/template snapshot query (`LIMIT 1`), with no participant or
definition reads. There are no page/count
queries or lease checks, and no database lock spans an HTTP request. A failing
Agent or Group change therefore costs at most 10 single-row reads and 10 HTTP attempts;
newly committed changes may legitimately start another budget.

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
