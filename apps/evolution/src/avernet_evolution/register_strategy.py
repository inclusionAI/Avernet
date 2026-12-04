"""Stdlib-only CLI for registering strategies on a developer's local Evolution API."""

import argparse
import http.client
import json
import os
from pathlib import Path


def read_file(path: Path) -> str:
    with path.open("rb") as file:
        data = file.read(128 * 1024 + 1)
    if len(data) > 128 * 1024:
        raise ValueError(f"file too large: {path.name}")
    return data.decode("utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directories", type=Path, nargs="+")
    parser.add_argument("--port", type=int, default=os.getenv("AVERNET_STRATEGY_PORT", "18091"))
    parser.add_argument(
        "--token-file",
        type=Path,
        default=os.getenv("AVERNET_STRATEGY_TOKEN_FILE"),
    )
    args = parser.parse_args()
    if not args.token_file:
        parser.error("set --token-file or AVERNET_STRATEGY_TOKEN_FILE")
    try:
        token = args.token_file.read_text().strip()
        if not (token.isascii() and token.isprintable() and not any(c.isspace() for c in token)):
            raise ValueError("invalid registration token file")
        for directory in args.directories:
            manifest = json.loads(read_file(directory / "strategy.json"))
            if not isinstance(manifest, dict):
                raise TypeError("strategy.json must be an object")
            has_entry = "entrypoint" in manifest
            target = manifest.pop("entrypoint", None)
            source = directory / "strategy.py"
            if has_entry and source.exists():
                raise ValueError("use either entrypoint or strategy.py, not both")
            impl = {"entrypoint": target} if has_entry else {"source": read_file(source)}
            body = json.dumps({"manifest": manifest, **impl}, ensure_ascii=False).encode()
            conn = http.client.HTTPConnection("127.0.0.1", args.port, timeout=30)
            try:
                conn.request(
                    "POST",
                    "/openapi/v1/evolution/strategies",
                    body,
                    {
                        "Authorization": f"Bearer {token}",
                        "Content-Type": "application/json",
                    },
                )
                result = conn.getresponse()
                if result.status != 200:
                    raise ValueError(f"{directory}: registration rejected (HTTP {result.status})")
                print(json.load(result)["data"]["strategy_ref"], flush=True)
            finally:
                conn.close()
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException) as exc:
        parser.exit(1, f"registration failed: {exc}\n")


if __name__ == "__main__":
    main()
