"""Worker entrypoint for a registered snapshot; loads user code after authenticated claim."""

import asyncio
import importlib.util
import inspect
import os
import sys
import tempfile
from pathlib import Path

from avernet_evolution.core.evolution_run.sandbox import (
    ENV_JOB_ENDPOINT,
    ENV_JOB_TOKEN,
    ENV_WORKER_ID,
)
from avernet_evolution.core.evolution_run.worker import Worker
from avernet_evolution.plugins.job_http import HttpWorkerTransport

from ..core.evolution_strategy.snapshot import snapshot_ref


def factory_from_grant(grant):
    snapshot = grant["snapshot"]
    if snapshot_ref(snapshot) != grant["strategy_ref"]:
        raise ValueError("development snapshot identity mismatch")
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "strategy.py"
        path.write_bytes(snapshot["source"].encode())
        spec = importlib.util.spec_from_file_location("_registered_strategy", path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        if not inspect.iscoroutinefunction(module.Strategy.run):
            raise ValueError("Strategy.run must be async")
        return module.Strategy


async def main():
    async with HttpWorkerTransport(os.environ[ENV_JOB_ENDPOINT]) as transport:
        worker = Worker(
            transport,
            {},
            os.environ[ENV_WORKER_ID],
            factory_from_grant=factory_from_grant,
        )
        await worker.run_once(os.environ[ENV_JOB_TOKEN])
        return int(worker.last_error is not None)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
