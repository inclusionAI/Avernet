# A2A Bot Card management application

Provides `A2aBotManagement`, implementing `A2aBotManagementService`. Authenticates
Provider management before public Card access, checks active Bot affiliation,
validates local credential readiness, then commits a complete Card through the
core contract. URL and inline JSON sources share validation; Bot names always come from Card.name; omitted summaries default from Card descriptions. Only Card, nullable source URL and revision
are persisted. Refresh scans bounded URL-only pages with a process-local cursor;
failures preserve the last committed snapshot. Routes derive from current policy
and credentials from the trusted Provider binding, rather than saved metadata.

Consumes `ProviderCoreService`, `A2aBotCoreService`, `BotRegistryCoreService`
and `A2aCardPort`. SDK/network
types, persistence SQL and concrete implementations stay outside this crate.
Bootstrap injects the implementations. Configuration time is supplied by the
trusted caller. No environment reads or probe task execution occur here.

Provider-admin creation consumes `A2aProviderRegistrationCoreService` after
public Card validation. It never creates an ordinary webhook Bot first or
mutates persistence directly. Core repeats Provider admission after the fetch
and commits the existing ownership/Card composite atomically, recording the
Provider principal. A2A duplicates conflict. Explicit updates without an expected
revision retry local CAS conflicts at most three times; legacy supplied revisions retain
single-attempt CAS behavior. Omitted labels are preserved from the latest record on
each attempt, while explicit label objects replace the collection. Card fetches
are performed once outside the retry loop. Refreshes always retain internal CAS protection.
Registration wiring also requires `BotRegistryCoreService`. After the atomic
ownership/Card registration succeeds, URL and inline registrations apply an
explicit avatar Set or Clear through `update_avatar_existing`; Keep issues no
avatar write. This matches ordinary Provider registration: a missing live target
returns BotNotFound and persistence failures propagate, while the ownership/Card
registration remains committed. There is no rollback or automatic retry of
registration when this subsequent write fails. Each explicit transition adds
one short existing-only registry transaction: a one-row existence query and
a guarded one-row update. Keep adds no registry query or write; no network
wait spans the avatar transaction.

Name-based management uses the existing Provider slug as provider_name, with
`[a-z][a-z0-9_-]{0,63}` validation. Bot names are exact, case-sensitive Card.name
values (2–64 Unicode characters, no control characters or surrounding whitespace).
Name resolution does not grant chat permission: the existing asynchronous chat
admission use case authenticates and authorizes the caller after resolution.
Name-only registration currently rejects AgentPass modes without a trusted
external Agent identity mapping; it never invents an AgentPass identity from a UUID.
Legacy identity-aware registration remains available.

Anonymous Agent authentication requires both a permissive Card and explicitly
enabled deployment policy. Bearer requirements require an enabled credential;
unsupported requirements fail before admission. Provider management credentials
remain mandatory and are separate from Agent-call authentication.

Centralized conformance tests exercise authorization, configuration, refresh,
stale writes and unchanged route semantics against real Bot core/SQLite storage.
The injected Card fixture records network-port invocations. Listening HTTP
fetch behavior is tested independently by the outbound client crate.

Public target resolution validates the Provider/ref and active A2A Card/Provider Bot binding
before pinning the Provider slug. Missing or invalid targets never mutate Provider
metadata. The conditional pin still fences a concurrent Provider rename.

## Public management v0.1

`management` derives Provider identity from an authenticated Provider-admin token,
validates the anonymous-only full Card and delegates commits to core contracts.
Its five-field result contains the stable BCN bot_id but never runtime credentials.
Provider-ID and Provider-name registration retain their admission policies and expose
the stable Bot identity. Public get/update/refresh use only bot_id, never Card.name.
Updates fence the original Bot ID and Provider binding across the fetch, retry local
CAS conflicts at most three times without refetching, and cannot retarget a renamed/deleted Bot.
Refresh retains single-CAS protection against newer explicit updates. Unmounted name
management handlers and their Service API methods are removed. Provider chat resolves
provider_bot_ref, not mutable names. Public registration requires that ref and returns
it with bot_id; Card names may repeat. Reference recovery authenticates the Provider,
queries existing env/Provider/ref columns exactly, rechecks binding and returns zero
or one management result. Classification v2 contains optional mutable party, no agentId. It is
not registration upsert or history storage.
The Provider must already have an enabled static-bearer downlink identity mode;
AgentPass identity-aware admission stays on the existing registration entry.

Public Agent registration accepts BCN visibility (protected by default, or public/private). The typed policy is passed into atomic ownership/Card admission; Card updates preserve it unless explicitly supplied; refreshes never modify it. Card and visibility updates share one CAS-fenced transaction. Legacy registration retains protected visibility. This policy does not alter user_visibility or existing discovery, connection and invocation authorization; private is not an owner-only Human access mode.


## V1 A2A application facade

`v1::A2aApiService` implements `application::v1::a2a::A2aService` for
registration, Provider/ref ID recovery, Card read/update/refresh and Provider-name
registration. It reuses the existing Provider-admin management use cases and
translates their errors into safe ApplicationErrors, retaining machine codes.
Messages describe each management failure category and include allowlisted validation
reasons and schema field paths when available. Unknown diagnostics, submitted values,
credentials and internal exception details are excluded; HTTP status, machine codes
and the V1 envelope remain unchanged. Catalog label failures explain dictionary rules
without echoing submitted keys/values. Internal errors remain non-diagnostic in public
responses. Card admission, ownership, authorization
and persistence remain in the existing management application. The facade adds
no store calls, network implementation or cache, and has no Bot identity or
chat-run dependency. Legacy chat/run handling is unchanged.

`tests/conformance_a2a_v1.rs` covers all six management operations, Provider-admin
credential forwarding, Card source/visibility forwarding and machine errors.

## Configured catalog labels

The [BCS label contract](../../../docs/catalog-labels.md) owns dictionary,
omission, atomic persistence, refresh fencing and complete-publication semantics.
Service API 7.0.0 adds typed metadata and explicit preserve/replace commands;
external Rust consumers rebuild together. Labels are not raw Card or authorization
state. Bootstrap loads the independent policy file once; no environment overlay
or request can extend it. See the change validation record for actual test and
release evidence; local code is not a published or deployed revision.

Provider authentication and name resolution are read-only. Public/named registration,
updates and refresh validate Card capability projections before name reservation;
invalid owner/ref/target/Card inputs do not newly pin a mutable slug. Successful
get/find results validate their view before reservation; an empty find performs no
reservation. Updates pin at most once across CAS retries, while the store's slug
comparison fences concurrent renames. Store projection validation remains defense
in depth. No transaction spans Card fetching; a later DB/CAS failure is not a
rollback guarantee for the separate Provider reservation.

V1 typed management failures now report code/field/reason to the explicit
`bcs-observability::business_warning` scope before safe response conversion.
HTTP owns the original wire snapshot; the application never reconstructs it or
logs raw ServiceError Debug strings or credentials. Without a transport snapshot,
the diagnostic marks payload unavailable. No extra database/network calls occur.

## BCS interfaces in stored Cards

The [BCS published interface spec](../../../specs/2026-12-10-a2a-bcs-published-interface/spec.md)
owns the rules. Bootstrap builds one `BcsInterfacePolicy` from
`[a2a_card_bcs_interfaces]` and injects it into both the registration Core and
`A2aBotCore`; each Core normalizes the Card in memory before its existing single
write, so a stored Card always lists the `active` BCS interfaces first. This
application never edits `supportedInterfaces` itself. A no-op refresh compares the
stored Card with `normalize_card` of the fetched Card, so a business Card that
lacks the BCS interface does not bump the revision on every refresh.

`reconcile_card_bcs_interfaces` is the manual, Human-only reconcile behind
`POST /admin/a2a/card-bcs-interfaces:reconcile`. Each call reads one keyset page
(at most 100 Cards) and performs at most one revision-fenced write per changed
Card. That write changes only the Card document and revision, fenced by the
Provider binding and expected revision in one statement, so a visibility or status
change made after the page was read is kept. Conflicts, rows that cannot be decoded
and per-Card failures are counted, not retried. Rewrites notify the catalog queue like any other Card write.

The V1 register service's `ProviderRegistrationCore` takes the same policy, and
both Card fetchers skip BCS addresses when they select the delivery interface.

## Profile-generated Card backfill

`backfill_agent_cards` is a Provider-admin use case over existing live Bots.
Its required Provider ID must match the authenticated admin token before any
Bot snapshot is loaded; the HTTP entry is `POST /providers/{provider_id}/bots:backfill`.
This scope comparison adds no database query. It does not reuse registration-only slug/default-owner/static-bearer checks or
require a previously valid Card. The injected deployment template and the core's
protected profile snapshot generate a replacement document; a narrow store CAS
preserves raw bot_info, labels, URL, connection mode and all other business
fields. Every committed replacement increments revision and notifies the shared
catalog queue. Errors are per-item safe codes; processing remains sequential
with a pause after each ten items, outside transactions. The result describes
DB commits only. Explicit Card registration remains a separate source path and
has priority over the optional profile-generation flag.

Legacy backfill affiliation is resolved by the repository: empty canonical
Provider ID may use a same-environment active binding, but conflicting nonempty
metadata cannot authorize the request. The authenticated Provider remains the
scope for every item. Binding changes and raw nullable affiliation/mode changes
are CAS-fenced; no metadata repair is performed. Native management and runtime
admission policies are unchanged.
