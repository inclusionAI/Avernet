#!/usr/bin/env python3
"""Live Provider-admin directed relationships, including inverse operations and cleanup."""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid

from provider_scope_story import Story


class DirectedStory(Story):
    def __init__(self, base, owner):
        super().__init__(base, owner)
        self.providers = []
        self.edges = []

    def edge(self, method, provider, source, target, *, revoke=False, token=None, status=200, query=""):
        path = "/api/v1/collaboration/edges/directed/" + urllib.parse.quote(source, safe="") + "/" + urllib.parse.quote(target, safe="")
        if revoke:
            path += "/revoke"
        path += query
        if token is None:
            token = provider["provider_admin_token"]
        # Test the advertised contract: no Principal, env, body or custom trace header.
        headers = {"Authorization": "Bearer " + token} if token else {}
        request = urllib.request.Request(self.base + path, method=method, headers=headers)
        try:
            response = self.http.open(request, timeout=15)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            code, raw = response.code, response.read()
        assert code == status, f"directed {method}: expected {status}, received {code}"
        value = json.loads(raw)
        assert value.get("request_id"), "missing server request ID"
        if status != 200:
            assert value["code"] != 20000 and value["data"].get("error_code"), "missing error envelope"
            self.checks += 1
            return value
        assert value["code"] == 20000
        data = value["data"]
        assert data["from_bot_id"] == source and data["to_bot_id"] == target and data["env"]
        expected = {"from_bot_id", "to_bot_id", "env", "effective"} if method == "GET" else {"from_bot_id", "to_bot_id", "env", "status", "outcome"}
        assert set(data) == expected, "unexpected public relationship fields"
        self.checks += 1
        return data

    def effective(self, p, a, b, expected):
        assert self.edge("GET", p, a, b)["effective"] is expected, "incorrect directed effectiveness"
        self.checks += 1

    def change(self, method, p, a, b, outcome, state):
        result = self.edge(method, p, a, b, revoke=method == "POST")
        assert (result["outcome"], result["status"]) == (outcome, state), "incorrect mutation outcome"
        self.checks += 1

    def run(self):
        self.request("POST", "/me/ensure-human", {})
        for _ in range(2):
            provider = self.request("POST", "/providers", {
                "name": "Directed fixture " + uuid.uuid4().hex[:12],
                "auth": {"mode": "static_bearer"},
                "webhook_url": "https://provider.example.com/directed-fixture",
            })
            self.providers.append(provider)
        p, foreign = self.providers
        a = self.bot(p, self.owner, "directed-a-" + uuid.uuid4().hex)
        b = self.bot(p, self.owner, "directed-b-" + uuid.uuid4().hex)
        c = self.bot(foreign, self.owner, "directed-c-" + uuid.uuid4().hex)
        # Register cleanup BEFORE any edge write, including a response-loss case.
        self.edges.extend([(p, a, b), (p, b, a)])
        self.effective(p, a, b, False)
        self.change("POST", p, a, b, "absent", "absent")
        self.effective(p, a, b, False)
        for method in ("GET", "PUT", "POST"):
            self.edge(method, p, a, b, revoke=method == "POST", token="", status=401)
            self.edge(method, p, a, b, revoke=method == "POST", token="invalid", status=401)
            self.edge(method, foreign, a, b, revoke=method == "POST", status=403)
            self.edge(method, p, a, c, revoke=method == "POST", status=403)
        self.effective(p, a, b, False)
        self.edge("PUT", p, a, a, status=400)
        self.change("PUT", p, a, b, "created", "approved")
        self.effective(p, a, b, True)
        normal = self.edge("GET", p, a, b)
        overridden = self.edge("GET", p, a, b, query="?env=not-the-server-environment")
        assert overridden == normal, "request env overrode the server environment"
        self.checks += 1
        self.effective(p, b, a, False)
        self.change("PUT", p, a, b, "unchanged", "approved")
        self.change("PUT", p, b, a, "created", "approved")
        self.change("POST", p, a, b, "revoked", "revoked")
        self.effective(p, a, b, False)
        self.effective(p, b, a, True)
        self.change("POST", p, a, b, "unchanged", "revoked")
        self.change("PUT", p, a, b, "reactivated", "approved")
        self.effective(p, a, b, True)
        # Provider retirement preserves runtime edges; revoke must still be usable.
        for provider, bot in self.bots:
            if bot["bot_uuid"] == b:
                admin_token = provider["provider_admin_token"]
                path = f"/providers/{provider['provider_id']}/bots/{bot['provider_bot_ref']}"
                self.request(
                    "DELETE", path,
                    token=admin_token,
                )
        self.edge("PUT", p, a, b, status=403)
        self.change("POST", p, a, b, "revoked", "revoked")
        self.effective(p, a, b, False)
        self.edge("PUT", p, a, b, status=403)
        self.change("POST", p, b, a, "revoked", "revoked")
        self.effective(p, b, a, False)
        print(f"Directed edge story: {self.checks} positive/inverse assertions passed")

    def cleanup(self):
        failures = []
        incomplete_providers = set()
        # Cleanup attempts all recorded resources, even after an earlier cleanup failure.
        for p, a, b in reversed(self.edges):
            try:
                self.edge("POST", p, a, b, revoke=True)
                self.effective(p, a, b, False)
            except Exception as error:
                failures.append(f"edge {a}->{b}: {type(error).__name__}")
                incomplete_providers.add(p["provider_id"])
        for provider, bot in reversed(self.bots):
            try:
                admin_token = provider["provider_admin_token"]
                path = f"/providers/{provider['provider_id']}/bots/{bot['provider_bot_ref']}"
                self.request(
                    "DELETE", path,
                    token=admin_token,
                )
            except Exception as error:
                failures.append(f"bot {bot['bot_uuid']}: {type(error).__name__}")
                incomplete_providers.add(provider["provider_id"])
        for p in reversed(self.providers):
            if p["provider_id"] in incomplete_providers:
                # Preserve the ability to retry cleanup; do not disable its credential scope.
                continue
            try:
                admin_token = p["provider_admin_token"]
                result = self.request(
                    "POST", f"/providers/{p['provider_id']}/disable",
                    token=admin_token,
                )
                assert result["disabled"] is True
            except Exception as error:
                failures.append(f"provider {p['provider_id']}: {type(error).__name__}")
        if failures:
            raise AssertionError("Cleanup incomplete: " + "; ".join(failures))
        print("Directed fixture cleanup passed: all created edges inactive, Bots retired, Providers disabled; lifecycle records retained")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--owner", required=True)
    args = parser.parse_args()
    story = DirectedStory(args.base_url, args.owner)
    failure = None
    try:
        story.run()
    except Exception as error:
        failure = error
    try:
        story.cleanup()
    except Exception as error:
        print(str(error), file=sys.stderr)
        if failure is None:
            failure = error
    if failure is not None:
        raise failure


if __name__ == "__main__":
    main()
