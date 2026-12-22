"""Exercise the authenticated mounted API against a local release registry."""

from agentclaw.community.utils.avernet_tenant import DEFAULT_AVERNET_TENANT
from dataclasses import replace
from agentclaw.community.core.evolution_runs.control.driver import ApiMountDriver
from agentclaw.community.core.evolution_runs.control.registry import MountedRegistry
from agentclaw.community.core.evolution_runs.control.releases import Release
from agentclaw.community.core.evolution_runs.mount_loop import MountRunSubmission
from agentclaw.community.core.evolution_runs.control.protocols import MountRuntime
from .test_mounted_control import policy, PROMPT
import io
import json
import time
import zipfile
from types import SimpleNamespace as NS
from unittest.mock import Mock
from uuid import uuid4

import pytest
from agentclaw.community.adapters.http.openapi_v1.dependencies import require_principal
from agentclaw.community.adapters.http.rsi import router
from agentclaw.community.core.evolution_runs.control.objects import digest, unpack
from agentclaw.community.core.evolution_runs.control.protocols import (
    Rejected,
    RsiControl,
)
from agentclaw.community.core.evolution_runs.control.service import Service
from agentclaw.community.core.evolution_runs.mount_loop import _spec_from_payload
from agentclaw.community.plugin_api.object_storage import (
    ObjectCreateResult,
    ObjectReadResult,
    ObjectReadStatus,
)
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import Injector

URL = "/openapi/v1/rsi"
PUBLISH = {
    "name": "examples/skill-review",
    "version": "1.0.0",
    "type": "prompt",
    "template": "repo-prompt-v1",
    "prompt": "Review this skill",
    "input_schema": {"required_aliases": ["experience"]},
}
RUN = {
    "strategy_ref": "examples/skill-review@1.0.0",
    "execution_mode": "strategy_only",
    "target": {
        "kind": "repo",
        "repos": [{"name": "demo", "ref": "main", "allowlist": ["docs/**"]}],
    },
}


class Storage(dict):
    def read_object(self, key):
        return (
            ObjectReadResult(ObjectReadStatus.FOUND, self[key])
            if key in self
            else ObjectReadResult(ObjectReadStatus.NOT_FOUND)
        )

    def get_object(self, key):
        return self.get(key)

    def put_object(self, key, content):
        self[key] = content
        return True

    def list_objects(self, prefix, max_keys=1000):
        return [k for k in self if k.startswith(prefix)][:max_keys]

    def create_object_if_absent(self, key, content):
        if key in self:
            return ObjectCreateResult.ALREADY_EXISTS
        self[key] = content
        return ObjectCreateResult.CREATED


class Journal(dict):
    def replay(self, *args):
        return None

    def submit(self, scope, seed, fingerprint, payload, seconds):
        rid = uuid4().hex
        self[rid] = {
            "scope": scope,
            "id": rid,
            "payload": payload,
            "created": time.time(),
            "deadline": time.time() + seconds,
            "state": "queued",
        }
        return rid

    def get(self, scope, rid):
        return self[rid] if rid in self and self[rid]["scope"] == scope else None

    def page(self, scope, index, size):
        rows = [row for row in self.values() if row["scope"] == scope]
        return len(rows), rows

    def move(self, row, state, payload):
        updated = row | {"state": state, "payload": payload}
        self[row["id"]] = updated
        return updated


def archive(names):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name in names:
            z.writestr(name, b"hello")
    return ("data.zip", out.getvalue())


@pytest.fixture
def api():
    storage = Storage()
    storage["rsi/shared/repos/latest.json"] = json.dumps(
        {"demo": {"sha": "a" * 40}}
    ).encode()

    registry = MountedRegistry(storage, "local", frozenset({PROMPT, "goal"}))
    runtime = Mock(spec_set=MountRuntime)
    runtime.registry = registry
    runtime.pin.side_effect = lambda pin: pin

    def stage(body, files, protocol, base):
        assert base.protocol == protocol
        ref = body["name"] + "@" + body["version"]
        release = Release(ref, protocol, "sha256:" + digest(body["prompt"].encode()))
        return registry.record(release, activate=False), {}

    def payload(strategy_identity, release_protocol, **kwargs):
        return MountRunSubmission(**kwargs).to_payload_spec() | {
            "strategy_identity": strategy_identity,
            "release_protocol": release_protocol,
        }

    runtime.stage.side_effect = stage
    runtime.payload.side_effect = payload
    journal = Journal()
    cache = Mock()
    owner = "user"
    base = policy()
    cfg = replace(
        base,
        operators=frozenset({owner, "other"}),
        publishers=frozenset({owner}),
        strategy_identity="source:user",
        bot_targets={"target:user": owner},
        template_pins={ref: "sha256:" + "b" * 64 for ref in base.templates.values()},
        profiles=base.profiles
        | {
            "keywords": {
                "kind": "bot",
                "total": None,
                "timeout_s": 3000,
                "evaluator_ref": "demo/bot-eval@1.0.0",
            }
        },
        approval_profiles={"repo": "full", "bot": "keywords"},
        bot_judge_models=frozenset({"test-model"}),
    )
    bots = Mock()
    bots.resolve.return_value.owner_id = owner
    bots.registry.get.return_value.list_refs.return_value = []
    bots.registry.get.return_value.get_revision.return_value.revision.id = "parent"
    service = Service(
        cfg=cfg,
        environment="local",
        tenant=DEFAULT_AVERNET_TENANT,
        runtime=lambda: runtime,
        cache=lambda: cache,
        journal=lambda: journal,
        bots=bots,
    )
    app = FastAPI()
    app.include_router(router)
    inj = Injector()
    inj.binder.bind(RsiControl, to=service)
    attach_injector(app, inj)
    caller = NS(user_id=owner, has_user=True, tenant=DEFAULT_AVERNET_TENANT)
    app.dependency_overrides[require_principal] = lambda: caller
    with TestClient(app) as client:

        def request(method, path, status=200, key=None, **kw):
            headers = kw.pop("headers", {}) | {"Idempotency-Key": key or uuid4().hex}
            res = client.request(method, URL + path, headers=headers, **kw)
            assert res.status_code == status, res.text[:350]
            return res.json()["data"]

        yield NS(
            request=request,
            policy=cfg,
            storage=storage,
            journal=journal,
            profiles=cfg.profiles,
            caller=caller,
            app=app,
            client=client,
            bots=bots,
        )


@pytest.mark.parametrize(
    "names", [["../evil"], ["/evil"], ["x\\y"], ["x", "X"], ["a", "a/b"], ["a//b"]]
)
def test_invalid_zip(names):
    with pytest.raises(Rejected):
        unpack(archive(names))


def test_input_ownership_and_archive(api):
    call = api.request
    item = call(
        "POST",
        "/inputs",
        201,
        key="one",
        data={"name": "samples"},
        files={"file": archive(["nested/a.md"])},
    )
    api.caller.user_id = "other"
    call("GET", "/inputs/" + item["input_id"], 404)
    assert call("GET", "/inputs")["total"] == 0
    api.caller.user_id = "user"
    assert (
        call("GET", "/inputs/" + item["input_id"])["manifest"]["items"][0]["path"]
        == "nested/a.md"
    )
    call(
        "POST",
        "/inputs",
        409,
        key="one",
        data={"name": "different"},
        files={"file": ("x", b"x")},
    )
    call("DELETE", "/inputs/" + item["input_id"])
    call("POST", "/strategies", 201, json=PUBLISH)
    call(
        "POST",
        "/runs",
        409,
        json=RUN | {"inputs": [{"alias": "experience", "input_id": item["input_id"]}]},
    )


def test_release_retry_and_fork(api):
    call = api.request
    release = call("POST", "/strategies", 201, json=PUBLISH)
    call("POST", "/runs", 422, json=RUN)
    item = call(
        "POST",
        "/inputs",
        201,
        data={"name": "data"},
        files={"file": archive(["nested/a.md"])},
    )
    spec = RUN | {"inputs": [{"alias": "experience", "input_id": item["input_id"]}]}
    rid = call("POST", "/runs", 202, key="run", json=spec)["run_id"]
    base = "/strategies/" + release["strategy_id"]
    newer = PUBLISH | {"prompt": "Updated"}
    call("POST", base + "/versions", 412, json=newer)
    current = call(
        "POST",
        base + "/versions",
        201,
        json=newer,
        headers={"If-Match": release["etag"]},
    )
    assert current["digest"] != release["digest"]
    call("DELETE", "/inputs/" + item["input_id"])
    assert rid == call("POST", "/runs", 202, key="run", json=spec)["run_id"]
    assert len(api.journal) == 1
    root = "/runs/" + rid
    assert call("GET", root + "/strategy-input")["release_id"] == release["release_id"]
    assert call("GET", root)["status"] == "queued"
    call(
        "POST",
        base + ":rollback",
        json={"version": "1.0.0", "release_id": release["release_id"]},
        headers={"If-Match": current["etag"]},
    )
    row = api.journal[rid]
    row["state"] = "running"
    driver = ApiMountDriver(
        journal=api.journal,
        coordinator=Mock(),
        sandbox=Mock(),
        store=NS(read_bytes=api.storage.get, write_bytes=api.storage.__setitem__),
    )
    driver._job_key = lambda rid: f"jobs/{rid}.json"
    from unittest.mock import patch

    with patch(
        "agentclaw.community.core.evolution_runs.mount_driver.MountRunDriver.start_strategy"
    ) as start:
        driver.start_strategy(_spec_from_payload(rid, row["payload"]["spec"]))
        start.assert_called_once()
    assert (
        api.storage[f"rsi/runs/{rid}/input/inputs/experience/nested/a.md"] == b"hello"
    )
    row["state"] = "completed"
    row["payload"].update(
        mount_state={"frozen_repos": {"demo": {"sha": "a" * 40}}},
        repo_patches=[
            {
                "repo": "demo",
                "base_sha": "a" * 40,
                "unified_diff": "diff",
                "bundle_sha256": "sha256:" + digest(b"diff"),
            }
        ],
    )
    cid = call("GET", root + "/candidates")["items"][0]["candidate_id"]
    eid = call(
        "POST",
        root + "/evaluations",
        202,
        json={"candidate_id": cid, "profile_ref": "smoke"},
    )["evaluation_id"]
    api.journal[eid]["state"] = "running"
    state = driver.start_strategy(
        _spec_from_payload(eid, api.journal[eid]["payload"]["spec"])
    )
    assert state.phase == "eval_queued" and f"jobs/{eid}.json" in api.storage
    assert call("GET", root + "/result")["evaluations"][0]["pending"] == 1
    api.caller.user_id = "other"
    call("GET", root, 404)
    call("GET", "/evaluations/" + eid, 404)


def test_inline(api):
    call = api.request
    call("POST", "/strategies", 201, json=PUBLISH)
    spec = RUN | {"inputs": [{"alias": "experience", "part": "tasks"}]}
    call(
        "POST",
        "/runs",
        202,
        data={"spec": json.dumps(spec)},
        files={"tasks": ("tasks.json", b"[]")},
    )
    assert call("GET", "/inputs")["total"] == 0


def test_bot(api):
    call = api.request
    body = {
        "strategy_ref": "examples/goal@1.0.0",
        "execution_mode": "strategy_and_eval",
        "target": {"kind": "bot", "bot_id": "target"},
        "params": {"goal": "ask for details"},
        "evaluation": {
            "profile_ref": "keywords",
            "cases": [{"prompt": "help", "keywords": ["details"]}],
        },
    }
    rid = call("POST", "/runs", 202, json=body)["run_id"]
    assert (
        call("GET", "/runs/" + rid + "/strategy-input")["parent_revision"] == "parent"
    )
    api.bots.resolve.side_effect = PermissionError
    call("GET", "/runs/" + rid, 403)


def test_full_gate_binds_review_to_evidence_and_candidate(api):
    call = api.request
    release = call("POST", "/strategies", 201, json=PUBLISH | {"input_schema": {}})
    rid = call("POST", "/runs", 202, json=RUN)["run_id"]
    row = api.journal[rid]
    row["state"] = "completed"
    row["payload"].update(
        mount_state={"frozen_repos": {"demo": {"sha": "a" * 40}}},
        repo_patches=[
            {
                "repo": "demo",
                "base_sha": "a" * 40,
                "unified_diff": "diff",
                "bundle_sha256": "sha256:" + digest(b"diff"),
            }
        ],
    )
    root = "/runs/" + rid
    cid = call("GET", root)["candidate_id"]
    call("POST", root + ":create-pr", 409)
    for profile in ("smoke", "full"):
        eid = call(
            "POST",
            root + "/evaluations",
            202,
            json={"candidate_id": cid, "profile_ref": profile},
        )["evaluation_id"]
        ev = api.journal[eid]
        ev["state"] = "completed"
        payload = ev["payload"]
        payload["gate"] = {"verdict": "PASS"}
        decision = {
            "candidate_id": cid,
            "evaluation_id": eid,
            "decision": "approve",
            "reason": "verified",
        }
        path = f"rsi/runs/{eid}/eval/output/evaluation/comparison.json"
        report = {
            "scope_mode": "full",
            "comparison_mode": "paired",
            "comparable": True,
            "scheduled": 5,
            "scored": 5,
            "unknown_count": 0,
            "policy_violations": 0,
            "conditions_sha256": payload["spec"]["conditions_sha256"],
        }
        api.storage[path] = json.dumps(report).encode()
        assert payload["spec"]["api"]["release_id"] == release["release_id"]
        if "smoke" in profile:
            call("POST", root + "/review", 409, json=decision)
    api.journal.record_review = lambda row, doc: row["payload"].setdefault(
        "review", doc
    )
    api.storage[path] = json.dumps(report | {"scored": 4, "unknown_count": 1}).encode()
    call("POST", root + "/review", 409, json=decision)
    api.storage[path] = json.dumps(report).encode()
    assert call("POST", root + "/review", json=decision)["evidence_sha256"]
    call("POST", root + ":create-pr", 503)
    api.storage[path] = json.dumps(report | {"baseline_id": "changed"}).encode()
    call("POST", root + ":create-pr", 409)
    assert call("GET", root + "/delivery")["status"] == "not_started"


def test_catalog_lifecycle_and_run_operations(api):
    call = api.request
    release = call("POST", "/strategies", 201, json=PUBLISH | {"input_schema": {}})
    path = "/strategies/" + release["strategy_id"]
    assert call("GET", "/strategies")["total"] == 1
    assert call("GET", path)["enabled"]
    assert call("GET", path + "/versions")["total"] == 1
    assert (
        call("GET", path + "/versions/1.0.0")["current"]["release_id"]
        == release["release_id"]
    )
    assert (
        call("GET", path + "/releases/" + release["release_id"])["status"] == "active"
    )
    call("POST", path + ":disable", json={"reason": "maintenance"})
    call("POST", "/runs", 409, json=RUN)
    call("POST", path + ":enable", json={"reason": "ready"})
    assert call("GET", "/evaluators")["total"] == 2
    rid = call("POST", "/runs", 202, json=RUN)["run_id"]
    run = "/runs/" + rid
    assert call("GET", run + "/resources")["strategy_bot"]["status"] == "not_observed"
    assert call("GET", run + "/events")["items"] == []
    assert call("GET", run + "/artifacts")["total"] == 0
    call("GET", run + "/artifacts/credentials", 404)
    call("POST", run + ":apply", 409)
    call("POST", run + ":cancel", 202)
    retry = call("POST", run + ":retry", 202, key="again")["run_id"]
    assert call("POST", run + ":retry", 202, key="again")["run_id"] == retry
    clone = call("POST", run + ":clone", 202, json={"name": "copy"})["run_id"]
    assert len({clone, retry, rid}) == 3
    assert call("GET", "/runs?status=queued")["total"] == 2
    assert call("GET", "/runs?limit=1")["next_cursor"] == "1"


def test_run_timeouts_are_frozen_and_can_be_overridden_on_clone(api):
    call = api.request
    call("POST", "/strategies", 201, json=PUBLISH | {"input_schema": {}})
    rid = call("POST", "/runs", 202, json=RUN)["run_id"]
    run = "/runs/" + rid
    assert call("GET", run)["timeouts"] == {"strategy_s": 3600, "evaluation_s": 0}
    for seconds in (179, 10801, True, 3600.0, "7200", None):
        call(
            "POST", "/runs", 422, json=RUN | {"budget": {"strategy_timeout_s": seconds}}
        )
    call("POST", "/runs", 422, json=RUN | {"budget": None})
    body = {
        "budget": {"strategy_timeout_s": 10800},
        "execution_mode": "strategy_and_eval",
        "evaluation": {"profile_ref": "full", "timeout_s": 43200},
    }
    clone = call("POST", run + ":clone", 202, json=body)["run_id"]
    spec = api.journal[clone]["payload"]["spec"]
    assert (spec["max_wall_clock_s"], spec["eval_timeout_s"]) == (10800, 43200)
    assert call("GET", "/runs/" + clone)["timeouts"] == {
        "strategy_s": 10800,
        "evaluation_s": 43200,
    }
    call("POST", "/runs/" + clone + ":cancel", 202)
    retry = call("POST", "/runs/" + clone + ":retry", 202)["run_id"]
    assert (
        call("GET", "/runs/" + retry)["timeouts"]
        == call("GET", "/runs/" + clone)["timeouts"]
    )
    assert call("GET", run)["timeouts"]["strategy_s"] == 3600


def test_one_run_two_evaluations_and_late_progress(api):
    from agentclaw.community.core.evolution_runs.control.objects import event

    call = api.request
    release = call("POST", "/strategies", 201, json=PUBLISH | {"input_schema": {}})
    rid = call("POST", "/runs", 202, json=RUN)["run_id"]
    run = "/runs/" + rid
    row = api.journal[rid]
    row["state"] = "completed"
    row["payload"].update(
        phase="completed",
        mount_state={"frozen_repos": {"demo": {"sha": "a" * 40}}},
        repo_patches=[
            {
                "repo": "demo",
                "base_sha": "a" * 40,
                "unified_diff": "patch",
                "bundle_sha256": "sha256:" + digest(b"patch"),
            }
        ],
    )
    registry = MountedRegistry(api.storage, "local", frozenset({PROMPT}))
    event(registry, row)
    event(registry, row)
    assert call("GET", run + "/events")["next_cursor"] == 1
    api.storage[f"rsi/runs/{rid}/strategy-chat/0.result"] = json.dumps(
        {"content": "summary", "token": "never"}
    ).encode()
    assert call("GET", run + "/strategy-output")["final_reply"] == "summary"
    assert call("GET", run + "/artifacts/answer") == {"data": "summary"}
    cid = call("GET", run)["candidate_id"]
    path = run + "/candidates/" + cid
    assert call("GET", path)["candidate_id"] == cid
    assert call("GET", path + "/diff") == {"diff": "patch"}
    config = {"candidate_id": cid, "profile_ref": "smoke", "mode": "paired"}
    eid = call("POST", run + "/evaluations", 202, json=config)["evaluation_id"]
    url = "/evaluations/" + eid
    ev = api.journal[eid]
    ev["state"] = "running"
    ev["payload"]["phase"] = "eval_queued"
    assert call("GET", url)["worker_status"] == "waiting_for_worker"
    receipt = {
        "heartbeat_at": "2020-01-01T00:00:00+00:00",
        "status": "running",
        "cases": [
            {
                "case_id": "c1",
                "status": "completed",
                "baseline": True,
                "candidate": False,
            }
        ],
    }
    api.storage[f"rsi/runs/{eid}/eval/progress.json"] = json.dumps(receipt).encode()
    assert call("GET", url)["worker_status"] == "heartbeat_stale"
    assert call("GET", url + "/cases?change=regressed")["total"] == 1
    assert call("GET", url + "/cases/c1")["change"] == "regressed"
    ev["state"] = "completed"
    report = {
        "scheduled": 1,
        "scored": 1,
        "unknown_count": 0,
        "comparison_mode": "paired",
        "baseline_id": "original",
        "conditions_sha256": ev["payload"]["spec"]["conditions_sha256"],
        "comparable": True,
        "in_scope_regression_count": 1,
        "in_scope_resolved_delta": -1,
    }
    api.storage[f"rsi/runs/{eid}/eval/output/evaluation/comparison.json"] = json.dumps(
        report
    ).encode()
    assert call("GET", url + "/comparison")["comparison"] == report
    eid2 = call(
        "POST", run + "/evaluations", 202, json=config | {"profile_ref": "full"}
    )["evaluation_id"]
    url2 = "/evaluations/" + eid2
    api.journal[eid2]["state"] = "expired"
    api.storage[f"rsi/runs/{eid2}/eval/progress.json"] = json.dumps(
        receipt | {"status": "completed"}
    ).encode()
    expired = call("GET", url2)
    assert expired["worker_status"] == "expired" and expired["paired"]["scored"] == 0
    retried = call("POST", url2 + ":retry", 202)["evaluation_id"]
    assert (
        call("POST", "/evaluations/" + retried + ":cancel", 202)["status"]
        == "cancelled"
    )
    assert call("GET", run + "/evaluations")["total"] == 3
    metrics = call("GET", "/strategies/" + release["strategy_id"] + "/metrics")[
        "items"
    ][0]
    assert metrics["runs"] == metrics["candidates"] == metrics["timed_runs"] == 1
    assert metrics["comparisons"][0]["net"] == -1


def test_http_error_contract(api):
    from agentclaw.community.adapters.http.rsi import HTTP_STATUS
    from agentclaw.community.core.evolution_runs.control.protocols import Failure

    assert set(HTTP_STATUS) == set(Failure)
    response = api.client.post(
        URL + "/runs", content=b"invalid", headers={"Content-Type": "text/plain"}
    )
    assert response.status_code == 415
    assert response.json()["message"] == "unsupported_media_type"
    response = api.client.get(URL + "/inputs/unknown")
    assert response.status_code == 404
    assert response.json()["message"] == "resource_not_found"


def test_cleanup_checks_assignment_and_retries(api):
    store = NS(read_bytes=api.storage.get, write_bytes=api.storage.__setitem__)
    sandbox = Mock()
    sandbox.poll.return_value = {"status": "RUNNING"}
    sandbox.collect_and_destroy.side_effect = [
        RuntimeError("network"),
        {"cleanup": "destroyed"},
    ]
    driver = ApiMountDriver(
        journal=api.journal, coordinator=Mock(), sandbox=sandbox, store=store
    )
    ownership = {
        "rsi_run": "another",
        "rsi_stage": "strategy",
        "rsi_assignment": "owned",
    }
    mount = {
        "phase": "strategy_running",
        "sandbox_id": "instance",
        "ownership": ownership,
    }
    api.journal["one"] = {
        "id": "one",
        "scope": "sample-repo",
        "state": "failed",
        "payload": {"spec": {"api": {"owner": "user"}}, "mount_state": mount},
    }
    driver.reap_failed("sample-repo")
    sandbox.poll.assert_not_called()
    ownership["rsi_run"] = "one"
    api.journal["one"]["state"] = "running"
    driver.reap_failed("sample-repo")
    sandbox.poll.assert_not_called()
    api.journal["one"]["state"] = "failed"
    receipt = "rsi/runs/one/cleanup/sandbox.json"
    driver.reap_failed("sample-repo")
    assert receipt not in api.storage
    driver.reap_failed("sample-repo")
    assert json.loads(api.storage[receipt]) == {
        "sandbox_id": "instance",
        "status": "destroyed",
    }
    driver.reap_failed("sample-repo")
    assert sandbox.collect_and_destroy.call_count == 2


def test_recover_completed_strategy_only_without_publishing_eval(api):
    call = api.request
    call("POST", "/strategies", 201, json=PUBLISH | {"input_schema": {}})
    rid = call("POST", "/runs", 202, json=RUN)["run_id"]
    row = api.journal[rid]
    row["state"] = "running"
    p = row["payload"]
    p.update(
        phase="eval_queued",
        mount_state={"phase": "eval_queued", "eval_deadline_ts": 42},
        repo_patches=[{"repo": "demo"}],
    )
    driver = ApiMountDriver(
        journal=api.journal,
        coordinator=Mock(),
        sandbox=Mock(),
        store=NS(read_bytes=api.storage.get, write_bytes=api.storage.__setitem__),
    )
    driver._job_key = lambda rid: f"jobs/{rid}.json"
    p["spec"]["api"]["mode"] = "evaluation"
    assert driver.cancel_pending("sample-repo") is None
    p["spec"]["api"]["mode"] = "strategy_only"
    assert driver.cancel_pending("sample-repo")["state"] == "completed"
    assert call("GET", "/runs/" + rid)["candidate_id"]
    assert call("GET", "/runs/" + rid + "/evaluations")["total"] == 0
    assert f"jobs/{rid}.json" not in api.storage
    assert driver.cancel_pending("sample-repo") is None


def test_real_principal_dependency_for_http_submission(api):
    import jwt
    from agentclaw.community.adapters.http.openapi_v1.dependencies import (
        PRINCIPAL_HEADER,
    )
    from agentclaw.community.utils.gateway_principal_config import (
        init_principal_verifier_config,
        reset_principal_verifier_config_cache,
    )

    api.app.dependency_overrides.pop(require_principal)
    # A fresh test-only key is confined to this in-process TestClient.
    key = uuid4().hex + uuid4().hex
    resolver = Mock()
    resolver.get_secret.return_value = NS(secret_user="gateway", secret_value=key)
    init_principal_verifier_config(resolver, "rsi-fixture", strict=False)
    try:
        now = int(time.time())
        claims = {
            "iss": "gateway",
            "aud": "backend",
            "iat": now,
            "exp": now + 60,
            "principals": [
                {
                    "type": "user",
                    "subject": {"id": "user", "username": "acceptance@example.invalid"},
                }
            ],
        }
        headers = {PRINCIPAL_HEADER: jwt.encode(claims, key, algorithm="HS256")}
        call = api.request
        assert call("GET", "/evaluation-profiles", headers=headers)["total"] == 3
        call("POST", "/strategies", 201, json=PUBLISH, headers=headers)
        spec = RUN | {"inputs": [{"alias": "experience", "part": "docs"}]}
        rid = call(
            "POST",
            "/runs",
            202,
            data={"spec": json.dumps(spec)},
            files={"docs": archive(["one.md"])},
            headers=headers,
        )["run_id"]
        assert call("GET", "/runs/" + rid, headers=headers)["run_id"] == rid
        assert (
            call("POST", "/runs/" + rid + ":cancel", 202, headers=headers)["status"]
            == "cancelled"
        )
        assert call("GET", "/runs/" + rid, headers=headers)["status"] == "cancelled"
    finally:
        reset_principal_verifier_config_cache()


def test_score_only_run_and_fork(api, monkeypatch):
    from agentclaw.community.core.evolution_runs.mount_driver import (
        MountRunDriver,
        MountRunState,
    )
    from agentclaw.community.core.evolution_runs.mount_loop import MountRunLoopService
    from agentclaw.community.core.evolution_runs.control.objects import encode

    api.profiles["scores"] = api.profiles["smoke"] | {
        "mode": "candidate_only",
        "limits": {"max_workers": {"min": 1, "max": 4, "default": 2}},
    }
    call = api.request
    assert call("GET", "/evaluation-profiles")["items"][-1]["mode"] == "candidate_only"
    call("POST", "/strategies", 201, json=PUBLISH | {"input_schema": {}})
    cfg = {"profile_ref": "scores", "mode": "candidate_only"}
    run = RUN | {"execution_mode": "strategy_and_eval"}
    for bad in (
        {"max_workers": True},
        {"max_workers": 5},
        {"mode": "paired"},
        {"baseline_id": "old"},
        {"profile_ref": "full"},
    ):
        call("POST", "/runs", 422, json=run | {"evaluation": cfg | bad})
    rid = call("POST", "/runs", 202, json=run | {"evaluation": cfg})["run_id"]
    row = api.journal[rid]
    row["state"] = "running"
    p = row["payload"]
    spec = _spec_from_payload(rid, p["spec"])
    driver = ApiMountDriver(
        journal=api.journal,
        coordinator=Mock(),
        sandbox=Mock(),
        store=NS(read_bytes=api.storage.get, write_bytes=api.storage.__setitem__),
    )
    driver._job_key = lambda key: f"jobs/{key}"
    patch = dict(
        repo="demo",
        base_sha="a" * 40,
        unified_diff="diff",
        bundle_sha256="sha256:" + digest(b"diff"),
        changed_paths=["docs/a.md"],
        rationale="r",
        evidence=[],
    )
    state = MountRunState(
        run_id=rid,
        phase="completed",
        deadline_ts=100,
        frozen_repos={"demo": {"sha": "a" * 40}},
    )
    settlement = NS(repo_patches=[NS(to_json=lambda: patch)])
    monkeypatch.setattr(
        MountRunDriver,
        "poll_strategy",
        lambda self, state, spec, now: (state, settlement),
    )
    state, _ = driver.poll_strategy(state, spec, now=time.time())
    assert state.benchmark_mode == "candidate_only"
    p.update(phase="eval_queued", mount_state=state.to_dict(), repo_patches=[patch])
    root = f"rsi/runs/{rid}/eval/"
    raw = api.storage[root + "request.json"]
    assert json.loads(raw)["execution"] == {"max_workers": 2}
    assert driver.poll_evaluation(state, spec, [])[1] is None
    assert (
        driver.poll_evaluation(state, spec, [], now=state.eval_deadline_ts)[0].phase
        == "failed"
    )
    case = dict(
        case_id="case-1",
        status="completed",
        candidate=False,
        attempt=1,
        error_code=None,
    )
    out = dict(
        ref=spec.evaluator_ref,
        run_id=rid,
        request_sha256=digest(raw),
        evaluation_kind="candidate_only",
        conditions_sha256=spec.conditions_sha256,
        status="completed",
        cases=[case],
    )
    path = root + "output/result.json"
    for invalid in (
        {"request_sha256": "bad"},
        {"cases": []},
        {"cases": [case | {"candidate": 1}]},
    ):
        api.storage[path] = encode(out | invalid)
        with pytest.raises(Rejected):
            driver.poll_evaluation(state, spec, [])
    api.storage[path] = encode(out | {"status": "failed"})
    assert driver.poll_evaluation(state, spec, [])[0].phase == "failed"
    api.storage[path] = encode(out)
    row = MountRunLoopService(api.journal).step_scope(
        "sample-repo", driver=driver, now=time.time()
    )
    assert row["state"] == "completed", row["payload"].get("error")
    url = "/evaluations/" + rid
    res = call("GET", url)
    assert (
        res["raw"] == {"candidate": {"passed": 0, "scored": 1}} and "paired" not in res
    )
    assert call("GET", url + "/cases")["items"] == [case]
    call("GET", url + "/comparison", 404)
    root = "/runs/" + rid
    cid = call("GET", root)["candidate_id"]
    eid = call(
        "POST",
        root + "/evaluations",
        202,
        json=cfg | {"candidate_id": cid, "max_workers": 3},
    )["evaluation_id"]
    assert (
        api.journal[eid]["payload"]["spec"]["api"]["scoring"]["execution"][
            "max_workers"
        ]
        == 3
    )


def test_bot_assets_and_history(api):
    target = {
        "kind": "bot",
        "bot_id": "target",
        "allowlist": ["persona/**", "skills/foo", "resources/**"],
    }
    params = {
        "goal": "ask for details",
        "days": 7,
        "limit": 25,
        "include_sessions": True,
        "include_feedback": True,
    }
    body = {
        "strategy_ref": "examples/goal@1.0.0",
        "execution_mode": "strategy_and_eval",
        "target": target,
        "params": params,
        "evaluation": {
            "profile_ref": "keywords",
            "cases": [{"turns": ["remember", "recall"], "keywords": ["ok"]}],
        },
    }
    rid = api.request("POST", "/runs", 202, json=body)["run_id"]
    spec = api.journal[rid]["payload"]["spec"]
    exp = spec["bot_experience"]
    assert (
        exp["allowed_genes"]
        == spec["params"]["allowed_genes"]
        == ["persona", "skills/foo", "resources"]
    )
    assert exp["days"] == 7 and exp["limit"] == 25
    assert exp["include_sessions"] and exp["include_feedback"] and exp["draft_only"]
    for invalid in ({"days": True}, {"limit": 501}, {"include_sessions": 1}):
        api.request("POST", "/runs", 422, json=body | {"params": params | invalid})
    for invalid in (
        ["engine_config"],
        ["skills/%2E%2E"],
        ["persona/*"],
        ["memory"],
        [],
    ):
        api.request(
            "POST",
            "/runs",
            422,
            json=body | {"target": target | {"allowlist": invalid}},
        )


def test_bot_registrations_freeze_versions_and_isolate_owners(api):
    from agentclaw.community.core.evolution_runs.control.bot_catalog import (
        verified_cases,
    )

    call = api.request
    path = "/bot/benchmarks"
    cases = [
        {
            "case_id": "101",
            "turns": ["remember", "recall"],
            "reference": ["private", "answer"],
        }
    ]
    bench = {"name": "multi", "version": "1", "cases": cases}
    call("POST", path, 422, json=bench | {"cases": cases * 2})
    first = call("POST", path, 201, key="publish-one", json=bench)
    assert call("POST", path, 201, key="publish-one", json=bench) == first
    assert call("GET", path)["total"] == 1
    assert call("GET", path + "/multi")["active"] == "1"
    etag = {"If-Match": first["etag"]}
    call("POST", path, 409, json=bench, headers=etag)
    call("POST", path, 412, json=bench | {"version": "2"})
    rule = {
        "kind": "llm_judge",
        "model": "test-model",
        "rubric": "correctness",
        "pass_score": 7,
    }
    judge = {"name": "quality", "version": "1", "rule": rule}
    call(
        "POST",
        "/bot/evaluators",
        403,
        json=judge | {"rule": rule | {"model": "unapproved"}},
    )
    call("POST", "/bot/evaluators", 422, json=judge | {"rule": rule | {"url": "other"}})
    call("POST", "/bot/evaluators", 201, json=judge)
    config = {
        "profile_ref": "bot-registered@1.0.0",
        "benchmark_ref": "multi",
        "evaluator_ref": "quality",
    }
    request = {
        "strategy_ref": "examples/goal@1.0.0",
        "execution_mode": "strategy_and_eval",
        "target": {"kind": "bot", "bot_id": "target"},
        "params": {"goal": "clarify"},
        "evaluation": config,
    }
    rid = call("POST", "/runs", 202, json=request)["run_id"]
    spec = api.journal[rid]["payload"]["spec"]
    assert verified_cases(spec)[0]["reference"] == ["private", "answer"]
    assert "private" not in json.dumps(spec["params"])
    assert spec["api"]["request"]["evaluation"]["benchmark_ref"] == "multi@1"
    assert spec["api"]["request"]["evaluation"]["evaluator_ref"] == "quality@1"
    second = call(
        "POST",
        path,
        201,
        json=bench
        | {"version": "2", "cases": [{"case_id": "102", "turns": ["other"]}]},
        headers=etag,
    )
    assert verified_cases(spec)[0]["case_id"] == "101"
    rid2 = call("POST", "/runs", 202, json=request)["run_id"]
    assert verified_cases(api.journal[rid2]["payload"]["spec"])[0]["case_id"] == "102"
    assert call("GET", path + "/multi/versions/1")["cases"][0]["case_id"] == "101"
    call("POST", path + "/multi:activate", 412, json={"version": "1"}, headers=etag)
    assert (
        call(
            "POST",
            path + "/multi:activate",
            json={"version": "1"},
            headers={"If-Match": second["etag"]},
        )["active"]
        == "1"
    )
    assert spec["eval_timeout_s"] == 86400
    for invalid in (True, 59, 86401):
        call(
            "POST",
            "/runs",
            422,
            json=request | {"evaluation": config | {"timeout_s": invalid}},
        )
    assert "private" not in json.dumps(call("GET", f"/runs/{rid}/strategy-input"))
    call("GET", "/evaluations/" + rid, 404)
    row = api.journal[rid]
    row["payload"]["candidate"] = {"patch_sha256": "fixed"}
    assert call("GET", "/evaluations/" + rid)["total"] == 1
    row["payload"]["bot_eval_pair"] = {
        k: {
            "cases": [
                {
                    "case_id": "101",
                    "passed": v >= 7,
                    "grade": {"score": v, "reason": "quality"},
                }
            ]
        }
        for k, v in (("parent", 4), ("candidate", 8))
    }
    assert call("GET", "/evaluations/" + rid)["paired"]["candidate_mean_score"] == 8
    assert (
        call("GET", "/evaluations/" + rid + "/cases/101")["baseline_grade"]["score"]
        == 4
    )
    from agentclaw.community.core.evolution_runs.control.review import review_evidence
    from agentclaw.community.core.evolution_runs.control.protocols import Rejected

    row["state"] = "completed"
    row["payload"].update(
        gate={"verdict": "PASS"},
        comparison={
            "comparison_mode": "paired",
            "comparable": True,
            "scheduled": 1,
            "scored": 1,
            "unknown_count": 0,
            "policy_violations": 0,
            "conditions_sha256": spec["conditions_sha256"],
        },
    )
    with pytest.raises(Rejected):
        review_evidence(NS(cfg=api.policy), row, row)
    trusted = replace(
        api.policy, bot_review_conditions=frozenset({spec["conditions_sha256"]})
    )
    assert review_evidence(NS(cfg=trusted), row, row)
    row["payload"]["comparison"]["unknown_count"] = 1
    with pytest.raises(Rejected):
        review_evidence(NS(cfg=trusted), row, row)
    api.caller.user_id = "other"
    call("GET", path + "/multi", 404)
    spec["bot_plan"]["rule"]["pass_score"] = 1
    with pytest.raises(ValueError):
        verified_cases(spec)


def test_bot_append_registered_keywords_pins_retry(api):
    call = api.request
    rid = call(
        "POST",
        "/runs",
        202,
        json={
            "strategy_ref": "examples/goal@1.0.0",
            "target": {"kind": "bot", "bot_id": "target"},
            "execution_mode": "strategy_only",
            "params": {"goal": "clarify"},
        },
    )["run_id"]
    source = api.journal[rid]
    source["state"] = "completed"
    source["payload"]["mount_state"] = {"phase": "completed"}
    source["payload"]["candidate"] = {"patch_sha256": "fixed"}
    cid = call("GET", "/runs/" + rid)["candidate_id"]
    benchmark = {
        "name": "basic",
        "version": "1",
        "cases": [{"case_id": "a", "turns": ["hello"], "keywords": ["world"]}],
    }
    initial = call("POST", "/bot/benchmarks", 201, json=benchmark)
    call(
        "POST",
        "/bot/evaluators",
        201,
        json={"name": "matches", "version": "1", "rule": {"kind": "keywords"}},
    )
    config = {
        "candidate_id": cid,
        "profile_ref": "bot-registered@1.0.0",
        "benchmark_ref": "basic",
        "evaluator_ref": "matches",
        "timeout_s": 7200,
    }
    eid = call("POST", f"/runs/{rid}/evaluations", 202, json=config)["evaluation_id"]
    ev = api.journal[eid]
    assert ev["payload"]["spec"]["eval_timeout_s"] == 7200
    call(
        "POST",
        "/bot/benchmarks",
        201,
        json=benchmark | {"version": "2"},
        headers={"If-Match": initial["etag"]},
    )
    ev["state"] = "failed"
    retry = call("POST", f"/evaluations/{eid}:retry", 202)["evaluation_id"]
    assert (
        api.journal[retry]["payload"]["spec"]["bot_plan"]["benchmark_ref"] == "basic@1"
    )
    assert (
        api.journal[retry]["payload"]["spec"]["conditions_sha256"]
        == ev["payload"]["spec"]["conditions_sha256"]
    )
