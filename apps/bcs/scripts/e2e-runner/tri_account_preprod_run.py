#!/usr/bin/env python3
"""Run the integrated three-account preprod E2E profile.

The profile fixes the existing Bots for stable roles. A temporary Bot is only
created for the friend-mutation lifecycle, and is deleted in a finally block.

This script never prints Cookie or Bot tokens. Credentials are read from the
private account directories under ``~/.codex/bcs-e2e/preprod-accounts``.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_PROFILE = Path(__file__).with_name("profiles") / "preprod.tri-account.json"


class RunError(RuntimeError):
    pass


class GroupRoleTransferError(RunError):
    """A Group participant holds a required role that must transfer before exit."""


class GroupExitForbiddenError(RunError):
    """The owner context is not allowed to remove the participant."""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line.startswith("export "):
            continue
        body = line[len("export "):]
        if "=" not in body:
            continue
        key, value = body.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key] = value
    return values


def refresh_account_cookies(profile: dict[str, Any], *, timeout: int = 120) -> None:
    """Refresh every Human Cookie before an online batch starts.

    Account scripts perform the actual login and atomically replace
    ``cookie.txt``. Their output is discarded so credentials and login
    diagnostics never enter the runner output.
    """
    for key, spec in profile["accounts"].items():
        account_dir = Path(os.path.expanduser(spec["account_dir"]))
        script = account_dir / "regenerate-cookie-token.sh"
        if (not account_dir.is_dir() or account_dir.is_symlink() or
                not script.is_file() or script.is_symlink()):
            raise RunError(f"{key}: cookie_refresh_unavailable")
        try:
            result = subprocess.run(
                [str(script)],
                cwd=str(account_dir),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=timeout,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise RunError(f"{key}: cookie_refresh_failed") from error
        if result.returncode != 0:
            raise RunError(f"{key}: cookie_refresh_failed")


def resolve_accounts(profile: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Load account credentials only; actors are declared separately in the profile."""
    accounts: dict[str, dict[str, Any]] = {}
    for key, spec in profile["accounts"].items():
        account_dir = Path(os.path.expanduser(spec["account_dir"]))
        cookie_path = account_dir / "cookie.txt"
        token_path = account_dir / "bot-tokens.env"
        if not cookie_path.is_file():
            raise RunError(f"{key}: cookie.txt not found at {cookie_path}")
        if not token_path.is_file():
            raise RunError(f"{key}: bot-tokens.env not found at {token_path}")
        cookie = cookie_path.read_text(encoding="utf-8").strip()
        if not cookie or "\n" in cookie:
            raise RunError(f"{key}: cookie.txt must be a single non-empty line")
        accounts[key] = {
            **spec,
            "key": key,
            "account_dir": account_dir,
            "cookie": cookie,
            "tokens": load_env_file(token_path),
        }
    return accounts


def resolve_actor(
    accounts: dict[str, dict[str, Any]],
    actors: dict[str, dict[str, Any]],
    name: str,
) -> dict[str, Any]:
    spec = actors.get(name)
    if not spec:
        raise RunError(f"unknown actor {name!r}; declared actors: {sorted(actors)}")
    account_key = spec.get("account")
    account = accounts.get(account_key)
    if not account:
        raise RunError(f"actor {name!r} references unknown account {account_key!r}")
    token_env = spec.get("token_env")
    token = account["tokens"].get(token_env) if token_env else None
    if not token:
        raise RunError(f"actor {name!r}: token env {token_env!r} is missing or empty")
    return {
        "name": name,
        "account_key": account_key,
        "account": account,
        "bot": {**spec, "token": token},
    }


def http_json(
    method: str,
    url: str,
    *,
    cookie: str | None = None,
    token: str | None = None,
    body: dict[str, Any] | None = None,
    origin: str | None = None,
    timeout: int = 30,
) -> tuple[int, dict[str, Any], dict[str, str]]:
    headers = {
        "Accept": "application/json",
        "X-Request-ID": uuid.uuid4().hex,
    }
    if cookie:
        headers["Cookie"] = cookie
    if token:
        headers["Authorization"] = "Bearer " + token
    if origin:
        headers["Origin"] = origin
        headers["Referer"] = origin + "/"
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
    request = urllib.request.Request(url, method=method, headers=headers, data=data)
    try:
        # Credential-bearing requests must never follow a redirect to another origin.
        from bcs_e2e.transport import NoRedirect, tls_context
        opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=tls_context()), NoRedirect())
        with opener.open(request, timeout=timeout) as response:
            status = response.status
            raw = response.read()
            response_headers = dict(response.headers.items())
    except urllib.error.HTTPError as error:
        status = error.code
        raw = error.read()
        response_headers = dict(error.headers.items())
    except urllib.error.URLError as error:
        raise RunError(f"{method} {url} network error: {error}") from error
    if not raw:
        return status, {}, response_headers
    try:
        payload = json.loads(raw)
    except Exception as error:
        snippet = raw[:200].decode("utf-8", "replace")
        raise RunError(f"{method} {url} returned non-JSON HTTP {status}: {snippet}") from error
    if not isinstance(payload, dict):
        raise RunError(f"{method} {url} returned non-object JSON")
    return status, payload, response_headers


def expect(status: int, expected: int | tuple[int, ...], action: str) -> None:
    allowed = (expected,) if isinstance(expected, int) else expected
    if status not in allowed:
        raise RunError(f"{action}: expected HTTP {allowed}, got {status}")


def payload_text(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


def extract_id(payload: dict[str, Any]) -> str | None:
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    for key in ("id", "group_id", "bot_id", "request_id"):
        value = data.get(key)
        if isinstance(value, str) and value:
            return value
        if isinstance(value, int):
            return str(value)
    return None


def extract_request_id(payload: dict[str, Any]) -> str | None:
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    value = data.get("request_id")
    if isinstance(value, str) and value:
        return value
    values = data.get("request_ids")
    if isinstance(values, list):
        for item in values:
            if isinstance(item, str) and item:
                return item
            if isinstance(item, int):
                return str(item)
    return None


def expect_bot_ids(payload: dict[str, Any], bot_ids: list[str], action: str) -> None:
    rendered = payload_text(payload)
    missing = [bot_id for bot_id in bot_ids if bot_id not in rendered]
    if missing:
        raise RunError(f"{action}: payload lost expected actor ids {missing}")


class Runner:
    def __init__(self, profile: dict[str, Any], accounts: dict[str, dict[str, Any]], *, allow_write: bool,
                 authorize_temp_bot: bool, evidence_dir: Path, timeout: int) -> None:
        self.profile = profile
        self.accounts = accounts
        self.allow_write = allow_write
        self.auto_authorize_temp_bot = authorize_temp_bot
        self.evidence_dir = evidence_dir
        self.timeout = timeout
        self.env = profile["environment"]
        self.origin = self.env["bcs_origin"].rstrip("/")
        self.bot_origin = self.env["bot_api_origin"].rstrip("/")
        self.browser_origin = self.env["browser_origin"].rstrip("/")
        self.run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
        self.results: list[dict[str, Any]] = []
        self.cleanup: list[dict[str, Any]] = []
        self.visibility_restore: list[dict[str, Any]] = []

    def record(self, scenario: str, action: str, status: str, **details: Any) -> None:
        self.results.append({
            "scenario": scenario,
            "action": action,
            "status": status,
            "at": utc_now(),
            **details,
        })

    def actor(self, name: str) -> dict[str, Any]:
        return resolve_actor(self.accounts, self.profile["actors"], name)

    def set_bot_visibility(self, actor: dict[str, Any], visibility: str) -> None:
        bot_id = actor["bot"]["bot_id"]
        url = f"{self.bot_origin}/openapi/v1/collaboration/bots/{urllib.parse.quote(bot_id, safe='')}"
        status, payload, _ = http_json(
            "PATCH", url, cookie=actor["account"]["cookie"], body={"visibility": visibility},
            origin=self.browser_origin, timeout=self.timeout,
        )
        expect(status, 200, f"bot_visibility.{visibility}.{actor['name']}")
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        if data.get("visibility") != visibility:
            raise RunError(f"bot_visibility.{actor['name']}: expected {visibility}, got {data.get('visibility')}")
        self.record("visibility", visibility, "PASS", actor=actor["name"], bot_id=bot_id)

    def ensure_public(self, actor: dict[str, Any]) -> None:
        default = actor["bot"].get("visibility_default", "private")
        if default != "public":
            self.set_bot_visibility(actor, "public")
            if actor not in self.visibility_restore:
                self.visibility_restore.append(actor)

    def restore_visibility(self) -> None:
        for actor in reversed(self.visibility_restore):
            default = actor["bot"].get("visibility_default", "private")
            try:
                self.set_bot_visibility(actor, default)
            except Exception as error:
                self.record("visibility", "restore", "FAIL", actor=actor.get("name"), error=str(error))
        self.visibility_restore.clear()

    def scenario_cross_account_group(self) -> None:
        scenario = "cross_account_group"
        spec = self.profile["scenarios"][scenario]
        driver = self.actor(spec["driver"])
        consultants = [self.actor(ref) for ref in spec["consultants"]]
        all_actors = [driver, *consultants]
        bot_ids = [a["bot"]["bot_id"] for a in all_actors]
        label = f'{spec["label_prefix"]}-{self.run_id}'
        group_id: str | None = None
        try:
            for actor in consultants:
                self.ensure_public(actor)
            group_body = {
                "group_kind": "normal",
                "name": label,
                "driver_bot_uuid": driver["bot"]["bot_id"],
                "participants": [
                    {"actor_id": driver["bot"]["bot_id"], "role": "driver"},
                    *[
                        {"actor_id": actor["bot"]["bot_id"], "role": "consultant"}
                        for actor in consultants
                    ],
                ],
                "collaboration": {"strategy": "chat"},
            }
            status, payload, _ = http_json(
                "POST", f"{self.origin}/openapi/v1/collaboration/groups",
                cookie=driver["account"]["cookie"], token=driver["bot"]["token"],
                body=group_body, origin=self.browser_origin, timeout=self.timeout,
            )
            expect(status, 201, "cross_account_group.create")
            data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
            group_id = data.get("group_id") or data.get("id")
            if not isinstance(group_id, str) or not group_id:
                raise RunError("cross_account_group.create: response has no group_id")
            self.cleanup.append({"kind": "group", "group_id": group_id, "driver": driver})
            self.record(scenario, "create", "PASS", group_id=group_id, label=label)

            for actor in all_actors:
                status, payload, _ = http_json(
                    "GET", f"{self.origin}/openapi/v1/collaboration/groups/{urllib.parse.quote(group_id, safe='')}",
                    cookie=actor["account"]["cookie"], origin=self.browser_origin, timeout=self.timeout,
                )
                expect(status, 200, f"cross_account_group.read.{actor['account_key']}")
                expect_bot_ids(payload, bot_ids, f"cross_account_group.read.{actor['account_key']}")

                list_query = urllib.parse.urlencode({"view_bot_id": actor["bot"]["bot_id"], "limit": 100})
                status, payload, _ = http_json(
                    "GET", f"{self.origin}/openapi/v1/collaboration/groups?{list_query}",
                    cookie=actor["account"]["cookie"], origin=self.browser_origin, timeout=self.timeout,
                )
                expect(status, 200, f"cross_account_group.bot_groups.{actor['account_key']}")
                if group_id not in payload_text(payload):
                    raise RunError(f"cross_account_group.bot_groups.{actor['account_key']}: group missing")
            self.record(scenario, "read_from_all_and_bot_groups", "PASS", actors=[a["account_key"] for a in all_actors])

            status, _, _ = http_json(
                "POST", f"{self.origin}/groups/{urllib.parse.quote(group_id, safe='')}/chat",
                cookie=driver["account"]["cookie"], token=driver["bot"]["token"],
                body={"message": f'{spec["message"]} [{self.run_id}]'},
                origin=self.browser_origin, timeout=self.timeout,
            )
            expect(status, 200, "cross_account_group.chat")
            self.record(scenario, "chat", "PASS")

            delete_query = urllib.parse.urlencode({"acting_bot_id": driver["bot"]["bot_id"]})
            status, _, _ = http_json(
                "DELETE", f"{self.origin}/openapi/v1/collaboration/groups/{urllib.parse.quote(group_id, safe='')}?{delete_query}",
                cookie=driver["account"]["cookie"], origin=self.browser_origin, timeout=self.timeout,
            )
            expect(status, 200, "cross_account_group.delete")
            self.cleanup = [item for item in self.cleanup if item.get("group_id") != group_id]

            status, _, _ = http_json(
                "GET", f"{self.origin}/openapi/v1/collaboration/groups/{urllib.parse.quote(group_id, safe='')}",
                cookie=driver["account"]["cookie"], origin=self.browser_origin, timeout=self.timeout,
            )
            expect(status, 404, "cross_account_group.verify_404")
            self.record(scenario, "delete_and_verify_404", "PASS", group_id=group_id)
        except Exception as error:
            self.record(scenario, "run", "FAIL", error=str(error))
            raise

    def create_friend_request(self, requester: dict[str, Any], target: dict[str, Any]) -> tuple[str | None, str | None]:
        body = {
            "from_actor": {"type": "bot", "id": requester["bot"]["bot_id"]},
            "to_actor": {"type": "bot", "id": target["bot"]["bot_id"]},
        }
        status, payload, _ = http_json(
            "POST", f"{self.origin}/openapi/v1/collaboration/friend-connections/requests",
            cookie=requester["account"]["cookie"], body=body,
            origin=self.browser_origin, timeout=self.timeout,
        )
        expect(status, (200, 201), "friend_request.create")
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        return data.get("status"), extract_request_id(payload)

    def decide_friend_request(self, decider: dict[str, Any], request_id: str, action: str) -> None:
        status, payload, _ = http_json(
            "POST",
            f"{self.origin}/openapi/v1/collaboration/friend-connections/requests/"
            f"{urllib.parse.quote(request_id, safe='')}/{action}",
            cookie=decider["account"]["cookie"], body={},
            origin=self.browser_origin, timeout=self.timeout,
        )
        expect(status, 200, f"friend_request.{action}")
        self.record("friend_request", action, "PASS", request_id=request_id, request_status=payload.get("data", {}).get("status"))

    def list_connections(self, actor: dict[str, Any]) -> dict[str, Any]:
        query = urllib.parse.urlencode({
            "actor_type": "bot",
            "actor_id": actor["bot"]["bot_id"],
            "target_type": "bot",
            "page": 1,
            "page_size": 20,
        })
        status, payload, _ = http_json(
            "GET", f"{self.origin}/openapi/v1/collaboration/friend-connections?{query}",
            cookie=actor["account"]["cookie"], origin=self.browser_origin, timeout=self.timeout,
        )
        label = actor.get("role") or actor.get("name") or "unknown"
        expect(status, 200, f"friend_connections.read.{actor['account_key']}.{label}")
        return payload

    def list_pending(self, actor: dict[str, Any]) -> dict[str, Any]:
        query = urllib.parse.urlencode({
            "actor_type": "bot", "actor_id": actor["bot"]["bot_id"],
            "direction": "all", "status": "pending", "page": 1, "page_size": 20,
        })
        status, payload, _ = http_json(
            "GET", f"{self.origin}/openapi/v1/collaboration/friend-connections/requests?{query}",
            cookie=actor["account"]["cookie"], origin=self.browser_origin, timeout=self.timeout,
        )
        expect(status, 200, "friend_requests.read")
        return payload

    def revoke_friendship(self, owner: dict[str, Any], target: dict[str, Any]) -> None:
        query = urllib.parse.urlencode({
            "actor_type": "bot",
            "actor_id": owner["bot"]["bot_id"],
            "target_actor_type": "bot",
            "target_actor_id": target["bot"]["bot_id"],
        })
        status, payload, _ = http_json(
            "DELETE", f"{self.origin}/openapi/v1/collaboration/friend-connections?{query}",
            cookie=owner["account"]["cookie"], origin=self.browser_origin, timeout=self.timeout,
        )
        expect(status, 200, "friend_connections.revoke")
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        if data.get("deleted") not in (True, False):
            raise RunError("friend_connections.revoke: response missing data.deleted")
        self.record("friend_request", "revoke", "PASS", deleted=data.get("deleted"))

    def scenario_friend_accept_revoke(self) -> None:
        scenario = "friend_request_accept_revoke"
        spec = self.profile["scenarios"][scenario]
        requester = self.actor(spec["requester"])
        accepter = self.actor(spec["accepter"])
        try:
            self.ensure_public(accepter)
            status, request_id = self.create_friend_request(requester, accepter)
            self.record(scenario, "create", "PASS", result_status=status, request_id=request_id)
            if status == "pending":
                if not request_id:
                    raise RunError("friend_request_accept_revoke: pending request has no request id")
                self.decide_friend_request(accepter, request_id, "accept")
            elif status != "approved":
                raise RunError(f"friend_request_accept_revoke: unexpected create status {status!r}")

            requester_view = self.list_connections(requester)
            accepter_view = self.list_connections(accepter)
            if accepter["bot"]["bot_id"] not in payload_text(requester_view):
                raise RunError("friend_request_accept_revoke: requester does not see friendship")
            if requester["bot"]["bot_id"] not in payload_text(accepter_view):
                raise RunError("friend_request_accept_revoke: accepter does not see friendship")
            self.record(scenario, "read_both", "PASS")

            self.revoke_friendship(requester, accepter)
            requester_view = self.list_connections(requester)
            accepter_view = self.list_connections(accepter)
            if accepter["bot"]["bot_id"] in payload_text(requester_view):
                raise RunError("friend_request_accept_revoke: requester still sees friendship")
            if requester["bot"]["bot_id"] in payload_text(accepter_view):
                raise RunError("friend_request_accept_revoke: accepter still sees friendship")
            self.record(scenario, "verify_absent", "PASS")
        except Exception as error:
            self.record(scenario, "run", "FAIL", error=str(error))
            try:
                self.revoke_friendship(requester, accepter)
            except Exception:
                pass
            raise

    def scenario_friend_reject(self) -> None:
        scenario = "friend_request_reject"
        spec = self.profile["scenarios"][scenario]
        requester = self.actor(spec["requester"])
        rejecter = self.actor(spec["rejecter"])
        try:
            # Private Bot is the reviewed create-time rejection path.
            self.set_bot_visibility(rejecter, "private")
            body = {
                "from_actor": {"type": "bot", "id": requester["bot"]["bot_id"]},
                "to_actor": {"type": "bot", "id": rejecter["bot"]["bot_id"]},
            }
            status, payload, _ = http_json(
                "POST", f"{self.origin}/openapi/v1/collaboration/friend-connections/requests",
                cookie=requester["account"]["cookie"], body=body,
                origin=self.browser_origin, timeout=self.timeout,
            )
            expect(status, 403, "friend_request_reject.create_private_target")
            data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
            self.record(scenario, "create_private_target", "PASS", http_status=status,
                        error_code=data.get("error_code"))
            requester_view = self.list_connections(requester)
            rejecter_view = self.list_connections(rejecter)
            if rejecter["bot"]["bot_id"] in payload_text(requester_view):
                raise RunError("friend_request_reject: requester unexpectedly sees friendship")
            if requester["bot"]["bot_id"] in payload_text(rejecter_view):
                raise RunError("friend_request_reject: rejecter unexpectedly sees friendship")
            self.record(scenario, "verify_no_connection", "PASS")
        except Exception as error:
            self.record(scenario, "run", "FAIL", error=str(error))
            raise

    def check_temp_browser(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as playwright:
            playwright.chromium.launch(headless=True).close()

    def live_temp_exclusions(self, owner, slots):
        from tri_account.capacity import live_ids
        return live_ids(self, owner, slots)

    def create_temp_bot(self, owner: dict[str, Any]) -> tuple[str, str | None, dict[str, Any]]:
        spec = self.profile["scenarios"]["temp_bot_friend_add_remove"]["temp_bot"]
        name = f'{spec.get("name_prefix", "bcs-e2e-temp")}-{self.run_id}'[:53] + "-" + uuid.uuid4().hex[:10]
        body = {
            "bot_name": name[:64],
            "bot_desc": spec.get("bot_desc", "temporary E2E Bot")[:200],
            "engine": spec.get("engine", "openclaw"),
            "cluster_name": spec.get("cluster_name", "ACRA"),
            "bot_type": spec.get("bot_type", "personal"),
        }
        query = urllib.parse.urlencode({"user_id": owner["user_id"]})
        status, payload, _ = http_json(
            "POST", f"{self.bot_origin}/openapi/v1/bots?{query}",
            cookie=owner["cookie"], body=body,
            origin=self.browser_origin, timeout=self.timeout,
        )
        expect(status, (200, 201, 202), "temp_bot.create")
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        bot_id = data.get("bot_id")
        if not isinstance(bot_id, str) or not bot_id:
            raise RunError("temp_bot.create: response has no bot_id")
        authorize_url = data.get("redirect_url") or data.get("iframe_url")
        self.cleanup.append({"kind": "temp_bot", "owner": owner, "bot_id": bot_id, "name": name})
        self.record("temp_bot_friend_add_remove", "create", "PASS", bot_id=bot_id, name=name)
        return bot_id, authorize_url if isinstance(authorize_url, str) else None, body

    def authorize_temp_bot(self, owner: dict[str, Any], bot_id: str, authorize_url: str | None) -> None:
        if not authorize_url:
            raise RunError("temp_bot.authorize: create response has no redirect_url/iframe_url")
        if not self.auto_authorize_temp_bot:
            raise RunError(
                "temp_bot.authorize: authorization required but --authorize-temp-bot was not supplied; "
                f"open this URL as {owner['user_id']} and re-run with a preauthorized bot"
            )
        try:
            from playwright.sync_api import sync_playwright
        except Exception as error:
            raise RunError("temp_bot.authorize: playwright is not available") from error

        cookie = owner["cookie"]
        token = cookie.split("=", 1)[1] if cookie.startswith("IAM_TOKEN=") else cookie
        parsed = urllib.parse.urlsplit(authorize_url)
        host = parsed.hostname or ""
        if (parsed.scheme != "https" or not host.endswith(".antgroup-inc.cn")
                or parsed.port not in (None, 443) or parsed.username is not None):
            raise RunError("temp_bot.authorize: untrusted approval origin")
        cookies = [
            {"name": "IAM_TOKEN", "value": token, "domain": ".antgroup-inc.cn", "path": "/", "secure": True},
        ]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            context = browser.new_context()
            context.add_cookies(cookies)
            page = context.new_page()
            page.goto(authorize_url, wait_until="networkidle", timeout=60000)
            # Only reviewed affirmative labels, not substring matches on refusal buttons.
            approve = re.compile(r"^(?:同意并授权|授权(?:\s*Agent)?)$")
            button = page.get_by_role("button", name=approve)
            if button.count() != 1 or not approve.fullmatch(button.inner_text().strip()):
                browser.close()
                raise RunError("temp_bot.authorize: authorize button not found")
            button.click()
            page.wait_for_timeout(2000)
            browser.close()
        self.record("temp_bot_friend_add_remove", "authorize", "PASS", bot_id=bot_id)

    def wait_temp_bot_ready(self, owner: dict[str, Any], bot_id: str,
                            timeout: int = 60) -> None:
        deadline = time.monotonic() + timeout
        last_status: Any = None
        while time.monotonic() < deadline:
            query = urllib.parse.urlencode({"user_id": owner["user_id"]})
            try:
                status, payload, _ = http_json(
                    "GET", f"{self.bot_origin}/openapi/v1/bots/{urllib.parse.quote(bot_id, safe='')}?{query}",
                    cookie=owner["cookie"], origin=self.browser_origin, timeout=self.timeout,
                )
            except Exception:
                time.sleep(1)
                continue
            data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
            last_status = data.get("status") or data.get("engine_status") or data.get("bot_status")
            rendered = payload_text(payload).lower()
            if status == 200 and (
                str(last_status).lower() in {"active", "running", "online", "ready"}
                or '"engine_status": "running"' in rendered
                or '"status": "active"' in rendered
            ):
                self.record("temp_bot_friend_add_remove", "ready", "PASS", bot_id=bot_id, bot_status=last_status)
                return
            time.sleep(1)
        # Do not fail hard on an unknown status: the friend call is the real gate.
        self.record("temp_bot_friend_add_remove", "ready", "WARN", bot_id=bot_id, bot_status=last_status)

    def ensure_temp_protected(self, owner: dict[str, Any], bot_id: str, *, check_only: bool = False) -> None:
        """Use C's owner identity, not a fixed Bot token or the public/private PATCH."""
        actor_id = f"{bot_id}:{owner['user_id']}"
        url = f"{self.origin}/bots/{urllib.parse.quote(actor_id, safe='')}/visibility"

        def visibility(method: str) -> str:
            status, payload, _ = http_json(
                method, url, cookie=owner["cookie"], origin=self.browser_origin, timeout=self.timeout,
                body={"visibility": "protected"} if method == "PUT" else None,
            )
            data = payload.get("data")
            if (status != 200 or payload.get("success") is not True or not isinstance(data, dict)
                    or data.get("bot_uuid") not in (bot_id, actor_id)
                    or data.get("visibility") not in ("protected", "private", "public")):
                raise RunError("temp_bot.visibility: unverified owner response")
            return data["visibility"]

        if visibility("GET") != "protected":
            if check_only or visibility("PUT") != "protected" or visibility("GET") != "protected":
                raise RunError("temp_bot.visibility: protected baseline not confirmed")

    def set_bot_visibility_by_id(self, owner: dict[str, Any], bot_id: str, visibility: str) -> None:
        actor_id = bot_id if ":" in bot_id else f"{bot_id}:{owner['user_id']}"
        url = f"{self.bot_origin}/openapi/v1/collaboration/bots/{urllib.parse.quote(actor_id, safe='')}"
        status, payload, _ = http_json(
            "PATCH", url, cookie=owner["cookie"], body={"visibility": visibility},
            origin=self.browser_origin, timeout=self.timeout,
        )
        expect(status, 200, f"temp_bot.visibility.{visibility}")
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        if data.get("visibility") != visibility:
            raise RunError(f"temp_bot.visibility: expected {visibility}, got {data.get('visibility')}")
        self.record("temp_bot_friend_add_remove", f"visibility_{visibility}", "PASS", bot_id=bot_id)

    def post_temp_bot_auth_status(self, owner: dict[str, Any], bot_id: str,
                                  body: dict[str, Any]) -> None:
        query = urllib.parse.urlencode({"user_id": owner["user_id"]})
        url = f"{self.bot_origin}/openapi/v1/bots/{urllib.parse.quote(bot_id, safe='')}/auth-status?{query}"
        status, payload, _ = http_json(
            "POST", url, cookie=owner["cookie"], body=body,
            origin=self.browser_origin, timeout=self.timeout,
        )
        expect(status, 200, "temp_bot.auth_status.post")
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        self.record("temp_bot_friend_add_remove", "auth_status_post", "PASS",
                    bot_id=bot_id, auth_status=data.get("status"))

    def wait_temp_bot_issued(self, owner: dict[str, Any], bot_id: str,
                             timeout: int = 90) -> None:
        query = urllib.parse.urlencode({"user_id": owner["user_id"]})
        url = f"{self.bot_origin}/openapi/v1/bots/{urllib.parse.quote(bot_id, safe='')}/auth-status?{query}"
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            try:
                status, payload, _ = http_json(
                    "GET", url, cookie=owner["cookie"], origin=self.browser_origin, timeout=self.timeout,
                )
            except Exception:
                time.sleep(2)
                continue
            data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
            last = data.get("status")
            if status == 200 and last == "ISSUED":
                self.record("temp_bot_friend_add_remove", "auth_status_issued", "PASS", bot_id=bot_id)
                return
            if last in {"REJECTED", "EXPIRED", "FAILED", "CANCELLED"}:
                raise RunError(f"temp_bot.auth_status: terminal status {last}")
            time.sleep(2)
        raise RunError(f"temp_bot.auth_status: not ISSUED within {timeout}s (last={last})")

    def wait_temp_bot_engine(self, owner: dict[str, Any], bot_id: str,
                             timeout: int = 300) -> None:
        query = urllib.parse.urlencode({"user_id": owner["user_id"]})
        url = f"{self.bot_origin}/openapi/v1/bots/{urllib.parse.quote(bot_id, safe='')}/engine/status?{query}"
        deadline = time.monotonic() + timeout
        detail = "engine_unreachable"
        while time.monotonic() < deadline:
            try:
                status, payload, _ = http_json(
                    "GET", url, cookie=owner["cookie"], origin=self.browser_origin, timeout=self.timeout,
                )
            except Exception:
                detail = "engine_unreachable"
                time.sleep(2)
                continue
            data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
            if status == 200 and data.get("running") is True:
                self.record("temp_bot_friend_add_remove", "engine_running", "PASS", bot_id=bot_id)
                return
            if status == 409 and payload.get("code") == 409000:
                detail = "engine_not_ready_409"
            elif status in (401, 403):
                detail = "engine_auth_failed"
                break
            else:
                detail = "engine_not_running" if status == 200 else "engine_unavailable"
            time.sleep(2)
        raise RunError(detail)

    def delete_temp_bot(self, owner: dict[str, Any], bot_id: str) -> None:
        query = urllib.parse.urlencode({"user_id": owner["user_id"]})
        status, payload, _ = http_json(
            "DELETE", f"{self.bot_origin}/openapi/v1/bots/{urllib.parse.quote(bot_id, safe='')}?{query}",
            cookie=owner["cookie"], origin=self.browser_origin, timeout=self.timeout,
        )
        expect(status, (200, 404), "temp_bot.delete")
        # An HTTP 200 alone does not prove business success. Verify absence
        # with the same owner and exact ID, including for idempotent deletes.
        for delay in (0, 1, 2):
            if delay:
                time.sleep(delay)
            check, doc, _ = http_json(
                "GET", f"{self.bot_origin}/openapi/v1/bots/{urllib.parse.quote(bot_id, safe='')}?{query}",
                cookie=owner["cookie"], origin=self.browser_origin, timeout=self.timeout,
            )
            if check == 404 and doc.get("code") == 404000:
                break
        else:
            raise RunError("temp_bot.delete: absence not confirmed")
        self.record("temp_bot_friend_add_remove", "delete", "PASS", bot_id=bot_id)

    def list_bot_groups(self, owner: dict[str, Any], bot_id: str, *,
                        membership: str = "direct") -> list[str]:
        """Bounded direct-membership page for one owned Bot; only IDs are kept.

        The pooled temporary Bot must hold no direct or session-only Group
        membership before disposal. Enumeration failures are delegated to the
        caller; this read never follows pages and never repairs anything.
        """
        if membership not in ("direct", "session_only"):
            raise RunError("temp_bot.groups.read: unsupported membership filter")
        actor_id = bot_id if ":" in bot_id else f"{bot_id}:{owner['user_id']}"
        query = urllib.parse.urlencode(
            {"view_bot_id": actor_id, "limit": 100, "membership": membership, "kind": "all"})
        status, payload, _ = http_json(
            "GET", f"{self.origin}/openapi/v1/collaboration/groups?{query}",
            cookie=owner["cookie"], origin=self.browser_origin, timeout=self.timeout,
        )
        expect(status, 200, "temp_bot.groups.read")
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        items = data.get("items")
        total = data.get("total")
        if (not isinstance(items, list) or len(items) > 100
                or type(total) is not int or total != len(items) or data.get("offset", 0) != 0):
            raise RunError("temp_bot.groups.read: bounded list shape not confirmed")
        group_ids = []
        for item in items:
            group_id = item.get("group_id") if isinstance(item, dict) else None
            if not isinstance(group_id, str) or not group_id or len(group_id) > 128 or not group_id.isascii():
                raise RunError("temp_bot.groups.read: bounded row shape not confirmed")
            if group_id in group_ids:
                raise RunError("temp_bot.groups.read: duplicate group")
            group_ids.append(group_id)
        return group_ids

    def read_group(self, owner: dict[str, Any], group_id: str) -> dict[str, Any] | None:
        """Read one Group detail; None when absent. Participants stay in memory."""
        status, payload, _ = http_json(
            "GET", f"{self.origin}/openapi/v1/collaboration/groups/{urllib.parse.quote(group_id, safe='')}",
            cookie=owner["cookie"], origin=self.browser_origin, timeout=self.timeout,
        )
        if status == 404:
            return None
        expect(status, 200, "temp_bot.groups.detail")
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        participants = data.get("participants")
        if not isinstance(participants, list) or not participants:
            raise RunError("temp_bot.groups.detail: bounded participants shape not confirmed")
        return data

    def leave_group(self, owner: dict[str, Any], group_id: str, actor_id: str) -> None:
        """Let one owned Bot leave a Group; a missing participant leaves idempotently.

        A 409 means a required role must be transferred first. The pool never
        transfers roles, so the rejection is typed and blocks disposal.
        """
        status, _, _ = http_json(
            "DELETE",
            f"{self.origin}/openapi/v1/collaboration/groups/"
            f"{urllib.parse.quote(group_id, safe='')}/participants/{urllib.parse.quote(actor_id, safe='')}",
            cookie=owner["cookie"], origin=self.browser_origin, timeout=self.timeout,
        )
        if status == 409:
            raise GroupRoleTransferError("group_leave.role_transfer_required")
        if status == 403:
            raise GroupExitForbiddenError("group_leave.forbidden")
        expect(status, (200, 404), "temp_bot.groups.leave")
        detail = self.read_group(owner, group_id)
        if detail is None:
            return
        if any(isinstance(row, dict) and row.get("actor_id") == actor_id
               for row in detail.get("participants", [])):
            raise RunError("temp_bot.groups.leave: participant still listed after exit")
        self.record("cleanup", "group_leave", "PASS", group_id=group_id)

    def delete_owned_group(self, owner: dict[str, Any], group_id: str, acting_actor_id: str) -> None:
        """Delete a Group that the owned Bot manages, then verify exact absence."""
        query = urllib.parse.urlencode({"acting_bot_id": acting_actor_id})
        status, _, _ = http_json(
            "DELETE",
            f"{self.origin}/openapi/v1/collaboration/groups/{urllib.parse.quote(group_id, safe='')}?{query}",
            cookie=owner["cookie"], origin=self.browser_origin, timeout=self.timeout,
        )
        if status == 409:
            raise RunError("temp_bot.groups.delete: group kind or state cannot be deleted")
        expect(status, 200, "temp_bot.groups.delete")
        if self.read_group(owner, group_id) is not None:
            raise RunError("temp_bot.groups.delete: absence not confirmed")
        self.record("cleanup", "group_delete", "PASS", group_id=group_id)

    def scenario_temp_bot_friend(self) -> None:
        scenario = "temp_bot_friend_add_remove"
        spec = self.profile["scenarios"][scenario]
        owner = self.accounts[spec["owner"]]
        peer = self.actor(spec["peer"])
        temp_bot_id: str | None = None
        try:
            self.ensure_public(peer)
            temp_bot_id, authorize_url, temp_body = self.create_temp_bot(owner)
            self.authorize_temp_bot(owner, temp_bot_id, authorize_url)
            self.post_temp_bot_auth_status(owner, temp_bot_id, temp_body)
            self.wait_temp_bot_issued(owner, temp_bot_id)
            self.wait_temp_bot_engine(owner, temp_bot_id)
            self.set_bot_visibility_by_id(owner, temp_bot_id, "public")
            temp_actor = {
                "name": "temp_bot",
                "account_key": spec["owner"],
                "account": owner,
                "bot": {"bot_id": f"{temp_bot_id}:{owner['user_id']}"},
            }
            status, request_id = self.create_friend_request(temp_actor, peer)
            self.record(scenario, "friend_create", "PASS", result_status=status, request_id=request_id)
            if status == "pending":
                if not request_id:
                    raise RunError("temp_bot_friend_add_remove: pending request has no request id")
                self.decide_friend_request(peer, request_id, "accept")
            elif status != "approved":
                raise RunError(f"temp_bot_friend_add_remove: unexpected create status {status!r}")
            owner_view = self.list_connections(temp_actor)
            peer_view = self.list_connections(peer)
            if peer["bot"]["bot_id"] not in payload_text(owner_view):
                raise RunError("temp_bot_friend_add_remove: temp bot does not see friendship")
            if temp_actor["bot"]["bot_id"] not in payload_text(peer_view):
                raise RunError("temp_bot_friend_add_remove: peer does not see friendship")
            self.record(scenario, "read_both", "PASS")
            self.revoke_friendship(temp_actor, peer)
        except Exception as error:
            self.record(scenario, "run", "FAIL", error=str(error))
            raise
        finally:
            if temp_bot_id:
                try:
                    self.delete_temp_bot(owner, temp_bot_id)
                    self.cleanup = [
                        item for item in self.cleanup
                        if not (item.get("kind") == "temp_bot" and item.get("bot_id") == temp_bot_id)
                    ]
                except Exception as error:
                    self.record(scenario, "delete", "FAIL", bot_id=temp_bot_id, error=str(error))

    def run_cleanup(self) -> None:
        for item in reversed(self.cleanup):
            try:
                if item["kind"] == "group":
                    driver = item["driver"]
                    query = urllib.parse.urlencode({"acting_bot_id": driver["bot"]["bot_id"]})
                    http_json(
                        "DELETE", f"{self.origin}/openapi/v1/collaboration/groups/{urllib.parse.quote(item['group_id'], safe='')}?{query}",
                        cookie=driver["account"]["cookie"], origin=self.browser_origin, timeout=self.timeout,
                    )
                    self.record("cleanup", "group_delete", "PASS", group_id=item["group_id"])
                elif item["kind"] == "temp_bot":
                    self.delete_temp_bot(item["owner"], item["bot_id"])
            except Exception as error:
                self.record("cleanup", item["kind"], "FAIL", error=str(error))
        self.restore_visibility()

    def run(self, selected: list[str]) -> int:
        scenarios = self.profile["scenarios"]
        names = list(scenarios) if "all" in selected else selected
        if not self.allow_write:
            print(f"[DRY-RUN] profile={self.profile['profile_id']} run_id={self.run_id}")
            print("[DRY-RUN] actors=" + ", ".join(sorted(self.profile.get("actors", {}))))
            for name, spec in sorted(self.profile.get("actors", {}).items()):
                print(f"[DRY-RUN]   {name}: account={spec['account']} bot={spec['bot_id']}")
            for name in names:
                if name in scenarios:
                    print(f"[DRY-RUN] scenario={name} accounts={scenarios[name].get('accounts', [scenarios[name].get('owner')])}")
            print("[DRY-RUN] pass --allow-write to execute; temp-bot authorization also needs --authorize-temp-bot")
            return 0
        failures = 0
        try:
            for name in names:
                if name not in scenarios:
                    raise RunError(f"unknown scenario {name!r}")
                if not scenarios[name].get("enabled", True):
                    self.record(name, "skip", "SKIP")
                    continue
                if name == "cross_account_group":
                    self.scenario_cross_account_group()
                elif name == "friend_request_accept_revoke":
                    self.scenario_friend_accept_revoke()
                elif name == "friend_request_reject":
                    self.scenario_friend_reject()
                elif name == "temp_bot_friend_add_remove":
                    self.scenario_temp_bot_friend()
                else:
                    raise RunError(f"scenario {name!r} has no implementation")
        except Exception as error:
            failures += 1
            print(f"[FAIL] {error}", file=sys.stderr)
        finally:
            self.run_cleanup()
            self.write_evidence()
        if failures:
            return 1
        print(f"[PASS] profile={self.profile['profile_id']} scenarios={','.join(names)}")
        return 0

    def write_evidence(self) -> None:
        self.evidence_dir.mkdir(parents=True, exist_ok=True)
        path = self.evidence_dir / f"tri-account-{self.run_id}.json"
        payload = {
            "schema_version": 1,
            "profile_id": self.profile["profile_id"],
            "run_id": self.run_id,
            "started_at": self.results[0]["at"] if self.results else utc_now(),
            "finished_at": utc_now(),
            "results": self.results,
        }
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"evidence: {path}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=Path, default=DEFAULT_PROFILE)
    parser.add_argument("--scenario", action="append", default=None,
                        help="scenario name; repeatable; default all")
    parser.add_argument("--allow-write", action="store_true", help="execute mutating scenarios")
    parser.add_argument("--authorize-temp-bot", action="store_true",
                        help="use Playwright to click the AgentPass authorize button")
    refresh = parser.add_mutually_exclusive_group()
    refresh.add_argument("--refresh-cookies", dest="refresh_cookies", action="store_true",
                        help="refresh all account Human Cookies before the scenarios (default)")
    refresh.add_argument("--no-refresh-cookies", dest="refresh_cookies", action="store_false",
                        help="use existing cookie.txt files; only for controlled diagnostics")
    parser.set_defaults(refresh_cookies=True)
    parser.add_argument("--evidence-dir", type=Path,
                        default=Path.home() / ".codex/bcs-e2e/preprod-live-evidence/tri-account")
    parser.add_argument("--timeout", type=int, default=30)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        profile = json.loads(args.profile.read_text(encoding="utf-8"))
        if args.refresh_cookies:
            refresh_account_cookies(profile)
        accounts = resolve_accounts(profile)
    except Exception as error:
        print(f"[FAIL] profile load: {error}", file=sys.stderr)
        return 2
    runner = Runner(
        profile,
        accounts,
        allow_write=args.allow_write,
        authorize_temp_bot=args.authorize_temp_bot,
        evidence_dir=args.evidence_dir,
        timeout=args.timeout,
    )
    return runner.run(args.scenario or ["all"])


if __name__ == "__main__":
    raise SystemExit(main())
