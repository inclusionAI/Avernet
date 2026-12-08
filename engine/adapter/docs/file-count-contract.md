# File count v1

Service API: `FileCountService.count_files(path, *, ignore_paths=(), exclude_skills_local=False) -> CountFilesResult`, exposed through
`EngineManager.file_counter`. The composition root selects the configured layout
and build-ignore rule roots for the current canonical engine name, including after runtime switches.
`LocalFileCountService` uses the same bounded scanner for all supported layouts.
Legacy `FileService.count_files` and `OpenClawFilePort.count_files` remain
available for compatibility, but HTTP counting does not dispatch through them.
Delivery:
- Unfiltered count: `GET /api/file/count?path=...&request_id=...` (100% backwards-compatible).
- Filtered effective count: `POST /api/file/count` with JSON body `{path, request_id, ignore_paths, exclude_skills_local}`. Both use existing FILE_LIST capability and runtime authentication.

Success uses ApiResponse with data `{path, file_count, elapsed_ms}` for `GET /api/file/count`. For `POST /api/file/count`, success data also includes explicit confirmation fields `{filters_applied: true, ignore_rule_count, exclude_skills_local}` so callers can verify filters were enforced and reject silent downgrade by older engines (which respond 405/404 to `POST /api/file/count`). The path is the original request, count and elapsed are nonnegative integers. OpenClaw relative paths use `workspace_root().parent`; absolute paths inside that root or its sibling `openclawExt` are accepted. Hidden files, ZIP files and each hardlink entry count once. File symlinks count their regular target; directory symlinks recurse, including symlinks in requested path components. Each logical alias counts independently. Special files are excluded. On `GET /api/file/count`, ignore rules do not apply. On `POST /api/file/count`, only the explicitly supplied `ignore_paths` (validated literal relative paths, deduplicated, total UTF-8 bytes <= 1 MiB) and optional `exclude_skills_local` filter apply; build-time built-in exclusions (`EngineBuildPlan.rsync_excludes` such as `.git`, `logs`, `memory`, `skills-repo`, `mcporter.json`) are never implicitly applied. No contents or file lists are returned. Counts observe a live tree and are not atomic snapshots.

## Filtered counting semantics (`POST /api/file/count`)

- **Rule roots & exact subtree matching**: `ignore_paths` match by exact path segment prefix against the engine's rule roots (`openclaw`: `(root, "")`; `claude_code`: `(HOME/.claude_code, "")` and `(HOME/.claude, "claude")`), without widening `allowed_roots`. A rule `workspace/bin` excludes `workspace/bin` and all descendants, never `workspace/binary`.
- **Directory pruning**: matched directories and symlinks are pruned before opening or resolving them, avoiding unnecessary traversal or errors inside excluded subtrees.
- **Logical + physical symlink paths**: the worker tracks both logical and physical paths while keeping `_resolve` anchored to the physical parent for relative `..` resolution. A link is excluded if its logical path matches before resolution, or if its resolved physical target matches `ignore_paths` or `skills-local`. Inside an allowed directory symlink (e.g. `workspace/clawmind -> ../../openclawExt/clawmind`), descendants still match logical `workspace/clawmind/...` rules.
- **`skills-local` exclusion**: when `exclude_skills_local=true`, excludes any directory or symlink whose relative path within an allowed root contains the exact segment `skills-local` (covering Legacy `workspace/skills/skills-local`, Pool `workspace/skills-pool/skills-local`, bridge symlinks `skills/skills-local`, and active Pool symlinks pointing into `skills-local`), and any regular file under a `skills-local` ancestor. Sibling names like `my-skills-local`, non-local skills (`skills-repo`, `skill-center`), ordinary files literally named `skills-local` outside a `skills-local` directory, and host ancestor directories outside allowed roots are never excluded.
- **Requested target excluded**: path validation, confinement, existence and directory-type checks run first (`path_not_found`, `not_directory`, `path_forbidden` still fail as before). Once verified as an existing directory, if the target's logical or physical path is excluded, the worker returns `file_count=0` without scanning it.
- **Worker IPC**: unfiltered calls retain the original argv contract. Filtered calls pass `--config-stdin` and send JSON `{ignore_paths, exclude_skills_local, rule_roots}` over `stdin` (capped at 2 MiB) to avoid Linux `MAX_ARG_STRLEN` limits. The worker emits constant-size aggregate `excluded_entries` (`build_ignore`, `skills_local`) for diagnostic logging only, never file lists.

Claude Code uses the existing filesystem layout's canonical engine root
(`HOME/.claude_code`) for relative paths. Thus `workspace/config` addresses
`HOME/.claude_code/workspace/config`, even with a custom working directory.
Absolute requests and link targets may also address its configured active skills
root (`HOME/.claude/skills`) and effective workspace (`CLAUDE_CODE_DEFAULT_CWD`,
then `RELAY_DEFAULT_CWD`, then the layout default). The workspace's parent is
never implicitly allowed, and Claude Code does not inherit `openclawExt` access.
Root symlink aliases are not resolved to enlarge authorization boundaries.

HTTP counting is independent of the engine's mutable file service and relay.
Legacy downstream engines inheriting an unimplemented `FileService.count_files`
therefore use the shared service as well. A downstream build must adopt this
community route and composition update; this is not a deployment change.
Direct calls to unsupported legacy adapters still fail as before; the Protocol
fallback now raises `NotImplementedError` instead of returning `None`.
Unknown runtime layouts return 501/unsupported. Existing file read/write/list
methods retain their behavior. Consumers must not downgrade to list_dir or
represent failures as zero.

The worker opens `/`, then directory components using descriptors and O_NOFOLLOW. Symlinks are read explicitly and resolved component by component within the explicitly configured allowed roots, retaining and verifying ancestors. Link expansion is bounded at 40 hops; active ancestor inode detection prevents directory cycles without globally deduplicating aliases. Cyclic, dangling and out-of-root links contribute zero, including when requested directly; no request error is raised for those skipped links. Permission errors, ordinary missing targets, directory replacements and worker failures still fail the request. Links in the configured root ancestry remain forbidden. Do not pass a symlink alias for the configured workspace; configure its actual absolute path. User-supplied `..` components are rejected, but relative link targets resolve `..` after preceding symlinks. `.` is the root. Empty, NUL and >4096 character inputs are invalid; request_id is required and at most 128 characters.

Limits per Engine process: two concurrent workers, no pending queue (immediate 503 on saturation), 120 seconds from admission through worker output. Timeout/cancellation terminates the process, allows 0.5 seconds to exit, then kills and reaps it before releasing capacity. Cleanup can add this grace interval and process-reaping time to response time. No thread or process continues scanning after cleanup. Worker executable/module are fixed and user paths are argv values, never shell text. The scan-completed log includes request correlation, timeout budget and aggregate `skipped_links` counts (`outside`, `dangling`, `cycle`), never resolved targets or individual child paths. IPC remains a constant-size aggregate; skipped diagnostics do not change HTTP response fields.

| HTTP | detail |
| --- | --- |
| 400 | invalid_path, invalid_ignore_path, not_directory |
| 403 | path_forbidden, permission_denied |
| 404 | path_not_found |
| 408 | scan_timeout |
| 409 | directory_changed |
| 500 | scan_failed |
| 501 | unsupported |
| 503 | busy |

FastAPI query schema violations return 422. Error details never contain raw exceptions or additional filesystem paths. Structured request/response/failure events include request_id, path, engine, status and elapsed time. Recursive key-based credential redaction covers nested dictionaries and lists. Cleanup inherits request correlation through ContextVar; cancellation produces a terminal failure event after child cleanup.

Contract tests: `api/tests/test_shared_file_count.py` exercises real HTTP composition, Claude Code layout/aliases and legacy file services; `api/tests/test_file_router.py::TestCount` covers OpenClaw HTTP counting and boundary errors; `plugins/tests/test_file_count.py` covers confinement, worker lifetime, races and unsupported implementations. Existing OpenClaw/Claude Code protocol-shape suites remain required.
