# Thin knowledge search delivery

Status: implemented; local verification completed. Merge and host integration pending.

## Scope and acceptance

1. Add `POST /api/knowledge/spaces/{space_id}/knowledge-bases/{kb_id}/search`
   to the existing knowledge content delivery capability, targeting the existing
   provider KB search endpoint. This change targets `dev`.
2. Authenticate the caller and verify exact workspace/KB access before retrieval.
   A read-only member may search without Bot grants, enablement or management rights.
   Browser input cannot select the actor, tenant, upstream origin or diagnostics.
3. Validate a nonblank query and bounded supported search options. Omitted options
   must remain omitted; the provider owns retrieval defaults.
4. Keep result JSON bytes unchanged, including unknown fields, renamed result
   collections and nested values. Do not add a result DTO, response envelope,
   enrichment, field filtering or a local retrieval implementation.
5. Reuse the existing configured transport, request-scoped credentials, response
   limit and error/header handling. Do not add retries or persistent state.
6. Verify the HTTP-to-provider path, schema evolution, denial and error cases;
   validate the candidate in Simulator before opening a draft PR.

## Boundaries

Only the public backend capability, its tests and owning documentation change.
No frontend view, provider endpoint, host configuration, database migration or
host gitlink change belongs to this PR. A host must consume the merged public
commit separately. JSON schema changes do not require backend response changes;
a different transport protocol or larger payload limit is a separate change.

## Implementation and verification

The existing synchronous catalog-detail delivery dependency runs in FastAPI's
worker pool; it verifies the exact scope before one async search request. No
new wiring or plugin is introduced. The durable capability contract is recorded
in the knowledge management README's Search content delivery section.

- Red witness: the new search HTTP test returned 404 before the endpoint existed.
- Locked-environment knowledge regression suite: 491 cases, including raw JSON
  formatting preservation and real repository-backed read-only scope admission.
- Protocol/module-boundary architecture checks: 7 cases passed.
- Independent Standards, Spec and Performance reviews: no confirmed P2+ findings.
- Simulator: the four changed runtime files were byte-identical to the pinned
  public base before patching; an incremental module image then matched all
  four candidate source hashes and the running Pod image ID. The existing host
  development-login adaptation was retained, not included in this public change.
- Native development login, scoped catalog preflight and search returned 200;
  returned bytes matched a direct native-provider request. The fixture was an
  existing owner-controlled empty KB, so this proves transport and authorization,
  not nonempty retrieval quality, indexing, ingestion or model quality.
- Anonymous access returned 401, nonmember 403, substituted scope/missing KB 404,
  and invalid query/diagnostic inputs 422. Response headers remained sanitized.
- No KB, document, membership, grant or job was created or changed for the final
  read-only acceptance. Existing background queues remained disabled. The host
  image/configuration was restored after validation.
- Result schema evolution is additionally covered with controlled upstream JSON
  fixtures; no production/pre-release deployment or frontend view was tested.

## CI follow-up

The first full Backend CI run found a missing endpoint-framework declaration,
not a provider response failure: the new route lacked registered happy/error
cases. The same coverage gate reproduced locally. Added framework-owned HTTP
cases using real DI/scope/service wiring and only a scripted external transport:
byte-preserving success, provider ACL denial, space-member denial before search,
and invalid query rejection. No baseline exemption or production change was made.
The focused framework/search regression selection passed 55 tests.
