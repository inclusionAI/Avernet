# Tasks: Connector peer split

## Group A — port
- [ ] A1 Add `DistPeerPort { handoff }`; make `DistWorkerPeerPort: DistPeerPort { source_done }`; move the security doc (AC2).
- [ ] A2 `ConnectorPorts.peers: Arc<dyn DistPeerPort>`; `DirectA2aStores::connector` takes `Arc<dyn DistPeerPort>` (AC1).
- [ ] A3 Worker runtime/drain: confirm no change is needed (supertrait call on `dyn`).

## Group B — shared client
- [ ] B1 `git mv external-clients/bcs-dist-worker-client external-clients/bcs-dist-peer-client`; rename package; workspace `members`/deps.
- [ ] B2 `HttpPeer` (`worker`/`connector`) implementing `DistPeerPort`; `HttpWorkerPeer` wrapper implementing both traits; drop TODO (AC3).
- [ ] B3 Error codes `worker_peer_*` → `peer_*`; README.

## Group C — HTTP adapters
- [ ] C1 New `adapters/http/bcs-dist-connector-http`: `connector_router`, `connector_handoff`, copied `caller`; Cargo.toml; README; workspace entries (AC4).
- [ ] C2 Move the Connector round-trip test + `Connector` fake into it (AC5).
- [ ] C3 `bcs-dist-worker-http`: remove Connector route and TODO; module doc, README, tests and dev-deps updated (AC4, AC6).

## Group D — callers and tests
- [ ] D1 Test fakes: `assembly.rs`, connector `rig/mod.rs`, `direct_a2a_chain.rs`, worker `support/mod.rs`.
- [ ] D2 `services/bcs-dist-worker/README.md`; specs index entry.

## Group E — validation
- [ ] E1 `cargo check --workspace --all-targets`; `Cargo.lock` regenerated.
- [ ] E2 nextest on the named crates; both round-trip tests pass (AC5).
- [ ] E3 clippy `-D warnings`; leftover-name grep (AC6); 1,000-line check (AC7).
