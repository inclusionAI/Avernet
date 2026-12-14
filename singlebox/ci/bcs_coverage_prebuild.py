#!/usr/bin/env python3
"""Own the instrumented build process group and publish an atomic join result.

The independent timing overlaps stack_setup/stack_start; it must not be summed
with those parent phase durations.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import time


class Cancelled(Exception):
    def __init__(self, signum: int):
        self.signum = signum


def cancel(signum, _frame):
    raise Cancelled(signum)


def supervise(command: list[str], status_file: Path, keep_success_descendants: bool = False) -> int:
    process = None
    code = 1
    start = time.monotonic()
    handlers = {sig: signal.signal(sig, cancel) for sig in (signal.SIGTERM, signal.SIGINT)}
    try:
        # Publish ownership before a pending signal can interrupt Popen's
        # return path; otherwise a just-spawned Cargo tree could escape cleanup.
        old_mask = signal.pthread_sigmask(signal.SIG_BLOCK, handlers)
        try:
            process = subprocess.Popen(
                command, start_new_session=True,
                preexec_fn=lambda: signal.pthread_sigmask(signal.SIG_SETMASK, old_mask),
            )
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, old_mask)
        code = process.wait()
    except Cancelled as exc:
        code = 128 + exc.signum
    finally:
        for sig in handlers:
            signal.signal(sig, signal.SIG_IGN)
        if process is not None and (code != 0 or not keep_success_descendants):
            # Signal the group even when its leader exited: Cargo/rustc/linker
            # descendants must never survive a failed or cancelled build.
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(process.pid, sig)
                except ProcessLookupError:
                    pass
                if sig == signal.SIGTERM:
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        pass
            process.wait()
        timing = {'phase': 'startup_command' if keep_success_descendants else 'bcs_coverage_prebuild', 'exit_code': code,
                  'duration_seconds': round(time.monotonic() - start, 3),
                  'overlaps': ['stack_setup', 'stack_start']}
        status_file.with_suffix('.timing.json').write_text(json.dumps(timing) + '\n')
        temporary = status_file.with_suffix('.tmp')
        temporary.write_text(str(code) + '\n')
        temporary.replace(status_file)
        for sig, handler in handlers.items():
            signal.signal(sig, handler)
    return code


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--keep-success-descendants', action='store_true')
    parser.add_argument('status_file', type=Path)
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    raise SystemExit(supervise(args.command, args.status_file, args.keep_success_descendants))
