"""Restore a verified candidate for reading, while retaining the original patch base."""

import hashlib
import json
from dataclasses import replace

from avernet_genome.gene_paths import covers

from avernet_evolution.core.evolution_strategy.local import LocalWorkspaceFactory


def overlay(root, sha, base, record, params):
    path = root / "evaluation" / (sha + ".json")
    if not record or path.resolve() != path or not path.is_file() or path.stat().st_size > 100 * 1024 * 1024:
        raise ValueError("invalid Genome input")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != sha:
        raise ValueError("inherited Genome changed")
    data = json.loads(raw)
    files = data["files"]
    rules = params.get("allowed_genes") or ["persona/SOUL.md"]
    if (
        data["base"] != base.id
        or data["revision"] != record["summary"]["candidate_revision"]
        or not 1 <= len(files) <= 32
        or any(
            name not in base.files
            or not any(covers(rule, name) for rule in rules)
            or not isinstance(text, str)
            or len(text.encode()) > 512 * 1024
            or "\x00" in text
            for name, text in files.items()
        )
    ):
        raise ValueError("invalid inherited Genome scope or revision")
    candidate = replace(base, id=data["revision"], files=base.files | files)
    return candidate, LocalWorkspaceFactory(base, inherited=candidate)
