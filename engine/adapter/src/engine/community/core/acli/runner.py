"""``AcliRunner`` — the only code in the engine that executes ``acli``.

``acli`` is the client for the internal CLI market: it installs a tool by its
market name and uninstalls what it installed. (Searching the market is the
platform's job; it needs no container.) The
platform reaches this through ``/api/cli/acli/*`` so a bot can gain or lose a
tool without a restart.

**Every call is a fixed argv.** ``create_subprocess_exec`` with no shell, so a
name or keyword is one argument and can never become a second command. Inputs
are still validated before a process starts, because an argument that begins
with ``-`` would be read by acli as a flag.

Market tools and their acli ledger live together on the local runtime disk.
``HOME`` and ``ACLI_HOME`` point at the sibling ``acli-home`` directory.
The old NAS ledger is visible until the operation migrates it.
Install and uninstall share a file lock with migration and bundle packaging.

**Failures raise :class:`AcliError`** with a short code and acli's own error
text, masked and bounded. Raw output is logged (masked, truncated) and never
returned: it is a tool's chatter, not an API.
"""
from __future__ import annotations

import asyncio
import fcntl
import json
import logging
import os
import re
import signal
import stat
import time
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

log = logging.getLogger("engine.acli")

#: A market name: ``dataphin``, ``deepinsight-cli``, ``yuntu-cli``. The first
#: character is never ``-``, so a name cannot be read as a flag. Refused:
#: ``name@version`` (acli records installs by bare name, so a pinned name could
#: be installed but never found again to uninstall) and npm package names such
#: as ``@antcli/yuntu-cli`` (not market names, and a ``/`` could not be
#: addressed by the platform's ``DELETE …/clis/{cli_code}``).
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_MAX_NAME_LENGTH = 256
#: The directory acli is told to install into must be a ``bin`` directory:
#: binary products land in it directly, and npm products treat its parent as
#: their prefix, so both kinds end up in the same ``PATH`` entry.
_INSTALL_DIR_NAME = "bin"
ACLI_HOME_NAME = "acli-home"
CLI_BUNDLE_LOCK = "/tmp/agentclaw-cli.lock"
NPM_CONFIG_CACHE_DIR = "/tmp/agentclaw-npm-cache"
XDG_CACHE_HOME_DIR = "/tmp/agentclaw-cache"

#: Bound each install or uninstall, including waiting for a bundle pack.
CHANGE_TIMEOUT_SECONDS = 1800.0
QUERY_TIMEOUT_SECONDS = 30.0
#: How long to wait for a killed process group to be reaped before giving up
#: on it. Bounded so a process that ignores the kill cannot hold the request.
_REAP_TIMEOUT_SECONDS = 5.0

_MAX_LOGGED_OUTPUT = 4096
_MAX_ERROR_MESSAGE = 512
_SECRET_RE = re.compile(
    r"(?i)((?:token|secret|password|passwd|api[_-]?key|access[_-]?key|authorization|"
    r"cookie|credential)[\"']?\s*[:=]\s*[\"']?(?:bearer\s+)?|bearer\s+)([^\s\"',;&]+)"
)


def _open_cli_bundle_lock(path: str) -> int:
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        return os.open(path, flags)
    except FileNotFoundError:
        try:
            return os.open(path, flags | os.O_CREAT | os.O_EXCL, 0o644)
        except FileExistsError:
            return os.open(path, flags)


class AcliError(Exception):
    """acli could not do what was asked.

    ``code`` is one of ``invalid_input``, ``acli_unavailable``, ``timeout``,
    ``bad_output``, ``install_failed``, ``uninstall_failed``, ``list_failed``,
    ``revert_failed``.
    ``message`` is safe to return to a caller.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class AcliTool:
    """One CLI described by the Market ledger or observed in the Default bin."""

    name: str
    command: str
    description: str
    version: str
    source: Literal["market", "default"] = "market"


#: Called with the pid of each acli process as it starts. acli leads its own
#: process group, so the pid is also the group id to kill.
SpawnHook = Callable[[int], None]


def mask_secrets(text: str) -> str:
    """Replace credential-looking values with ``****``."""
    return _SECRET_RE.sub(lambda m: f"{m.group(1)}****", text)


def validate_name(name: str) -> str:
    if (
        not isinstance(name, str)
        or len(name) > _MAX_NAME_LENGTH
        or not _NAME_RE.fullmatch(name)
        or ".." in name
    ):
        raise AcliError("invalid_input", f"invalid acli tool name: {name!r}")
    return name


def validate_install_dir(install_dir: str) -> Path:
    path = Path(install_dir) if isinstance(install_dir, str) else None
    if (
        path is None
        or not path.is_absolute()
        or ".." in path.parts
        or path.name != _INSTALL_DIR_NAME
    ):
        raise AcliError(
            "invalid_input",
            f"install_dir must be an absolute path ending in /{_INSTALL_DIR_NAME}: "
            f"{install_dir!r}",
        )
    return path


def acli_home_for(install_dir: Path) -> Path:
    """Keep the acli ledger beside the binaries it describes."""
    return install_dir.parent / ACLI_HOME_NAME


def _installed_tool(tools: list[Mapping[str, Any]], name: str) -> AcliTool | None:
    """The installed tool ``name`` refers to, or ``None``.

    ``name`` is normally the market name, but an install requested by alias
    (``di``) records the market name (``deepinsight-cli``); matching the
    command as well lets the cleanup of such an install still find it.
    """
    match = next((t for t in tools if t["name"] == name), None)
    if match is None:
        match = next((t for t in tools if t.get("command") == name), None)
    if match is None:
        return None
    return _market_tool(match)


def _market_tool(tool: Mapping[str, Any]) -> AcliTool:
    return AcliTool(
        name=str(tool["name"]),
        command=str(tool.get("command") or ""),
        description=str(tool.get("description") or ""),
        version=str(tool.get("version") or ""),
    )


def _bounded(text: str, limit: int) -> str:
    masked = mask_secrets(text)
    return masked if len(masked) <= limit else masked[:limit] + "…"


def _parse_json(stdout: str) -> dict[str, Any] | None:
    """The JSON object acli printed, or ``None``.

    acli can print a blank line before its JSON, so decoding starts at the
    first ``{`` rather than at byte 0.
    """
    start = stdout.find("{")
    if start < 0:
        return None
    try:
        value, _ = json.JSONDecoder().raw_decode(stdout[start:])
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


class AcliRunner:
    """Run acli. Each call is one acli process; callers keep changes one at a time."""

    def __init__(
        self, *, environ: Mapping[str, str], install_dir: str, executable: str = "acli",
        legacy_install_dir: str | None = None,
        default_bin_dir: str | None = None, default_cli_aliases: Mapping[str, str] | None = None,
    ) -> None:
        """``environ`` and ``install_dir`` come from the composition root.

        ``install_dir`` is where Market tools are installed. The optional
        ``default_bin_dir`` is a read-only inventory source owned by Bootloader.
        """
        try:
            self._install_dir = validate_install_dir(install_dir)
            self._legacy_dir = validate_install_dir(legacy_install_dir) if legacy_install_dir else None
        except AcliError as error:
            raise ValueError(error.message) from error
        self._default_bin_dir = Path(default_bin_dir) if default_bin_dir is not None else None
        if self._default_bin_dir is not None and (
            not self._default_bin_dir.is_absolute()
            or self._default_bin_dir.resolve().is_relative_to(self.install_root.resolve())
        ):
            raise ValueError("Default CLI bin must be an absolute path outside the Market CLI root")
        self._default_cli_aliases = {
            command: validate_name(code) for command, code in (default_cli_aliases or {}).items()
        }
        # The process environment acli inherits, supplied by the composition
        # root so this core module never reads runtime configuration itself.
        self._environ = environ
        self._executable = executable

    @property
    def home(self) -> Path:
        """The local directory acli runs with as ``HOME``."""
        return acli_home_for(self._install_dir)

    @property
    def executable(self) -> str:
        return self._executable

    @property
    def install_root(self) -> Path:
        return self._install_dir.parent

    @property
    def legacy_root(self) -> Path | None:
        return self._legacy_dir.parent if self._legacy_dir is not None else None

    async def install(
        self, name: str, *, on_spawn: SpawnHook | None = None, lock_fd: int | None = None,
    ) -> AcliTool:
        """Install ``name`` into the engine's install directory and describe it."""
        validate_name(name)
        directory = self._install_dir
        payload = await self._run_change(
            ["install", name, "--install-dir", str(directory), "--yes"],
            env=self._env_for(directory, failure_code="install_failed"),
            failure_code="install_failed",
            on_spawn=on_spawn,
            lock_fd=lock_fd,
        )
        cli_payload = payload.get("cli")
        cli = cli_payload if isinstance(cli_payload, Mapping) else {}
        installed = AcliTool(
            name=str(payload.get("name") or cli.get("name") or ""),
            command=str(payload.get("command") or cli.get("command") or ""),
            description=str(cli.get("description") or payload.get("description") or ""),
            version=str(payload.get("version") or cli.get("version") or ""),
        )
        if not installed.name or not installed.command:
            raise AcliError("bad_output", "acli install reported no name or command")
        return installed

    async def list_tools(self) -> list[AcliTool]:
        """Effective inventory, in local Market, active Default, then NAS order."""
        env = self._env_for(self._install_dir, failure_code="list_failed")
        local = await self._list_installed(env, failure_code="list_failed", on_spawn=None)
        tools = {tool["name"]: _market_tool(tool) for tool in local}
        for tool in self._list_default_tools():
            tools.setdefault(tool.name, tool)
        if self._legacy_dir is not None:
            legacy_home = acli_home_for(self._legacy_dir)
            if (legacy_home / ".acli" / "tools").is_dir():
                try:
                    legacy = await self._list_installed(
                        self._home_env(legacy_home), failure_code="list_failed", on_spawn=None,
                    )
                except AcliError as error:
                    log.warning("[acli] legacy listing unavailable: %s", error.code)
                else:
                    for tool in legacy:
                        tools.setdefault(tool["name"], _market_tool(tool))
        return list(tools.values())

    def _list_default_tools(self) -> list[AcliTool]:
        if self._default_bin_dir is None:
            return []
        try:
            entries = sorted(self._default_bin_dir.iterdir())
        except FileNotFoundError:
            return []
        except OSError as error:
            log.warning("[acli] default CLI bin listing unavailable: %s", error)
            return []
        return [
            AcliTool(
                name=self._default_cli_aliases.get(entry.name, entry.name), command=entry.name,
                description="", version="", source="default",
            )
            for entry in entries
            if (
                _NAME_RE.fullmatch(entry.name) and ".." not in entry.name
                and os.path.isfile(entry) and os.access(entry, os.X_OK)
            )
        ]

    async def local_codes(self, *, failure_code: str, on_spawn: SpawnHook | None) -> list[str]:
        tools = await self._list_installed(
            self._env_for(self._install_dir, failure_code=failure_code),
            failure_code=failure_code,
            on_spawn=on_spawn,
        )
        return [validate_name(tool["name"]) for tool in tools]

    async def find_installed(
        self, name: str, *, failure_code: str, on_spawn: SpawnHook | None = None,
    ) -> AcliTool | None:
        """The tool acli installed that ``name`` (market name or command) refers to."""
        validate_name(name)
        env = self._env_for(self._install_dir, failure_code=failure_code)
        tools = await self._list_installed(env, failure_code=failure_code, on_spawn=on_spawn)
        return _installed_tool(tools, name)

    async def remove(
        self, name: str, *, on_spawn: SpawnHook | None = None, lock_fd: int | None = None,
    ) -> None:
        """Uninstall the tool acli recorded as ``name`` (a market name from the listing).

        acli's exit status is the result: a tool acli says it removed is not
        listed again by the runner to check.
        """
        validate_name(name)
        await self._run_change(
            ["tool", "uninstall", name, "--yes"],
            env=self._env_for(self._install_dir, failure_code="uninstall_failed"),
            failure_code="uninstall_failed",
            on_spawn=on_spawn,
            lock_fd=lock_fd,
        )

    async def _list_installed(
        self, env: dict[str, str], *, failure_code: str, on_spawn: SpawnHook | None
    ) -> list[Mapping[str, Any]]:
        """Every tool acli has installed here, each with a usable ``name``."""
        listing = await self._run(
            ["tool", "list"],
            env=env,
            timeout=QUERY_TIMEOUT_SECONDS,
            failure_code=failure_code,
            on_spawn=on_spawn,
        )
        # A listing of the wrong shape must not read as "not installed":
        # skipping the uninstall would leave the program on PATH. An explicit
        # null is an empty listing.
        if "tools" not in listing or not isinstance(listing["tools"], (list, type(None))):
            raise AcliError("bad_output", "acli tool list returned no tools list")
        tools: list[Mapping[str, Any]] = []
        for tool in listing["tools"] or []:
            # Same rule as the listing itself: an entry without a usable name
            # must not read as "some other tool", or the uninstall is skipped.
            tool_name = tool.get("name") if isinstance(tool, Mapping) else None
            if not isinstance(tool_name, str) or not tool_name:
                raise AcliError("bad_output", "acli tool list returned an entry without a name")
            tools.append(tool)
        return tools

    # ── execution ────────────────────────────────────────────────────────

    def _env_for(self, install_dir: Path, *, failure_code: str) -> dict[str, str]:
        home = acli_home_for(install_dir)
        try:
            home.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            log.warning("[acli] cannot prepare HOME=%s: %s", home, error)
            raise AcliError(failure_code, f"cannot prepare acli home under {install_dir.parent}") from error
        return self._home_env(home)

    def _home_env(self, home: Path) -> dict[str, str]:
        return {
            **self._environ,
            "HOME": str(home),
            "ACLI_HOME": str(home),
            "NPM_CONFIG_CACHE": NPM_CONFIG_CACHE_DIR,
            "XDG_CACHE_HOME": XDG_CACHE_HOME_DIR,
        }

    async def _run_change(
        self, args: Sequence[str], *, env: Mapping[str, str],
        failure_code: str, on_spawn: SpawnHook | None, lock_fd: int | None,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + CHANGE_TIMEOUT_SECONDS
        if lock_fd is None:
            async with self.change_lock(failure_code) as lock_fd:
                return await self._run(
                    args, env=env, failure_code=failure_code, on_spawn=on_spawn,
                    timeout=max(0, deadline - time.monotonic()), pass_fds=(lock_fd,),
                )
        # The subprocess keeps the lock if its parent exits before it.
        return await self._run(
            args, env=env, failure_code=failure_code, on_spawn=on_spawn,
            timeout=CHANGE_TIMEOUT_SECONDS, pass_fds=(lock_fd,),
        )

    @staticmethod
    @asynccontextmanager
    async def change_lock(failure_code: str) -> AsyncIterator[int]:
        deadline = time.monotonic() + CHANGE_TIMEOUT_SECONDS
        try:
            lock = os.fdopen(_open_cli_bundle_lock(CLI_BUNDLE_LOCK), "rb")
        except OSError as error:
            raise AcliError(failure_code, "cannot open CLI bundle lock") from error
        with lock:
            try:
                if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode):
                    raise OSError("invalid market CLI lock")
                while True:
                    try:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if time.monotonic() >= deadline:
                            raise AcliError("timeout", "timed out waiting for CLI bundle lock")
                        await asyncio.sleep(0.05)
            except OSError as error:
                raise AcliError(failure_code, "cannot acquire CLI bundle lock") from error
            yield lock.fileno()

    @staticmethod
    async def _kill_group(proc: asyncio.subprocess.Process) -> None:
        """Kill acli and everything it started, then reap it, bounded.

        acli runs npm and installers as children that inherit its pipes, so
        killing acli alone would leave them holding the pipes open and the
        request waiting on them.
        """
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=_REAP_TIMEOUT_SECONDS)
        except TimeoutError:
            log.warning("[acli] pid=%s not reaped after kill", proc.pid)

    async def _run(
        self,
        args: Sequence[str],
        *,
        env: Mapping[str, str],
        timeout: float,
        failure_code: str,
        on_spawn: SpawnHook | None = None,
        pass_fds: tuple[int, ...] = (),
    ) -> dict[str, Any]:
        argv = [self._executable, *args, "--json"]
        started = time.monotonic()
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                env=dict(env),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                # Its own process group, so a timeout or a cancelled request
                # can kill acli together with whatever it spawned.
                start_new_session=True,
                pass_fds=pass_fds,
            )
        except (FileNotFoundError, PermissionError) as error:
            log.warning("[acli] unavailable argv=%s: %s", argv[:3], error)
            raise AcliError("acli_unavailable", "acli is not installed in this container") from error
        if on_spawn is not None:
            on_spawn(proc.pid)
        try:
            raw_out, raw_err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except TimeoutError as error:
            await self._kill_group(proc)
            log.warning("[acli] timeout argv=%s after %.0fs", argv[:3], timeout)
            raise AcliError("timeout", f"acli did not finish within {timeout:.0f}s") from error
        except asyncio.CancelledError:
            await self._kill_group(proc)
            raise
        stdout = raw_out.decode("utf-8", errors="replace")
        stderr = raw_err.decode("utf-8", errors="replace")
        duration_ms = int((time.monotonic() - started) * 1000)
        payload = _parse_json(stdout)
        succeeded = proc.returncode == 0 and payload is not None and payload.get("success") is not False
        log.info(
            "[acli] argv=%s exit=%s success=%s duration_ms=%s",
            argv[:3], proc.returncode, succeeded, duration_ms,
        )
        if succeeded and payload is not None:
            return payload
        log.warning(
            "[acli] failed argv=%s exit=%s stdout=%s stderr=%s",
            argv[:3], proc.returncode,
            _bounded(stdout, _MAX_LOGGED_OUTPUT), _bounded(stderr, _MAX_LOGGED_OUTPUT),
        )
        if payload is None:
            if proc.returncode == 0:
                raise AcliError("bad_output", "acli printed no JSON result")
            reason = stderr.strip() or f"acli exited with status {proc.returncode}"
            raise AcliError(failure_code, _bounded(reason, _MAX_ERROR_MESSAGE))
        reason = str(payload.get("error") or f"acli exited with status {proc.returncode}")
        raise AcliError(failure_code, _bounded(reason, _MAX_ERROR_MESSAGE))


__all__ = [
    "ACLI_HOME_NAME",
    "AcliError",
    "AcliRunner",
    "AcliTool",
    "NPM_CONFIG_CACHE_DIR",
    "SpawnHook",
    "XDG_CACHE_HOME_DIR",
    "acli_home_for",
    "mask_secrets",
    "validate_install_dir",
    "validate_name",
]
