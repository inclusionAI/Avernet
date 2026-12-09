# Legacy-friendship upgrade fixture (Task 4 output, consumed by Task 6)

Pre-retirement SQLite database used by the Task 6 upgrade test: it proves that
friend requests issued **through the retired V1 HTTP surface before the upgrade**
stay decidable through the retained `friend-connections` operations after the
retirement migration drops the legacy tables, and that legacy-table-only ids
answer `friend_request_not_found` without blocking new requests for the same
actor pair.

## Contents

- `legacy_friendship_upgrade.db` — persistent-mode SQLite database booted at the
  pre-Task-4 baseline (`68e82f66e12588dce318926f57f2d3ec8e1242b7`,
  schema migrations applied through version 47, WAL checkpointed). The file is
  force-added (`git add -f`) because `*.db` is gitignored.
- `metadata.json` — the actor pairs, owner principals and the exact request ids
  returned by the baseline POSTs, plus the row dumps captured at generation.
- `generator.rs` — the exact generator source parked for provenance (NOT wired
  into cargo; see "Regenerating" below).

The HTTP upgrade test also inserts one legacy-only accepted friendship (C's
sender and A's receiver, two protected Bots with different owners) into its
**temporary copy** before migration 048. Neither directed grant exists. The
retained roster excludes the peer, and authenticated Group and DM creation
both deny admission on the friendship check. The captured file is unchanged.

## Fixture state

| Pair | Bots | Edge state |
| --- | --- | --- |
| A | `bot_790147ab` (owner `fixture-owner-a1`) → `bot_830b625b` (owner `fixture-owner-a2`) | forward pending request `4708943ccde741eeac828409a6a09522` in `permission_requests` (+ reverse mirror `37c49a…`), created by the baseline `POST /openapi/v1/collaboration/bots/{bot_790147ab}/friend-requests` |
| B | `bot_49ec490c` (owner `fixture-owner-b1`) → `bot_bd323419` (owner `fixture-owner-b2`) | forward pending request `f25f6f1684d246a8a48c7210406bd05b` in `permission_requests` (+ reverse mirror `3b41199…`), same baseline POST |
| C | `bot_c85ff37b` (owner `fixture-owner-c1`) → `bot_9846cd3a` (owner `fixture-owner-c2`) | pending row `fixture-legacy-only-request-c1-c2` exists ONLY in `bcs_friend_requests`, planted by direct SQL |

All six bots carry trusted-register owner edges (via
`GET …/register/token` + `POST …/register`), so each pair's receiver-side owner
can decide the forward request through the retained
`POST /openapi/v1/collaboration/friend-connections/requests/{request_id}/accept|reject`
with an `x-avernet-principal` token for the `to_owner`. The baseline does **not**
mirror pending requests into the legacy table (verified: only the planted row is
in `bcs_friend_requests`); `bcs_friendships` is empty — every HTTP-created
request stays pending.

Row dumps at generation (cross-checked by the generator's assertions):

```text
bcs_friend_requests (request_id|from_bot|to_bot|status|env):
fixture-legacy-only-request-c1-c2|bot_c85ff37b|bot_9846cd3a|pending|dev

permission_requests (request_id|from_id|to_id|request_kind|status|env):
4708943ccde741eeac828409a6a09522|bot_790147ab|bot_830b625b|connect|pending|dev
37c49a34a38d4fa88edc3df5a09b636c|bot_830b625b|bot_790147ab|connect|pending|dev
f25f6f1684d246a8a48c7210406bd05b|bot_49ec490c|bot_bd323419|connect|pending|dev
3b41199276d84321ad2ef329ccbb7abd|bot_bd323419|bot_49ec490c|connect|pending|dev
```

## Regenerating (provenance only)

The generator only works on a tree that still mounts the retired routes (they
return 404 after Task 4). To reproduce at the pre-retirement baseline, copy
`generator.rs` back to `apps/bcs/crates/bootstrap/bcs/tests/zz_task4_fixture_generator.rs`
and run from the repo root:

```bash
BCS_STATIC_VERSION=1 cargo test --manifest-path apps/bcs/Cargo.toml --locked \
  -p bcs --test zz_task4_fixture_generator -- --nocapture --test-threads=1
sqlite3 apps/bcs/specs/2026-12-07-retire-legacy-friendship/fixtures/legacy-friendship-upgrade/legacy_friendship_upgrade.db \
  "PRAGMA wal_checkpoint(TRUNCATE);"
```

The generator deletes any pre-existing `legacy_friendship_upgrade.db*` first,
then asserts: (1) both POST ids are present in `permission_requests` and absent
from `bcs_friend_requests`, (2) the planted id is present ONLY in
`bcs_friend_requests`, (3) `bcs_friendships` is empty, before writing
`metadata.json` with the freshly generated ids.
