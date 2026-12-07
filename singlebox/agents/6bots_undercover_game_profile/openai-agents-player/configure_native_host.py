"""Prepare the stopped Singlebox referee for the optional local Ollama profile."""
import argparse
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as pending:
        try:
            if path.exists():
                os.fchmod(pending.fileno(), path.stat().st_mode & 0o777)
            json.dump(value, pending, ensure_ascii=False, indent=2)
            pending.write("\n")
            pending.close()
            os.replace(pending.name, path)
        finally:
            Path(pending.name).unlink(missing_ok=True)


def configure(profile, source, *, check=False):
    config_file = profile / "openclaw.json"
    config, native = read(config_file), read(source)
    defaults, wanted = config["agents"]["defaults"], native["agents"]["defaults"]
    agents = [a for a in config["agents"]["list"] if a["id"] == "main"]
    if len(agents) != 1:
        raise ValueError("Expected the original Singlebox referee with one main agent")
    # The optional local model has its own embedded settings. Original agent credentials
    # and settings stay in the normal agent directory. Session transcripts stay under main.
    local_dir = (profile / "agents" / "main" / "native-ollama").resolve()
    settings_file = local_dir / "settings.json"
    settings = read(settings_file) if settings_file.exists() else {}
    budget = wanted["compaction"]
    embedded = {key: budget[key] for key in ("reserveTokens", "keepRecentTokens")}
    if check:
        if (agents[0].get("agentDir") != str(local_dir) or config.get("models") != native["models"]
                or defaults.get("model") != wanted["model"]
                or any(defaults.get("compaction", {}).get(k) != v for k, v in budget.items())
                or any(settings.get("compaction", {}).get(k) != v for k, v in embedded.items())):
            raise ValueError("The generated native referee profile or its token budgets differ")
        return
    # These are the model fields compared by Singlebox when preserving a prepared profile.
    for key in ("model", "models", "imageModel", "thinkingDefault", "timeoutSeconds"):
        if key in wanted:
            defaults[key] = wanted[key]
        else:
            defaults.pop(key, None)
    config["models"] = native["models"]
    defaults.setdefault("compaction", {}).update(budget)
    agents[0]["agentDir"] = str(local_dir)
    settings.setdefault("compaction", {}).update(embedded)
    write(settings_file, settings)
    write(config_file, config)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("profile", type=Path, help="Generated profiles/undercover-referee directory")
    cli.add_argument("--source", type=Path, default=Path(__file__).parent / "native-host" / "openclaw.json")
    cli.add_argument("--check", action="store_true", help="Check the installed profile after Singlebox starts")
    args = cli.parse_args()
    try:
        configure(args.profile, args.source, check=args.check)
    except (OSError, ValueError, KeyError, TypeError) as error:
        cli.exit(1, f"Native referee profile: {error}\n")
