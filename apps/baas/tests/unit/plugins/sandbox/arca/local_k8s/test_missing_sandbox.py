"""Distinguish a deleted sandbox from a temporarily unavailable Pod."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from kubernetes.client import ApiException

from secbaas.community.api.device_manage import ArcaCredentials, ErrorCode, PaasError
from secbaas.community.core.service.paas import ArcaPaasService
from secbaas.community.plugins.sandbox.arca.local_k8s import LocalK8sArcaSandboxPlugin


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("deployment_status", "service_status", "configmap_status", "expected_code"),
    [
        (404, 404, 404, ErrorCode.DEVICE_NOT_FOUND),
        (200, 404, 404, ErrorCode.DEVICE_UNAVAILABLE),
        (403, 404, 404, ErrorCode.DEVICE_UNAVAILABLE),
        (503, 404, 404, ErrorCode.DEVICE_UNAVAILABLE),
        (404, 200, 404, ErrorCode.DEVICE_UNAVAILABLE),
        (404, 404, 200, ErrorCode.DEVICE_UNAVAILABLE),
        (404, 403, 404, ErrorCode.DEVICE_UNAVAILABLE),
        (404, 404, 503, ErrorCode.DEVICE_UNAVAILABLE),
    ],
)
async def test_readback_with_no_pod(
    monkeypatch, deployment_status, service_status, configmap_status, expected_code
):
    monkeypatch.setenv("LOCAL_K8S_NAMESPACE", "test-namespace")
    credentials = ArcaCredentials(
        base_url="http://provider.test",
        api_key="synthetic",
        tenant_name="test-tenant",
        template_uuid="test-template",
        template_id=1,
    )
    sandbox_id = "test-sandbox"
    plugin = LocalK8sArcaSandboxPlugin(credentials=credentials)
    service = ArcaPaasService(credentials, plugin)
    with (
        patch.object(plugin, "_client", return_value=MagicMock()),
        patch("kubernetes.client.CoreV1Api") as pods,
        patch("kubernetes.client.AppsV1Api") as deployments,
    ):
        core = pods.return_value
        core.list_namespaced_pod.return_value = SimpleNamespace(items=[])
        read_deployment = deployments.return_value.read_namespaced_deployment
        for read, status in (
            (read_deployment, deployment_status),
            (core.read_namespaced_service, service_status),
            (core.read_namespaced_config_map, configmap_status),
        ):
            if status != 200:
                read.side_effect = ApiException(status=status)

        with pytest.raises(PaasError) as error:
            await service.get_device_info(sandbox_id)

        assert error.value.code == expected_code
        read_deployment.assert_called_once_with(
            name=sandbox_id, namespace="test-namespace"
        )

        if deployment_status == 404:
            core.read_namespaced_service.assert_called_once_with(
                name=f"{sandbox_id}-svc", namespace="test-namespace"
            )
            if service_status == 404:
                core.read_namespaced_config_map.assert_called_once_with(
                    name=f"envoy-header-rules-{sandbox_id}", namespace="test-namespace"
                )

        if deployment_status == 404 and configmap_status == 200:
            with pytest.raises(PaasError) as destroy_error:
                await service.destroy_device(sandbox_id)
            assert destroy_error.value.code == ErrorCode.DEVICE_DESTROY_FAILED
