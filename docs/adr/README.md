# Architecture decisions

## Record

Record durable decisions, rationale, consequences, status and supersession links. Follow any existing ADR lifecycle.

## Do not record

Do not put task plans or unverified incident hypotheses here.

See [knowledge standard](../agents/knowledge-standard.md).

## Bot publication

- [Use the Bot public risk record for application progress](0027-bot-publication-risk-is-the-application-state.md)

## Managed CLI

- [CLI capability takes effect independently of the Passport grant](0027-cli-capability-orthogonal-to-passport-grant.md): a grant persists when the CLI is deactivated or removed.

## Evolution ownership

- [Backend control and isolated plugin execution](0029-backend-control-isolated-evolution-execution.md): proposed successor to the deployment boundary in ADR 0021; RSI is disabled by default.
