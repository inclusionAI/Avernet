# Signed rescue contract smoke

From `apps/evolverun/clawweb/public/modules/workflow`, with dependencies installed
in both workspaces and a Node version supported by both projects (including `node:sqlite`):

```sh
CLAWMIND_CHECKOUT=/absolute/path/to/trusted/ClawMind npm exec -- vitest run --config e2e/guardian-rsi/vitest.config.ts
```

This opt-in test requires the matching engine source and fails if the checkout is
missing. It runs that code in a child process with a temporary home and overlay
store. The business executor, Guardian proposal, bound-task state, chat notifications
and viewer permission lookup are fixtures. The controller, admission, Episode sender, signature verifier,
SQLite migrations, scoped statistics, experiment JSON export and detail routes are
real. The HTTP server binds loopback and the Ed25519 keypair is ephemeral.

The healthy-path test checks that one business failure earns one successful repair, that the
signed proposal and settlement are each counted once, that both reference the
right workflow, that the persisted scope is `run`, and that the export contains
no synthetic prompt or reasoning. Two failure cases restart a separate engine process with the same
outbox, without rerunning the business executor: a real unavailable repository (503) must produce
two new inserts on startup; a dropped HTTP response after the SQLite commit must produce two
idempotent acknowledgements, not two additional Episodes. Both cases check the public evidence
and an empty second drain. These are process-restart tests, not simulated host power loss.

The suite does not contact a deployed engine, perform
an online experiment, or measure a production recovery SLO.
