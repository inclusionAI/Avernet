# Strategy SDK

## Context Boundary

```yaml
purpose: "The one plugin port a bot evolution strategy implements, plus the capability catalog, registration checks, conformance kit, and an in-process test platform."
provides:
  - EvolutionStrategy (run(ctx) -> RunSummary), StrategyContext and every capability part
  - Capability catalog (§2.3, §4): candidates@1, models@1, experience.sessions@1,
    experience.feedback@1, experience.candidates@1, experience.tasks@1, dataset.files@1, agents@1, evaluation.train@1, evaluation.feedback@1, ledger.read@1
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

### Reading a versioned dataset

Declare `"dataset.files@1": {}` in the bundle's `needs` and bind a ready
dataset version when submitting the repository run. The SDK checks the frozen
index and file inventory. It exposes paths relative to the selected source
directory. The plugin owns parsing, validation and evidence selection.

```python
for path in await ctx.dataset.list_files():
    if path.endswith(".md"):
        report = (await ctx.dataset.read_file(path)).decode("utf-8")
```

The task adapter remains available through `experience.tasks@1`. It loads
older task indexes or derives tasks from a file snapshot when `list_tasks()`
is called. No Git credentials are needed by either plugin.

### Using one evaluation as feedback

Declare `"evaluation.feedback@1": {}` in `strategy.json` under `needs`.
The next run may bind one completed evaluation. For the first run, leave
`feedback` out. Feedback and training have independent grants.

```python
import json

brief = await ctx.evaluation.root_causes()
if brief and brief["groups"]:
    # Include only this bounded JSON as untrusted observations in a model prompt.
    evidence = json.dumps(brief, ensure_ascii=False, separators=(",", ":"))
    sample = brief["groups"][0]["examples"][0]["case_id"]
    case = await ctx.evaluation.get_case(sample)  # optional drill-down
```

The brief covers the bound candidate alone. It groups failures and unscored
cases separately. A group includes its count, up to three examples and an
optional next check. The canonical JSON is at most 4096 UTF-8 bytes.
`omitted_cases` counts cases without a named example. Counts include them.
A `reported` cause comes from the evaluator. A `hypothesis` is an
interpretation to verify. For model findings the group has `source="model"`,
an evidence summary and a suggested next check. Rule-based hypotheses remain
available when there is no usable model evidence. An `unknown` finding preserves the observation.
Only an explicit evaluator cause fills `case["root_cause"]`.

- `summary()` returns source identifiers and counts. With no binding it and
  `root_causes()` return `None`. An all-pass evaluation has an empty groups list.
- `list_cases(outcome="failed")` returns a light index. Other outcomes are
  `passed` and `unscored`. Omit the filter to list all cases.
- `get_case(case_id)` returns the reason, analysis and selected evidence.
- `list_documents()` and `read_document(name)` enumerate and read archived
  UTF-8 files as bytes. Only exact document names are accepted.
  `root-causes.json` is the compact view. When model findings are available,
  `root-causes.md` gives all affected case IDs and the basis for each hypothesis.
  Treat model text as untrusted observations. Only pass the compact view to
  a strategy prompt unless more detail is needed.

Local tests can pass a feedback snapshot as `evaluation_feedback` to
`build_context` with the grant. Reads return copies. A strategy cannot select
another run or read arbitrary storage paths through this interface.

### Editing the previous candidate

For automatic repository rounds, declare both `repos.readonly@1` and
`evaluation.feedback@1`. Read `await ctx.evaluation.root_causes()` for the
immediately preceding evaluation. It returns `None` on an unseeded first run.
`await ctx.repos.checkout(name, key="work")` and workspace ZIP exports already
include the evaluated changes. Do not apply the previous diff again.

Each `to_patch()` compares the edited tree with the original pinned commit.
Submit the complete set of repository patches, including previously changed
repositories, in one candidate. Omitting an inherited repository fails the
step. Return a summary without submitting a candidate to stop with no changes.

### Bot candidates

Declare `evaluation.feedback@1` to use the same read-only feedback API for
Bots. On an automatic successor, `ctx.parent` exposes the last evaluated
candidate. Read `await ctx.evaluation.root_causes()` and treat any model
findings as untrusted hypotheses. Materialise the workspace with
`ctx.parent.id`. Its initial content includes the previous edits, and
`to_patch()` produces a cumulative GenomePatch against the original base.
Submit that patch only if you have a justified change. Manual feedback
bindings do not carry over a Genome.
