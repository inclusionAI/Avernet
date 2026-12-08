"""Emit an image release descriptor for CI. No imports from the strategy or network I/O."""

import argparse
import json
import re
from pathlib import Path
from typing import Any

from jsonschema import SchemaError

from .core.evolution_strategy.image_manifest import StrategyImageManifest
from .core.evolution_strategy.params_schema import validate_parameters_schema
from .core.evolution_strategy.registration import registration_from_json, validate_registration


def descriptor(manifest: StrategyImageManifest, image: str, commit: str) -> dict:
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit):
        raise ValueError("expected a full Git commit hash")
    record = manifest.registration_payload(image)
    if manifest.params_schema is not None:
        validate_parameters_schema(manifest.params_schema)
    problems = validate_registration(registration_from_json(record))
    if problems:
        raise ValueError("; ".join(problems))
    return {
        "kind": "strategy",
        "sdk": manifest.sdk,
        "entrypoint": manifest.entrypoint,
        "source_commit": commit,
        "registration": record,
    }


def validated_descriptor(payload: dict[str, Any]) -> dict[str, Any]:
    """Read the exact SDK 1 CI wire format without executing the entrypoint."""
    try:
        metadata = dict(payload["registration"])
        image = metadata.pop("runtime")["image"]
        manifest = StrategyImageManifest(**metadata, sdk=payload["sdk"], entrypoint=payload["entrypoint"])
        verified = descriptor(manifest, image, payload["source_commit"])
        # No extensions, silent coercions or missing fields. Python equality alone
        # would treat booleans as integers; compare their wire representations.
        if json.dumps(verified, sort_keys=True, allow_nan=False) != json.dumps(
            payload, sort_keys=True, allow_nan=False
        ):
            raise ValueError
        return verified
    except (KeyError, TypeError, ValueError, SchemaError, RecursionError):
        raise ValueError("invalid strategy release descriptor") from None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--image", required=True)
    parser.add_argument("--commit", required=True)
    args = parser.parse_args()
    manifest = StrategyImageManifest.model_validate_json(args.manifest.read_bytes())
    print(json.dumps(descriptor(manifest, args.image, args.commit), sort_keys=True))


if __name__ == "__main__":
    main()
