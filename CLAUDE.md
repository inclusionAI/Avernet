# Avernet working context

Start with [AGENTS.md](AGENTS.md) for working rules and [CONTEXT-MAP.md](CONTEXT-MAP.md) for the app and domain entry points. Use the app's own instructions and commands.

## Public and enterprise boundary

Keep public behavior reproducible without enterprise providers. When an interface crosses into an enterprise overlay, verify the consuming checkout at its recorded public commit and exercise its composition root before claiming enterprise compatibility.

For local cross-service behavior, follow the [Singlebox module guide](singlebox/MODULES.md). For release gates and changes spanning app boundaries, use the [validation guide](docs/agents/validation.md). Choose the narrowest tests that exercise the change before running the corresponding CI entry points.

## Documentation

Run `python3 scripts/check_agent_docs.py` from the repository root when changing active guidance. Check [knowledge maintenance](docs/agents/knowledge-standard.md) for where to put evidence, contracts and decisions.
