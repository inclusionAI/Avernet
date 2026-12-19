from unittest.mock import MagicMock, patch

import pytest
from kubernetes.client import ApiClient

from secbaas.community.api.device_manage import MountPoint, Storage
from secbaas.community.plugins.sandbox.arca.local_k8s._sandbox import (
    LocalK8sArcaSandbox,
)
from secbaas.community.plugins.sandbox.arca.local_k8s._sandbox_plugin import (
    LocalK8sArcaSandboxPlugin,
)


@pytest.mark.parametrize("envs", [None, {}])
def test_exec_without_overrides_keeps_shell_command(envs):
    sandbox = MagicMock(_container_name="bot-runtime")

    result = LocalK8sArcaSandbox.exec_command(sandbox, "true", envs=envs)

    sandbox._exec_in_container.assert_called_once_with(
        container_name="bot-runtime",
        command=["/bin/sh", "-c", "true"],
        timeout_in_millis=30_000,
    )
    assert result is sandbox._exec_in_container.return_value


def test_exec_forwards_values_as_arguments():
    sandbox = MagicMock(_container_name="bot-runtime")
    value = "$HOME; 'literal'\nsecond line"
    cmd = 'printf "%s" "$EXAMPLE"'

    LocalK8sArcaSandbox.exec_command(sandbox, cmd, 750, {"EXAMPLE": value, "EMPTY": ""})

    sandbox._exec_in_container.assert_called_once_with(
        container_name="bot-runtime",
        command=["env", f"EXAMPLE={value}", "EMPTY=", "/bin/sh", "-c", cmd],
        timeout_in_millis=750,
    )


@pytest.mark.parametrize("name", ["-i", "A=B", "2NAME", "环境"])
def test_exec_rejects_invalid_environment_names(name):
    sandbox = MagicMock()

    with pytest.raises(ValueError, match="invalid local_k8s command environment name"):
        LocalK8sArcaSandbox.exec_command(sandbox, "true", envs={name: "value"})

    sandbox._exec_in_container.assert_not_called()


@pytest.mark.parametrize(
    ("storage", "mount_points", "error"),
    [
        (
            Storage(storage_id="test", path="/etc/local-k8s"),
            [],
            "bot storage conflicts with the trusted CA mount",
        ),
        (
            None,
            [
                MountPoint(
                    id="test",
                    remote_dir="/artifacts/test",
                    local_dir="/etc/local-k8s/trusted-ca",
                    permission="ro",
                )
            ],
            "duplicate or overlapping mount destination",
        ),
    ],
)
def test_ca_mount_conflicts_fail_before_kubernetes_writes(
    monkeypatch, storage, mount_points, error
):
    monkeypatch.setenv("LOCAL_K8S_TRUSTED_CA_CONFIGMAP", "example-ca")
    monkeypatch.setenv("LOCAL_K8S_PVC_MOUNT_MAPPINGS", '{"/artifacts": "published"}')
    plugin = MagicMock()

    with pytest.raises(ValueError, match=error):
        LocalK8sArcaSandboxPlugin.create_sync_sandbox(
            plugin, template_id="test", storage=storage, mount_points=mount_points
        )

    assert plugin.mock_calls == []


@pytest.mark.parametrize(
    ("ca_configmap", "explicit_ssl_dir", "expected_ssl_dir"),
    [
        (None, None, None),
        ("example-ca", None, "/etc/ssl/certs:/etc/local-k8s/trusted-ca"),
        ("example-ca", "/etc/custom", "/etc/custom"),
    ],
)
def test_trusted_ca_mount_is_opt_in_and_preserves_explicit_ssl_dir(
    monkeypatch, ca_configmap, explicit_ssl_dir, expected_ssl_dir
):
    if ca_configmap is None:
        monkeypatch.delenv("LOCAL_K8S_TRUSTED_CA_CONFIGMAP", raising=False)
    else:
        monkeypatch.setenv("LOCAL_K8S_TRUSTED_CA_CONFIGMAP", ca_configmap)
    envs = {"SSL_CERT_DIR": explicit_ssl_dir} if explicit_ssl_dir else {}
    original_envs = dict(envs)
    plugin = MagicMock(CONTAINER_NAME="bot-runtime")

    with patch("kubernetes.client.AppsV1Api") as apps:
        LocalK8sArcaSandboxPlugin._create_deployment(
            plugin,
            deployment_name="test",
            template_id="test",
            image="runtime:test",
            sidecar_image="sidecar:test",
            container_port=8080,
            envs=envs,
            resource_spec=None,
            configmap_name="headers",
        )
        deployment = apps.return_value.create_namespaced_deployment.call_args.kwargs[
            "body"
        ]

    pod = ApiClient().sanitize_for_serialization(deployment)["spec"]["template"]["spec"]
    runtime, sidecar = pod["containers"]
    volumes = {volume["name"]: volume for volume in pod["volumes"]}
    mounts = {mount["name"]: mount for mount in runtime["volumeMounts"]}
    assert {entry["name"]: entry["value"] for entry in runtime.get("env", [])}.get(
        "SSL_CERT_DIR"
    ) == expected_ssl_dir
    assert envs == original_envs
    assert all(mount["name"] != "trusted-ca" for mount in sidecar["volumeMounts"])

    if ca_configmap:
        assert volumes["trusted-ca"]["configMap"] == {
            "name": ca_configmap,
            "optional": True,
        }
        assert mounts["trusted-ca"] == {
            "name": "trusted-ca",
            "mountPath": "/etc/local-k8s/trusted-ca",
            "readOnly": True,
        }
    else:
        assert "trusted-ca" not in volumes
        assert "trusted-ca" not in mounts
