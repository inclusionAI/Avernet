# Retrieval provider contracts (v0.1)

Service API: `RetrievalService.retrieve(RetrievalRequest) -> SearchResult`.
Plugin API: `RetrievalIndex`, `EmbeddingProvider`, `Reranker`. Business applications
construct these providers at bootstrap.

| Provider | Input and output | Required behavior |
| --- | --- | --- |
| RetrievalIndex | query/vector, limit, attribute filters → ranked hits | Different filter fields AND; values within a field OR. Filter before top-k. An empty list of values for a filter matches nothing. IDs remain opaque. |
| EmbeddingProvider | text → vector | Dimension/model must match the stored index. HTTP/status/parse failures remain errors. Explicit configuration supplied by composition. |
| Reranker | query, candidate IDs and text, top-k → scored IDs | Preserve candidate identity; finite model scores. No business profile lookup or LLM answer synthesis. |

A catalog host can populate `CatalogSearchCommand.peer_ids` from a trusted
relationship lookup. Omission preserves ordinary field filtering. When supplied,
the index receives a typed `PeerVisibilityFilter`: common filters still apply to
all hits, requested public visibility matches any source, and requested protected
or private visibility requires a matching `source_id`. An empty peer set can
only return requested public items. Omitted visibility and unknown values grant
no access in scoped mode. The same predicate applies before the dense and lexical
limits and the fallback index page. Result and default candidate caches include
the peer set, and the catalog checks applied visibility after metadata hydration.
Hosts providing additional result policies use `request.filters_for(source_id)`
to validate each candidate before taking their limit. Business HTTP filters do
not populate the trusted peer set.

The default orchestration starts lexical recall independently of Embedding, fuses
ranked IDs with RRF, and optionally reranks the bounded candidate set. Index/model
failures raise `SearchUnavailable`; they are distinguishable from a successful
query with no matches. Model-specific scores are not interchangeable with RRF.

TC retains its own fragment aggregation and Worker/Profile policy. Its thin
adapters reexport shared value classes, load existing env configuration, preserve
TC diagnostics, and explicitly enable Worker-ID keyword priority. Generic sparse
retrieval does no such ID lookup. Provider conformance coverage lives in
`tests/test_provider_execution.py` and `tests/test_retrieval_pipeline.py`; TC and
OCB additionally run their existing compatibility/composition suites.

## Durable index documents

`IndexDocument` carries a storage-neutral `VectorPoint`, source revision, artifact
version, deletion marker and opaque auxiliary metadata. Business applications can supply Card/Profile conversion. The optional default
converter selects documented semantic fields; recovery always consumes saved
artifacts without calling converters or models. `SqlIndexDocuments` is an optional DB-API provider scoped by
explicit `environment` and `index_key`. Every restore/change/version read is scoped.
Provision production tables externally; SQLite helpers are for local execution.

`save_in_transaction` requires the caller to own a transaction and fence the
source revision/producer lease. It does not commit or provide a distributed lock.
A business repository must atomically publish its prepared marker and document,
including when a connection uses autocommit. JSON vectors are numeric and finite;
metadata is opaque to the provider. Logical deletion retains a replayable document.

`iter_batches` restores bounded ID pages; `iter_change_batches_since` provides an
inclusive timestamp fast path. Timestamp order alone does not imply transaction
commit order. Consumers must also reconcile `iter_versions` (ID/version pages)
and fetch only mismatches to catch late commits. Never physically remove tombstones
without a separately defined consumer recovery protocol.

`core.index_sync.apply_snapshot_pages` and `apply_change_pages` contain the batch
application used by both TC and Agent Search. A change checkpoint advances only
after the complete batch succeeds. TC retains its legacy SQL, locks and schedule;
new providers do not require migrating existing TC tables.

`load_vector_candidates(source_id, embedding_key)` is the explicit exception to
generation-scoped reads: it returns nondeleted candidates across generations in
the same environment, newest first, for embedding reuse only. Doc IDs may repeat.
Consumers rerun conversion and match text hashes, model/dimension and valid vectors;
they must never restore or serve these candidates directly. Contract coverage is
in `tests/test_index_documents.py`; current source revisions still fence publication.

For new MySQL-compatible deployments, `gmt_create` and `gmt_modify` are
`TIMESTAMP(6)`, with database initialization and automatic modification time.
The SQL adapter projects modification time through `UNIX_TIMESTAMP` and binds
write/range values through `FROM_UNIXTIME`; the service-facing cursor remains
epoch seconds. Range predicates keep the indexed column unwrapped. SQLite retains
its existing numeric schema. Nonpositive initial replay checkpoints use a positive
fractional epoch before `FROM_UNIXTIME`, because MariaDB returns NULL at epoch
zero. The `vector` identifier is backtick-quoted in reads and writes for servers
that reserve VECTOR (MariaDB 11.7+); result keys and stored values are unchanged.
The optional `test_index_documents_mysql.py` suite runs against an isolated
MySQL-compatible database when `SEARCH_CORE_TEST_MYSQL_HOST`,
`SEARCH_CORE_TEST_MYSQL_DATABASE`, `SEARCH_CORE_TEST_MYSQL_USER` and
`SEARCH_CORE_TEST_MYSQL_PASSWORD` are set (`SEARCH_CORE_TEST_MYSQL_PORT` defaults
to 3306). It creates and drops only uniquely named fixture tables and requires
`mysql-connector-python`; use a test-only account and database, never production.
Deploy this adapter with its matching timestamp DDL;
existing numeric MySQL columns require an explicit data migration, not a direct
type change or merely rerunning `CREATE TABLE IF NOT EXISTS`.

`IndexDocument.filters` stores structured pre-filter labels separately from its
text/association payload. Applications choose the allowed fields during conversion;
the SQL provider only persists them. `to_index_point(filter_fields)` projects these
labels into the engine payload used by both dense and keyword retrieval. Configured
filter fields are removed from legacy payload before applying explicit filter values.
`None` / SQL NULL preserves legacy payload labels; `{}` means explicitly no labels.
Neither recovery nor filter-only changes require generating new vectors.

SQLite initialization adds the nullable column to existing local databases. MySQL
tables must receive the nullable `filters JSON` column before deploying the adapter.
Existing rows need no bulk rewrite. Applications must supply their legacy filter
field names when projecting explicitly cleared labels. TC's legacy provider, schema
and behavior are unchanged.

## Card management

- Service API: `search_core.api.cards.CardManagement`, consumed by
  `search_core.adapters.http.cards.create_card_router`.
- Storage Plugin API: `search_core.plugin_api.card_store.CardStore`, consumed by
  `search_core.core.card_management.CardManagementService`. `read_card` must not
  load vectors; `upsert` merges provided fields and commits before returning;
  `remove` is idempotent. Failures propagate. Versions remain internal.
  SQL source deletion uses a dedicated `is_deleted` column and never rewrites
  `card_json`. Catalog composition tombstones all Docs for the source across
  index keys in the same source transaction, bumping artifact versions/timestamps.
  Source-only composition has no Doc table to update. Leases and source revisions
  fence in-flight producers; a failed Doc update rolls back source deletion.
- Builder Plugin API: `search_core.plugin_api.card_documents.CardDocumentConverter`
  consumes an opaque source `CardSnapshot` and returns `CardProjection` (documents
  plus filter labels). Composition owns converter choice and version. Management
  never invokes the converter to decide whether a Card should exist.
- Public adapter: `search_core.providers.sql_cards.SqlCardRepository` accepts a
  DB-API connection factory; SQLite and MySQL placeholders are supported. It
  does not obtain secrets or initialize production schema on startup. The host
  owns connection and background-task lifecycle. `sqlite_card_repository(path)`
  initializes local source tables transactionally, without external services.
- Internal storage envelope: `search_core.catalog.cards.CardSnapshot` contains
  identity, opaque `source_card`, internal revision token, deletion marker and
  separate optional operations settings. Business JSON is not normalized. Hosts
  with historical normalized records can subclass the snapshot and override the
  repository decoder; public storage/write semantics remain shared.
- `CardRecord.preparation_key` carries the existing source-row error owner. Status
  exposes a source preparation error only when it belongs to the responding
  instance's index key; other generation failures are queried through build status.
- HTTP Card writes accept `card`, `labels` and optional `resource_type`; reads return
  the complete merged business object and system revision. Omitted labels preserve
  existing labels; supplied labels replace the complete map, including removing
  omitted keys. An empty map clears labels where host validation permits it. Optional internal
  operations settings are not accepted as an HTTP `search_config` field.
  Legacy adapters may pass internal `label_updates` to adjust individual keys on
  the latest snapshot inside conflict retries; HTTP Card writes do not expose it.
- `CardRecord.prepared` is an optional host artifact-cache value, carried through
  internal writes for compatibility. Public CRUD does not read an artifact table.
- Conformance: `tests/test_card_management.py` exercises the actual public router,
  service and SQLite adapter (including failures), with no OCB imports. The import
  boundary suite prevents public dependencies on either application. OCB runs its
  existing builder/index integration tests against the same contracts.

Affected consumer: OCB's Card management. No new routes or storage are selected
for TC; its existing startup remains unchanged. The wire paths, status codes,
business-field partial updates and SQL table layout are preserved. Label writers
submit the complete label set; legacy partial-label callers must be adapted. Public and host
packages must be released together at compatible revisions; extraction alone
is not deployment evidence.

## Optional catalog runtime

`bootstrap.catalog.create_catalog_search_app` explicitly assembles the public
preparation/synchronization and query flow. `catalog.updates.CardUpdates` owns
leases, source-revision checks, restoration, incremental reads and reconciliation;
`SqlCatalogRepository` publishes Doc groups and their source marker atomically.
The host supplies DB connections, model/index providers and authentication.
`application` holds optional Pydantic-backed policy models; `core` and `api`
remain framework-independent. No background activity starts at import time.

`DefaultCardDocumentConverter` returns one `CardProjection` containing `main`.
Applications replace it through the existing `CardDocumentConverter` contract:
`convert(snapshot)` returns text documents and explicitly allowed filter labels.
The runtime embeds/reuses vectors, publishes the complete group, retires removed
Docs, and groups retrieval by source ID. Converter `version` participates in the
configuration key; changing conversion behavior requires a new version or an
explicit repair/rebuild. OCB retains its historical version/key calculation.

The catalog factory accepts application-specific update, metadata and HTTP factories
for hosts that need legacy Card decoding, operational state or a different response
projection. These are ordinary injected callables, not a plugin registry.
Ranked and filtered empty-result candidates pass the same retrieval
request to metadata enrichment. A host can select a read scope from that request.
Scoped batch reads receive the IDs and scope; the default reader takes only IDs.
The scope participates in cache lookup and in-flight batch sharing. Card changes
still invalidate all cached projections of the affected ID.
`QdrantProcessProvider` and `VectorIndexLifecycleProvider` are public optional
providers; binary paths, process environment, schedules and internal SDK clients
remain the host's responsibility. Install the `scheduler` extra for the latter.

## Optional index statistics

`IndexStatistics.point_counts()` is a Plugin API capability implemented by
`QdrantRetrievalIndex` for Local and Server. Without an argument it returns
`vector_points` and `keyword_points`. With `point_counts(index_key)` it additionally
returns `vector_matching_points`, `vector_mismatched_points`,
`keyword_matching_points` and `keyword_mismatched_points`. The provider counts
payload matches and their complement using Qdrant exact filtered counts; totals
are their sums. Missing or different `index_key` values count as mismatched. It does not enumerate IDs or fetch vectors, and does not sum old
versions or other replicas. Errors propagate; unavailable storage is never zero.
The counts are observations, not a distributed snapshot or source Card count.
Existing `RetrievalIndex` implementations do not have to provide this capability.

The catalog HTTP composition requests it only for `/ready?include_counts=true`,
passing the effective instance index key through its bounded probe executor. Default readiness checks remain unchanged.
Provider conformance is exercised by `tests/test_qdrant_modes.py`; HTTP behavior
and normal readiness under count failures by `tests/test_public_catalog.py`.

### Card change discovery

`CardChangeSource.iter_changes(checkpoint, batch_size)` returns lightweight
`(ID/revision page, upper_checkpoint)` pairs including soft deletions. Pages are
keyset ordered by `(gmt_modify, agent_id)` within an environment. The first
nonempty query captures database time as the fixed upper bound for every page;
no application clock or OFFSET is used. An empty scan retains its checkpoint.
Consumers commit the upper checkpoint only after the whole iterator succeeds.
Equal timestamps are replayed inclusively and deduplicated by revision.

The SQL provider requires `(environment, gmt_modify, agent_id)` indexing. SQLite
initialization adds it; hosts provision the equivalent production index before
rollout. Preparation-only writes must retain `gmt_modify`. Every replica keeps
unfinished revisions independently of the cursor and retries with 5–60 second
backoff. New revisions reset backoff. Successful publication remains pending until
local index application succeeds. Restart discovers durable Cards from zero.

Full Card and Doc version checks default to 10 minutes, with stable instance-ID
hash offsets across the entire period. Startup restoration runs immediately.
Checks are serialized, read at most 1000 version records per SQL page and pause
10 ms between pages; full vectors are fetched only for stale groups. Failed
checks retry on the next ordinary poll. Each completed check schedules the next
future slot, never catches up missed slots. A DRM period change takes effect
without creating another worker. Late transactions behind a timestamp cursor
are repaired by these checks; incremental polling alone is not a strict delivery
latency guarantee. Tests: `test_card_incremental.py` and `test_catalog_startup.py`.


### Optional document mapping contracts

Hosts opt into `MappedCardManagement` and `MappedIndexBuildManagement` at HTTP
composition. Alipay and TC v2 enable them; unconfigured business conversion remains unchanged.
`config.document_mapping.DocumentMapping` validates templates and paths; it has no
business imports. `catalog.mapping.map_projection` applies rules to a business-supplied
projection. Partial mappings retain document keys and fragments; an explicit search
template produces one expression. `CardUpdates` owns pre-save validation and mapping
application, while the host owns default conversion and protected business filters.
`MappedCardIndexBuildService` shares build validation and mapping inheritance.
Hosts keep their source publisher and model selection in their composition roots.
An explicit search template may supply all text when the standard default
converter's text fields are absent. Its declared filters are still validated;
unmapped conversion and custom business converter validation remain unchanged.

`CardStore.upsert` optionally accepts `document_mapping` and `validate_mapping`.
The sentinel means preserve; null/empty clears; nonempty replaces that config key.
Other config keys must survive. The validator receives the complete merged
snapshot and config on every CAS attempt and returns warnings; a failure must
abort before writing. Saving Card/config is one transaction and one source
revision. Mapping-only updates advance revision and modified time so existing
change discovery sees them. Storage failures roll back both, and are never
reported as success. The service retains responsibility for business validation.

`IndexBuildConfig.document_mapping` is optional and immutable with its index key.
Absent mapping is omitted from serialized configs for historical compatibility.
Single-Card text overrides inherit unspecified templates; filter overrides may
only replace globally declared keys. Old-generation readers ignore override keys
not declared in that generation. They do not mutate saved overrides. The host
must pass the selected mapping to incremental preparation and explicit rebuilds.
Existing text/model/vector validity checks continue to control reuse.

Conformance: `test_document_mapping.py` covers syntax/rendering;
`test_card_management.py` covers atomic rollback and CAS retry. The Alipay suite
covers host opt-in, pre-save validation, global build/selection, mapping clearing,
operational metadata retention, Qdrant filtering and replica recovery. TC contracts
also cover Worker/Profile defaults, isolated named builds, model/dimension selection,
and restart/rollback without changing the original generation.

A catalog host can opt into a bounded empty-search fallback on the active keyword
collection. The reader scrolls one filtered page of up to five points without vectors and returns
distinct source IDs in point order. The application checks local eligibility,
loads Cards using the active metadata policy, and returns eligible Cards in page order up to the
smaller of the requested limit and five. It does not fetch another page. The
fallback is enabled by default under the legacy emergency policy and takes the
host's startup `request_retrieval_defaults` value on hosts that opted into
separate retrieval defaults. Set the corresponding
`empty_result_fallback_enabled` through `update_retrieval` (opt-in hosts) or
`retrieval.empty_result_fallback_enabled` in `emergencyConfig` (legacy hosts) to
false to return the empty result without reading a fallback page. A successful
fallback adds `default_candidates` and has no relevance
score on the host wire contract. Recommendation and all-off paths retain their
existing selection rules.
