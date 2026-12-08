# avernet-genome-contracts

Python 3.12 package `avernet_genome` (`1.0.0`): shared Genome DTOs, patch types,
canonicalization/content hashing, logical paths and strict text edits.
Used by Backend and the isolated Evolution worker; no transport, environment,
registry storage, Engine filesystem, publication or promotion policy lives here.

## Context Boundary

```yaml
purpose: Share versioned pure Genome data contracts without coupling Evolution to Backend internals.
provides:
  - BotRef
  - GenomeSpec
  - GenomePatch
  - MutationSelector
  - FrozenMutationScope
  - resolve_scope
  - mutation_problems
  - canonicalize
  - revision_id
  - sha256_digest
consumes: []
internal_dependencies: []
```

### Change impact

Backend and the execution SDK share the canonical JSON/hash rules, GenomeSpec, patch operations and logical mutation paths. Preserve existing revision IDs and verify the packaged schemas and deterministic vectors under `src/avernet_genome/contract/` when changing them.

Storage is **not** a shared contract: `acm-tree-v1` encoding/decoding, tree digest construction, storage limits, audit rows and revision persistence stay in Backend. Sandboxes receive only the selected content, not stored tree blobs. See the [Backend wire regression](../../apps/backend/tests/community/contracts/test_genome_content_wire.py).

## Update-only mutation authorization

`mutation_scope.py` owns pure `MutationSelector` / `FrozenMutationScope` DTOs,
`resolve_scope` and `mutation_problems`, used by Backend and the execution SDK. A selector names
raw Persona filenames or raw Skill names (`include: "all"` or a nonempty list,
optional `exclude`, `operations: ["update"]`); Skill selectors require
`origin: "local"`. It does not select SkillSet, Center or repository Skills.

Resolution intersects the strategy capability, Binding request, existing parent
inventory, parent and platform mutable policy, pins, and any legacy
`allowed_genes` ceiling. It emits concrete canonical paths and retained pins.
A frozen empty scope grants nothing; `None` is the historical path-only contract,
not an empty grant. Scope metadata is outside Genome revision and patch hashes.

Validation checks actual operations and **every** `skill.update` member, not only
the package root. Backend additionally supplies the parent spec to enforce
existing/local ownership independently. This package neither authenticates the
caller nor persists authorization; the Backend Run service freezes the scope, and the Genome registry enforces it.
See the [Backend Run contract](../../apps/backend/src/agentclaw/community/core/evolution_runs/README.md).
