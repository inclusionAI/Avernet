# A2A AgentCard fetcher

`bcs-a2a-card` fetches and validates public A2A AgentCards under the configured outbound URL policy. It owns no outbound A2A task/message transport clients; hosts inject HTTP delivery peers through `bcs-a2a-binding-api` and register custom bindings through `bcs_a2a_binding_api::registry()`.

`HttpA2aCardFetcher` enforces DNS/IP pinning, disables redirects and proxies, omits credentials, caps Card payloads at 1 MiB, and delegates declaration selection to [card selection](../../auxiliary/bcs-a2a-client-support/src/card.rs).
