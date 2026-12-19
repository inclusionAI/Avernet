"""Generate or validate an evaluator descriptor without importing author code."""

import argparse
import json
import re
from pathlib import Path
from typing import Any, Literal

from .image_identity import PluginImageManifest, pinned_image


class EvaluationImageManifest(PluginImageManifest):
    gene: Literal["persona", "skills", "repo_assets"]


def descriptor(manifest: EvaluationImageManifest, image: str, commit: str) -> dict[str, Any]:
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit):
        raise ValueError("expected a full Git commit hash")
    return {
        "kind": "evaluator",
        "sdk": manifest.sdk,
        "entrypoint": manifest.entrypoint,
        "source_commit": commit,
        "registration": manifest.model_dump(exclude={"sdk", "entrypoint"})
        | {"runtime": {"kind": "evaluation_worker", "image": pinned_image(image)}},
    }


def validated_descriptor(payload: dict[str, Any]) -> dict[str, Any]:
    try:
        metadata = dict(payload["registration"])
        image = metadata.pop("runtime")["image"]
        manifest = EvaluationImageManifest(**metadata, sdk=payload["sdk"], entrypoint=payload["entrypoint"])
        verified = descriptor(manifest, image, payload["source_commit"])
        if json.dumps(payload, sort_keys=True, allow_nan=False) != json.dumps(verified, sort_keys=True):
            raise ValueError
        return verified
    except (ValueError, TypeError, KeyError, RecursionError):
        raise ValueError("invalid evaluation release descriptor") from None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--image", required=True)
    parser.add_argument("--commit", required=True)
    args = parser.parse_args()
    manifest = EvaluationImageManifest.model_validate_json(args.manifest.read_bytes())
    print(json.dumps(descriptor(manifest, args.image, args.commit), sort_keys=True))


if __name__ == "__main__":
    main()
