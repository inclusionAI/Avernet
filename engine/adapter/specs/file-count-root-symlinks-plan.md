# File-count configured root symlinks

## Requirement and design

Count workspace links through configured root aliases such as `workspace/clawmind -> openclawExt/clawmind -> /opt/openclawExt/clawmind` without returning `path_forbidden` or silently omitting those files. The user explicitly authorizes relaxing the root-symlink restriction and submitting one commit to GitHub `inclusionAI/Avernet`, based on `REL20261210`.

Keep the existing worker and descriptor traversal. At scan start, add the physical destinations of configured roots to the same allowlist; allow root/ancestor links to use normal bounded symlink resolution. Retain request `..` rejection, rejection of `/` roots, confinement of unrelated targets, per-entry identity checks for directly traversed entries, and cycle/dangling handling. Configured root chains are trusted configuration resolved to physical destinations for the scan, not an audited chain of every intermediate alias; ordinary user-tree links retain the 40-hop bound. Root targets are trusted deployment configuration for this scan. Merely deleting the check would skip the physical extension directory; rewriting the scanner or changing runtime links is outside scope.

## Plan and validation

- [x] Add a real-filesystem regression for the two-level extension link in raw/effective modes and observe the current failure.
- [x] Add physical configured-root destinations and remove the root-alias rejection; include the policy in the existing completion diagnostic.
- [x] Update the two assertions and contract that intentionally required real roots. Cover root ancestors, outside/dangling/cycle links, alias retargeting, and `/` rejection.
- [ ] Run focused tests, the Engine suite, lint/SAST and coverage gates. Preserve actual failures and fix relevant issues without weakening gates.
- [ ] Rebase on the latest GitHub `REL20261210`, publish one commit, create the English PR and follow reviews/checks. Do not create an OCB worktree or change its gitlink.

## Boundaries

Production changes belong only to `plugins/file_count_worker.py` and the existing completion event in `plugins/file_count.py`; tests and the owning file-count contract accompany them. No Backend, relay, bootloader, public API schema, dependency or credential changes. The completion diagnostic logs the selected policy, not physical paths or file content. No live Bot writes or deployment.
