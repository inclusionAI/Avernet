# PR convergence: OpenAPI failed publication reset

## Scope
- Repository / push remote: inclusionAI/Avernet / github
- Head / base: feat/openapi-publish-failed-to-draft / dev
- Initial base: bbc6913440be5a472fefd3a283d372d7accb8b75
- Fetched final base: d270a0b6e242316f4ec303f20ecaa61a58233960
- PR title: feat(backend): reset failed service publications to draft
- Description sections: Problem / Solution / Validation / Compatibility and risk / Spec
- Reviewers: none requested; OCB defaults do not apply.
- Human comments: auto
- OCB: excluded by explicit user scope; no gitlink changes or worktree.

## Local review and regression
- Independent review PASS: final HTTP 13 passed; facade 84 passed; architecture/schema/framework 36 passed; targeted implementation changed lines 40/40.
- Independent regression PASS: existing edit-lock/collaborator-lock and actual HTTP 60 passed, 0 failed, 0 skipped.
- Secret scan, SAST, unused-name checks and diff checks PASS.
- Full Backend attempt: 37,633 passed, 1 failed, 41 skipped. The async contract detector found the HTTP handler sharing the sync facade name. Rename the handler only, preserving the URL and service call; targeted confirmation and final full rerun remain required.
- The interrupted failure did not emit valid full coverage XML; no full coverage result is claimed.

## Compatibility
The existing entity/Owner collision address remains fail-closed in shared authorization/lock services. Real HTTP proves both normal same-owner multi-entity isolation and collision refusal with zero reset writes. This feature does not migrate shared address semantics.

## Delivery state
- PR: NOT_CREATED
- Automated reviews: PENDING until the PR exists.
- Remote CI: PENDING until final pushed-head jobs exist.
- Local final full CI: PENDING
- Next: confirm renamed-handler contract, amend one commit, rebase on fetched dev, run final affected checks, publish PR and observe actual jobs/comments.
