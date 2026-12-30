"""Owner-scoped datasets. Only a trusted importer can produce a ready version."""

import json
import re
import time

from .objects import digest, encode, now, page, require, segment
from .protocols import Failure

WRITES = {"dataset_create", "dataset_refresh"}
READS = {"datasets", "dataset", "dataset_versions", "dataset_version"}
TTL = 3600


def _stored_source(source):
    # Earlier imports implicitly used tasks/. Preserve the receipt request as stored.
    return {"path": "tasks", **source}


def _source(ctx, source):
    require(
        isinstance(source, dict)
        and set(source) == {"kind", "repository", "ref", "path"}
        and source["kind"] == "git"
        and isinstance(source["path"], str),
        "unsupported_dataset_source",
    )
    path = source["path"].removesuffix("/")
    require(
        (source["repository"], source["ref"], path) in ctx.cfg.dataset_sources,
        "unsupported_dataset_source",
    )
    return source | {"path": path}


def _queue(ctx):
    return ctx.registry.root + "dataset-imports/"


def _version(ctx, entry):
    request = entry["request"]
    version = request["version_id"]
    raw = ctx.registry.read(_queue(ctx) + "results/" + version + ".json")
    info = {k: request[k] for k in ("dataset_id", "version_id", "source")}
    info["source"] = _stored_source(info["source"])
    info["created_at"] = entry["created_at"]
    if raw is None:
        return info | {
            "status": "expired" if time.time() >= request["deadline"] else "pending"
        }
    receipt = json.loads(raw)
    require(
        isinstance(receipt, dict)
        and receipt.get("request") == request
        and receipt.get("status") in ("ready", "failed"),
        "invalid_dataset_receipt",
        Failure.CONFLICT,
    )
    if receipt["status"] == "failed":
        return info | {"status": "failed"}
    count = "file_count" if "file_count" in receipt else "task_count"
    require(
        not ("task_count" in receipt and "file_count" in receipt)
        and isinstance(receipt.get("archive_sha"), str)
        and re.fullmatch("[a-f0-9]{40}", receipt["archive_sha"])
        and isinstance(receipt.get("index_sha256"), str)
        and re.fullmatch("[a-f0-9]{64}", receipt["index_sha256"])
        and type(receipt.get(count)) is int
        and receipt[count] > 0,
        "invalid_dataset_receipt",
        Failure.CONFLICT,
    )
    return info | {
        k: receipt[k] for k in ("status", "archive_sha", "index_sha256", count)
    }


def _schedule(ctx, dataset, seed):
    did = dataset["dataset_id"]
    vid = "dv_" + seed[:32]
    key = "versions_" + did + "/" + vid
    record = ctx.objects.read(key, True)
    if record is None:
        request = {
            "dataset_id": did,
            "version_id": vid,
            "source": _stored_source(dataset["source"]),
            "deadline": int(time.time()) + TTL,
        }
        record = ctx.objects.write(
            key, {"request": request, "created_at": now()}, immutable=True
        )
    ctx.registry.create(
        _queue(ctx) + "requests/" + vid + ".json", encode(record["request"])
    )
    return {"dataset_id": did, "version_id": vid, "status": "pending"}


def dispatch(ctx, op, ids, query, body, seed):
    require(ctx.cfg.dataset_sources, "datasets_disabled", Failure.UNAVAILABLE)
    objects = ctx.objects
    if op == "datasets":
        rows = [
            r for r in objects.list("datasets") if query.get("name", "") in r["name"]
        ]
        for row in rows:
            row["source"] = _stored_source(row["source"])
        return page(sorted(rows, key=lambda r: r["created_at"], reverse=True), query)
    if op == "dataset_create":
        require(
            set(body) == {"name", "source"}
            and isinstance(body["name"], str)
            and 0 < len(body["name"].strip()) <= 160,
            "invalid_dataset",
        )
        source = _source(ctx, body["source"])
        did = "ds_" + seed[:32]
        key = "datasets/" + did
        dataset = objects.read(key, True)
        if dataset is None:
            dataset = objects.write(
                key,
                {
                    "dataset_id": did,
                    "name": body["name"],
                    "source": source,
                    "created_at": now(),
                },
                immutable=True,
            )
        require(
            dataset["name"] == body["name"]
            and _stored_source(dataset["source"]) == source,
            "idempotency_conflict",
            Failure.CONFLICT,
        )
        return _schedule(ctx, dataset, seed)
    did = ids["dataset_id"]
    dataset = objects.read("datasets/" + did)
    dataset["source"] = _stored_source(dataset["source"])
    if op == "dataset":
        return dataset
    if op == "dataset_refresh":
        require(not body, "invalid_dataset")
        _source(ctx, dataset["source"])
        return _schedule(ctx, dataset, seed)
    if op == "dataset_versions":
        rows = sorted(
            objects.list("versions_" + did), key=lambda r: r["created_at"], reverse=True
        )
        result = page(rows, query)
        return result | {"items": [_version(ctx, e) for e in result["items"]]}
    return _version(ctx, objects.read("versions_" + did + "/" + ids["version_id"]))


def strategy_manifest(ctx, release):
    return json.loads(
        ctx.registry.read(release.directory.strip("/") + "/strategy.json") or b"{}"
    )


def needs(ctx, release):
    return set(strategy_manifest(ctx, release).get("needs", {}))


def bind(ctx, ref, release):
    require(
        isinstance(ref, dict) and set(ref) == {"dataset_id", "version_id"},
        "invalid_dataset_binding",
    )
    ids = {k: segment(v) for k, v in ref.items()}
    version = dispatch(ctx, "dataset_version", ids, {}, {}, "")
    require(version["status"] == "ready", "dataset_not_ready", Failure.CONFLICT)
    _source(ctx, version["source"])
    require(
        needs(ctx, release) & {"experience.tasks@1", "dataset.files@1"},
        "dataset_not_supported",
    )
    return version


def archive_inputs(version):
    if not version:
        return {}
    sha, checksum = version["archive_sha"], version["index_sha256"]
    return {"archive_sha": sha, "archive_rel_path": f"datasets/{sha}/{checksum}"}


def verify(store, version):
    if not version:
        return
    path = archive_inputs(version)["archive_rel_path"]
    generic = "file_count" in version
    name = "dataset-index.json" if generic else "tasks-index.json"
    count = "file_count" if generic else "task_count"
    raw = store.read_bytes(f"rsi/shared/{path}/{name}")
    if not raw or digest(raw) != version["index_sha256"]:
        raise ValueError("dataset_changed")
    index = json.loads(raw)
    if (
        index.get("archive_sha") != version["archive_sha"]
        or index.get(count) != version[count]
    ):
        raise ValueError("dataset_changed")
