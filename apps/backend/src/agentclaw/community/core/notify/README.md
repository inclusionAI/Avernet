# Notify Bot selection

## Context Boundary

```yaml
purpose: "Select authorized notification-capable Bots from metadata; leave engine probing to the existing consumer."
provides:
  - "NotifyBotLister (unchanged legacy contract)"
  - "NotifyBotSelection (explicit new queries)"
  - "NotifyTarget and NotifyBotPage"
consumes:
  - "BotRepository"
  - "DeviceBindingRepository"
  - "CollaboratorRepositoryProtocol (legacy production listing)"
internal_dependencies:
  - agentclaw.community.core.bot_management.errors
  - agentclaw.community.core.repository.protocols.bot
  - agentclaw.community.core.repository.protocols.devices
  - agentclaw.community.log
  - agentclaw.community.utils.env_utils
```

## Compatibility and selection

`NotifyBotLister.list_bot_mappings` retains the historical provider-specific
listing, caps, deduplication and error behavior. Unparameterized HTTP requests
(or `bot_id=all` without selection parameters) retain the original summary
fields: no `owner_id` or `total`, including null placeholders.

The independent `NotifyBotSelection` service owns `select_bot_page` and
`select_bot`. The HTTP adapter injects it separately; legacy lister protocols,
constructors and profile providers remain unchanged. New queries
use complete live owner/collaborator Bot metadata, current owner identity and
immutable-PK deduplication from `BotRepository.list_for_bot_pagination`.
Eligibility requires a supported engine, ACTIVE binding in the current
environment with staff entity type, and sandbox/device metadata. These reads
never build a connection, expand runtime instances, provision or probe a Bot.
Metadata errors propagate; partial enumeration is not a valid total. Engine
eligibility is applied before the runtime-locator ambiguity check, so an
unsupported namesake does not make an otherwise selectable Bot unusable.
Binding metadata for all candidates is resolved in one `get_by_ids` batch;
`total` no longer costs one query per Bot.

Pages use creation descending (missing last) and PK ascending; page >= 1 and
size 1..20. Count and slice use the same complete static candidate list. Only
selected targets reach the runtime consumer. Empty/runtime-failed Bots do not
reduce total or trigger backfill. No cross-request snapshot is promised.

Single selection applies exact Bot/current-owner filters in SQL. Inaccessible
or absent Bots raise PermissionError; ambiguous locators raise
BotLookupAmbiguousError. Authorized but statically ineligible Bots return an
empty list without probing. Different owners' `default` Bots remain distinct;
multiple eligible same-owner Bot locators are rejected, never arbitrarily
collapsed.

The HTTP adapter adds required owner identity only to new-mode summaries and
adds required Bot total only to pages. Existing probe/status semantics and
routing remain unchanged. There is no new retry/recovery protocol.

## Change impact and verification

`NotifyBotSelection` uses constructor injection of the existing Bot and binding
repository contracts. It needs no profile-specific provider or legacy lister
inheritance. Verify its injection alongside the production, singlebox and test
listers when changing dependencies. Construction does not read metadata; only
explicit new requests invoke selection. Existing no-query callers must not
acquire new filters.
Selection behavior is covered by `test_notify_bot_selection`, repository
`test_bot_pagination`, and HTTP `test_notify_pagination`; legacy suites retain
old field and probe expectations.
