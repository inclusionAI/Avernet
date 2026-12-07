"""CLI bundle packing through the actual commands and injected storage seams."""

from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tarfile
from unittest.mock import Mock

import pytest

from agentclaw.community.core.acli_clis.bundle_packer import (
    CliBundlePacker,
    build_cli_bundle_oss_key,
)
from agentclaw.community.kernel.device_dto import CommandResult

PACK_ARGS = dict(
    device_affinity="stage-owner-affinity",
    bot_uuid="verify-runtime",
    tenant="default",
    env="test",
    bot_pk=12,
    stage="verify",
    platform_key="linux-amd64",
    cli_codes=["z", "a", "z"],
)
URL = "https://objects.example.test/bundle?signature=example&other=keep%2Fencoded"


def test_bundle_object_key_uses_the_stable_bot_primary_key():
    assert build_cli_bundle_oss_key("test-west_1", 12, "a" * 64) == (
        "cli-bundles/test-west_1/12/" + "a" * 64 + ".tar.gz"
    )


@pytest.mark.parametrize(
    "env, bot_pk, digest",
    [
        ("../test", 12, "a" * 64),
        ("test\n", 12, "a" * 64),
        ("", 12, "a" * 64),
        ("x" * 33, 12, "a" * 64),
        ("test", 0, "a" * 64),
        ("test", True, "a" * 64),
        ("test", 12, "A" * 64),
        ("test", 12, "a" * 63),
    ],
)
def test_bundle_object_key_rejects_unsafe_components(env, bot_pk, digest):
    with pytest.raises(ValueError):
        build_cli_bundle_oss_key(env, bot_pk, digest)


class LocalCommands:
    """Run the production container code against isolated filesystem fixtures."""

    def __init__(self, sandbox: Path) -> None:
        self.sandbox = sandbox
        self.root = sandbox / "agentclaw"
        (self.root / "bin").mkdir(parents=True)
        (self.root / "bin" / "tool").write_text("installed tool")
        (self.root / "alias").symlink_to("bin/tool")
        self.curl_log = sandbox / "curl.json"
        self.calls = []
        self.curl_returncode = 0
        self.lose_upload_response = False
        self.max_size = None

        curl = sandbox / "curl"
        curl.write_text(f"""#!{sys.executable}
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
archive = Path(args[args.index("-T") + 1])
if not archive.is_file():
    sys.exit(2)
Path(os.environ["CURL_LOG"]).write_text(json.dumps({{"args": args, "archive": archive.read_bytes().hex()}}))
sys.exit(int(os.environ["CURL_RETURNCODE"]))
""")
        curl.chmod(0o700)

    def execute_command(self, target, command, *, affinity, timeout_seconds, env=None):
        self.calls.append((target, command, affinity, timeout_seconds, env))
        original = shlex.split(command)
        workdir = next(arg for arg in original if arg.startswith("/tmp/cli-bundle."))
        replacements = {
            workdir: str(self.sandbox / Path(workdir).name),
            "/opt/agentclaw": str(self.root),
            "/tmp/agentclaw-cli.lock": str(self.sandbox / "lock"),
        }
        argv = [replacements.get(arg, arg) for arg in original]
        if argv[-1] == "524288000" and self.max_size is not None:
            argv[-1] = str(self.max_size)
        result = subprocess.run(
            argv,
            timeout=timeout_seconds,
            text=True,
            capture_output=True,
            check=False,
            env={
                **os.environ,
                **(env or {}),
                "PATH": f"{self.sandbox}:{os.environ['PATH']}",
                "CURL_LOG": str(self.curl_log),
                "CURL_RETURNCODE": str(self.curl_returncode),
            },
        )
        if env and self.lose_upload_response:
            raise RuntimeError(env["CLI_BUNDLE_PUT_URL"])
        return CommandResult(
            stdout=result.stdout, stderr=result.stderr, exit_code=result.returncode
        )

    def assert_clean(self):
        assert list(self.sandbox.glob("cli-bundle.*")) == []

    def upload(self):
        evidence = json.loads(self.curl_log.read_text())
        return evidence["args"], bytes.fromhex(evidence["archive"])


@pytest.fixture
def packing(tmp_path):
    commands = LocalCommands(tmp_path)
    signer, repository = Mock(), Mock()
    signer.sign_put_url.return_value = URL
    return CliBundlePacker(commands, signer, repository), commands, signer, repository


def test_upload_binds_headers_and_records_only_after_confirmation(packing, tmp_path):
    packer, commands, signer, repository = packing
    signer.object_exists.side_effect = [False, True]

    result = packer.pack_and_record_for_bot(**{**PACK_ARGS, "stage": "draft"})

    assert result.status == "packed"
    bundle = result.bundle
    assert bundle is not None
    assert (bundle.cli_codes, bundle.stage, bundle.compression) == (
        ("a", "z"),
        "DRAFT",
        "gzip",
    )
    args, compressed = commands.upload()
    archive = tmp_path / "saved.tar.gz"
    archive.write_bytes(compressed)
    with tarfile.open(archive) as unpack:
        assert unpack.getnames() == ["alias", "bin", "bin/tool"]
        assert unpack.extractfile("bin/tool").read() == b"installed tool"
        assert unpack.getmember("alias").linkname == "bin/tool"
    assert bundle.size_bytes == len(compressed)
    assert bundle.bundle_sha256 == hashlib.sha256(compressed).hexdigest()
    assert bundle.oss_key == f"cli-bundles/test/12/{bundle.bundle_sha256}.tar.gz"
    md5 = base64.b64encode(
        hashlib.md5(compressed, usedforsecurity=False).digest()
    ).decode()
    signer.sign_put_url.assert_called_once_with(
        bundle.oss_key,
        expires=300,
        content_md5=md5,
        content_type="application/gzip",
        forbid_overwrite=True,
    )
    assert [args[index + 1] for index, arg in enumerate(args) if arg == "-H"] == [
        f"Content-MD5: {md5}",
        "Content-Type: application/gzip",
        "x-oss-forbid-overwrite: true",
    ]
    assert args[args.index("-X") + 1] == "PUT"
    assert args[args.index("--url") + 1] == URL
    assert signer.object_exists.call_count == 2
    repository.upsert.assert_called_once_with(bundle)
    assert len(commands.calls) == 2
    assert {call[2] for call in commands.calls} == {"stage-owner-affinity"}
    assert all(URL not in call[1] for call in commands.calls)
    commands.assert_clean()


def test_same_bot_snapshot_has_stable_sha_and_skips_upload_when_already_stored(packing):
    packer, commands, signer, repository = packing
    signer.object_exists.side_effect = [False, True, True]
    first = packer.pack_for_publish(**PACK_ARGS)
    second = packer.pack_for_publish(**PACK_ARGS)

    assert first.status == "packed"
    assert first == second
    assert second.bundle.stage == "VERIFY"
    assert signer.sign_put_url.call_count == 1
    assert repository.mock_calls == []
    assert len(commands.calls) == 4  # First pack + PUT, second pack + cleanup.
    commands.assert_clean()


@pytest.mark.parametrize("curl_returncode", [0, 22])
def test_missing_uploaded_object_leaves_pointer_intact(packing, curl_returncode):
    packer, commands, signer, repository = packing
    commands.curl_returncode = curl_returncode
    signer.object_exists.side_effect = [False, False]

    assert packer.pack_and_record_for_bot(**PACK_ARGS).status == "failed"
    assert repository.mock_calls == []
    assert signer.object_exists.call_count == 2
    commands.assert_clean()


def test_concurrent_write_once_winner_can_supply_the_confirmed_object(packing):
    packer, commands, signer, repository = packing
    commands.curl_returncode = 22
    signer.object_exists.side_effect = [False, True]

    result = packer.pack_and_record_for_bot(**PACK_ARGS)

    assert result.status == "packed"
    repository.upsert.assert_called_once_with(result.bundle)
    commands.assert_clean()


def test_oversized_archive_skips_signing_and_is_removed(packing):
    packer, commands, signer, repository = packing
    commands.max_size = (
        1  # Exercise the rejection path without creating a 500 MiB file.
    )

    assert packer.pack_and_record_for_bot(**PACK_ARGS).status == "oversized"
    assert signer.mock_calls == repository.mock_calls == []
    assert len(commands.calls) == 1
    assert shlex.split(commands.calls[0][1])[-1] == "524288000"
    commands.assert_clean()


@pytest.mark.parametrize("link_target", ["/outside", "../outside", "nested/escape"])
def test_symlink_outside_source_is_rejected(packing, link_target):
    packer, commands, signer, repository = packing
    nested = commands.root / "nested"
    nested.mkdir()
    if link_target == "nested/escape":
        (nested / "escape").symlink_to("../../outside")
    (commands.root / "bad").symlink_to(link_target)

    assert packer.pack_and_record_for_bot(**PACK_ARGS).status == "unsafe_source"
    assert signer.mock_calls == repository.mock_calls == []
    commands.assert_clean()


def test_missing_source_skips_transfer(packing):
    packer, commands, signer, repository = packing
    commands.root = commands.sandbox / "missing"

    assert packer.pack_and_record_for_bot(**PACK_ARGS).status == "missing_source"
    assert signer.mock_calls == repository.mock_calls == []
    commands.assert_clean()


def test_signing_and_ambiguous_transport_failures_still_clean_up(packing, caplog):
    packer, commands, signer, repository = packing
    signer.object_exists.return_value = False
    signer.sign_put_url.side_effect = RuntimeError(URL)

    assert packer.pack_and_record_for_bot(**PACK_ARGS).status == "failed"
    commands.assert_clean()

    signer.sign_put_url.side_effect = None
    commands.lose_upload_response = True
    assert packer.pack_and_record_for_bot(**PACK_ARGS).status == "failed"
    assert repository.mock_calls == []
    assert len(commands.calls) == 5
    assert URL not in caplog.text
    commands.assert_clean()


def test_empty_collection_clears_pointer_with_no_container_or_storage_work(packing):
    packer, commands, signer, repository = packing

    assert (
        packer.pack_and_record_for_bot(**{**PACK_ARGS, "cli_codes": []}).status
        == "empty"
    )
    repository.delete.assert_called_once_with(
        "default", "test", 12, "verify", "linux-amd64"
    )
    assert commands.calls == signer.mock_calls == []


def test_archive_checks_links_after_resolving_captured_relative_targets(packing):
    packer, commands, signer, repository = packing
    nested = commands.root / "nested"
    nested.mkdir()
    (nested / "hop").symlink_to("..")
    # The hop itself stays inside the source. Following it before processing
    # the next parent segment would leave the archive root.
    (commands.root / "escape").symlink_to("nested/hop/../outside")

    assert packer.pack_and_record_for_bot(**PACK_ARGS).status == "unsafe_source"
    assert signer.mock_calls == repository.mock_calls == []
    commands.assert_clean()
