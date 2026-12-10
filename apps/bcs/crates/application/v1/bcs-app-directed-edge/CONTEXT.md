# Directed edge application boundary

`DirectedEdgeManagement` implements `application::v1::DirectedEdgeService`.
It authenticates an active Provider through `ProviderCoreService`, supplies the
verified Provider ID to the injected `DirectedEdgeCoreService`, maps service
errors to application errors and records the application result.

Runtime dependencies are contracts (`bcs-service-api`), the edge-specific log
scope, `async-trait` and `tracing`. Concrete Core/store/DB implementations and HTTP
frameworks are forbidden here. Bootstrap chooses them; tests may compose them.

Request/trace IDs are diagnostic scope data, not required business operands.
Ambient subjects cannot authenticate a caller: the application clears ambient
attribution, authenticates the credential, and scopes the verified subject only
around the Core call. Failed authentication never reaches the repository and
logs no asserted Provider identity. The new in-workspace Rust request types no
longer contain log-only fields; REST URLs, authentication and responses are unchanged.

Tests in `tests/conformance_directed.rs` exercise real Provider authentication and Core
validation with a recording repo, including forged ambient identity and secret
redaction. Store conformance remains in `bcs-edge-permission-store`.
