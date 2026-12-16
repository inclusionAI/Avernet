"""Look up resources owned by a local Kubernetes sandbox."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ._config import (
    _STORAGE_ID_ANNOTATION,
    _TEMPLATE_ID_ANNOTATION,
    _build_header_rules_configmap_name,
    _build_service_name,
)

if TYPE_CHECKING:
    from kubernetes.client import ApiClient, V1Deployment


def read_deployment(
    client: ApiClient, namespace: str, deployment_name: str
) -> V1Deployment | None:
    """Return None when Kubernetes confirms that the Deployment is absent."""
    from kubernetes.client import ApiException, AppsV1Api

    try:
        return AppsV1Api(client).read_namespaced_deployment(
            name=deployment_name, namespace=namespace
        )
    except ApiException as exc:
        if exc.status == 404:
            return None
        raise


def deployment_template_id(deployment: V1Deployment | None, sandbox_id: str) -> str:
    """Legacy deployments only have a lossy template label."""
    if deployment is None or deployment.metadata is None:
        return sandbox_id
    template_id = (deployment.metadata.annotations or {}).get(_TEMPLATE_ID_ANNOTATION)
    return template_id if isinstance(template_id, str) else sandbox_id


def deployment_storage_id(deployment: V1Deployment | None) -> str | None:
    """Recover the storage ID recorded when the sandbox was provisioned."""
    if deployment is None or deployment.metadata is None:
        return None
    storage_id = (deployment.metadata.annotations or {}).get(_STORAGE_ID_ANNOTATION)
    return storage_id if isinstance(storage_id, str) else None


def sandbox_auxiliary_resources_exist(
    client: ApiClient, namespace: str, deployment_name: str
) -> bool:
    """Detect remaining resources after a partial sandbox deletion."""
    from kubernetes.client import ApiException, CoreV1Api

    core = CoreV1Api(client)
    for read, name in (
        (core.read_namespaced_service, _build_service_name(deployment_name)),
        (
            core.read_namespaced_config_map,
            _build_header_rules_configmap_name(deployment_name),
        ),
    ):
        try:
            read(name=name, namespace=namespace)
            return True
        except ApiException as exc:
            if exc.status != 404:
                raise
    return False
