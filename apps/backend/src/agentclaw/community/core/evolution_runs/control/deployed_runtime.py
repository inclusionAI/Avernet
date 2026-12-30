"""Publish immutable SDK files from the deployed distribution, never from a strategy."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory

import avernet_evolution
import avernet_genome
from avernet_evolution.plugins.plugin_bundle import stage_runtime_bundle

from .protocols import ReleaseStore


@lru_cache(maxsize=1)
def installed_runtime() -> tuple[str, dict[str, bytes]]:
    # Same two packages as the trusted offline release build. Keep the exact
    # bytes hashed for this process, including during overlapping deployments.
    with TemporaryDirectory() as temp:
        directory = Path(temp) / "runtime"
        digest, _ = stage_runtime_bundle(
            [
                Path(pkg.__file__).resolve().parent
                for pkg in (avernet_evolution, avernet_genome)
            ],
            directory,
        )
        files = {
            p.relative_to(directory).as_posix(): p.read_bytes()
            for p in directory.rglob("*")
            if p.is_file()
        }
    required = {
        "avernet_evolution/workspace.py",
        "avernet_evolution/plugins/mount_models.py",
        "avernet_evolution/core/evolution_strategy/feedback.py",
    }
    if not required <= files.keys():
        raise ValueError("incomplete deployed strategy runtime")
    return digest, files


def runtime_dir(digest: str) -> str:
    return "runtime/skill-agent-v1/" + digest.removeprefix("sha256:")


@dataclass(frozen=True)
class RuntimeDeployment:
    """Publish the installed SDK only for host-bound protocols and templates."""

    environment: str
    strategies: Mapping[str, tuple[str, str]]

    def supports(self, spec: dict) -> bool:
        expected = self.strategies.get(spec.get("scope"))
        if not expected:
            return False
        protocol, template = expected
        if spec.get("release_protocol") is None:
            return spec.get("strategy_ref") == template
        return spec["release_protocol"] == protocol

    def publish(self, registry: ReleaseStore) -> str:
        if registry.root != f"rsi/registry/{self.environment}/":
            raise ValueError("unexpected runtime namespace")
        digest, files = installed_runtime()
        receipt = registry.root + "runtimes/" + digest[7:] + ".ready"
        if registry.read(receipt) != digest.encode():
            prefix = "rsi/shared/" + runtime_dir(digest) + "/"
            for name, data in sorted(files.items()):
                registry.create(prefix + name, data)
            registry.create(receipt, digest.encode())
        return digest

    def _verify(self, spec: dict) -> str:
        if not self.supports(spec):
            raise ValueError("unexpected packaged runtime strategy")
        digest, _ = installed_runtime()
        if (
            spec.get("runtime_overlay_rel_dir") != runtime_dir(digest)
            or spec.get("runtime_overlay_sha256") != digest
        ):
            raise ValueError("unapproved packaged runtime")
        return digest

    def bind(self, registry: ReleaseStore, spec: dict) -> None:
        digest = self._verify(spec)
        if self.publish(registry) != digest:
            raise ValueError("packaged runtime changed during submission")
        spec["runtime_source"] = "deployment"

    def approved_runtime(
        self, spec: dict, enabled: bool, *, registry: ReleaseStore | None = None
    ) -> str:
        """Verify a frozen deployment without publishing the current SDK."""
        if (
            not enabled
            or (spec.get("api") or {}).get("environment") != self.environment
        ):
            raise ValueError("unapproved packaged runtime")
        if registry is None:
            # Older adapters can only verify the installed distribution.
            return self._verify(spec)
        digest = spec.get("runtime_overlay_sha256")
        if (
            not self.supports(spec)
            or spec.get("runtime_source") != "deployment"
            or registry.root != f"rsi/registry/{self.environment}/"
            or not isinstance(digest, str)
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
            or spec.get("runtime_overlay_rel_dir") != runtime_dir(digest)
            or registry.read(registry.root + "runtimes/" + digest[7:] + ".ready")
            != digest.encode()
        ):
            raise ValueError("unapproved packaged runtime")
        return digest
