# Cross-Account Group Story

## Purpose

This story formalizes the three-account collaboration case proven on 2026-12-03.

It does **not** hard-code your three employee accounts into the repository.
Instead, it reads a private JSON file containing three account records:

```json
[
  {
    "cookie": "<raw Cookie header>",
    "bot_id": "<driver bot id>",
    "token": "<driver bot token>"
  },
  {
    "cookie": "<raw Cookie header>",
    "bot_id": "<consultant bot id>",
    "token": "<consultant bot token>"
  },
  {
    "cookie": "<raw Cookie header>",
    "bot_id": "<consultant bot id>",
    "token": "<consultant bot token>"
  }
]
```

## Flow

1. Create a normal group with three cross-account participants.
2. Read the group from all three accounts.
3. Verify each participant’s bot appears in its own group list.
4. Send a group chat message from the driver.
5. Delete the group and verify 404.

## Enable

Set the private accounts file before running the story suite:

```bash
export BCS_E2E_CROSS_ACCOUNTS_FILE=/path/to/tri_accounts.json
bash apps/bcs/scripts/e2e-test/e2e.sh -t stories
```

If `BCS_E2E_CROSS_ACCOUNTS_FILE` is not set, the story is omitted from the default run.

## Why this is useful

This is the smallest formal wrapper around the cross-account journey that does not require five bots per account or a five-bot fixture pool.
