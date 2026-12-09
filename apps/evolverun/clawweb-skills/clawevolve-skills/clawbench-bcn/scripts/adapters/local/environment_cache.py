"""Local bootstrap: provision pinned dependencies once, separately from episode state."""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import signal
import subprocess
import sys
import time


def _preparation_env():
    preparation_keys = ('PATH', 'HOME', 'TMPDIR', 'LANG', 'LC_ALL', 'HTTP_PROXY', 'HTTPS_PROXY', 'NO_PROXY',
                        'http_proxy', 'https_proxy', 'no_proxy', 'SSL_CERT_FILE', 'SSL_CERT_DIR')
    preparation_env = {key: os.environ[key] for key in preparation_keys if key in os.environ}
    preparation_env.update(PYTHONDONTWRITEBYTECODE='1', PYTHONNOUSERSITE='1',
                           GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull)
    return preparation_env

class EnvironmentCache:
    def __init__(self, case_root, case_id, spec, config, output, override):
        self.case_root, self.case_id, self.spec = Path(case_root), case_id, spec
        self.config, self.output, self.override = config, output, override
        self.process = None
        self.stopped = True
        self.manifest_sha = hashlib.sha256(spec['asset_manifest'].read_bytes()).hexdigest()
        inputs = [spec['asset_manifest'].read_bytes(), spec['prepare'].read_bytes(),
                  platform.system().encode(), platform.machine().encode()]
        controls = spec['prepare'].with_name('controls.py')
        if not controls.is_file():
            controls = self.case_root / 'controls.py'
        if controls.is_file():
            inputs.append(controls.read_bytes())
        self.key = hashlib.sha256(b'\0'.join(inputs)).hexdigest()

    def ready(self, directory):
        marker = directory / 'environment.json'
        if not marker.is_file() or marker.is_symlink():
            return False
        try:
            data = json.loads(marker.read_text())
        except (ValueError, OSError):
            return False
        if not isinstance(data, dict) or data.get('schema_version') != 1:
            return False
        source = data.get('asset_manifest_sha256', data.get('manifest_sha256'))
        if source != self.manifest_sha:
            return False
        baseline = data.get('baseline')
        if not (data.get('controls_passed') is True
                or isinstance(baseline, dict) and baseline.get('passed') is True):
            return False
        if not any(key in data for key in ('python', 'ci_python', 'node_platform')):
            return False
        for key in ('python', 'ci_python'):
            if key in data and (not isinstance(data[key], str) or not Path(data[key]).is_file()):
                return False
        if 'node_platform' in data:
            machine = {'aarch64': 'arm64', 'x86_64': 'x64'}.get(platform.machine(), platform.machine())
            if data['node_platform'] != platform.system().lower() + '-' + machine:
                return False
            if not (directory / 'node/bin/node').is_file():
                return False
            if not (directory / 'dependencies/node_modules/jest/bin/jest.js').is_file():
                return False
        return True

    @contextmanager
    def locked(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('a') as stream:
            notice = 0
            while True:
                try:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() - notice >= 30:
                        self.output.progress('等待另一轮完成同版本依赖准备')
                        notice = time.monotonic()
                    time.sleep(.2)
            try:
                yield
            finally:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)

    def ensure(self):
        if self.override is not None:
            directory = Path(self.override).expanduser().resolve()
            if not self.ready(directory):
                raise ValueError('Explicit environment is not prepared for this Case')
            self.output.progress('复用指定的固定依赖: ' + str(directory))
            return directory, 'explicit'
        cache_root = self.config.get('environment_cache_dir')
        if cache_root is None:
            cache_root = Path(os.environ.get('CLAWBENCH_ENV_CACHE') or '~/.cache/clawbench-bcn/environments').expanduser().resolve()
        directory = cache_root / self.case_id / self.key[:24]
        if directory.resolve().is_relative_to(self.case_root):
            raise ValueError('Dependency cache must be outside the Case source directory')
        # Only this managed slot is writable; existing prepared directories are read-only inputs.
        with self.locked(directory.with_name(directory.name + '.lock')):
            if self.ready(directory):
                self.output.progress('复用固定依赖缓存: ' + str(directory))
                return directory, 'managed-cache'
            for relative in self.spec['reuse_directories']:
                candidate = (self.config['repository'] / relative).resolve()
                if self.ready(candidate):
                    self.output.progress('复用已有固定依赖: ' + str(candidate))
                    return candidate, 'existing'
            directory.mkdir(parents=True, exist_ok=True)
            (directory / 'environment.json').unlink(missing_ok=True)
            self.output.progress('首次准备固定依赖，进度见 environment-preparation.log；完成后自动复用')
            self._prepare(directory)
            if not self.ready(directory):
                raise ValueError('Preparation did not produce a valid dependency environment')
            return directory, 'prepared'

    def _prepare(self, directory):
        log_path = self.output.directory / 'environment-preparation.log'
        began = notice = time.monotonic()
        command = [sys.executable, '-u', '-B', str(self.spec['prepare']), '--directory', str(directory)]
        env = self.config.get('preparation_env')
        if env is None:
            env = _preparation_env()
        with log_path.open('w') as log:
            self.process = subprocess.Popen(command, cwd=self.case_root,
                env=env, stdin=subprocess.DEVNULL,
                stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            self.stopped = False
            try:
                while self.process.poll() is None:
                    now = time.monotonic()
                    if now - began >= 3600:
                        raise TimeoutError('Dependency preparation exceeded one hour')
                    if now - notice >= 30:
                        self.output.progress(f'依赖准备中；已用 {int(now - began)}s，详见 {log_path}')
                        notice = now
                    time.sleep(.2)
                if self.process.returncode:
                    self.output.progress(f'依赖准备失败，退出码 {self.process.returncode}；查看 {log_path}')
                    raise RuntimeError('Pinned dependency preparation failed')
            finally:
                self.stop()

    def stop(self):
        if self.process and self.process.poll() is None:
            # SIGINT lets the existing setup scripts unwind their owned subprocesses.
            for sig, timeout in ((signal.SIGINT, 15), (signal.SIGTERM, 5), (signal.SIGKILL, 5)):
                try:
                    os.killpg(self.process.pid, sig)
                except ProcessLookupError:
                    break
                try:
                    self.process.wait(timeout=timeout)
                    break
                except subprocess.TimeoutExpired:
                    continue
        self.stopped = self.process is None or self.process.poll() is not None
        if not self.stopped:
            raise RuntimeError('Dependency preparation process did not stop')
