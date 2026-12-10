"""Real worker deadlines return committed progress and stop scanning."""
import asyncio
import os
import sys
import time

import pytest

from engine.community.plugins import file_count as scanner


@pytest.mark.asyncio
@pytest.mark.parametrize("seen,local_seen", [(0, 0), (7, 3)])
async def test_deadline_reaps_blocked_worker_and_returns_committed_progress(tmp_path, monkeypatch, seen, local_seen):
    original = asyncio.create_subprocess_exec
    processes = []

    async def spawn(*args, **kwargs):
        # Fixed child seam: publish progress, then block without checking a cooperative deadline.
        fd = kwargs["pass_fds"][0]
        script = (f"import mmap,time,runpy; Progress=runpy.run_path({scanner._WORKER!r})['Progress']; "
                  f"state=Progress(mmap.mmap({fd},49)); "
                  f"[state.advance(i < {local_seen}) for i in range({seen})]; time.sleep(60)")
        process = await original(sys.executable, "-c", script, **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(scanner.asyncio, "create_subprocess_exec", spawn)
    before = time.monotonic()
    result = await scanner.count_files(tmp_path, ".", timeout_seconds=0.25)
    assert result["file_count"] == seen
    assert result["skills_local_file_count"] == local_seen
    assert result["timed_out"] is True and result["complete"] is False
    assert result["timeout_seconds"] == 0.25
    assert time.monotonic() - before < 2
    assert processes[0].returncode is not None
    with pytest.raises(ProcessLookupError):
        os.kill(processes[0].pid, 0)


@pytest.mark.asyncio
async def test_completed_count_has_budget_evidence_and_slot_recovers(tmp_path):
    (tmp_path / "one").write_text("file")
    result = await scanner.count_files(tmp_path, ".", timeout_seconds=2.0)
    assert result["file_count"] == 1
    assert result["complete"] is True and result["timed_out"] is False
    assert result["timeout_seconds"] == 2.0


@pytest.mark.parametrize("value", [0, -1, 121, float("inf"), float("nan"), True])
@pytest.mark.asyncio
async def test_invalid_budget_is_rejected(tmp_path, value):
    from engine.community.kernel.file_count import FileCountError

    with pytest.raises(FileCountError, match="invalid_timeout"):
        await scanner.count_files(tmp_path, ".", timeout_seconds=value)



def test_checkpoint_reader_ignores_uncommitted_slot():
    import mmap
    import struct
    from engine.community.plugins.file_count_worker import Progress, read_progress

    with mmap.mmap(-1, 49) as buffer:
        state = Progress(buffer)
        state.advance(True)
        state.advance()
        inactive = 1 - buffer[48]
        struct.pack_into("=Q", buffer, inactive * 24, 999999)
        assert read_progress(buffer) == (2, 1, 0)


@pytest.mark.asyncio
async def test_nested_progress_survives_blocked_subtree_return(tmp_path, monkeypatch):
    root = tmp_path / "nested"
    root.mkdir()
    for name in ("one", "two", "three"):
        (root / name).write_text("one")
    original = asyncio.create_subprocess_exec

    async def spawn(*args, **kwargs):
        fd = kwargs["pass_fds"][0]
        script = f"""
import mmap,runpy,time
from pathlib import Path
worker=runpy.run_path({scanner._WORKER!r})
real=worker['_scan']
def blocking(fd,physical,*args,**kwargs):
    result=real(fd,physical,*args,**kwargs)
    if physical.name=='nested': time.sleep(60)
    return result
real.__globals__['_scan']=blocking
progress=worker['Progress'](mmap.mmap({fd},49))
worker['count']({str(tmp_path)!r},'.',progress=progress,local_roots=(Path({str(root)!r}),))
"""
        return await original(sys.executable, "-c", script, **kwargs)

    monkeypatch.setattr(scanner.asyncio, "create_subprocess_exec", spawn)
    result = await scanner.count_files(tmp_path, ".", timeout_seconds=0.25)
    assert result["file_count"] == 3 and result["timed_out"] is True
    assert result["skills_local_file_count"] == 3


@pytest.mark.asyncio
async def test_observed_error_is_not_converted_to_partial_at_deadline(tmp_path, monkeypatch):
    from engine.community.kernel.file_count import FileCountError
    original = asyncio.create_subprocess_exec

    async def spawn(*args, **kwargs):
        fd = kwargs["pass_fds"][0]
        script = f"""
import mmap,runpy,time
worker=runpy.run_path({scanner._WORKER!r})
progress=worker['Progress'](mmap.mmap({fd},49))
progress.advance()
progress.publish(2+worker['PROGRESS_ERRORS'].index('permission_denied'))
time.sleep(60)
"""
        return await original(sys.executable, "-c", script, **kwargs)

    monkeypatch.setattr(scanner.asyncio, "create_subprocess_exec", spawn)
    with pytest.raises(FileCountError, match="permission_denied"):
        await scanner.count_files(tmp_path, ".", timeout_seconds=0.25)


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["success", "error", "cancel"])
async def test_checkpoint_resources_are_closed_on_every_exit(tmp_path, monkeypatch, action):
    files, maps = [], []
    real_file = scanner.tempfile.TemporaryFile
    real_map = scanner.mmap.mmap

    def create_file(*args, **kwargs):
        value = real_file(*args, **kwargs)
        files.append(value)
        return value

    def create_map(*args, **kwargs):
        value = real_map(*args, **kwargs)
        maps.append(value)
        return value

    monkeypatch.setattr(scanner.tempfile, "TemporaryFile", create_file)
    monkeypatch.setattr(scanner.mmap, "mmap", create_map)
    if action == "cancel":
        original = asyncio.create_subprocess_exec
        ready = asyncio.Event()
        async def spawn(*args, **kwargs):
            process = await original(sys.executable, "-c", "import time;time.sleep(60)", **kwargs)
            ready.set()
            return process
        monkeypatch.setattr(scanner.asyncio, "create_subprocess_exec", spawn)
        task = asyncio.create_task(scanner.count_files(tmp_path, "."))
        await ready.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    elif action == "error":
        from engine.community.kernel.file_count import FileCountError
        with pytest.raises(FileCountError, match="path_not_found"):
            await scanner.count_files(tmp_path, "missing")
    else:
        assert (await scanner.count_files(tmp_path, "."))["complete"] is True
    assert files and all(value.closed for value in files)
    assert maps and all(value.closed for value in maps)


@pytest.mark.asyncio
async def test_unfinished_reaping_is_bounded_and_retains_capacity_until_exit(tmp_path, monkeypatch):
    import threading
    from engine.community.kernel.file_count import FileCountError

    real_spawn = asyncio.create_subprocess_exec
    released = asyncio.Event()
    storage = []
    real_file = scanner.tempfile.TemporaryFile
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(scanner, "_SLOTS", slots)

    def create_file(*args, **kwargs):
        file = real_file(*args, **kwargs)
        storage.append(file)
        return file

    class DelayedWait:
        def __init__(self, child):
            self.child = child
        def __getattr__(self, name):
            return getattr(self.child, name)
        @property
        def returncode(self):
            return self.child.returncode if released.is_set() else None
        async def wait(self):
            await released.wait()
            return await self.child.wait()

    async def spawn(*args, **kwargs):
        child = await real_spawn(sys.executable, "-c", "import time;time.sleep(60)", **kwargs)
        return DelayedWait(child)

    monkeypatch.setattr(scanner.tempfile, "TemporaryFile", create_file)
    monkeypatch.setattr(scanner.asyncio, "create_subprocess_exec", spawn)
    started = time.monotonic()
    result = await scanner.count_files(tmp_path, ".", timeout_seconds=0.05)
    assert time.monotonic() - started < 1.5
    assert result["complete"] is False and result["file_count"] == 0
    assert not storage[0].closed
    with pytest.raises(FileCountError, match="busy"):
        await scanner.count_files(tmp_path, ".")
    released.set()
    await asyncio.wait_for(asyncio.gather(*scanner._REAPERS), 1)
    assert storage[0].closed
    assert slots.acquire(blocking=False)
    slots.release()


@pytest.mark.asyncio
async def test_pending_spawn_returns_at_budget_and_has_one_cleanup_owner(tmp_path, monkeypatch, caplog):
    import threading
    from engine.community.kernel.file_count import FileCountError

    caplog.set_level("INFO", logger="engine.file_count")
    original = asyncio.create_subprocess_exec
    deliver = asyncio.Event()
    created = asyncio.Event()
    children = []
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(scanner, "_SLOTS", slots)

    async def spawn(*args, **kwargs):
        child = await original(sys.executable, "-c", "import time;time.sleep(60)", **kwargs)
        children.append(child)
        created.set()
        await deliver.wait()
        return child

    monkeypatch.setattr(scanner.asyncio, "create_subprocess_exec", spawn)
    task = asyncio.create_task(scanner.count_files(tmp_path, ".", timeout_seconds=0.1))
    await created.wait()
    result = await asyncio.wait_for(task, 1)
    assert result["file_count"] == 0 and result["timed_out"] is True
    with pytest.raises(FileCountError, match="busy"):
        await scanner.count_files(tmp_path, ".")
    assert len(scanner._REAPERS) == 1
    deliver.set()
    await asyncio.wait_for(asyncio.gather(*scanner._REAPERS), 1)
    assert children[0].returncode is not None
    reaped = [r for r in caplog.records if r.msg == "engine.file_count.cleanup"
              and getattr(r, "status", None) == "reaped" and r.pid == children[0].pid]
    assert len(reaped) == 1
    assert slots.acquire(blocking=False)
    slots.release()


@pytest.mark.asyncio
@pytest.mark.parametrize("effective,cancel", [(False, False), (True, False), (False, True)])
async def test_delayed_process_delivery_never_starts_real_scan_after_deadline(tmp_path, monkeypatch, effective, cancel):
    import mmap
    from engine.community.kernel.file_count import FileCountPolicy
    from engine.community.plugins.file_count_worker import read_progress

    for index in range(30):
        (tmp_path / str(index)).write_text("one")
    original = asyncio.create_subprocess_exec
    delivered = asyncio.Event()
    created = asyncio.Event()
    child_maps = []
    children = []

    async def spawn(*args, **kwargs):
        # Use production main/count/Progress, slowing real file confirmations to observe continuation.
        fd = kwargs["pass_fds"][0]
        script = f"""
import runpy,time,sys
worker=runpy.run_path({scanner._WORKER!r})
real=worker['Progress'].advance
def slow(self, *args, **kwargs):
    real(self, *args, **kwargs)
    time.sleep(.02)
worker['Progress'].advance=slow
sys.argv[0]={scanner._WORKER!r}
worker['main']()
"""
        child = await original(sys.executable, "-c", script, *args[2:], **kwargs)
        children.append(child)
        child_maps.append(mmap.mmap(fd, 49))
        created.set()
        await delivered.wait()
        return child

    monkeypatch.setattr(scanner.asyncio, "create_subprocess_exec", spawn)
    options = {"policy": FileCountPolicy((), 1)} if effective else {}
    task = asyncio.create_task(scanner.count_files(tmp_path, ".", timeout_seconds=.1, **options))
    await created.wait()
    if cancel:
        task.cancel()
    try:
        if cancel:
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            result = await asyncio.wait_for(task, 1)
            assert result["file_count"] == 0 and result["timed_out"] is True
        first = read_progress(child_maps[0])[0]
        await asyncio.sleep(.15)
        later = read_progress(child_maps[0])[0]
        assert first == later == 0
        assert children[0].returncode is None  # Alive awaiting permission, not scanning.
    finally:
        delivered.set()
        if scanner._REAPERS:
            await asyncio.wait_for(asyncio.gather(*scanner._REAPERS), 1)
        for buffer in child_maps:
            buffer.close()


@pytest.mark.asyncio
async def test_scan_deadline_uses_event_loop_clock_with_positive_offset(tmp_path, monkeypatch):
    (tmp_path / "one").write_text("ordinary")
    loop = asyncio.get_running_loop()
    original_time = loop.time
    with monkeypatch.context() as patch:
        patch.setattr(loop, "time", lambda: original_time() + 10000)
        try:
            result = await scanner.count_files(tmp_path, ".", timeout_seconds=1.0)
            assert result["complete"] is True and result["timed_out"] is False
            assert result["file_count"] == 1
        finally:
            if scanner._REAPERS:
                await asyncio.gather(*scanner._REAPERS)


@pytest.mark.asyncio
@pytest.mark.parametrize("error_first", [False, True])
async def test_effective_metadata_error_precedes_deadline_while_other_stat_blocks(tmp_path, monkeypatch, error_first):
    from engine.community.kernel.file_count import FileCountError, FileCountPolicy

    for name in ("a", "b", "c", "d"):
        (tmp_path / name).write_text("file")
    original = asyncio.create_subprocess_exec
    children = []

    async def spawn(*args, **kwargs):
        script = f"""
import runpy,sys,time,threading
from contextlib import contextmanager
worker=runpy.run_path({scanner._WORKER!r})
real=worker['os'].scandir
started=threading.Event()
class Entry:
    def __init__(self, entry): self.entry,self.name=entry,entry.name
    def is_file(self, *, follow_symlinks):
        # Model a filesystem whose unknown d_type needs the blocking metadata lookup.
        self.stat(follow_symlinks=follow_symlinks)
        return self.entry.is_file(follow_symlinks=follow_symlinks)
    def stat(self, *, follow_symlinks):
        if self.name=={'a' if error_first else 'b'!r}:
            started.wait(2)
            raise PermissionError('private metadata error')
        started.set()
        time.sleep(60)
        return self.entry.stat(follow_symlinks=follow_symlinks)
@contextmanager
def scan(fd):
    with real(fd) as entries:
        yield iter(Entry(entry) for entry in sorted(entries,key=lambda item:item.name))
worker['os'].scandir=scan
sys.argv[0]={scanner._WORKER!r}
worker['main']()
"""
        child = await original(sys.executable, "-c", script, *args[2:], **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(scanner.asyncio, "create_subprocess_exec", spawn)
    with pytest.raises(FileCountError, match="permission_denied"):
        await scanner.count_files(tmp_path, ".", policy=FileCountPolicy((), 1), timeout_seconds=.5)
    assert children[0].returncode is not None
    with pytest.raises(ProcessLookupError):
        os.kill(children[0].pid, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("effective,workers", [(False, 1), (True, 4)])
async def test_completed_scan_diagnostics_report_metadata_concurrency(tmp_path, caplog, effective, workers):
    from engine.community.kernel.file_count import FileCountPolicy

    caplog.set_level("INFO", logger="engine.file_count")
    (tmp_path / "file").write_text("file")
    result = await scanner.count_files(tmp_path, ".", policy=FileCountPolicy((), 1) if effective else None)
    assert result["file_count"] == 1 and result["complete"] is True
    record = next(r for r in caplog.records if r.msg == "engine.file_count.scan_completed")
    assert record.scan_workers == workers
    assert record.metadata_strategy == ("direntry_file_type" if effective else "stat")
    assert record.file_count == 1 and record.timeout_seconds == 2.0


@pytest.mark.asyncio
async def test_effective_blocked_metadata_returns_only_committed_batch_and_releases_slot(tmp_path, monkeypatch):
    from engine.community.kernel.file_count import FileCountPolicy

    for name in [f"{prefix}{index}" for prefix in ("a", "z") for index in range(4)]:
        (tmp_path / name).write_text("file")
    original = asyncio.create_subprocess_exec
    children = []

    async def spawn(*args, **kwargs):
        script = f"""
import runpy,sys,time
from contextlib import contextmanager
worker=runpy.run_path({scanner._WORKER!r})
real=worker['os'].scandir
class Entry:
    def __init__(self, entry): self.entry,self.name=entry,entry.name
    def is_file(self, *, follow_symlinks):
        # Model a filesystem whose unknown d_type needs the blocking metadata lookup.
        self.stat(follow_symlinks=follow_symlinks)
        return self.entry.is_file(follow_symlinks=follow_symlinks)
    def stat(self, *, follow_symlinks):
        if self.name.startswith('z'): time.sleep(60)
        return self.entry.stat(follow_symlinks=follow_symlinks)
@contextmanager
def scan(fd):
    with real(fd) as entries:
        yield iter(Entry(entry) for entry in sorted(entries,key=lambda item:item.name))
worker['os'].scandir=scan
sys.argv[0]={scanner._WORKER!r}
worker['main']()
"""
        child = await original(sys.executable, "-c", script, *args[2:], **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(scanner.asyncio, "create_subprocess_exec", spawn)
    result = await scanner.count_files(tmp_path, ".", policy=FileCountPolicy((), 1),
                                       local_roots=(tmp_path,), timeout_seconds=.5)
    assert result["file_count"] == result["skills_local_file_count"] == 4
    assert result["complete"] is False and result["timed_out"] is True
    assert children[0].returncode is not None
    with pytest.raises(ProcessLookupError):
        os.kill(children[0].pid, 0)
    monkeypatch.setattr(scanner.asyncio, "create_subprocess_exec", original)
    assert (await scanner.count_files(tmp_path, "."))["file_count"] == 8
