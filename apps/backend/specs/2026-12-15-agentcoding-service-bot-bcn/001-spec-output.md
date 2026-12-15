---
agent: teamclaw-goal
status: approved
created: 2026-12-15
task: agentcoding-service-bot-bcn
source: product-requirement-intake_cee77c71674855eaebe7de5b
---

# AgentCoding Application Bot: Service Conversion and BCN Collaboration

## 1. Requirement

An application Coding Bot (AgentCoding, `template_type=applicationCoding`) created
through the hand-written application-coding form must be able to:

1. join BCN collaboration groups as a provider Bot; and
2. be created as, or converted into, a service Bot that serves external users.

The current codebase already attempts BCN provider registration for every created
or restarted Bot, including application Coding. The remaining product gates were:

- `BotPublishService.upgrade_bot_to_service` refused every Bot whose stored
  `active_engine` is `aicoding`;
- `AicodingProvisioningStrategy.prepare_create` refused hand-written
  application-coding `bot_type=service`;
- the Bot workshop hard-disabled `canJoinBcn`, `canUpgradeToService` and
  `availableForServiceBot` for application Coding, and the nextgen capability
  helper returned `false` for `applicationCoding` regardless of template data.

## 2. Design

### 2.1 Native service capability

`core/bot_management/capabilities.py` owns the shared capability vocabulary:

- `NATIVE_SERVICE_BOT_TEMPLATE_TYPES = {"applicationCoding"}`;
- `can_upgrade_to_service_bot(template_config)` reads the template-factory
  `capabilities.upgrade_service_bot` flag (nested `upgrade_to_service.allowed` is
  accepted as the equivalent form);
- `can_create_service_with_template` returns `true` natively for
  `applicationCoding`, and for other snapshots accepts either the BCN
  `join_as_provider` capability or the new service-conversion capability.

Application Coding is native because the service Bot shape and the hand-written
application-coding shape share the same hosted-workspace provisioning path
(allocation + soft-delete rollback) already exercised by factory snapshots that
build service Bots.

### 2.2 Create path

`AicodingProvisioningStrategy.prepare_create` no longer rejects hand-written
application-coding service creates. Factory snapshots for `applicationCoding`
also bypass the capability opt-in; other factory templates keep the explicit
capability gate. `requires_workspace_hosting` remains `true` in all forms.

### 2.3 Upgrade path

`BotPublishService.upgrade_bot_to_service` replaces the unconditional legacy
`aicoding` refusal with `_assert_service_upgrade_supported`:

- non-`aicoding` engines keep their historical eligibility;
- `applicationCoding` and legacy `personalCoding` are natively convertible;
- any other template on the legacy `aicoding` engine must declare
  `capabilities.upgrade_service_bot`;
- the guard runs before Passport, BCN `switch_bot`, DB update, restart and
  publish-record side effects.

After conversion the existing flow still calls BCN `switch_bot`, updates
`bot_type=service`, restarts the Bot (which re-registers the BCN provider with
the stable service reference) and creates the draft publish record. This is the
same delivery path used by the already-supported architecture and personal
Coding service Bots, so the same BCN group invitations and external service use
apply.

### 2.4 Bot workshop surfaces

- TeamClaw internal `ApplicationCodingAdapter`: `canJoinBcn`,
  `canUpgradeToService` and `availableForServiceBot` are enabled.
- `ServiceBotDetail` treats `applicationCoding` as natively upgradeable and
  accepts both `claude_code` and legacy `aicoding` stored engines.
- Template-factory options for `applicationCoding` are service-enabled and show
  the BCN capability tag even without a capability node.
- nextgen `getServiceBotCapability` / `getBcnCapability` return `true` for
  `applicationCoding`, and the create form no longer forces the service switch
  off for the application-coding form.

## 3. Compatibility and rollback

- Other engines and other template types keep their previous eligibility; the
  only widened surface is `applicationCoding` plus the explicit
  `upgrade_service_bot` opt-in.
- No schema, RPC payload, BCN endpoint or publish-state-machine change.
- Rollback is a code revert; no data migration is required. Bots already
  converted keep `bot_type=service` and their publish records, which is the
  existing supported service-Bot state.

## 4. Verification

- `tests/community/unit/test_template_capabilities.py`
- `tests/community/core/bot_management/test_application_coding_create.py`
- `tests/community/core/bot_management/test_create_flow_coding_service_create.py`
- `tests/community/core/service_bot/services/test_bot_publish_service.py`
- `tests/community/core/bot_management/services/test_bot_service_create_bcn_register.py`
- nextgen Jest: `agentCodingTemplateService.test.ts`, `botMapper.test.ts`,
  `botWorkshopService.test.ts`
- `ruff check` and `git diff --check`

Runtime/service-container behavior on a real BaaS deployment remains outside
this unit-level evidence and is disclosed as UNVERIFIED where applicable.
