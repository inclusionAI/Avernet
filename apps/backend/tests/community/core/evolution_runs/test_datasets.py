"""A dataset version can only be bound through an owner-visible, matching receipt."""

import json
from dataclasses import replace
from unittest.mock import Mock

import pytest
from agentclaw.community.core.evolution_runs.control import datasets
from agentclaw.community.core.evolution_runs.control.objects import digest
from agentclaw.community.core.evolution_runs.mount_loop import _spec_from_payload

from .test_mounted_http import PUBLISH, RUN
from .test_mounted_http import api as api

SOURCE = {"kind": "git", "repository": "archive", "ref": "main", "path": "tasks"}
CREATE = {"name": "history", "source": SOURCE}


@pytest.fixture
def enabled(api):
    api.service.cfg = replace(
        api.policy,
        dataset_sources=(
            ("archive", "main", "tasks"),
            ("archive", "debug/v2", "snapshots/tasks"),
        ),
    )
    return api


def create(api):
    result = api.request("POST", "/datasets", 202, key="create", json=CREATE)
    did, vid = result["dataset_id"], result["version_id"]
    return {"dataset_id": did, "version_id": vid}, f"/datasets/{did}/versions/{vid}"


def ready(api, ref):
    key = "rsi/registry/local/dataset-imports/requests/" + ref["version_id"] + ".json"
    job = json.loads(api.storage[key])
    index = json.dumps({"archive_sha": "a" * 40, "task_count": 2}).encode()
    receipt = dict(
        request=job,
        status="ready",
        archive_sha="a" * 40,
        index_sha256=digest(index),
        task_count=2,
    )
    key = key.replace("/requests/", "/results/")
    api.storage[key] = json.dumps(receipt).encode()
    return key, receipt, index


def test_disabled(api):
    api.request("POST", "/datasets", 503, json=CREATE)


@pytest.mark.parametrize(
    "source",
    [
        SOURCE | {"url": "file:///tmp"},
        SOURCE | {"ref": "other"},
        SOURCE | {"path": "../tasks"},
        SOURCE | {"path": "/tasks"},
        SOURCE | {"path": "other"},
        SOURCE | {"path": None},
        {k: v for k, v in SOURCE.items() if k != "path"},
        {k: v for k, v in SOURCE.items() if k != "ref"},
        SOURCE | {"repository": "private"},
        SOURCE | {"token": "x"},
        None,
    ],
)
def test_sources(enabled, source):
    enabled.request("POST", "/datasets", 422, json=CREATE | {"source": source})
    assert not any("dataset-imports" in k for k in enabled.storage)


def test_dataset_owner_refresh_and_idempotency(enabled):
    api = enabled
    call = api.request
    ref, url = create(api)
    assert create(api)[0] == ref
    call("POST", "/datasets", 409, key="create", json=CREATE | {"name": "another"})
    assert call("GET", "/datasets")["total"] == 1
    root = url.split("/versions/")[0]
    assert call("GET", root)["source"] == SOURCE
    assert call("GET", url)["status"] == "pending"
    ready(api, ref)
    assert call("GET", url)["status"] == "ready"
    new = call("POST", root + "/versions", 202, json={})
    assert new["version_id"] != ref["version_id"]
    assert call("GET", root + "/versions?limit=1")["total"] == 2
    assert call("GET", url)["status"] == "ready"
    api.caller.user_id = "other"
    assert call("GET", "/datasets")["total"] == 0
    call("GET", url, 404)
    call("POST", root + "/versions", 404, json={})


def test_binding_freeze_and_clone(enabled):
    api = enabled
    call = api.request
    ref, url = create(api)
    info = call("POST", "/strategies", 201, json=PUBLISH | {"input_schema": {}})
    run = RUN | {"dataset": ref}
    call("POST", "/runs", 409, json=run)
    _, receipt, index = ready(api, ref)
    call("POST", "/runs", 422, json=run)
    call(
        "POST",
        "/runs",
        422,
        json=run | {"dataset": ref | {"archive_rel_path": "../other"}},
    )
    registry = api.service.runtime().registry
    release = registry.resolve(info["strategy_ref"])
    registry.create(
        release.directory.strip("/") + "/strategy.json",
        b'{"needs":{"experience.tasks@1":{}}}',
    )
    rid = call("POST", "/runs", 202, json=run)["run_id"]
    path = "/runs/" + rid
    version = call("GET", url)
    assert call("GET", path + "/strategy-input")["dataset"] == version
    row = api.journal[rid]
    spec = _spec_from_payload(rid, row["payload"]["spec"])
    assert spec.archive_inputs == {
        "archive_sha": "a" * 40,
        "archive_rel_path": "datasets/" + "a" * 40 + "/" + receipt["index_sha256"],
    }
    store = Mock()
    store.read_bytes.return_value = index
    datasets.verify(store, version)
    store.read_bytes.return_value = b"changed"
    with pytest.raises(ValueError, match="dataset_changed"):
        datasets.verify(store, version)
    call("POST", url.rsplit("/", 1)[0], 202, json={})
    row["state"] = "failed"
    for action in (":retry", ":clone"):
        new = call("POST", path + action, 202, json={})["run_id"]
        assert call("GET", "/runs/" + new)["dataset"] == version


@pytest.mark.parametrize(
    "fault", ["failed", "wrong_id", "bad_sha", "empty", "bad_digest"]
)
def test_receipts_fail_closed(enabled, fault):
    ref, url = create(enabled)
    key, r, _ = ready(enabled, ref)
    if fault == "failed":
        r["status"] = "failed"
    elif fault == "wrong_id":
        r["request"]["dataset_id"] = "ds_other"
    elif fault == "bad_sha":
        r["archive_sha"] = "../escape"
    elif fault == "empty":
        r["task_count"] = 0
    else:
        r["index_sha256"] = "invalid"
    enabled.storage[key] = json.dumps(r).encode()
    if fault == "failed":
        assert enabled.request("GET", url)["status"] == "failed"
    else:
        enabled.request("GET", url, 409)


def test_expiry_and_new_attempt(enabled, monkeypatch):
    ref, url = create(enabled)
    monkeypatch.setattr(datasets, "time", Mock(time=lambda: 2**32))
    assert enabled.request("GET", url)["status"] == "expired"
    versions = url.rsplit("/", 1)[0]
    enabled.request("POST", versions, 422, json={"source": SOURCE})
    next_ref = enabled.request("POST", versions, 202, json={})
    assert next_ref["version_id"] != ref["version_id"]
    assert (
        enabled.request("GET", versions + "/" + next_ref["version_id"])["status"]
        == "pending"
    )


def test_explicit_branch_path_is_pinned_on_refresh(enabled):
    call = enabled.request
    source = SOURCE | {"ref": "debug/v2", "path": "snapshots/tasks"}
    first = call(
        "POST",
        "/datasets",
        202,
        json=CREATE | {"source": source | {"path": "snapshots/tasks/"}},
    )
    root = "/datasets/" + first["dataset_id"]
    assert call("GET", root)["source"] == source
    second = call("POST", root + "/versions", 202, json={})
    for ref in [first, second]:
        _, receipt, _ = ready(enabled, ref)
        assert receipt["request"]["source"] == source
        assert call("GET", root + "/versions/" + ref["version_id"])["source"] == source
    call("POST", "/datasets", 422, json=CREATE | {"source": source | {"ref": "main"}})


def test_legacy_version_receipt_stays_valid(enabled):
    ref, url = create(enabled)
    key, receipt, _ = ready(enabled, ref)
    for name in list(enabled.storage):
        if name.endswith("/" + ref["dataset_id"]) or name.endswith(
            "/" + ref["version_id"]
        ):
            item = json.loads(enabled.storage[name])
            item.get("request", item)["source"].pop("path")
            enabled.storage[name] = json.dumps(item).encode()
    receipt["request"]["source"].pop("path")
    enabled.storage[key] = json.dumps(receipt).encode()
    assert enabled.request("GET", url)["source"]["path"] == "tasks"
    assert enabled.request("GET", url)["status"] == "ready"
    new = enabled.request("POST", url.rsplit("/", 1)[0], 202, json={})
    _, receipt, _ = ready(enabled, new)
    assert receipt["request"]["source"]["path"] == "tasks"


def test_file_strategy_requires_bound_version(enabled):
    api = enabled
    call = api.request
    repo = "https://git.example.org/team/incidents.git"
    api.service.cfg = replace(api.policy, dataset_sources=((repo, "main", "reports"),))
    source = SOURCE | {"repository": repo, "path": "reports"}
    for bad in ({"ref": "dev"}, {"path": "other"}, {"repository": repo + "?x"}):
        call("POST", "/datasets", 422, json=CREATE | {"source": source | bad})
    response = call("POST", "/datasets", 202, json=CREATE | {"source": source})
    ref = {k: response[k] for k in ("dataset_id", "version_id")}
    key, receipt, _ = ready(api, ref)
    del receipt["task_count"]
    index = json.dumps({"archive_sha": "a" * 40, "file_count": 1}).encode()
    receipt.update(file_count=1, index_sha256=digest(index))
    api.storage[key] = json.dumps(receipt).encode()
    info = call("POST", "/strategies", 201, json=PUBLISH | {"input_schema": {}})
    registry = api.service.runtime().registry
    release = registry.resolve(info["strategy_ref"])
    registry.create(
        release.directory.strip("/") + "/strategy.json",
        b'{"needs":{"dataset.files@1":{}}}',
    )
    call("POST", "/runs", 422, json=RUN)
    rid = call("POST", "/runs", 202, json=RUN | {"dataset": ref})["run_id"]
    version = call("GET", "/runs/" + rid + "/strategy-input")["dataset"]
    assert version["file_count"] == 1 and version["source"] == source
    store = Mock()
    store.read_bytes.return_value = index
    datasets.verify(store, version)
    assert store.read_bytes.call_args.args[0].endswith("/dataset-index.json")


def test_repository_scoped_import_still_pins_a_concrete_source(enabled):
    api = enabled
    api.service.cfg = replace(api.policy, dataset_sources=(("archive", "*", "*"),))
    source = SOURCE | {"ref": "experiments/review-v2", "path": "snapshots/tasks"}
    assert api.request("GET", "/datasets")["sources"] == [
        {"repository": "archive", "ref": "*", "path": "*"}
    ]
    result = api.request("POST", "/datasets", 202, json=CREATE | {"source": source})
    root = "/datasets/" + result["dataset_id"]
    new = api.request("POST", root + "/versions", 202, json={})
    assert new["version_id"] != result["version_id"]
    assert all(
        row["source"] == source
        for row in api.request("GET", root + "/versions")["items"]
    )
    api.service.cfg = replace(api.policy, dataset_sources=(("archive", "*", "tasks"),))
    api.request("POST", root + "/versions", 422, json={})
    api.request(
        "POST", "/datasets", 202, json=CREATE | {"source": source | {"path": "tasks"}}
    )


@pytest.mark.parametrize(
    "override",
    [
        {"repository": "another"},
        {"repository": "archive/other"},
        {"repository": "*"},
        {"ref": "*"},
        {"ref": "HEAD"},
        {"ref": "feature/../x"},
        {"ref": "-branch"},
        {"ref": "foo.lock/bar"},
        {"ref": "main."},
        {"ref": 123},
        {"ref": "main:other"},
        {"path": "*"},
        {"path": ""},
        {"path": ".git/config"},
        {"path": "../tasks"},
        {"path": "/tmp"},
    ],
)
def test_repository_policy_rejects_untrusted_arguments(enabled, override):
    enabled.service.cfg = replace(
        enabled.policy, dataset_sources=(("archive", "*", "*"),)
    )
    enabled.request(
        "POST", "/datasets", 422, json=CREATE | {"source": SOURCE | override}
    )
    assert not any("dataset-imports" in key for key in enabled.storage)
