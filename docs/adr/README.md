# Architecture decisions

## Record

Record durable decisions, rationale, consequences, status and supersession links. Follow any existing ADR lifecycle.

## Do not record

Do not put task plans or unverified incident hypotheses here.

See [knowledge standard](../agents/knowledge-standard.md).

## Capability planning

- [Unify apply capability planning](0026-unify-apply-capability-planning.md): dependent skills, skill sets and MCP changes share one planning and validation scope.

## Bot publication

- [Use the Bot public risk record for application progress](0027-bot-publication-risk-is-the-application-state.md)

## Managed CLI

- [CLI capability takes effect independently of the Passport grant](0027-cli-capability-orthogonal-to-passport-grant.md): a grant persists when the CLI is deactivated or removed.

## Evolution ownership

- [Backend control and isolated plugin execution](0029-backend-control-isolated-evolution-execution.md): proposed successor to the deployment boundary in ADR 0021; RSI is disabled by default.

## Earlier decisions

- [0001-stable-skill-identity-across-versions](0001-stable-skill-identity-across-versions.md)
- [0002-market-and-space-skills-track-latest](0002-market-and-space-skills-track-latest.md)
- [0003-skill-space-ownership-is-relational](0003-skill-space-ownership-is-relational.md)
- [0004-block-withdrawal-when-bots-reference-skill](0004-block-withdrawal-when-bots-reference-skill.md)
- [0005-separate-internal-version-ordinal-from-external-version-key](0005-separate-internal-version-ordinal-from-external-version-key.md)
- [0006-preserve-observable-skill-identities](0006-preserve-observable-skill-identities.md)
- [0007-separate-space-governance-from-skill-grants](0007-separate-space-governance-from-skill-grants.md)
- [0008-skill-md-is-the-metadata-source-of-truth](0008-skill-md-is-the-metadata-source-of-truth.md)
- [0009-separate-draft-attempt-version-and-propagation-state](0009-separate-draft-attempt-version-and-propagation-state.md)
- [0010-teamclaw-is-authority-for-managed-skills](0010-teamclaw-is-authority-for-managed-skills.md)
- [0011-dedicated-skill-draft-edit-lease-with-fencing](0011-dedicated-skill-draft-edit-lease-with-fencing.md)
- [0014-engine-owned-package-deletion](0014-engine-owned-package-deletion.md)
- [0014-separate-bot-mcp-overrides-from-user-config](0014-separate-bot-mcp-overrides-from-user-config.md)
- [0015-event-driven-desktop-skill-recovery](0015-event-driven-desktop-skill-recovery.md)
- [0015-merge-user-and-bot-mcp-headers-per-key](0015-merge-user-and-bot-mcp-headers-per-key.md)
- [0015-scope-default-mcp-exclusion-to-default-source](0015-scope-default-mcp-exclusion-to-default-source.md)
- [0016-mcp-url-and-explicit-headers-are-independent](0016-mcp-url-and-explicit-headers-are-independent.md)
- [0016-separate-skills-pool-admission-from-observation](0016-separate-skills-pool-admission-from-observation.md)
- [0017-preserve-recorded-local-skill-locators](0017-preserve-recorded-local-skill-locators.md)
- [0018-manifest-capability-full-replace-direct-claims](0018-manifest-capability-full-replace-direct-claims.md)
- [0019-bot-genome-is-the-unit-of-evolution](0019-bot-genome-is-the-unit-of-evolution.md)
- [0020-promotion-is-platform-owned](0020-promotion-is-platform-owned.md)
- [0021-evolution-control-plane-in-apps-evolution](0021-evolution-control-plane-in-apps-evolution.md)
- [0022-apply-engine-desired-state-and-observed-drift](0022-apply-engine-desired-state-and-observed-drift.md)
- [0023-bot-mcp-config-lifecycle](0023-bot-mcp-config-lifecycle.md)
