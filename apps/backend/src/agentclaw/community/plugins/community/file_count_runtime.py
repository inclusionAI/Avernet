"""Fixed-instance Engine HTTP file counting, without fallback enumeration."""
import asyncio
import json
from dataclasses import asdict
from time import monotonic

from agentclaw.community.kernel.file_count import FileCountError, FileCountPolicy, safe_log_fields
from agentclaw.community.log import get_logger
from agentclaw.community.plugin_api.device_adapter_transport import (
    DeviceAdapterHTTPStatusError, DeviceAdapterEndpointNotFoundError,
)
from agentclaw.community.plugin_api.http_client import HttpClientTimeoutError

logger = get_logger()
ENDPOINT = "/api/file/count"
TRANSPORT_GRACE_SECONDS = 2.0
ERROR_CODES = {
    400: {"invalid_path", "not_directory"},
    403: {"path_forbidden", "permission_denied"},
    404: {"path_not_found"},
    408: {"scan_timeout"},
    409: {"directory_changed"},
    501: {"unsupported"},
    503: {"busy"},
    500: {"scan_failed"},
}


def _error_code(status, payload):
    # COSEC: only allowlisted error codes cross the untrusted Engine boundary.
    detail = payload.get("detail", payload) if isinstance(payload, dict) else {}
    if isinstance(detail, dict):
        code = detail.get("error_code") or detail.get("code") or detail.get("message")
    else:
        code = detail
    if isinstance(code, str) and code in ERROR_CODES.get(status, set()):
        return code
    return "unsupported" if status in {404, 405, 501} else "engine_call_failed"


class HttpFileCountRuntime:
    def __init__(self, baas, resolver, transport, http):
        self.baas, self.resolver, self.transport, self.http = baas, resolver, transport, http

    async def targets(self, binding):
        if binding.device_provider == "arca":
            return [binding.device_id] if binding.device_id else []
        devices = await asyncio.to_thread(self.baas.list_devices_by_bot_uuid, binding.device_id)
        if not isinstance(devices, list) or any(not isinstance(d, dict) for d in devices):
            raise FileCountError("invalid_device_snapshot")
        targets = [d["device_uuid"] if "device_uuid" in d else d.get("uuid") for d in devices]
        if any(not isinstance(target, str) or not target.strip() for target in targets):
            raise FileCountError("invalid_device_snapshot")
        if len(set(targets)) != len(targets):
            raise FileCountError("invalid_device_snapshot")
        return targets

    async def query(self, binding, target, query, operator_id, policy: FileCountPolicy | None = None):
        started = monotonic()
        transport_timeout = query.timeout_seconds + TRANSPORT_GRACE_SECONDS
        result = {"provider": binding.device_provider, "binding_id": binding.id,
                  "instance_id": target, "path": query.path, "file_count": None, "skills_local_file_count": None,
                  "timeout_seconds": query.timeout_seconds}
        metadata = policy.metadata() if policy is not None else {}
        result.update(metadata)
        method = "POST" if policy is not None else "GET"
        if query.count_mode == "defaults":
            result["count_mode"] = "defaults"
        fields = {**asdict(query), **result, "engine_request_id": query.request_id,
                  "operator_id": operator_id, "method": method, "route": ENDPOINT,
                  "system": "engine", "operation": "file_count", "direction": "outbound", "elapsed_ms": 0,
                  "transport_timeout_seconds": transport_timeout}
        if policy is not None:
            fields.update(paths=list(policy.paths), rule_count=len(policy.paths))
        logger.info("backend.file_count.engine_request %s", safe_log_fields(fields))
        try:
            async with asyncio.timeout(transport_timeout):
                # COSEC: resolve trusted connections and pin each BaaS device UUID.
                ctx = await asyncio.to_thread(
                    self.resolver.resolve_for_binding_invoke,
                    binding.id, operator_id, bot_id=query.bot_id,
                    device_uuid=target if binding.device_provider == "baas" else None,
                )
                params = {"path": query.path, "request_id": query.request_id, "timeout_seconds": query.timeout_seconds}
                if query.count_mode != "raw" and policy is None:
                    raise FileCountError("invalid_ignore_config")
                payload = {"params": params} if policy is None else {"body" if binding.device_provider == "baas" else "json": {
                    **params, "count_mode": query.count_mode, "paths": list(policy.paths),
                    "ignore_revision": policy.ignore_revision, "exclude_local_skills": False,
                }}
                if policy is not None and policy.build_policy is not None:
                    payload["body" if binding.device_provider == "baas" else "json"]["build_policy"] = policy.build_policy.payload()
                if binding.device_provider == "baas":
                    response = await self.transport.invoke(
                        ctx.conn_info, method, ENDPOINT, **payload,
                        timeout=transport_timeout,
                    )
                else:
                    # COSEC: caller path is only a query value, never the destination URL.
                    raw = await asyncio.to_thread(
                        (self.http.post if policy is not None else self.http.get),
                        ctx.conn_info["url"].rstrip("/") + ENDPOINT,
                        **payload, headers=ctx.conn_info.get("headers", {}),
                        timeout=transport_timeout,
                    )
                    response = raw.json()
                    if raw.status_code >= 400:
                        raise FileCountError(_error_code(raw.status_code, response))
                if not isinstance(response, dict) or response.get("success") is not True:
                    raise FileCountError("invalid_engine_response")
                data = response.get("data")
                if query.count_mode == "defaults":
                    rules = data.get("default_excludes") if isinstance(data, dict) else None
                    if (policy is None or policy.build_policy is None or not isinstance(rules, list)
                            or data.get("build_policy_revision") != policy.build_policy.revision
                            or any(not isinstance(rule, str) or not rule or len(rule) > 4096 for rule in rules)
                            or not set(policy.build_policy.additional_excludes).issubset(rules)):
                        raise FileCountError("invalid_engine_response")
                    # No user paths, counts, or filesystem metadata are returned by this mode.
                    return {"status": "success", "default_excludes": rules}
                if (not isinstance(data, dict) or not isinstance(data.get("path"), str)
                    or not data["path"] or type(data.get("file_count")) is not int
                    or data["file_count"] < 0 or type(data.get("skills_local_file_count")) is not int
                    or not 0 <= data["skills_local_file_count"] <= data["file_count"]
                    or type(data.get("elapsed_ms")) is not int
                    or data["elapsed_ms"] < 0):
                    raise FileCountError("invalid_engine_response")
                if (
                    type(data.get("timeout_seconds")) not in (int, float)
                    or data["timeout_seconds"] != query.timeout_seconds
                    or type(data.get("complete")) is not bool or type(data.get("timed_out")) is not bool
                    or data["complete"] == data["timed_out"]
                ):
                    raise FileCountError("invalid_engine_response")
                if policy is not None and (
                    data.get("count_mode") != "effective" or data.get("rule_source") != "build_ignore"
                    or type(data.get("ignore_revision")) is not int
                    or data["ignore_revision"] != policy.ignore_revision
                    or data.get("exclude_local_skills") is not False
                ):
                    raise FileCountError("invalid_engine_response")
                if policy is not None and policy.build_policy is not None:
                    actual_revision = data.get("effective_default_policy_revision")
                    if (data.get("build_policy_revision") != policy.build_policy.revision
                        or data.get("default_excludes_applied") is not True
                        or not isinstance(actual_revision, str) or len(actual_revision) != 64
                        or any(char not in "0123456789abcdef" for char in actual_revision)):
                        raise FileCountError("invalid_engine_response")
                    result.update(default_excludes_applied=True,
                                  effective_default_policy_revision=actual_revision)
                result.update(status="success", path=data["path"], file_count=data["file_count"],
                              skills_local_file_count=data["skills_local_file_count"],
                              complete=data["complete"], timed_out=data["timed_out"])
        except (DeviceAdapterHTTPStatusError, DeviceAdapterEndpointNotFoundError) as exc:
            try:
                payload = json.loads(exc.response_text)
            except (ValueError, TypeError):
                payload = {}
            code = _error_code(exc.status_code, payload)
            result.update(status="timeout" if code == "scan_timeout" else "failed", error_code=code)
            fields.update(error_type=type(exc).__name__, status_code=exc.status_code)
        except Exception as exc:
            timeout = isinstance(exc, (TimeoutError, HttpClientTimeoutError))
            code = "timeout" if timeout else (exc.code if isinstance(exc, FileCountError) else "engine_call_failed")
            result.update(status="timeout" if timeout or code == "scan_timeout" else "failed", error_code=code)
            fields["error_type"] = type(exc).__name__
        result["elapsed_ms"] = int((monotonic() - started) * 1000)
        # COSEC: log the validated result projection, never connection/headers/raw payload.
        event = "response" if result["status"] == "success" else "failure"
        logger.info("backend.file_count.engine_%s %s", event, safe_log_fields({**fields, **result}))
        return result
