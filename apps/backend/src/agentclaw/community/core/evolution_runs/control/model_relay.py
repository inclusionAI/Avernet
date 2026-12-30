"""Bridge approved mounted requests to the host provider without blocking the scope poller."""

import asyncio
import json
import time
from dataclasses import asdict

from avernet_evolution.core.evolution_strategy.models import (
    MODEL_CALL_LIMIT,
    MODEL_REQUEST_BYTES,
)

from agentclaw.community.plugin_api.object_storage import ObjectCreateResult

from .model_provider import RsiModels
from .objects import digest, encode, segment
from .registry import MountedRegistry


class ModelRelay:
    def __init__(self, registry: MountedRegistry, models: RsiModels):
        self.registry = registry
        self.models = models
        self.tasks: dict[str, asyncio.Task] = {}

    def cancel(self, rid: str) -> None:
        if task := self.tasks.get(rid):
            task.cancel()

    async def shutdown(self) -> None:
        tasks = list(self.tasks.values())
        # Give in-flight providers a bounded chance to persist their response.
        # This port has no remote handle for reattachment after a hard exit.
        if tasks:
            _, pending = await asyncio.wait(tasks, timeout=5)
            for task in pending:
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def advance(self, row: dict) -> None:
        payload = row.get("payload") or {}
        spec = payload.get("spec") or {}
        api = spec.get("api") or {}
        mount = payload.get("mount_state") or {}
        rid = segment(row["id"])
        if row["state"] != "running" or mount.get("phase") != "strategy_running":
            self.cancel(rid)
            return
        if (
            not api.get("strategy_model")
            or not api.get("owner")
            or api["owner"] != spec.get("operator")
            or not spec.get("plugin_sha256")
            or (spec.get("params") or {}).get("agent_backend") != "host"
        ):
            return
        if rid in self.tasks or mount["deadline_ts"] <= time.time() + 15:
            return
        # Only output/ is writable by the sandbox. A durable claim prevents
        # redispatch after ownership changes, including a crash during inference.
        private = self.registry.root + "model-calls/" + rid
        output = f"rsi/runs/{rid}/output/model"
        slot = int(
            await asyncio.to_thread(self.registry.read, private + "/cursor") or b"0"
        )
        if not 0 <= slot < MODEL_CALL_LIMIT:
            return
        key = f"{output}/{slot}"
        raw = await asyncio.to_thread(self.registry.read, key + ".request.json")
        if not raw or (
            len(raw) <= MODEL_REQUEST_BYTES and not raw.rstrip().endswith(b"}")
        ):
            # A mount can expose an open request before its final write.
            return
        # A brace can end a nested message or occur inside the prompt.
        # Never reserve the immutable slot for a prefix of the request.
        request = None
        if len(raw) <= MODEL_REQUEST_BYTES:
            try:
                request = json.loads(raw)
            except json.JSONDecodeError as exc:
                if exc.pos == len(exc.doc) or exc.msg.startswith("Unterminated string"):
                    return
            except (ValueError, RecursionError):
                pass  # A malformed request gets the usual sanitized failure.
        base = f"{private}/{slot}"
        deadline = min(time.time() + 120, mount["deadline_ts"] - 15)
        claim = encode({"digest": digest(raw), "deadline": deadline})
        created = await asyncio.to_thread(
            self.registry.storage.create_object_if_absent, base + ".claim", claim
        )
        if created == ObjectCreateResult.CREATED:
            task = asyncio.create_task(
                self._complete(raw, request, api["strategy_model"], deadline, base)
            )
            self.tasks[rid] = task
            task.add_done_callback(lambda done: self._finished(rid, done))
            return
        if created != ObjectCreateResult.ALREADY_EXISTS:
            raise RuntimeError("model claim unavailable")
        saved = json.loads(await asyncio.to_thread(self.registry.read, base + ".claim"))
        result = await asyncio.to_thread(self.registry.read, base + ".result")
        if result is None and time.time() < saved["deadline"] + 5:
            return
        if result is None or saved["digest"] != digest(raw):
            result = encode({"digest": digest(raw), "error": "unavailable"})
        if not await asyncio.to_thread(
            self.registry.replace, key + ".response.json", result
        ):
            raise RuntimeError("model response unavailable")
        if not await asyncio.to_thread(
            self.registry.replace, private + "/cursor", str(slot + 1).encode()
        ):
            raise RuntimeError("model cursor unavailable")

    def _finished(self, rid, task):
        self.tasks.pop(rid, None)
        if not task.cancelled():
            # A storage failure is resolved by the durable claim timeout.
            task.exception()

    async def _complete(self, raw, request, pinned, deadline, base):
        try:
            if len(raw) > MODEL_REQUEST_BYTES or pinned != self.models.strategy_model:
                raise ValueError("invalid model request")
            if (
                not isinstance(request, dict)
                or set(request) != {"model", "messages", "max_tokens"}
                or request["model"] != pinned
            ):
                raise ValueError("invalid model request")
            async with asyncio.timeout(deadline - time.time()):
                response = asdict(await self.models.complete(**request))
        except Exception:
            # Never return transport details, prompts or credentials to a plugin.
            response = {"error": "unavailable"}
        await asyncio.to_thread(
            self.registry.create,
            base + ".result",
            encode(response | {"digest": digest(raw)}),
        )
