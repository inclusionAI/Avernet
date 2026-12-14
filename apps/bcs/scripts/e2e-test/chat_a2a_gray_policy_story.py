#!/usr/bin/env python3
"""Exercise the human-only gray policy admin API against a live BCS.

Journey: an allowlisted operator inspects and hot-updates the direct and group
A2A gray bot lists, a non-operator Human is refused (403), unauthenticated
requests are refused (401), unknown scenes are rejected (400), and the two
scenes' cache overrides stay isolated until DELETE restores their static
config fallback. Values are asserted, never just status codes: the operator
identity, scene isolation, normalization and fallback semantics are the
runtime contract the changed-line coverage gate measures.
"""

import argparse
import json
import sys
import urllib.error
import urllib.request


class Story:
    def __init__(self, base_url, human):
        self.base_url = base_url.rstrip("/")
        self.human = human
        self.failures = []

    def check(self, condition, message):
        if not condition:
            self.failures.append(message)

    def request(self, label, method, path, status=200, body=None, human="keep", nick="keep"):
        headers = {"Content-Type": "application/json"}
        if human == "keep":
            headers["X-Mock-User-Id"] = self.human
            headers["X-Mock-Nick-Name"] = "Gray policy operator"
        elif human is not None:
            headers["X-Mock-User-Id"] = human
            headers["X-Mock-Nick-Name"] = nick
        request = urllib.request.Request(
            self.base_url + path,
            data=None if body is None else json.dumps(body).encode(),
            headers=headers,
            method=method,
        )
        try:
            response = urllib.request.urlopen(request, timeout=15)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            self.check(response.status == status,
                       f"{label}: HTTP {response.status}, expected {status}")
            payload = {}
            if response.status != status:
                return payload
            raw = response.read().decode().strip()
            if raw.startswith("{"):
                try:
                    payload = json.loads(raw)
                except json.JSONDecodeError:
                    self.check(False, f"{label}: response is not JSON")
            return payload


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--human", required=True, help="allowlisted operator staff number")
    parser.add_argument("--outsider", default="990001")
    args = parser.parse_args()
    story = Story(args.base_url, args.human)
    actor_id = f"human_{args.human}"

    direct = "/admin/chat-a2a-gray/policy"
    group = "/admin/chat-a2a-gray/group/policy"
    put_delete = "/admin/chat-a2a-gray/bots"

    # Baseline views fall back to static config for both scenes.
    view = story.request("read direct policy", "GET", direct)
    story.check(view.get("mode") == "gray", f"direct mode: {view.get('mode')!r}")
    story.check(view.get("source") == "config", f"direct source: {view.get('source')!r}")
    story.check(view.get("bot_uuids") == ["gray-direct-default"],
                f"direct fallback: {view.get('bot_uuids')!r}")

    group_view = story.request("read group policy", "GET", group)
    story.check(group_view.get("mode") == "gray", f"group mode: {group_view.get('mode')!r}")
    story.check(group_view.get("bot_uuids") == ["gray-group-default"],
                f"group fallback: {group_view.get('bot_uuids')!r}")

    # The empty staff_no path: no login headers at all.
    story.request("unauthenticated read", "GET", direct, status=401, human=None)

    # Hot update normalizes and stores the direct scene only.
    updated = story.request(
        "replace direct bots", "PUT", put_delete,
        body={"bot_uuids": [" direct-hot ", "direct-hot", "b-direct"]},
    )
    story.check(updated.get("source") == "cache", f"updated source: {updated.get('source')!r}")
    story.check(updated.get("bot_uuids") == ["b-direct", "direct-hot"],
                f"normalized direct bots: {updated.get('bot_uuids')!r}")
    story.check(updated.get("updated_by") == actor_id,
                f"updated_by: {updated.get('updated_by')!r}")

    # Scene isolation: the group override neither reads the direct list nor...
    story.request("replace group bots", "PUT", "/admin/chat-a2a-gray/group/bots",
                  body={"bot_uuids": ["group-hot"]})
    isolated = story.request("reread group policy", "GET", group)
    story.check(isolated.get("bot_uuids") == ["group-hot"],
                f"group override: {isolated.get('bot_uuids')!r}")
    story.check(isolated.get("updated_by") == actor_id,
                f"group updated_by: {isolated.get('updated_by')!r}")
    guard = story.request("reread direct policy", "GET", direct)
    story.check(guard.get("bot_uuids") == ["b-direct", "direct-hot"],
                f"direct unaffected by group write: {guard.get('bot_uuids')!r}")

    # Only the configured operator staff number may mutate the policy.
    story.request("outsider cannot write", "PUT", put_delete,
                  body={"bot_uuids": ["forbidden"]}, status=403,
                  human=args.outsider, nick="Outsider")
    story.request("outsider cannot clear", "DELETE", put_delete,
                  status=403, human=args.outsider, nick="Outsider")
    outsider_view = story.request("outsider may read", "GET", direct,
                                  human=args.outsider, nick="Outsider")
    story.check(outsider_view.get("bot_uuids") == ["b-direct", "direct-hot"],
                "outsider read must not mutate the policy")

    # Unknown scenes are rejected before any mutation happens.
    before = story.request("policy before bad scene", "GET", direct)
    story.request("unknown scene write", "PUT", "/admin/chat-a2a-gray/wormhole/bots",
                  status=400, body={"bot_uuids": ["x"]})
    after = story.request("policy after bad scene", "GET", direct)
    story.check(before == after, "unknown scene write must not mutate the policy")

    # DELETE restores the static config fallback scene by scene.
    cleared = story.request("clear direct bots", "DELETE", put_delete)
    story.check(cleared.get("source") == "config", f"cleared source: {cleared.get('source')!r}")
    story.check(cleared.get("bot_uuids") == ["gray-direct-default"],
                f"cleared direct fallback: {cleared.get('bot_uuids')!r}")
    still_hot = story.request("group survives direct clear", "GET", group)
    story.check(still_hot.get("bot_uuids") == ["group-hot"],
                f"group still overridden: {still_hot.get('bot_uuids')!r}")
    story.request("clear group bots", "DELETE", "/admin/chat-a2a-gray/group/bots")
    final_group = story.request("reread group after clear", "GET", group)
    story.check(final_group.get("source") == "config",
                f"group cleared source: {final_group.get('source')!r}")
    story.check(final_group.get("bot_uuids") == ["gray-group-default"],
                f"group cleared fallback: {final_group.get('bot_uuids')!r}")

    if story.failures:
        for failure in story.failures:
            print(f"  check failed: {failure}", file=sys.stderr)
        print(f"chat A2A gray policy story: {len(story.failures)} check(s) failed",
              file=sys.stderr)
        return 1
    print("chat A2A gray policy story: all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
