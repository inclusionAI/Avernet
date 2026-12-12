"""Protected publisher job: reads one verified descriptor, never starts an image."""

import argparse
import json
import os
from pathlib import Path

import httpx

from avernet_evolution import evaluation_release, strategy_release
from avernet_evolution.plugins.arca_agent import origin, tls_verify


def publish(kind, payload, client, backend):
    module, path = {
        "strategy": (strategy_release, "strategies"),
        "evaluator": (evaluation_release, "evaluators"),
    }[kind]
    record = module.validated_descriptor(payload)
    response = client.post(f"{origin(backend)}/api/internal/evolution-publisher/v1/{path}", json=record)
    if response.status_code not in (200, 201):
        raise SystemExit(f"registration refused: HTTP {response.status_code}")
    print(f"registered {kind}: HTTP {response.status_code}")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("kind", choices=("strategy", "evaluator"))
    cli.add_argument("descriptor", type=Path)
    args = cli.parse_args()
    with httpx.Client(
        verify=tls_verify(),
        trust_env=False,
        follow_redirects=False,
        timeout=30,
        headers={"Authorization": "Bearer " + os.environ["PUBLISHER_TOKEN"]},
    ) as client:
        publish(
            args.kind, json.loads(args.descriptor.read_bytes()), client, os.environ["BACKEND_INTERNAL_ORIGIN"]
        )
