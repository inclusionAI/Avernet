# Task execution identity log

Emit one INFO event immediately before a registered task handler is dispatched, containing worker_id, task_id and task_type. Use the existing per-process worker identity. Do not log task payloads, change queue ownership, add execution context APIs or change outcomes.

Verify the log exists when the handler starts, identifies the actual claimed task/worker, and excludes a payload credential. Retain the missing-handler failure path without emitting a misleading execution-start event. Run queue regressions, static checks and local/remote CI.

Rebase onto authoritative GitHub REL20261201, submit a single-commit PR, do not merge/deploy or modify OCB/gitlink.
