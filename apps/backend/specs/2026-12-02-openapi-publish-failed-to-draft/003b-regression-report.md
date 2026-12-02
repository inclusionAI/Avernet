# Independent local regression: failed publication reset

## Scope and environment

- Date: 2026-12-02.
- Repository: Avernet; branch `feat/openapi-publish-failed-to-draft`.
- Reviewed head: `d0683298b904fdea5799c3466ceea49a7d27f224`; base `github/dev`.
- Interpreter: worktree Backend `.venv`, Python 3.12; `DEPLOY_PROFILE=test`.
- Backend metadata-only change. No Engine/Relay/provider change, process startup,
  container access, deployment or production mutation was needed or performed.
  Engine-specific registered live scenarios and new Engine script registration
  are not applicable; the new behavior is registered in the existing Backend
  HTTP endpoint framework instead.

## Executed verification

From `apps/backend/`:

```bash
DEPLOY_PROFILE=test .venv/bin/python -m pytest -q \
  tests/community/core/service_bot/services/test_service_edit_lock_service.py \
  tests/community/core/bot_collaborator/test_collaborator_lock_service.py \
  tests/community/adapters/http/openapi_v1/test_failed_publication_reset.py
```

Result: **60 passed, 0 failed, 0 skipped**, 34.87 seconds. Existing warnings
were reported (9,275, predominantly deprecated `datetime.utcnow()` paths);
no unrelated source or warning policy was changed. `git diff --check`: PASS.

This independent selection verifies the unchanged service/collaborator lock
semantics alongside the new real HTTP/SQLite operation. It complements the
separate reviewer's facade/framework checks and the orchestrator's full Backend
CI; it does not replace either gate.

## Behavior and diagnostic evidence

- Same-owner Bots with the same Bot ID/version in distinct entities are seeded
  through actual repositories. The target returns draft; the registered HTTP
  happy assertion verifies the other entity remains failed and its ext unchanged.
- Strict version/type/extra-field and required entity validation are exercised
  through HTTP. Unknown entity fails rather than falling back.
- A repeat reset conflicts after the first transition. The stored ext preserves
  unrelated fields and sets `source_status` to an empty string.
- The HTTP CAS-race test performs an actual same-status competing repository write
  after the facade snapshot. Reset returns 409, the status remains failed, and
  the concurrent ext is preserved.
- Existing owner/entity collision ambiguity is rejected before the action; the
  test asserts the original failed status and source ext remain unchanged. The
  feature preserves this existing fail-closed limitation instead of broadening
  shared authorization/lock semantics.
- Captured events `service_publication.reset.request`, `.succeeded` and `.failed`
  are asserted with Bot/entity/operation/publication/timing fields. Request logs
  include route/method, trace and actor/version/status coordinates; success logs
  contain the public projection; failure logs contain controlled type/status and
  duration. A short placeholder credential in stored ext and the signed request
  principal are explicitly absent from captured logs. No new outbound network
  call exists, so outbound request/response events are not applicable.

## Coverage and remote gate separation

- Focused case pass rate: 60/60 (100%), skipped=0, failed=0.
- Total line coverage: PENDING the orchestrator's isolated full Backend CI.
- Changed-line coverage: PENDING its same-base/head full coverage report; the
  required workflow expectation is >=90% and no threshold/exclusion was changed.
- No shared coverage file was written by this independent run.
- Remote ACI/CI: PENDING actual PR checks; this local result cannot establish a
  remote pass.

## Conclusion

**Local regression PASS** for the scoped Backend HTTP/persistence and existing
lock behavior. Full coverage and remote CI remain separately owned gates.
