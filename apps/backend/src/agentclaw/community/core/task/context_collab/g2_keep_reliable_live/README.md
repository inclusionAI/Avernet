# G2: Keep Reliable and Live

Owner: Backend `core/task/context_collab/g2_keep_reliable_live`.
G2 is a cross-cutting reliability and liveness concern, not a replacement for
L4 facts, L5 execution decisions or L6 product authority.

## Responsibilities and contracts

- [Optimistic version checks](reliability.py): `ensure_expected_version` is a
  stateless, IO-free guard reused by write paths.
- [Collet runtime supervision](harness/README.md): one lifecycle-managed sidecar
  detects stalled or missing-work Product executions and requests recovery through
  the existing Product contract. G2 owns the recovery policy, intervention identity,
  bounded history retries and delivery-uncertainty handling.
- L6 supplies the product-fact/SQL adapter for G2's repository port, including
  locked revalidation and durable claims/results. DI chooses and assembles it.
  G2 does not import a concrete Product service, ORM models or SQL repositories.
- Existing Product/L5 services retain all transition, successor, dispatch, stop
  and acceptance authority. Recovery requests are not execution facts.

See the [collaboration boundary](../README.md) for adjacent layer ownership and
the [harness contract](harness/README.md) for thresholds, human activity, races,
verification and limitations. This local package layout expresses the governance
responsibility; it does not claim full ACCS conformance.
