#!/usr/bin/env python3
"""Owner bot-policy fixture for isolated BCS E2E stacks.

`set_usage()` sends an authenticated PATCH and then a GET to the dedicated
``/openapi/v1/collaboration/bots/{bot_id}/policy`` resource. It never touches
the database or any legacy protocol entry. The caller identity follows the
local E2E convention: a Gateway Human Principal signed with the same
``AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE`` that ``stories.sh`` uses.

The GET must echo the complete Bot ID and exactly the boolean that was
written. A missing or mismatched value is an error, never coerced to ``false``.
"""

from __future__ import annotations

import argparse
import json
import os
import urllib.error
import urllib.parse
import urllib.request

from group_session_ws_probe import _gateway_principal_token

DEFAULT_SIGNING_KEY = "avernet-dev-signing-key-NOT-FOR-PROD"
TENANT = "bcs-e2e"


def _principal(owner: str, signing_key: str) -> str:
    return _gateway_principal_token(
        user_id=owner,
        username=owner,
        tenant=TENANT,
        signing_key=signing_key,
        issuer="gateway",
    )


def _signing_key(explicit: str | None) -> str:
    return explicit or os.environ.get(
        "AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE", DEFAULT_SIGNING_KEY)


def _request(base_url: str, method: str, path: str, *, principal: str,
             body: dict | None = None, expected: int = 200) -> dict:
    headers = {
        "Content-Type": "application/json",
        "X-Avernet-Principal": principal,
    }
    request = urllib.request.Request(
        base_url.rstrip("/") + path,
        method=method,
        headers=headers,
        data=None if body is None else json.dumps(body).encode(),
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        response = opener.open(request, timeout=15)
    except urllib.error.HTTPError as failure:
        response = failure
    with response:
        status, raw = response.code, response.read()
    if status != expected:
        raise AssertionError(
            f"{method} {path}: expected {expected}, received {status}: {raw[:300]!r}")
    return json.loads(raw) if raw else {}


def _policy_path(bot_id: str) -> str:
    return "/openapi/v1/collaboration/bots/%s/policy" % urllib.parse.quote(
        bot_id, safe="")


def _view(reply: dict, bot_id: str) -> bool:
    data = reply.get("data") or {}
    echoed = data.get("bot_id")
    if echoed != bot_id:
        raise AssertionError(
            f"policy GET echoed bot_id={echoed!r}, expected {bot_id!r}")
    value = data.get("allow_public_workflow_usage")
    if not isinstance(value, bool):
        raise AssertionError(
            f"policy GET returned a non-boolean value: {value!r}")
    return value


def get_usage(base_url: str, owner: str, bot_id: str, *,
              signing_key: str | None = None) -> bool:
    """Read the Owner's current public-group usage flag (authenticated GET)."""
    principal = _principal(owner, _signing_key(signing_key))
    reply = _request(base_url, "GET", _policy_path(bot_id), principal=principal)
    return _view(reply, bot_id)


def set_usage(base_url: str, owner: str, bot_id: str, value: bool, *,
              signing_key: str | None = None) -> bool:
    """PATCH the Owner's public-group usage flag and GET-confirm it."""
    principal = _principal(owner, _signing_key(signing_key))
    path = _policy_path(bot_id)
    _request(base_url, "PATCH", path, principal=principal,
             body={"allow_public_workflow_usage": bool(value)})
    reply = _request(base_url, "GET", path, principal=principal)
    saved = _view(reply, bot_id)
    if saved != bool(value):
        raise AssertionError(
            f"policy GET returned {saved!r}, expected {bool(value)!r}")
    return saved


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--owner", required=True)
    parser.add_argument("--bot-id", required=True)
    parser.add_argument("--value", choices=("true", "false"))
    parser.add_argument("--get-only", action="store_true")
    parser.add_argument("--signing-key", default=None)
    args = parser.parse_args()
    if args.get_only:
        saved = get_usage(args.base_url, args.owner, args.bot_id,
                          signing_key=args.signing_key)
    else:
        if args.value is None:
            parser.error("--value is required unless --get-only is set")
        saved = set_usage(args.base_url, args.owner, args.bot_id,
                          args.value == "true", signing_key=args.signing_key)
    print(json.dumps({"bot_id": args.bot_id,
                      "allow_public_workflow_usage": saved}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
