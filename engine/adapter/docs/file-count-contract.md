# File count v1

Service API: `FileCountService.count_files(path, policy=None, *, timeout_seconds=2.0) -> CountFilesResult`, exposed through
`EngineManager.file_counter`. The composition root selects the configured layout
for the current canonical engine name, including after runtime switches.
`LocalFileCountService` uses the same bounded scanner for all supported layouts.
Legacy `FileService.count_files` and `OpenClawFilePort.count_files` remain
available for compatibility, but HTTP counting does not dispatch through them.
Delivery: `GET /api/file/count?path=...&request_id=...&timeout_seconds=2`, existing FILE_LIST capability and runtime authentication.

Success uses ApiResponse with data `{path, file_count, skills_local_file_count, elapsed_ms, timeout_seconds, complete, timed_out}`. A completed scan has `complete=true, timed_out=false`; a scan deadline returns committed progress with `complete=false, timed_out=true`, including zero. The path is the original request; counts and elapsed are nonnegative integers, and `0 <= skills_local_file_count <= file_count` in both complete and partial results. Local Skills remain included in file_count; skills_local_file_count is its local-content subset. OpenClaw relative paths use `workspace_root().parent`; absolute paths inside that root or its sibling `openclawExt` are accepted. Hidden files, ZIP files and each hardlink entry count once. File symlinks count their regular target; directory symlinks recurse, including symlinks in requested path components. Each logical alias counts independently. Special files are excluded. Raw GET does not apply ignore rules. No contents or file lists are returned. Counts observe a live tree and are not atomic snapshots.

Claude Code uses the existing filesystem layout's canonical engine root
(`HOME/.claude_code`) for relative paths. Thus `workspace/config` addresses
`HOME/.claude_code/workspace/config`, even with a custom working directory.
Absolute requests and link targets may also address its configured active skills
root (`HOME/.claude/skills`) and effective workspace (`CLAUDE_CODE_DEFAULT_CWD`,
then `RELAY_DEFAULT_CWD`, then the layout default). The workspace's parent is
never implicitly allowed, and Claude Code does not inherit `openclawExt` access.
Configured root aliases authorize their physical destinations for each scan; the physical parent is not implicitly allowed. An alias resolving to the filesystem root `/` is rejected.

HTTP counting is independent of the engine's mutable file service and relay.
Legacy downstream engines inheriting an unimplemented `FileService.count_files`
therefore use the shared service as well. A downstream build must adopt this
community route and composition update; this is not a deployment change.
Direct calls to unsupported legacy adapters still fail as before; the Protocol
fallback now raises `NotImplementedError` instead of returning `None`.
Unknown runtime layouts return 501/unsupported. Existing file read/write/list
methods retain their behavior. Consumers must not downgrade to list_dir or
represent failures as zero.

The worker opens `/`, then directory components using descriptors and O_NOFOLLOW. Symlinks are read explicitly and resolved component by component within the explicitly configured allowed roots, retaining and verifying ancestors. Link expansion is bounded at 40 hops; active ancestor inode detection prevents directory cycles without globally deduplicating aliases. Cyclic, dangling and out-of-root links contribute zero, including when requested directly; no request error is raised for those skipped links. Root-owned (numeric UID 0) entries are excluded in both raw and effective scans before descent or link expansion. A root-owned directory and its subtree contribute zero, including when requested directly; root-owned regular files and symlink entries also contribute zero. Non-root links to root-owned targets are excluded before opening those targets. This applies only within configured allowed roots: root-owned infrastructure ancestors outside those roots remain traversable. Direct requests for ordinary files still fail with `not_directory`. Non-root permission errors, ordinary missing targets, directory replacements and worker failures still fail the request. Configured roots and their ancestor aliases are trusted deployment configuration: their chains are canonicalized against physical destinations captured at scan start, before appending the unresolved requested suffix. Intermediate configuration aliases are not individually retained or checked for later replacement; the 40-hop limit applies to ordinary traversed links. The allowlist includes configured paths and their physical destinations, not their physical parents. Unrelated targets remain outside the boundary; opened entries and directly traversed links retain identity checks. User-supplied `..` components are rejected, but relative link targets resolve `..` after preceding symlinks. `.` is the root. Empty, NUL and >4096 character inputs are invalid; request_id is required and at most 128 characters.

Limits per Engine process: two concurrent workers, no pending queue (immediate
503 on saturation). `timeout_seconds` defaults to 2.0 and must be finite, positive
and at most 120. The scan budget starts at Engine admission, including worker
startup and policy transfer. At the deadline the parent terminates the worker,
allows 0.5 seconds to exit, then requests SIGKILL and waits at most another
0.1 seconds. Normally the child is reaped before reading progress and releasing
capacity. If the OS has not completed exit (for example uninterruptible filesystem
I/O), return the last committed progress after requesting SIGKILL; a retained
asynchronous reaper keeps the slot and checkpoint until actual exit, so the
process cannot resume user-space scanning and replacement scans cannot bypass
the concurrency cap. If subprocess startup has not yet delivered a Process at
the deadline, return partial zero and hand the startup task to that same retained
cleanup owner; it stops/reaps the child as soon as startup delivers it, without
releasing capacity in between. Both raw and effective workers block on a fixed
parent-ready stdin byte before any scan. The parent sends it only after receiving
the Process and checking that the budget remains; timeout/cancellation never
release a worker whose startup is still pending. Cleanup and network overhead are additional to the
scan budget; this is not a two-second end-to-end HTTP guarantee. Backend transport
wait is the scan budget plus two seconds.

The worker commits each confirmed ordinary file to a fixed 49-byte shared
checkpoint: two total/local/state slots and one single-byte active selector. It writes
the inactive slot before committing the selector, so termination during a write
leaves the previous complete checkpoint readable. Total and local counts commit
together, including at timeout; local can never exceed total. Nested traversal contributes
immediately rather than waiting for a subtree to return. The parent reads only
after the worker is reaped or SIGKILL has been requested with exit pending,
including when filesystem I/O blocked without cooperative deadline checks. The unlinked temporary backing file and mmap close
on success, failure and cancellation after child exit; pending-kill cleanup
retains them with its slot until the reaper observes exit; no file list or per-file IPC stream is used.
Permission/path/race/process errors remain errors; an observed worker error
checkpoint is never converted to a partial success. Caller cancellation still
propagates cancellation after cleanup rather than returning progress. A killed worker cannot resume user-space scanning. A kernel-blocked process can
remain present with SIGKILL pending until the kernel allows exit. Pending startup
remains owned and is terminated as soon as its Process becomes available; the
slot is retained throughout that startup/cleanup interval.

Worker executable/module are fixed and user paths are argv values, never shell
text. Scan-completed logs retain correlation, aggregate skipped-link reasons and
add actual timeout_seconds, complete and timed_out. The internal worker result and completion event also carry aggregate `skipped_root_owned` (default zero), separate from `skipped_links`; one pruned directory contributes one exclusion without enumerating descendants. Root exclusions contribute to neither total nor local counts. The HTTP response is unchanged; timeout checkpoints may omit this aggregate like other skip diagnostics. No resolved targets or child
paths are logged.

| HTTP | detail |
| --- | --- |
| 400 | invalid_path, not_directory, invalid_timeout |
| 403 | path_forbidden, permission_denied |
| 404 | path_not_found |
| 408 | legacy scan_timeout failure; current scan-budget expiry is partial success |
| 409 | directory_changed |
| 500 | scan_failed |
| 501 | unsupported |
| 503 | busy |

FastAPI query schema violations return 422. Error details never contain raw exceptions or additional filesystem paths. Structured request/response/failure events include request_id, path, engine, status and elapsed time. Recursive key-based credential redaction covers nested dictionaries and lists. Cleanup inherits request correlation through ContextVar; cancellation produces a terminal failure event after child cleanup.

Contract tests: `api/tests/test_shared_file_count.py` exercises real HTTP composition, Claude Code layout/aliases and legacy file services; `api/tests/test_file_router.py::TestCount` covers OpenClaw HTTP counting and boundary errors; `plugins/tests/test_file_count.py` covers confinement, worker lifetime, races and unsupported implementations. Existing OpenClaw/Claude Code protocol-shape suites remain required.

## Effective source counts

`POST /api/file/count` accepts one saved build-ignore snapshot as JSON. It uses
exactly the same authentication, FILE_LIST capability, concurrency limit,
timeout and confined scanner as raw GET counting. Raw traversal semantics are unchanged; both modes now include explicit budget/completion fields.
Effective scans default to local-only Skill content: within the layout-owned
active and Pool Skill directories, nonlocal Skill subtrees are skipped before
their contents are enumerated. Exact legacy/Pool `skills-local` stores and
activation links resolving into those stores remain included and separately
counted. Ordinary workspace files remain included. This default also applies to
direct requests for a nonlocal Skill subtree, which return a completed zero
count; malformed or unauthorized requests retain their existing errors.
The filter is derived from the original layout roots, not the parents of
resolved local stores, so ordinary neighbours of a relocated store are retained.
It neither changes nor saves the supplied build-ignore snapshot. Explicit user
rules still take precedence, including rules excluding a local store or its
logical parent. Raw GET continues to count all Skill content.

Effective scans reuse one four-thread metadata reader pool within the existing
isolated worker; raw scans remain serial. Exclusions are filtered before stat,
and batches contain at most four tasks. Each batch drains before directory
recursion or descriptor cleanup, including on failure. The coordinator alone
updates total/local checkpoints; an observed metadata error is committed before
waiting for any blocked reader, so deadline cleanup cannot hide that error.
A partial result contains only confirmed coordinator progress, not prefetched
metadata, and is not guaranteed to match a serial scan's partial count.
Scan-completed diagnostics include `scan_workers` (the metadata concurrency
limit, four for effective and one for raw), `default_skill_filter` (`local_only`
or `none`), and aggregate `skipped_non_local_skills` entry counts, separate from
abnormal `skipped_links`. The HTTP response is unchanged. Timeout checkpoints
retain total/local counts but may not retain aggregate skip counts.


```bash
curl -X POST "$ENGINE_URL/api/file/count" \
  -H 'Content-Type: application/json' \
  -d '{"path":".","request_id":"preview-1","count_mode":"effective","paths":["workspace/runs"],"ignore_revision":3,"exclude_local_skills":false,"timeout_seconds":2}'
```

The original six policy fields are required; optional `timeout_seconds` defaults to 2.0 and follows the same finite (0,120] budget as GET. `ignore_revision` is a nonnegative integer, not a
boolean; `exclude_local_skills` must be the boolean `false`. Rules are literal
relative paths anchored to the canonical engine root, including when `path`
selects a subdirectory or uses an absolute address. A rule excludes itself and
all descendants using complete path segments (`runs` does not match `runs2`).
Rules accept the existing build-ignore normalization of leading `./` and trailing
`/`, and reject absolute paths, empty/parent components, controls and glob/filter
syntax. Each rule is at most 4096 characters; combined UTF-8 rule bytes are at
most 1 MiB. The JSON request is streamed with a 6 MiB + 64 KiB transport limit
before parsing (413 `count_policy_too_large`); invalid policy values return 422.
This larger transport bound accommodates JSON encoding and per-rule overhead.

The layout resolver supplies exact legacy local content roots, the Pool local
content root and the local bridge in both modes. Their ordinary paths and aliases
resolving into local content contribute to both file_count and
skills_local_file_count. Local membership follows logical or physical origin;
once traversal enters a local store, its outward links within allowed roots
retain local origin, including when entering the store through another alias. Similarly named ordinary business directories contribute
only to the total. A single traversal classifies each eligible regular file;
there is no second scan to compute the subset. User build-ignore rules still
prune logical subtrees before descent, removing matching entries from both
counts. Raw mode applies no user rules. The worker receives the bounded policy
and layout-owned local roots through stdin, never a URL query or user command.

Success adds `count_mode: "effective"`, `rule_source: "build_ignore"`, the exact
`ignore_revision`, and `exclude_local_skills: false` to the original
`path/file_count/skills_local_file_count/elapsed_ms/timeout_seconds/complete/timed_out` data. The Backend reads the authorized Bot's latest
build-ignore snapshot once per query and uses it for every selected instance.
An old Engine lacking this response contract is a failure, never a fallback to
raw totals. Multiple instances remain separate results and are not summed.

Effective requests must address the canonical main engine root. Independently
allowed extra roots (OpenClaw's `openclawExt`, or Claude Code's external cwd and
active Skills directory) return 501 `unsupported` when requested directly;
raw GET retains its existing ability to count them. Confined links reached from
the main root retain raw alias semantics. Local content targets remain included
and identified in the local subset. User rules match the logical alias path.

`rule_source` identifies the source of the user rules; it does not mean that
user rules are the only filtering applied by the scanner.

This is a live source-tree count after the selected user rules and the default
local-only Skill filter, not a count of
a completed release artifact: default build exclusions, extra sync roots,
materialization, generated configuration and later filesystem changes can make
the artifact differ. Runtime installation `.service_bot_publish_ignore` rules
are separate and are not applied here. Budget expiry returns committed partial
progress explicitly marked incomplete; non-timeout errors and caller cancellation
remain failures. Boundary and scan-completed logs include the
mode and rule revision; request logs include the non-sensitive rules, without
credentials or scanned child-file lists.

Completion diagnostics include `root_symlink_policy=follow_configured_targets`; no physical paths or file contents are added to this event.
