# Strategy SDK

## Context Boundary

```yaml
purpose: "The one plugin port a bot evolution strategy implements, plus the capability catalog, registration checks, conformance kit, and an in-process test platform."
provides:
  - EvolutionStrategy (run(ctx) -> RunSummary), StrategyContext and every capability part
  - Capability catalog (§2.3, §4): candidates@1, models@1, experience.sessions@1,
    experience.feedback@1, agents@1, evaluation.train@1, ledger.read@1
  - RunSummary, Candidate, Verdict, Operation, Budget, Message/Completion
  - StrategyRegistration, Runtime, AgentDefinition, RegisteredStrategy (§2.2)
  - ConformanceState/Status and run_conformance (§8.4)
  - In-memory author conformance fixtures
  - Capability errors: CapabilityNotGranted, BudgetExhausted, RunCancelled,
    UnknownAgentDefinition, StaleAttempt, UnknownCapability, InvalidCapabilityArguments,
    NoProviderForEngine, AgentDefinitionInvalid, VersionExists, StrategyNotFound
  - Reference strategies: IdentityHardening, CorrectionFixer (§11)
  - An in-process test platform (StaticRevision, LocalWorkspace, build_context, run_once)
consumes:
  - avernet_genome.patch_models   # GenomePatch, ops, text edits
  - avernet_genome.gene_paths  # canonical targets, matching, and Skill member path decoding
  - avernet_genome.text_diff   # unified_diff for to_patch()
  - avernet_genome.canonical      # canonicalize + sha256_digest (candidate id)
internal_dependencies: []
```

### Change impact

Authors implement `run(ctx)` against the SDK; local contexts and conformance checks are test fixtures, not a scheduler or a release catalog. The deployed profiles expose only their approved inputs and capabilities. Strategy plugins propose patches, never grant a verdict or move active. Evaluators run in separate, versioned images. See the [persona image](../../../../examples/image-strategies/persona-heading/) and [plugin release procedure](../../../../deploy/arca/README.md) for the executable contract.
