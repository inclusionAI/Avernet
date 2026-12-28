# BCSFUSE agent guidance

Read the [app entry](README.md), applicable contracts and the [repository knowledge standard](../../docs/agents/knowledge-standard.md) before changing this app. Check the target revision and the closest applicable domain rules. Update affected flow, diagnostic and navigation knowledge with durable behavior or boundary changes.

For knowledge or architecture changes, read the [app knowledge standard](docs/agents/knowledge-standard.md), [architecture index](docs/arch/README.md), and [decision index](docs/adr/README.md).

## Simulator regression

For runtime changes, including shared `packages/search-core` changes, run the
[BCSFuse Simulator cases](tests/e2e/FEATURE-MAP.md) alongside shared smoke tests.
From the repository root, point `SIM_BCSFUSE_URL` at a disposable instance and run
`uv run --project apps/backend python -m pytest --confcutdir=apps/bcsfuse/tests/e2e/simulator apps/bcsfuse/tests/e2e/simulator -v`.
Skipped cases provide no runtime evidence. Register disposable workers for cleanup
before syncing them. After editing case metadata, run `python3 tests/e2e/cli.py sync-map`.
