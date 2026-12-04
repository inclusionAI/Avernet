"""One OpenClaw Job per rollout. A controller-only ingress and no egress are required.

Only fixed program text is sent to Kubernetes. The sandbox cannot call the model;
its single inference request is relayed using the controller's configured port.
"""

import asyncio
import ipaddress
import re
import uuid
from pathlib import Path

import httpx


class KubernetesSandbox:
    def __init__(self, kube, models, *, namespace: str, image: str, model: str, pull_secrets=()):
        if not re.fullmatch(r"[a-z0-9./:_-]+@sha256:[0-9a-f]{64}", image):
            raise ValueError("IFEval requires a digest-pinned engine image")
        if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", namespace):
            raise ValueError("invalid sandbox namespace")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", model):
            raise ValueError("IFEval requires an explicit supported model ID")
        self.image, self.model, self.namespace = image, model, namespace
        self.kube, self.models, self.pull_secrets = kube, models, pull_secrets
        self.capacity = asyncio.Semaphore(1)

    def job(self, name):
        def script(file):
            return Path(__file__).with_name(file).read_text()

        return {
            "apiVersion": "batch/v1",
            "kind": "Job",
            "metadata": {"name": name},
            "spec": {
                "backoffLimit": 0,
                "activeDeadlineSeconds": 120,
                "ttlSecondsAfterFinished": 30,
                "template": {
                    "metadata": {"labels": {"app": "ifeval-rollout"}},
                    "spec": {
                        "restartPolicy": "Never",
                        "automountServiceAccountToken": False,
                        "enableServiceLinks": False,
                        "terminationGracePeriodSeconds": 1,
                        "securityContext": {
                            "runAsUser": 1000,
                            "runAsGroup": 1000,
                            "runAsNonRoot": True,
                            "seccompProfile": {"type": "RuntimeDefault"},
                        },
                        "imagePullSecrets": [{"name": s} for s in self.pull_secrets],
                        "containers": [
                            {
                                "name": "engine",
                                "image": self.image,
                                "imagePullPolicy": "IfNotPresent",
                                "command": [
                                    "node",
                                    "-e",
                                    script("exchange.cjs"),
                                    script("agent.cjs"),
                                ],
                                "securityContext": {
                                    "allowPrivilegeEscalation": False,
                                    "readOnlyRootFilesystem": True,
                                    "capabilities": {"drop": ["ALL"]},
                                },
                                "resources": {
                                    "requests": {"cpu": "5m", "memory": "64Mi"},
                                    "limits": {"cpu": "1", "memory": "1536Mi"},
                                },
                                "volumeMounts": [{"name": "tmp", "mountPath": "/tmp"}],
                            }
                        ],
                        "volumes": [{"name": "tmp", "emptyDir": {"sizeLimit": "128Mi"}}],
                    },
                },
            },
        }

    async def turn(self, soul, prompt):
        async with self.capacity:
            name = "ifeval-" + uuid.uuid4().hex
            jobs = f"/apis/batch/v1/namespaces/{self.namespace}/jobs"
            pods = f"/api/v1/namespaces/{self.namespace}/pods"
            try:
                async with (
                    asyncio.timeout(115),
                    httpx.AsyncClient(trust_env=False, timeout=100) as io,
                ):
                    job = await self.kube.post(jobs, json=self.job(name))
                    job.raise_for_status()
                    uid = job.json()["metadata"]["uid"]
                    while True:
                        response = await self.kube.get(
                            pods,
                            params={"labelSelector": f"batch.kubernetes.io/controller-uid={uid}"},
                        )
                        response.raise_for_status()
                        items = response.json()["items"]
                        if items and items[0]["status"]["phase"] in (
                            "Failed",
                            "Succeeded",
                        ):
                            raise ValueError("sandbox exited before readiness")
                        if len(items) == 1 and items[0]["status"]["phase"] == "Running":
                            ip = ipaddress.ip_address(items[0]["status"]["podIP"])
                            origin = f"http://{ip if ip.version == 4 else '[' + str(ip) + ']'}:8080"
                            try:
                                ready = await io.get(origin + "/ready", timeout=1)
                                if ready.status_code == 200:
                                    break
                            except httpx.TransportError:
                                pass
                        await asyncio.sleep(0.4)
                    query = await io.post(
                        origin + "/turn",
                        json={"soul": soul, "prompt": prompt, "model": self.model},
                    )
                    query.raise_for_status()
                    result = await self.models.complete(
                        messages=query.json()["messages"],
                        model=self.model,
                        max_tokens=512,
                    )
                    if result.finish_reason != "stop":
                        raise ValueError("model did not finish its answer")
                    if not result.text.strip() or len(result.text.encode()) > 32768:
                        raise ValueError("invalid model output")
                    reply = await io.post(
                        origin + "/finish",
                        json={"text": result.text, "tokens": result.tokens},
                    )
                    reply.raise_for_status()
                    return reply.json()["text"], result.tokens
            except (httpx.HTTPError, OSError, ValueError, LookupError, TypeError, RuntimeError) as exc:
                # The verdict is visible to operators. Never echo model, Bot, or HTTP payloads.
                raise RuntimeError(f"IFEval sandbox/model exchange failed ({type(exc).__name__})") from None
            finally:
                # TTL and activeDeadline also bound leaks after controller death/create timeout.
                deleted = await self.kube.request(
                    "DELETE",
                    jobs + "/" + name,
                    json={"propagationPolicy": "Background"},
                )
                if deleted.status_code not in (200, 202, 404):
                    raise RuntimeError("IFEval sandbox cleanup failed")
