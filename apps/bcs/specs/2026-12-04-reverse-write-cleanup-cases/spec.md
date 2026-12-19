# 2026-12-04 · BCS Singlebox reverse-write cleanup assertions

## Status

This enhancement is implemented inside the default BCS E2E `stories` and
`edge_permission` suites. It deliberately does **not** add a separate cleanup
case family or runner, because doing so would duplicate the existing fixture
and environment-preparation work and would increase the test surface without
improving the behavior under test.

## Goal

Verify that forward writes made by an existing story can be accurately undone
by their corresponding reverse write. Each covered flow now follows:

```text
environment/setup -> forward operation -> read-back verification
                   -> inverse operation -> absence read-back
```

The added assertions must prove the transition in a queryable way. They do not
treat a successful DELETE response as sufficient by itself.

## Design rules

1. Embed the inverse operation at the tail of the story that already creates
   the fixture.
2. Reuse the Group, Session, File, Bot, and friend fixtures already set up by
   the story.
3. Prefer precise HTTP `404` details for one-of-one resources.
4. Use `assert_not_contains` for list responses where an identifier must not
   be present.
5. Keep suite-level restoration only where later tests intentionally depend on
   a seeded relationship (for example, the CEO/ENG demo-bot friendship).
6. Do not add best-effort cleanup assertions with `|| true`; a cleanup
   read-back failure must fail the owning test.
7. Do not introduce a new environment setup path or a case family solely for
   cleanup.

## Embedded coverage

### Stories

| Story | Inverse operation | Absence proof |
| --- | --- | --- |
| `story_user_runs_and_shares_sessions` | Delete the completed chat Session, service Session, and their Group | Session and Group details return `404` |
| `story_user_has_direct_agent_conversation` | Delete the asynchronous direct-conversation Session if cancellation has not already finalized it | When the DELETE is an explicit `200`, the following GET is `404`; when cancellation already returned deletion as `404`, the session is still required to stay `404` |
| `story_session_file_workspace` | Delete the uploaded file, then the enclosing Session and Group | File metadata returns `404`; file list excludes the file; Session and Group details return `404` |
| `story_owner_manages_bot_friend_roster` | Remove the Bot friend through the owner-public API | Friend list excludes the removed Bot |
| `story_cli_operator_creates_custom_collaboration` | Delete the trial and persistent custom-collaboration Groups | Group details return `404` |
| `story_cli_operator_builds_collaboration_team` | Delete the completed and terminated CLI Groups | Group details return `404` |
| `story_cli_operator_runs_sessions_and_services` | Delete the chat Session, service Session, and their Group | Session and Group details return `404` |
| `story_cli_operator_validates_channel_management` | Delete the channel-lookup Session and its Group | Session and Group details return `404` |
| `story_cli_operator_manages_group_context` | Delete the Group Context workspace Group | Group detail returns `404` |
| `test_register_full_flow` | Delete the registered temporary Bot | Bot detail already returns `404`; owner list excludes the Bot |

The session-file flow also keeps the explicit absence check on the list view.
This catches soft-deletion mistakes where metadata is hidden but list
projection still exposes the file ID.

### Edge permission

| Test | Inverse operation | Absence proof |
| --- | --- | --- |
| `test_ep_friend_connections_friend_revoke` | Revoke the CEO/ENG friendship | CEO's friend list excludes ENG |
| `test_ep_friend_connections_full_lifecycle` | Revoke after the pending/accept journey | Both CEO and ENG lists exclude the opposite member, when both Bot tokens are available |

These edge tests restore the seeded CEO/ENG relationship at the end. That
restoration is intentional: later suite cases rely on the demo Bot matrix. The
test still proves that the inverse transition makes the relationship disappear
from both caller-visible lists first.

## Audit boundary

The broader story and edge-permission review also considered Python-backed
journeys. Existing journeys that already exercise negative-state read-backs
are not duplicated. Journeys whose only reverse-like endpoint is a designed
no-op or branch-rejection check remain focused on that endpoint instead of
being converted into resource-cleanup tests.

The work does not perform a bulk database reset, delete unrelated historical
data, or change preproduction behavior. Reverse operations target IDs created
or recorded by the same test journey.

## Success criteria

The enhancement is complete when:

1. A focused local replay of every modified `stories` case passes with the new
   read-back assertions.
2. The local `edge_permission` suite passes with the new presence/absence
   checks.
3. The affected shell files pass syntax and whitespace checks.
4. Repeat runs do not rely on leftover IDs created by the calling story.
5. A cleanup failure is visible as a failed assertion in the owning story.
6. Existing seeded relationships that later cases rely on are restored where
   explicitly stated.
