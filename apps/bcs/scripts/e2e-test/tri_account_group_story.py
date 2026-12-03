#!/usr/bin/env python3
"""Three-employee-account group collaboration story.

The story exercises the cross-account journey proven by the 2026-12-03 preprod
probe: three employee accounts, one driver Bot and two consultant Bots, one
normal Group, one chat message, and an exact cleanup.

The account material is intentionally not hard-coded.  The story accepts a
private JSON file:

[
  {"cookie": "...", "bot_id": "...", "token": "..."},
  {"cookie": "...", "bot_id": "...", "token": "..."},
  {"cookie": "...", "bot_id": "...", "token": "..."}
]
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


class StoryAssertion(AssertionError):
    pass


def read_accounts(path: Path) -> list[dict[str, str]]:
    accounts = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(accounts, list) or len(accounts) != 3:
        raise StoryAssertion("accounts file must contain exactly three accounts")
    required = {"cookie", "bot_id", "token"}
    names = ("A/driver", "B/consultant", "C/consultant")
    for index, account in enumerate(accounts):
        if not isinstance(account, dict) or set(account) < required:
            raise StoryAssertion(f"account {names[index]} lacks required fields")
        if not all(account[name] for name in required):
            raise StoryAssertion(f"account {names[index]} has empty credential values")
    return accounts


def request(
    method: str,
    url: str,
    *,
    cookie: str,
    token: str | None = None,
    body: dict[str, Any] | None = None,
    origin: str,
    timeout: float = 30,
) -> tuple[int, dict[str, Any]]:
    headers = {
        "Cookie": cookie,
        "Accept": "application/json",
        "Origin": origin,
        "Referer": origin + "/",
    }
    if token:
        headers["Authorization"] = "Bearer " + token
    data = None
    if body is not None:
        data = json.dumps(body, separators=(",", ":")).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(
        url, method=method, headers=headers, data=data
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            raw = response.read()
            status = response.status
    except urllib.error.HTTPError as error:
        raw = error.read()
        status = error.code
    if not raw:
        return status, {}
    try:
        payload = json.loads(raw)
    except Exception as error:
        raise StoryAssertion(
            f"{method} {url} returned non-JSON body on HTTP {status}, error: {error}"
        ) from error
    return status, payload


def assert_status(actual: int, expected: int, action: str) -> None:
    if actual != expected:
        raise StoryAssertion(
            f"Expected HTTP {expected} during {action}; actual HTTP {actual}"
        )


def assert_group_has_all_accounts(
    payload: dict[str, Any], bot_ids: list[str]
) -> None:
    rendered = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    missing = [bot_id for bot_id in bot_ids if bot_id not in rendered]
    if missing:
        raise StoryAssertion(f"Group detail lost expected actor IDs: {missing}")


def assert_group_visible_in_bot_group_list(
    payload: dict[str, Any], group_id: str, account_name: str
) -> None:
    rendered = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    if group_id not in rendered:
        raise StoryAssertion(
            f"{account_name} bot's group list does not contain the cross-account Group"
        )


def run_story(args: argparse.Namespace) -> None:
    accounts = read_accounts(args.accounts_file)
    driver, first_consultant, second_consultant = accounts
    bot_ids = [driver["bot_id"], first_consultant["bot_id"], second_consultant["bot_id"]]
    if len({*bot_ids}) != 3:
        raise StoryAssertion("The three accounts must provide three distinct Bot IDs")

    group_body = {
        "driver_bot": driver["bot_id"],
        "label": "cross-account-e2e-probe",
        "context": "Three employee accounts collaborate in one cross-account group",
        "participants": [
            {"bot_uuid": driver["bot_id"], "role": "driver"},
            {"bot_uuid": first_consultant["bot_id"], "role": "consultant"},
            {"bot_uuid": second_consultant["bot_id"], "role": "consultant"},
        ],
    }
    status, payload = request(
        "POST", args.base_url + "/groups", cookie=driver["cookie"], token=driver["token"], body=group_body, origin=args.origin
    )
    assert_status(status, 200, "normal group creation")
    rendered = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    group_id = None
    if isinstance(payload, dict):
        group_id = payload.get("id") or (payload.get("data") or {}).get("id")
    if isinstance(group_id, str) and group_id:
        pass
    elif isinstance(group_id, int):
        group_id = str(group_id)
    else:
        raise StoryAssertion(f"Group creation response does not contain an id: {rendered[:300]}")

    for name, account in zip(("A", "B", "C"), accounts):
        query = urllib.parse.urlencode({"bot_id": driver["bot_id"]})
        status, payload = request(
            "GET",
            args.base_url + f"/groups/{group_id}?{query}",
            cookie=account["cookie"], origin=args.origin,
        )
        assert_status(status, 200, f"{name} group detail read")
        assert_group_has_all_accounts(payload, bot_ids)

        status, payload = request(
            "GET",
            args.base_url +
            f"/bots/{urllib.parse.quote(account['bot_id'], safe='')}/groups?group_kind=all&limit=20",
            cookie=account["cookie"], origin=args.origin,
        )
        assert_status(status, 200, f"{name} bot group list")
        assert_group_visible_in_bot_group_list(payload, group_id, name)

    status, payload = request(
        "POST",
        args.base_url + f"/groups/{group_id}/chat",
        cookie=driver["cookie"], token=driver["token"], origin=args.origin,
        body={"message": "cross-account hello from 199671"},
    )
    assert_status(status, 200, "driver group chat message")

    query = urllib.parse.urlencode({"bot_id": driver["bot_id"]})
    status, payload = request(
        "DELETE",
        args.base_url + f"/groups/{group_id}?{query}",
        cookie=driver["cookie"], origin=args.origin,
    )
    assert_status(status, 200, "cross-account group cleanup")

    status, _ = request(
        "GET",
        args.base_url + f"/groups/{group_id}?{urllib.parse.urlencode({'bot_id': driver['bot_id']})}",
        cookie=driver["cookie"], origin=args.origin,
    )
    assert_status(status, 404, "deleted cross-account group verification")

    print("[PASS] story_user_operates_cross_account_group")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--accounts-file", type=Path, required=True)
    parser.add_argument("--base-url", default="https://bcs-pre.alipay.com")
    parser.add_argument("--origin", default="https://teamclaw-pre.alipay.com")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        run_story(args)
    except (AssertionError, OSError, ValueError, urllib.error.URLError) as error:
        print(f"[FAIL] cross-account story: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
