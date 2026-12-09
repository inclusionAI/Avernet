# Connector control HTTP adapter

`connector_router` serves the Connector's peer route,
`POST /internal/bcn/connector/handoff`: a draining Connector offers one of its
command partitions to a peer Connector, which commits it through
`DistConnectorRuntimeService::accept_handoff`. The route calls only that
application service. The Worker routes (`/internal/bcn/worker/*`) are not
served here; they live in `bcs-dist-worker-http`.

Request bodies are bounded to 16 KiB. Host middleware binds both node and
incarnation and installs `Extension<Instance>`; missing identity returns 401.
Source and target are checked by the application/runtime. The host may
authenticate the exact instance or accept a declared instance on a listener
restricted to mutually trusted Connectors; a shared or public listener requires
instance authentication. The router requires an explicit mount and an instance
binding.

The external client is `HttpPeer::connector` in `bcs-dist-peer-client`. A
loopback integration test exercises its actual requests against this router.
Transport errors are not proof that the handoff was not committed.
