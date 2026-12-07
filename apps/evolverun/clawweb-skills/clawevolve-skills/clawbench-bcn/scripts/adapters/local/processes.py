"""Own only child process groups created by this run; never kill by port/name."""
from contextlib import ExitStack
import os
import signal
import socket
import subprocess
import time


def listening(port):
    with socket.socket() as sock:
        sock.settimeout(.3)
        return sock.connect_ex(('127.0.0.1', port)) == 0


class Processes:
    def __init__(self):
        self.children = []
        self.drained = set()

    def start(self, command, cwd, env, log, *, stderr_log=None):
        with ExitStack() as files:
            output = files.enter_context(log.open('a'))
            errors = files.enter_context(stderr_log.open('a')) if stderr_log else subprocess.STDOUT
            proc = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                    stdout=output, stderr=errors, start_new_session=True)
        self.children.append(proc)
        return proc

    def _active_members(self, proc):
        # POSIX retains the group leader's PID until wait(). Never poll/reap
        # this child before its owned group is drained.
        if proc not in self.children or proc.returncode is not None:
            raise RuntimeError('Cannot establish process group ownership')
        rows = subprocess.check_output(
            ['ps', '-A', '-o', 'pid=', '-o', 'pgid=', '-o', 'stat='], text=True)
        active = set()
        leader = False
        for row in rows.splitlines():
            pid, group, state = row.split()
            if int(group) == proc.pid:
                leader |= int(pid) == proc.pid
                if not state.startswith('Z'):
                    active.add(int(pid))
        if not leader:
            raise RuntimeError('process group leader is no longer pinned')
        return active

    def exit_code(self, proc):
        if proc.pid in self._active_members(proc):
            return None
        return self.stop_group(proc)

    def stop_group(self, proc, term_timeout=3):
        if proc in self.drained:
            return proc.returncode
        active = self._active_members(proc)
        for sig, seconds in ((signal.SIGTERM, term_timeout), (signal.SIGKILL, 5)):
            if not active:
                break
            os.killpg(proc.pid, sig)
            deadline = time.monotonic() + seconds
            while active and time.monotonic() < deadline:
                time.sleep(.05)
                active = self._active_members(proc)
        if active:
            raise RuntimeError('process group still contains active processes')
        code = proc.wait()
        self.drained.add(proc)
        return code

    def stop(self):
        failures = []
        for proc in reversed(self.children):
            try:
                self.stop_group(proc, term_timeout=15)
            except Exception:
                failures.append(proc.pid)
        if failures:
            raise RuntimeError(f'Owned processes did not stop: {failures}')


def wait_ready(proc, check, timeout, label, processes):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if processes.exit_code(proc) is not None:
            raise RuntimeError(f'{label} exited before ready; inspect its private log')
        if check():
            return
        time.sleep(.5)
    raise RuntimeError(f'{label} startup timed out; inspect its private log')
