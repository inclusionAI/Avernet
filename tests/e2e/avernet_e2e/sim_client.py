"""Simulator HTTP/OpenAPI client with /_dev/login identity and deadline polling."""

from __future__ import annotations

import http.cookiejar
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from copy import copy
from typing import Any, Callable, Literal, NoReturn, TypeVar
from uuid import uuid4

from avernet_e2e.recorder import E2ERecorder, ResourceRegistry

T = TypeVar("T")

DEFAULT_MANIFEST = (
    "schema_version: 1\n"
    "manifest:\n"
    "  identity:\n"
    "    - type: SOUL.md\n"
    "      content: 'You are a deterministic E2E test bot.'\n"
    "  mcp: []\n"
    "  resources: []\n"
    "  skills: []\n"
    "  cli_tools: []\n"
    "script:\n"
    "  body: 'echo e2e-probe'\n"
)

TERMINAL_BOT_STATES = frozenset(
    {
        "READY",
        "FAILED",
        "CREATE_FAILED",
        "APPLY_FAILED",
        "AUTHORIZATION_REJECTED",
        "AUTHORIZATION_EXPIRED",
    }
)


class BotAuthorizationRequired(RuntimeError):
    """The Simulator requires interactive Passport consent for this creation."""


class SimApiClient:
    """Thin black-box OpenAPI client authenticated via Simulator /_dev/login."""

    def __init__(
        self,
        *,
        gateway_url: str,
        referer_url: str | None = None,
        legacy_base_url: str | None = None,
        staff_id: str = "001",
        nick_name: str = "sim_owner",
        registry: ResourceRegistry | None = None,
        run_id: str = "run",
    ) -> None:
        self.gateway_url = gateway_url.rstrip("/")
        self.legacy_base_url = (legacy_base_url or gateway_url).rstrip("/")
        self.referer_url = (referer_url or gateway_url).rstrip("/")
        self.staff_id = staff_id
        self.nick_name = nick_name
        self.registry = registry or ResourceRegistry()
        self.run_id = run_id
        self._cookie_jar = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self._cookie_jar)
        )
        self._logged_in = False

    @classmethod
    def from_env(
        cls,
        *,
        registry: ResourceRegistry | None = None,
        run_id: str = "run",
        staff_id: str | None = None,
        nick_name: str | None = None,
    ) -> "SimApiClient":
        gateway = os.environ.get("SIM_GATEWAY_URL", "").strip()
        if not gateway:
            raise RuntimeError("SIM_GATEWAY_URL is not configured")
        referer = os.environ.get("SIM_REFERER_URL", "").strip() or gateway
        resolved_staff = (
            staff_id or os.environ.get("SIM_STAFF_ID", "001").strip() or "001"
        )
        resolved_nick = (
            nick_name
            or os.environ.get("SIM_NICK_NAME", f"sim_{resolved_staff}").strip()
        )
        return cls(
            gateway_url=gateway,
            legacy_base_url=os.environ.get("SIM_LEGACY_BASE_URL", "").strip()
            or gateway,
            referer_url=referer,
            staff_id=resolved_staff,
            nick_name=resolved_nick,
            registry=registry,
            run_id=run_id,
        )

    def login(self) -> int:
        """Obtain Simulator cookie jar via /_dev/login without printing credentials."""
        parsed = urllib.parse.urlparse(self.referer_url)
        next_target = str(parsed.port or 12009)
        qs = urllib.parse.urlencode(
            {
                "next": next_target,
                "staff_id": self.staff_id,
                "nick_name": self.nick_name,
            }
        )
        url = f"{self.referer_url}/_dev/login?{qs}"
        req = urllib.request.Request(url, method="GET")
        try:
            with self._opener.open(req, timeout=15.0) as resp:
                self._logged_in = True
                return resp.status
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"/_dev/login failed with HTTP {exc.code}") from exc

    def clone_as(
        self, *, staff_id: str, nick_name: str | None = None
    ) -> "SimApiClient":
        """Create an isolated client authenticated as another Simulator user."""
        other = SimApiClient(
            gateway_url=self.gateway_url,
            legacy_base_url=self.legacy_base_url,
            referer_url=self.referer_url,
            staff_id=staff_id,
            nick_name=nick_name or f"sim_{staff_id}",
            registry=self.registry,
            run_id=self.run_id,
        )
        other.login()
        return other

    def request(
        self,
        method: str,
        path: str,
        *,
        query: dict[str, str] | None = None,
        body: dict[str, Any] | None = None,
        timeout: float = 60.0,
    ) -> tuple[int, Any]:
        """Issue JSON HTTP request against Simulator OpenAPI gateway."""
        if not self._logged_in:
            self.login()
        base = (
            self.legacy_base_url
            if path == "/api" or path.startswith("/api/")
            else self.gateway_url
        )
        url = f"{base}{path}"
        if query:
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}{urllib.parse.urlencode(query)}"
        payload = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=payload, method=method.upper())
        if payload is not None:
            req.add_header("Content-Type", "application/json")
        req.add_header("Referer", self.referer_url)
        req.add_header("Origin", self.referer_url)
        try:
            with self._opener.open(req, timeout=timeout) as resp:
                raw, status = resp.read().decode("utf-8", errors="replace"), resp.status
        except urllib.error.HTTPError as exc:
            raw, status = exc.read().decode("utf-8", errors="replace"), exc.code

        try:
            return status, json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            return status, raw

    @staticmethod
    def wait_until(
        probe: Callable[[], tuple[bool, T]],
        *,
        timeout: float = 180.0,
        interval: float = 2.0,
        desc: str = "condition",
    ) -> T:
        """Deadline-bounded poll helper; never equates fixed sleep with pass."""
        deadline = time.monotonic() + timeout
        last_val: Any = None
        while time.monotonic() < deadline:
            done, last_val = probe()
            if done:
                return last_val
            time.sleep(min(interval, max(0.2, deadline - time.monotonic())))
        raise TimeoutError(
            f"Timed out after {timeout}s waiting for {desc}; last={last_val!r}"
        )

    def create_bot_with_manifest(
        self,
        *,
        name_prefix: str = "sim-e2e-bot",
        engine: str = "openclaw",
        cluster_name: str = "ACRA",
        space_id: str | None = None,
        config_manifest: str = DEFAULT_MANIFEST,
    ) -> tuple[int, dict[str, Any], str]:
        """Create personal bot via OpenAPI and register LIFO cleanup on acceptance."""
        bot_name = f"{name_prefix}-{self.run_id}"
        status, body = self.request(
            "POST",
            "/openapi/v1/bots/with-manifest",
            query={"user_id": self.staff_id},
            body={
                "bot_name": bot_name,
                "bot_desc": f"e2e verification probe ({self.run_id})",
                "engine": engine,
                "cluster_name": cluster_name,
                "bot_type": "personal",
                "config_manifest": config_manifest,
                **({"space_id": space_id} if space_id is not None else {}),
            },
        )
        data = (body.get("data") or {}) if isinstance(body, dict) else {}
        bot_id = str(data.get("bot_id") or "")
        if bot_id:
            self.registry.register(
                "bot",
                bot_id,
                lambda bid=bot_id: self.delete_bot_and_verify(bid),
            )
        if status == 202 and (data.get("iframe_url") or data.get("redirect_url")):
            raise BotAuthorizationRequired(
                "Simulator requires interactive Passport consent"
            )
        return status, body, bot_id

    def wait_bot_terminal(self, bot_id: str, *, timeout: float = 180.0) -> str:
        """Poll with-manifest status until terminal state."""

        def _probe() -> tuple[bool, str]:
            _, body = self.request(
                "GET",
                f"/openapi/v1/bots/{bot_id}/with-manifest/status",
                query={"user_id": self.staff_id},
            )
            data = (body.get("data") or {}) if isinstance(body, dict) else {}
            state = str(data.get("state") or "")
            # The status API also projects this state before the asynchronous
            # job creates an already-authorized Bot. Only a consent handle
            # tells the caller that human action is required.
            if state == "AWAITING_AUTHORIZATION" and (
                data.get("iframe_url") or data.get("redirect_url")
            ):
                raise BotAuthorizationRequired(
                    "Simulator requires interactive Passport consent"
                )
            return state in TERMINAL_BOT_STATES, state

        return self.wait_until(
            _probe, timeout=timeout, interval=3.0, desc=f"bot {bot_id} terminal"
        )

    def get_bot(
        self, bot_id: str, *, owner_id: str | None = None
    ) -> tuple[int, dict[str, Any]]:
        return self.request(
            "GET",
            f"/openapi/v1/bots/{bot_id}",
            query={"user_id": self.staff_id, "owner_id": owner_id or self.staff_id},
        )

    def delete_bot_and_verify(self, bot_id: str) -> None:
        status, body = self.request(
            "DELETE",
            f"/openapi/v1/bots/{bot_id}",
            query={"user_id": self.staff_id},
        )
        if status not in (200, 202, 204, 404):
            raise RuntimeError(f"delete bot {bot_id} failed: HTTP {status} {body!r}")
        read_status, _ = self.get_bot(bot_id)
        if read_status != 404:
            raise RuntimeError(
                f"deleted bot {bot_id} still readable: HTTP {read_status}"
            )


def ensure_owner_baseline_bot(
    sim_api: SimApiClient,
    e2e_recorder: E2ERecorder,
    *,
    fail_mode: Literal["skip", "fail"] = "skip",
) -> None:
    """Keep the protected first Bot outside disposable case cleanup."""

    def blocked(reason: str) -> NoReturn:
        import pytest

        e2e_recorder.mark_blocked(reason)
        if fail_mode == "fail":
            pytest.fail(reason)
        pytest.skip(reason)

    def has_bots() -> bool:
        status, envelope = sim_api.request(
            "GET",
            "/openapi/v1/bots",
            query={"user_id": sim_api.staff_id, "page_size": "1"},
        )
        if status != 200:
            raise AssertionError(f"Bot baseline inventory returned HTTP {status}")
        items = envelope["data"]["items"]
        if not isinstance(items, list):
            raise AssertionError("Invalid Bot baseline inventory")
        return bool(items)

    if has_bots():
        return
    if sim_api.staff_id != "000001" and os.getenv(
        "SIM_ENSURE_BASELINE_BOT", ""
    ).strip() not in ("1", "true", "yes"):
        blocked(
            "A pre-existing owner Bot is required so the disposable Bot is deletable"
        )

    # Reuse the authenticated session, but isolate both registry cleanup and
    # Legacy BaaS cleanup, which also matches names containing the case run ID.
    seed = copy(sim_api)
    seed.registry = ResourceRegistry()
    seed.run_id = uuid4().hex[:12]
    try:
        status, _, bot_id = seed.create_bot_with_manifest(name_prefix="sim-baseline")
        if status != 202 or not bot_id:
            blocked(f"Baseline Bot creation was not accepted (HTTP {status})")
        state = seed.wait_bot_terminal(bot_id)
        if state != "READY":
            blocked(f"Baseline Bot did not reach READY ({state})")
        if not has_bots():
            blocked("Baseline Bot missing from owner inventory after READY")
    except BotAuthorizationRequired:
        blocked("Simulator requires interactive Passport consent")
    except (
        AssertionError,
        OSError,
        RuntimeError,
        KeyError,
        TypeError,
        AttributeError,
    ) as exc:
        blocked(f"Baseline Bot provisioning failed ({type(exc).__name__})")
