"""Bounded subprocess lifecycle for read-only file counting."""
from __future__ import annotations

import asyncio
import json
import logging
import mmap
from pathlib import Path
import sys
import threading
import tempfile
import time

from engine.community.kernel.file_count import (
    DEFAULT_TIMEOUT_SECONDS, FileCountError, FileCountPolicy, file_count_request_id, validate_timeout_seconds,
)
from engine.community.plugins.file_count_worker import (
    EFFECTIVE_SCAN_WORKERS, PROGRESS_ERRORS, PROGRESS_SIZE, START_SCAN, read_progress,
)

log = logging.getLogger("engine.file_count")
MAX_CONCURRENT_SCANS = 2
_SLOTS = threading.BoundedSemaphore(MAX_CONCURRENT_SCANS)
_WORKER = str(Path(__file__).with_name("file_count_worker.py"))


_REAPERS: set[asyncio.Task] = set()


async def _stop(process: asyncio.subprocess.Process) -> bool:
    """Bound cleanup even if a killed process remains in uninterruptible kernel I/O."""
    if process.returncode is None:
        try:
            process.terminate()
        except ProcessLookupError:
            pass
        try:
            await asyncio.wait_for(process.wait(), timeout=0.5)
        except TimeoutError:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(process.wait(), timeout=0.1)
            except TimeoutError:
                log.info("engine.file_count.cleanup", extra={
                    "status": "kill_pending", "pid": process.pid, "request_id": file_count_request_id.get(),
                })
                return False
    log.info("engine.file_count.cleanup", extra={
        "status": "reaped", "pid": process.pid, "request_id": file_count_request_id.get(),
    })
    return True


async def _reap_pending(process, progress, storage, slots, spawn=None) -> None:
    """Keep the original slot and checkpoint until an already-killed child exits."""
    try:
        if process is None:
            try:
                process = await spawn
            except (OSError, ValueError):
                log.info("engine.file_count.cleanup", extra={
                    "status": "spawn_failed", "request_id": file_count_request_id.get(),
                })
                return
            if await _stop(process):
                return
        await process.wait()
        log.info("engine.file_count.cleanup", extra={
            "status": "reaped", "pid": process.pid, "request_id": file_count_request_id.get(),
        })
    finally:
        progress.close()
        storage.close()
        slots.release()


async def count_files(
    root: Path, path: str, *, allowed_roots: tuple[Path, ...] | None = None,
    policy: FileCountPolicy | None = None, local_roots: tuple[Path, ...] = (),
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> dict:
    """Return complete observations, or committed progress after deadline cleanup."""
    timeout_seconds = validate_timeout_seconds(timeout_seconds)
    started = time.monotonic()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_seconds
    if not path.strip() or "\x00" in path or len(path) > 4096:
        raise FileCountError("invalid_path")
    if not _SLOTS.acquire(blocking=False):
        raise FileCountError("busy")
    spawn = None
    process = None
    storage = None
    progress = None
    timed_out = False
    cleanup_deferred = False
    reap_target = None
    slots = _SLOTS
    result = {}
    try:
        try:
            # COSEC: an anonymous temporary backing file is inherited only by the fixed worker.
            storage = tempfile.TemporaryFile()
            storage.truncate(PROGRESS_SIZE)
            progress = mmap.mmap(storage.fileno(), PROGRESS_SIZE)
            try:
                async with asyncio.timeout_at(deadline):
                    roots = allowed_roots if allowed_roots is not None else (root, root.parent / "openclawExt")
                    worker_args = [str(root), path, json.dumps([str(item) for item in roots])]
                    if policy is not None:
                        worker_args.append("effective")
                    payload = START_SCAN + json.dumps({
                        "paths": policy.paths if policy is not None else None,
                        "local_roots": [str(item) for item in local_roots],
                    }, ensure_ascii=False).encode("utf-8")
                    worker_args.extend(("--progress-fd", str(storage.fileno())))
                    # COSEC: fixed executable/module, no shell; only the checkpoint fd is inherited.
                    spawn = asyncio.create_task(asyncio.create_subprocess_exec(
                        sys.executable, _WORKER, *worker_args,
                        pass_fds=(storage.fileno(),),
                        stdin=asyncio.subprocess.PIPE,
                        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                    ))
                    process = await asyncio.shield(spawn)
                    if loop.time() >= deadline:
                        raise TimeoutError
                    # Release the worker only after owning its Process and checking the budget.
                    output, _ = await process.communicate(payload)
                if process.returncode != 0:
                    raise FileCountError("scan_failed")
                result = json.loads(output)
                if "error" in result:
                    raise FileCountError(result["error"])
            except TimeoutError:
                timed_out = True
        finally:
            async def cleanup():
                nonlocal cleanup_deferred, reap_target
                try:
                    target = process
                    if target is None and spawn is not None:
                        if not spawn.done():
                            # Startup has not delivered a Process; retain exactly one cleanup owner.
                            cleanup_deferred = True
                            return
                        try:
                            target = spawn.result()
                        except (OSError, ValueError):
                            return
                    if target is not None:
                        reap_target = target
                        cleanup_deferred = not await _stop(target)
                finally:
                    if not cleanup_deferred:
                        slots.release()

            # Keep checkpoint and slot until the child is reaped, even on repeated cancellation.
            closing = asyncio.create_task(cleanup())
            cancelled = False
            while not closing.done():
                try:
                    await asyncio.shield(closing)
                except asyncio.CancelledError:
                    cancelled = True
            closing.result()
            if cancelled:
                raise asyncio.CancelledError
        if timed_out:
            # The writer is reaped or has SIGKILL pending; read only a fully committed slot.
            count, local_count, state = (0, 0, 0) if cleanup_deferred and reap_target is None else read_progress(progress)
            if state >= 2:
                raise FileCountError(PROGRESS_ERRORS[state - 2] if state - 2 < len(PROGRESS_ERRORS) else "scan_failed")
            result = {"file_count": count, "skills_local_file_count": local_count}
            timed_out = state != 1
        count = result["file_count"]
        local_count = result["skills_local_file_count"]
        if type(count) is not int or type(local_count) is not int or not 0 <= local_count <= count:
            raise FileCountError("scan_failed")
        data = {"path": path, "file_count": count, "skills_local_file_count": local_count, "elapsed_ms": int((time.monotonic() - started) * 1000),
                "complete": not timed_out, "timed_out": timed_out, "timeout_seconds": timeout_seconds}
        log.info("engine.file_count.scan_completed", extra={
            "request_id": file_count_request_id.get(), **data,
            "skipped_links": result.get("skipped_links", {}),
            "default_skill_filter": "local_only" if policy is not None else "none",
            "skipped_non_local_skills": result.get("skipped_non_local_skills", 0),
            "skipped_root_owned": result.get("skipped_root_owned", 0),
            "scan_workers": EFFECTIVE_SCAN_WORKERS if policy is not None else 1,
            "root_symlink_policy": "follow_configured_targets",
            **(policy.metadata() if policy is not None else {}),
        })
        return data
    except (OSError, ValueError, KeyError, TypeError):
        raise FileCountError("scan_failed") from None
    finally:
        if cleanup_deferred:
            task = asyncio.create_task(_reap_pending(reap_target, progress, storage, slots, spawn))
            _REAPERS.add(task)
            task.add_done_callback(_REAPERS.discard)
        else:
            if progress is not None:
                progress.close()
            if storage is not None:
                storage.close()
