"""A sandbox must not select another run, version, or retry by changing its advertised refs."""

from dataclasses import replace

import httpx
import pytest

from avernet_evolution.adapters.jobs import PREFIX, build_job_app
from avernet_evolution.core.evolution_run.job_protocol import JobUnauthorized
from avernet_evolution.core.evolution_run.records import Job

from .worker_fixture import BOT, JOB_ID, RUN_ID, STRATEGY, TOKENS, seed_channel


async def test_dispatch_claim_is_one_attempt_even_when_an_older_matching_run_is_queued():
    channel = seed_channel(queued=True)
    channel.require_dispatch = True
    second = replace(channel.store.get_run(RUN_ID), id="second-run", idempotency_key="second-key")
    channel.store.insert_run(second, BOT.owner_id, BOT.bot_id, "second")
    channel.store.insert_job(Job(id="second-job", run_id=second.id, attempt=1))
    token = TOKENS.issue_dispatch("w", "second-job", STRATEGY)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=build_job_app(channel, prefix=PREFIX)),
            base_url="http://worker.test",
        ) as client:

            async def claim(worker_id, token, refs):
                return await client.post(
                    f"{PREFIX}/jobs:claim",
                    json={"worker_id": worker_id, "token": token, "strategy_refs": refs},
                )

            for worker, credential, refs in (
                ("w", TOKENS.issue("w"), [STRATEGY]),
                ("other", token, [STRATEGY]),
                ("w", token, ["other/version@1.0.0"]),
                ("w", token + "corrupt", [STRATEGY]),
            ):
                assert (await claim(worker, credential, refs)).status_code == 401
            reply = await claim("w", token, [STRATEGY, "other/version@1.0.0"])
            assert reply.status_code == 200 and reply.json()["job_id"] == "second-job"
            assert (await claim("w", token, [STRATEGY])).status_code == 204
            await channel.jobs.requeue("second-job")
            assert (await claim("w", token, [STRATEGY])).status_code == 204
            assert channel.store.get_run(RUN_ID).status.value == "queued"
            assert channel.store.get_run(second.id).attempt == 2
    finally:
        channel.store.conn.close()


def test_expired_dispatch_cannot_start_a_lease(monkeypatch):
    from avernet_evolution.core.evolution_run import dispatch_credentials

    monkeypatch.setattr(dispatch_credentials.time, "time", lambda: 0)
    with pytest.raises(JobUnauthorized):
        TOKENS.dispatch_scope("w", TOKENS.issue_dispatch("w", JOB_ID, STRATEGY))
