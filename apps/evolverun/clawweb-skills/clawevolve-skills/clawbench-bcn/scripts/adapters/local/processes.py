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

    def start(self, command, cwd, env, log, *, stderr_log=None):
        with ExitStack() as files:
            output = files.enter_context(log.open('a'))
            errors = files.enter_context(stderr_log.open('a')) if stderr_log else subprocess.STDOUT
            proc = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                    stdout=output, stderr=errors, start_new_session=True)
        self.children.append(proc)
        return proc

    def _solo_active(self, proc):
        # POSIX retains the group leader's PID until wait(). Never poll/reap
        # this child before its owned group is drained.
        if proc not in self.children or proc.returncode is not None:
            raise RuntimeError('Cannot establish Solo group ownership')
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
            raise RuntimeError('Solo group leader is no longer pinned')
        return active

    def solo_exit_code(self, proc):
        if proc.pid in self._solo_active(proc):
            return None
        return self.stop_solo(proc)

    def stop_solo(self, proc):
        active = self._solo_active(proc)
        for sig, seconds in ((signal.SIGTERM, 3), (signal.SIGKILL, 5)):
            if not active:
                break
            os.killpg(proc.pid, sig)
            deadline = time.monotonic() + seconds
            while active and time.monotonic() < deadline:
                time.sleep(.05)
                active = self._solo_active(proc)
        if active:
            raise RuntimeError('Solo group still contains active processes')
        return proc.wait()

    def stop(self):
        failures = []
        for proc in reversed(self.children):
            # A live child is the ownership proof. Do not signal a recycled PID.
            if proc.poll() is not None:
                continue
            try:
                os.killpg(proc.pid, signal.SIGTERM)
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait(timeout=5)
            except ProcessLookupError:
                pass
            except Exception:
                failures.append(proc.pid)
        if failures:
            raise RuntimeError(f'Owned processes did not stop: {failures}')


def wait_ready(proc, check, timeout, label):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f'{label} exited before ready; inspect its private log')
        if check():
            return
        time.sleep(.5)
    raise RuntimeError(f'{label} startup timed out; inspect its private log')
