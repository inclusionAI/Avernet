# Knowledge management

This module enriches a bounded provider catalog/grant page with public workspace
and Bot metadata. It does not store knowledge assets, canonical ACLs or grants.
Bot enablement remains owned by the existing bot_knowledge module.

The configured space_tenant identifies the current public space dataset; because
legacy spaces are not tenant-column scoped, reads outside that configured tenant
fail before SQL. Grant platform/environment and composite Bot identity are checked
before enrichment. Compatibility wire names such as kgbase_status describe the
existing browser contract, not a vendor-specific engine dependency.

## Context Boundary

```yaml
purpose: Provider-neutral workspace knowledge management and bounded display aggregation.
provides:
  - KnowledgeAutoAuthorizationServiceProtocol
  - KnowledgeAutoAuthorizationService
  - KnowledgeAutomationExecutor
  - KnowledgeManagementService
  - ConversationKnowledgeService
  - KnowledgeSourceRepository
  - KnowledgeManagementConfig
consumes:
  - KnowledgeCatalog
  - DatabasePlugin
  - SpaceKnowledgeSync
  - CollaboratorServiceProtocol
  - HumanBotFriendshipServiceProtocol
internal_dependencies:
  - agentclaw.community.core.knowledge_management
  - agentclaw.community.core.repository.protocols
  - agentclaw.community.core.ports
  - agentclaw.community.core.bot_knowledge
  - agentclaw.community.core.bot_chat
  - agentclaw.community.core.bot_collaborator
  - agentclaw.community.core.spaces
  - agentclaw.community.plugin_api
  - agentclaw.community.kernel
  - agentclaw.community.utils
```

### Change impact
Management browser clients and external knowledge providers consume this contract.
Configuration is disabled by default. Providers retain native authorization,
content construction and schedule execution. No schema or publication change.

## Legacy personal Bot ownership

Candidate pages and composite Bot/Owner lookups accept historical Bots whose
`space_id` is NULL only in their Owner's existing, undeleted PERSONAL space in
the same environment. Explicit space assignments are unchanged. Team spaces
and other Owners' personal spaces never inherit NULL Bots. The two disjoint
SQL branches each apply seek, keyword, tenant and LIMIT filters before a bounded
merge (at most twice the page size plus two). A point lookup determines whether
the target is PERSONAL; Team pages retain their single Bot query. This avoids
wide OR scans and does not depend on database UNION LIMIT pushdown. No Bot is
moved and no space is created during reads.
Grant-state, grant writes and authorized-Bot display use this same lookup.


## Conversation-only references

`GET /api/knowledge/bots/{bot_id}/conversation-knowledge-bases` accepts the
composite `owner_id`, an opaque integer `cursor` (initially 0), and `limit` 1–20.
The authenticated actor must have native conversation access: owner, public Bot,
native MEMBER permission, or an accepted Human-to-Bot friendship verified by the
existing friendship service. Dependency failures deny access. A browser page or
client-supplied actor identity is never admission evidence.

The response is `{"items":[{"kb_id":"...","name":"..."}],"next_cursor":null}`.
Only currently granted, enabled and ready knowledge is projected. Grant pages,
selection reads and metadata batches are bounded; filtered pages may be empty
with a non-null cursor. Clients must follow that cursor rather than mistake an
empty page for completion. No per-KB transport fan-out or full-list scan is used.

After admission and supported-Bot validation, one indexed existence query checks
for local enabled selections under the exact tenant/environment/Bot PK/space.
When none exist (including first use or all selections disabled), return an empty
terminal page without contacting the provider or creating its tenant. This also
applies to legacy personal Bots resolved from NULL space IDs. Any enabled row
retains the existing provider grant/metadata checks and their errors; no provider
404, denial or dependency failure is converted to an empty result. Existence-read
failures also propagate rather than being treated as absence.

Bot sharing does not require the chatting actor to hold a direct KB viewer ACL.
After conversation admission, provider metadata is resolved using the trusted Bot
Owner, and only reference IDs/names are returned. This never grants direct KB
asset, original-file, management or Editor access; existing management routes
retain their original checks. ACLs, grants and enablement rows are never mutated.

Both Bot GET URLs now accept `runtime_stage=draft|verify|online` (default draft).
Personal draft responses retain their exact original fields. Service responses
with valid stage state also expose selection_status, publication_id and captured_at. The shared local
stage reader resolves native publications; draft uses enabled, verify uses the
publication observation, online uses online_enabled with exact version/workflow
provenance. Valid non-draft items have a boolean enabled and revision=null
(read-only). Missing/corrupt stage data or optional stage-store failures return
exactly {"items": [], "next_cursor": null} for both URLs: no unknown-state notice,
status metadata or underlying exception is exposed. This is not a disabled-state
write; existing permissions/invalid-input/provider errors are not swallowed. Service draft/verify additionally
require native Editor standing; online keeps native conversation admission.
Neither interface substitutes draft data for unknown historical state. Snapshots
are always intersected with current grants and conversation-ready metadata.
No new URL, runtime retrieval policy, ACL or native publish transaction is added.

## Authorization activity display snapshots

Grant writes forward a bounded `bot_name` from the existing scoped Bot display
read to the provider. The browser cannot set that display snapshot. Missing
metadata on retained-grant revocation sends an empty name; native authorization,
CAS revision and composite Bot/Owner identity are unchanged. The authenticated
actor stays separate from the target Owner. This adds no display lookup or
per-target I/O. Activity responses remain provider-owned and pass through the
content adapter without reconstructing historical names locally.

## Whole-book content delivery

The ordinary content router also exposes `yuque/books` (q/offset/limit) and
`yuque/book-imports` (list/start/detail/cancel/sync/sync-runs/auto-sync) under
the existing space/KB prefix. A start accepts exactly one positive `book_id`;
there is no document-subset or caller-selected execution target. The provider
must enforce native KB read/write ACLs and exact source/run ownership before
repair or mutations. The remote adapter uses one fixed KB-scoped upstream request
per operation; it does not enumerate documents, persist jobs or run a scheduler.

Catalog search precedes pagination upstream. Import-list `next_offset` counts
examined source rows, so sparse/empty pages may have a continuation. Task
acceptance is not completion; preserve partial, capped, empty-skip and blocked
calendar semantics. Whole-book operations must not widen preexisting subtree
sources. Calendar writes retain the existing version CAS and do not imply an
enabled platform worker. Existing single-document routes remain unchanged.

The book catalog additionally accepts optional `source=personal|team`; omission
preserves the existing combined catalog. `sources?exclude_book_documents=true`
opts into a provider-side filtered page with matching totals. The default source
list is unchanged. Book list/detail responses pass through the provider's
persisted `current_run` progress; the BFF never repairs or guesses task state.

`DELETE yuque/book-imports/{source_id}` sends one fixed provider request. `202`
means the provider durably accepted asynchronous removal, not that child cleanup
finished. `GET yuque/book-imports/{source_id}/deletion` reads its progress after
the connector disappears from the active list. The provider disables scheduling,
fences old work, preserves independent document participation, and owns child
cleanup, recovery and terminal results. No document fan-out, mutation retries,
local task records or scheduler are added to this adapter. Neither operation
deletes the original remote book or its documents. Native authorization and
failures are preserved; accepted deletion is never projected as completed.


## Knowledge-base deletion forwarding

`DELETE /api/knowledge/spaces/{space_id}/knowledge-bases/{kb_id}` forwards one
provider deletion request. The default requests a configurable cancellable grace
period; `?immediate=true` skips that period on an active KB. A pending KB must
first cancel deletion before requesting immediate deletion. A successful response is durable
acceptance, not confirmation that physical resources have been reclaimed.
`POST .../{kb_id}/cancel-delete` asks the provider to cancel before its deadline.
Both reuse authentication, local space membership and native provider Owner/KB
checks. No active catalog/registry read is required before cancellation: pending
KBs remain readable for human management under their existing native ACL,
without making them available to Bot or retrieval consumption. The adapter preserves native statuses,
opaque KB identities, deadline, warnings and cleanup state. It adds no scheduler,
worker, table, automatic retry, restore policy or frontend UI. Protected default
KBs and expired/deleted cancellation remain provider-denied; the adapter does not
weaken those rules.


### Management-list lifecycle metadata

`GET /api/knowledge/spaces/{space_id}/knowledge-bases` forwards the provider's
management page, including `active` and `pending_delete` knowledge bases within
the existing space membership and native ACL visibility. Both `items` and
`knowledge_bases` expose the same optional provider fields:

- `status`: `active` or `pending_delete`, independent of `kgbase_status`.
- `delete_at_ms`: the persisted epoch-millisecond deadline, or null when active.
- `can_cancel_delete`: the current actor's provider-owned cancellation capability.
- `can_delete`: the current actor's provider-owned deletion capability, based on
  native Owner and lifecycle rules; never inferred from `can_manage`.

`GET .../{kb_id}/catalog-detail` additionally forwards optional
`deletion_grace_period_seconds` (configured grace interval) and
`delete_preview_at_ms` (preview epoch-millisecond deadline). The preview is not
an accepted deletion or a persisted deadline; the DELETE response's
`delete_at_ms` remains authoritative. The detail's `can_delete` is preserved too.

Explicit false/null values and the cursor are preserved. An older provider that
omits these fields remains compatible; the adapter does not fabricate defaults,
filter lifecycle states, read a clock or infer cancellation from `can_manage`.
The provider owns Owner/deadline checks and excludes permanently deleted KBs.
Seeing pending management metadata does not grant content/retrieval/Bot access.
No extra provider request, local lifecycle state or database change is added.


### Opt-in Yuque catalog browsing

`GET .../yuque/books` additionally accepts `pagination=cursor` and optional
`cursor` (up to 4096 characters). Both are forwarded only when supplied. The
provider owns cursor authentication, source/query compatibility, page bounds and
`{items,next_cursor}` response semantics. The adapter never decodes the bookmark
or stores a query session. No total is synthesized. Clients must use the
provider continuation, including on a short or empty page.

Omitting the mode retains the existing q/source/offset/limit request unchanged.
Global name and URL search stays on that full-catalog path, not on a partially
loaded page. No import, synchronization, deletion or scheduler behavior changes.

### Unified source catalog

`GET /api/knowledge/spaces/{space_id}/knowledge-bases/{kb_id}/data-sources`
accepts `offset >= 0` (default 0) and `1 <= limit <= 100` (default 20).
After the existing login and space membership gates, `data_sources` forwards
one GET to the configured provider's fixed KB-scoped `/data-sources` path with
the prepared session. Native provider KB authorization remains authoritative.
The response is passed through unchanged: `{total, offset, limit, next_offset,
items}`. A document item has `kind=document` and nested `document`; a whole-book
item has `kind=yuque_book` and nested `book`. IDs are provider-owned opaque strings.
The provider owns ordering, filtering, totals and progress. The BFF does not merge
pages, enrich items, retry via legacy lists, or schedule work. Existing `/sources`
and `/yuque/book-imports` contracts are unchanged. Deploy provider support before
clients switch to this additive endpoint.

## Minimal automatic Bot authorization

Per-library policy switches are stored in existing common_config, default OFF.
Policy reads retain space membership and native provider read admission. Changing
the switch requires provider `can_manage`, an active library and the deployment
admission flag; it is not restricted to the original creator. `can_change` is
computed from one catalog-detail request, without a second creator-detail lookup.
GET/PUT response fields and frontend consumers are unchanged.
The existing queue carries an ON fill task and immutable source lifecycle tasks.
A single executor pages through current libraries/Bots in memory and invokes the
external grant port with native grant revisions. Each OFF-to-ON fill grants all
current space Bots, including prior false records; already-true grants are not
rewritten. First enablement uses the same rule. Fresh entry may also regrant a
prior false. OFF retains actual grants. A completed fill does not periodically
reconcile manual revocations; reopening the switch requests another fill.

Manual grant APIs are unchanged. There is no manual-priority ledger, per-Bot lane,
command reservation, progress store, completion marker or dedicated replay tool.
Retries start from the beginning using existing Worker backoff/deadline. An entry
or ON fill still pending after a lost provider response can regrant over a manual revocation
made before its retry; continuous-membership manual priority is not guaranteed.
Current source checks skip stale entry/exit, not a FIFO or cross-service atomic
guarantee.
Normalizing a legacy NULL Bot to its Owner's existing personal-space ID is not
an entry: the source write emits no task, and retained normalization tasks have
no grant effect. Entry tasks skip a provider library reported as not found and
continue other libraries. On a source-space exit, the revoke loop likewise
tolerates `KNOWLEDGE_REMOTE_NOT_FOUND`: a space without a synchronized ECB
tenant has no provider-owned libraries to revoke, so the transition continues
with the destination space instead of remaining pending; every other remote
failure, access denial, conflict or transient failure still propagates to the
existing Worker retry. No local policy cleanup is inferred. See [automatic
authorization
tests](../../../../../tests/community/knowledge_management/test_auto_authorization.py).
Owner carryover creates the new subject's missing choice before revoking the old.

`bot_knowledge_lifecycle.capture_enabled` is the only deployment admission flag,
not the per-library switch. Production AutomationGrantAccess now delegates
native grant-state reads and grant/revoke writes to the current library Owner.
Existing provider metadata returns the Owner; an active local space member is
used only for metadata discovery, never as the grant actor. Owner metadata is
resolved once per library/fill attempt (paged exit catalogs already include it),
not once per Bot. A retry resolves it again, so a transferred library does not
keep using its creator or the policy setter. No Owner login cookie is required.
Service-caller authentication is outside this feature's approved scope; this
adapter does not claim to authenticate a supplied staff number.
No runtime permission change or new schema. ON/OFF emits no activity; actual
Provider grant/revoke activity remains native. The common-config operator API is
an operational escape hatch, not the product switch API and does not enqueue fill.

Existing Bot HTTP entry points retain their original synchronous service calls;
automatic authorization adds only transactional queue capture beneath them.
Threadpool migration is outside this feature. The source INSERT still runs in
that original request execution context; it is not an event-loop responsiveness
guarantee. Remote grant work stays on the existing off-loop TaskWorker.

## Search content delivery

`POST /api/knowledge/spaces/{space_id}/knowledge-bases/{kb_id}/search`
uses the existing authenticated content capability. A catalog-detail preflight
checks the exact space/KB relationship and native read access before retrieval;
its synchronous I/O runs in FastAPI's worker pool. Read access is sufficient:
management rights, Bot grants and Bot enablement are not required.

The request requires a nonblank `query` (at most 4096 characters). Optional
`top_k` budgets (topic/segment/fact, each 1–100), `mode` (cascade/segment_only),
`hybrid_retrieval`, `entity_bridge`, `rerank`, `direct_fact_retrieval`,
`evidence_set_selector` and `query_decomposition` are validated. Omitted options
stay omitted so provider defaults remain authoritative. Actor, tenant, upstream
URL and evaluation diagnostics are not browser inputs.

The provider adapter posts once to its fixed KB search path using the existing
request-scoped credentials. Result JSON bytes pass through without a response
DTO, field filtering, renaming, enrichment or envelope. The provider owns result
schema evolution; browser consumers adapt to breaking field changes. Existing
JSON object/array validation, 2 MiB response cap, HTTP timeout, sanitized headers
and error translation remain unchanged. This does not add streaming, automatic
retries, persistence, configuration, a new provider/plugin or a frontend view.

Verification: `tests/community/knowledge_management/test_search_http.py` covers
schema evolution, authenticated forwarding, scope/ACL refusal, request validation
and upstream error compatibility through the real content adapters.

### Suggested queries

Under the same space/KB prefix, `GET /suggested-queries` reads the provider's
cached `{questions, stale}` without scheduling work. A separate, parameterless
`POST /suggested-queries/refresh` requests asynchronous refresh; `202` with
`{accepted}` reports admission only. Both require the same membership, exact
catalog detail and scoped session as search. Pending deletion disables both.
The browser adapter accepts only `200` for reads and `202` for refresh. It
projects only the fields above (string array and strict booleans), preserving
an optional `data` envelope with optional `success: true`. Unexpected success
statuses, failed envelopes and schema violations return a sanitized `502`;
native 4xx errors and transport error mapping are unchanged. The adapter does
not cache, generate, retry or poll. See the [HTTP contract tests](../../../../../tests/community/knowledge_management/test_suggested_queries_http.py).
