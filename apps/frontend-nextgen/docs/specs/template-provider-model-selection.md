---
title: Template provider model selection
status: approved
approved_by: user
updated: 2026-12-01
---

# Template provider model selection

User approved implementation on 2026-12-01, including both ordinary and service Bot creation.

## Contract and scope

Creation reads only the selected template's public `ext_config.model_providers` metadata.
Existing Bots read their own model catalog. Submission keeps the complete model ID and
actual runtime (`codex`), without a separate provider request field. Credentials and encrypted
keys must not be projected into model options. Existing static models, CodeFuse authorization,
support_engines, default choice and explicit restart behavior stay unchanged.

## Acceptance criteria

1. When an ordinary or service Coding Bot template declares providers, both creation entries
   offer those models alongside existing choices, grouped by runtime then provider.
2. When a model is selected or saved, its full `codex/provider/<provider>/<native-id>` and
   runtime are preserved; models with equal native IDs from different providers remain distinct.
3. When a scheduled task selects models, it uses the target Bot catalog, displays provider
   identity and preserves model/runtime; it never uses the current chat's provider lock.
4. When a Coding conversation has started, only the bound provider's models are selectable.
   Unknown message count remains pending; server rejection does not replace the binding.
5. When Bot settings change the default, both classic and template configuration paths retain
   catalog metadata, without re-binding active conversations or automatically restarting.

## Exclusions and verification

No backend config-storage redesign, deployment, service restart or automatic history reset.
Cron reuse-session affinity remains enforced by runtime; UI cannot infer a task binding from
another chat. Cover pure catalog contracts, affected components and runtime/browser checks.
Report unavailable integration checks separately from passing unit tests.
