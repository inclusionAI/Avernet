# G2 ownership of Collet runtime supervision

## Record and scope

- Owner: Backend `core/task/context_collab`.
- Baseline: `74e2f4d8380bb4e9105543f67ab9876887937ea9`.
- Status: implemented and verified locally in the working tree; no PR, merge,
  enterprise integration or deployment is asserted.
- Superseded (2026-12-25): the creation window referenced by item 5 was widened
  from the 12-hour value in force at this baseline to seven days (168 hours) by
  [PR #5672](https://github.com/inclusionAI/Avernet/pull/5672); the remaining
  items stay the historical record of the G2 ownership move.
- Intent: align the existing runtime supervisor with G2 reliability/liveness
  ownership, without adding another supervisor or changing recovery behavior.
- Authority: [architecture constitution](../../../../docs/arch/arch.rules.md),
  [collaboration boundary](../../src/agentclaw/community/core/task/context_collab/README.md)
  and the [harness contract](../../src/agentclaw/community/core/task/context_collab/g2_keep_reliable_live/harness/README.md).
  This is a local responsibility/layout refactor, not a new system-wide ADR or
  a claim of full ACCS conformance.

## Accepted implementation boundary

1. Move `context_collab/harness` to `g2_keep_reliable_live/harness` and update
   repository consumers, DI, module-boundary registration and documentation.
2. G2 owns the single supervision loop, bounded history retries, action priority,
   timing policy, deterministic intervention identity and delivery uncertainty.
3. L6 keeps the SQL adapter: authoritative current execution/activity/route reads,
   transactionally revalidated claims and append-only results. Candidate reads,
   locked reservations and final checks reuse the same pure G2 rules.
4. Product/L5 services alone adjudicate feedback and commit/dispatch successors.
   Do not bypass planner, budget, authorization, CAS, stop or review gates.
5. Preserve every threshold, the original 12-hour creation window, strict
   dispatch-age grace, human-activity behavior and the existing v1 hash bytes.
   No HTTP/Service API signature, table, event schema or database migration changes.
6. Internal Python import paths change; all known repository consumers migrate.
   External hosts importing the old internal path must update their imports;
   external host consumers and runtime integration are not verified here.

## Acceptance and validation

- Pure policy tests pin strict boundaries, the two clocks and unchanged identity
  bytes, including Unicode serialization and all identity axes.
- Existing SQL/DI tests retain replica/restart deduplication, unknown-delivery
  fencing, trusted system identity, route selection and concurrent-change fences.
- Additional SQL tests preserve the new-human-epoch behavior and a full
  30-minute grace for a dispatched successor after an earlier intervention.
- Architecture checks keep G2 free of concrete L6/SQL implementations and ensure
  policy/values do not acquire runtime or IO dependencies.
- Check affected source sizes, formatting/lint, navigation links and stale paths.

## Evidence and remaining gaps

- Before editing: 76 focused harness/activity tests passed.
- Post-change verification: completed below.
- Full backend CI, live provider behavior, enterprise integration and deployment
  are not covered by the baseline result.

## Durable knowledge

- [G2 responsibilities](../../src/agentclaw/community/core/task/context_collab/g2_keep_reliable_live/README.md).
- [G2 supervision and L6 adaptation](../../src/agentclaw/community/core/task/context_collab/g2_keep_reliable_live/harness/README.md#g2-supervision-and-l6-adaptation).
- [Product service boundary](../../src/agentclaw/community/core/task/context_collab/l6_products/product_profile_service/README.md).

## Final local verification (2026-12-04)

- Focused policy, SQL harness, activity and boundary checks: **113 passed**.
- Full architecture + context-collaboration core/repository regression:
  **2894 passed**, 45 warnings (existing deprecation/syntax warnings), using:

  ```bash
  DEPLOY_PROFILE=test uv run --no-sync pytest -q \
    tests/community/architecture \
    tests/community/core/task/context_collab \
    tests/community/repository/task/context_collab
  ```

- Separately compared **3360** combinations of status, dispatch age, human age
  and history-check mode against the baseline timing implementation: all agree.
- Frozen v1 claim digest and legacy-codec Unicode parity tests pass. Supervisor
  and scheduler logic match baseline apart from import relocation.
- Ruff passes for the other 13 affected/new Python files. Checking the touched
  `test_module_boundaries.py` also reports its pre-existing F401 (`textwrap`,
  line 24); baseline/current diagnostics were compared and are identical. No
  unrelated cleanup or lint suppression was added.
- All affected Python sources/tests remain below 1000 lines; whitespace checks
  pass, 19 added/relocated local documentation links resolve, and no Python
  consumer retains the old `context_collab.harness` import.
- The module-dependent map was regenerated by the architecture gate.
- Not run: full backend CI/coverage gate, live providers or enterprise-host
  integration. No commit, PR, merge or deployment was performed.
