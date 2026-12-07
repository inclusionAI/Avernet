# BaaS architecture gates

Run `just test-arch` from the BaaS app. Read the [BaaS ADR index](../../docs/adr/README.md)
and [architecture constitution](../../../../docs/arch/arch.rules.md) for the
decisions behind the checks.

The tests define the enforced rules. The [frozen baseline](architecture-baseline.json)
records existing exceptions for absolute private imports, middleware imports,
source and function size, environment calls and missing behavioral Protocol
references. Protocol discovery checks references in test modules and mypy
checks implementation types. Review the actual assertions when changing a
Protocol contract.

[Maintaining the baseline](TECH-DEBT-CHECKLIST.md) explains how to retire
exceptions when repairing existing violations.
