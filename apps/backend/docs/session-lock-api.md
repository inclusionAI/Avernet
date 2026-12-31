# Session lock error responses

The session lock acquire, release, steal, and info endpoints use the existing
`ApiResponse` envelope and HTTP 200 for business errors. Every request first
resolves the Bot address; if it cannot be resolved, these endpoints return
`success: false`, `error_code: 404`, and `data: null`. Previously this condition
returned business error code 500. The response must not be interpreted as a
successful lock operation.

All four operations then verify that the caller has effective collaborator
`MEMBER` permission on the Bot. A caller without that permission receives
`success: false`, `error_code: 403`, and `data: null`; the check applies before
any lock state is read or changed. This is distinct from lock contention:
`acquire` by a member while another user holds the lock returns `success: true`
with `acquired: false` and no lock. Release by a non-holder without `force`
continues to use business code 403.

Other exceptions that reach the HTTP handler continue to use business code 500.
The check does not remove historical lock records or stop clients from sending
requests for deleted Bots. Clients that branch on `error_code` should handle
membership denial and the not-found code. HTTP status and response shape are
unchanged.
