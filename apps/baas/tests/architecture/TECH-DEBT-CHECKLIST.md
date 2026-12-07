# Maintaining BaaS architecture exceptions

Run `just test-arch` before changing an allowance. The failure names the rule
and the exact import, call, Protocol, file or function in violation.

- Refactor new violations behind the owning boundary. The
  [frozen baseline](architecture-baseline.json) records existing debt.
- Remove resolved entries in the same change. Size entries allow incremental
  reductions above the threshold. Tighten the recorded ceiling when reducing
  a known oversized file or function.
- The private import in the byte-ported file-transfer implementation preserves
  its upstream source identity. Coordinate changes to that import with the
  upstream implementation and the byte-identity check.
- For architecture work outside these gates, use the [ADR index](../../docs/adr/README.md)
  to identify the owner and applicable decision before changing the policy.
