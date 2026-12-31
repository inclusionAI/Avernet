"""Authenticated mounted RSI surface. Request bodies cannot select host infrastructure."""

import json
import re

from fastapi import APIRouter, Depends, Request, Response
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from agentclaw.community.adapters.http.openapi_v1.dependencies import (
    Principal,
    require_principal,
    resolve_avernet_tenant,
)
from agentclaw.community.adapters.http.openapi_v1.principal import caller_owner_id
from agentclaw.community.adapters.http.openapi_v1.response_envelopes import (
    accepted,
    created,
    envelope,
)
from agentclaw.community.api.rsi_control_service import (
    Actor,
    Failure,
    Rejected,
    RsiControl,
)
from agentclaw.community.di import Injected
from agentclaw.community.log import get_logger

router = APIRouter(prefix="/openapi/v1/rsi", tags=["RSI"])
logger = get_logger()
LIMIT = 25 * 1024 * 1024
HTTP_STATUS = {
    Failure.DENIED: 403,
    Failure.MISSING: 404,
    Failure.CONFLICT: 409,
    Failure.STALE: 412,
    Failure.TOO_LARGE: 413,
    Failure.INVALID: 422,
    Failure.UNAVAILABLE: 503,
}
ROUTES = {
    "datasets": "GET /datasets",
    "dataset_create": "POST /datasets",
    "dataset": "GET /datasets/{dataset_id}",
    "dataset_refresh": "POST /datasets/{dataset_id}/versions",
    "dataset_versions": "GET /datasets/{dataset_id}/versions",
    "dataset_version": "GET /datasets/{dataset_id}/versions/{version_id}",
    "inputs": "GET /inputs",
    "upload": "POST /inputs",
    "input": "GET /inputs/{input_id}",
    "archive": "DELETE /inputs/{input_id}",
    "strategies": "GET /strategies",
    "publish": "POST /strategies",
    "strategy": "GET /strategies/{sid}",
    "versions": "GET /strategies/{sid}/versions",
    "version_create": "POST /strategies/{sid}/versions",
    "version": "GET /strategies/{sid}/versions/{version}",
    "release": "GET /strategies/{sid}/releases/{release_id}",
    "metrics": "GET /strategies/{sid}/metrics",
    "rollback": "POST /strategies/{sid}:rollback",
    "enable": "POST /strategies/{sid}:enable",
    "disable": "POST /strategies/{sid}:disable",
    "tasks": "GET /tasks",
    "task": "GET /tasks/{tid}",
    "compare_tasks": "GET /experiments/compare",
    "presets": "GET /task-configs",
    "preset_create": "POST /task-configs",
    "preset_versions": "GET /task-configs/{pid}/versions",
    "preset_save": "POST /task-configs/{pid}/versions",
    "task_template": "GET /task-templates/{kind}",
    "task_preview": "POST /task-config:preview",
    "runs": "GET /runs",
    "run_create": "POST /runs",
    "run": "GET /runs/{rid}",
    "events": "GET /runs/{rid}/events",
    "resources": "GET /runs/{rid}/resources",
    "strategy_input": "GET /runs/{rid}/strategy-input",
    "strategy_output": "GET /runs/{rid}/strategy-output",
    "candidates": "GET /runs/{rid}/candidates",
    "candidate": "GET /runs/{rid}/candidates/{cid}",
    "diff": "GET /runs/{rid}/candidates/{cid}/diff",
    "artifacts": "GET /runs/{rid}/artifacts",
    "artifact": "GET /runs/{rid}/artifacts/{aid}",
    "cancel": "POST /runs/{rid}:cancel",
    "retry": "POST /runs/{rid}:retry",
    "clone": "POST /runs/{rid}:clone",
    "result": "GET /runs/{rid}/result",
    "review": "POST /runs/{rid}/review",
    "delivery": "GET /runs/{rid}/delivery",
    "create_pr": "POST /runs/{rid}:create-pr",
    "apply": "POST /runs/{rid}:apply",
    "evaluators": "GET /evaluators",
    "profiles": "GET /evaluation-profiles",
    "bot_profiles_list": "GET /bot/evaluation-profiles",
    "bot_profiles_create": "POST /bot/evaluation-profiles",
    "bot_profiles_show": "GET /bot/evaluation-profiles/{profile_id}",
    "bot_profiles_transition": "POST /bot/evaluation-profiles/{profile_id}:transition",
    "evaluations": "GET /runs/{rid}/evaluations",
    "append": "POST /runs/{rid}/evaluations",
    "evaluation": "GET /evaluations/{eid}",
    "cases": "GET /evaluations/{eid}/cases",
    "case": "GET /evaluations/{eid}/cases/{case_id}",
    "comparison": "GET /evaluations/{eid}/comparison",
    "feedback": "GET /evaluations/{eid}/feedback",
    "eval_retry": "POST /evaluations/{eid}:retry",
    "eval_cancel": "POST /evaluations/{eid}:cancel",
}
CATALOG_PUBLISH = {"bot_profiles_create"}
CATALOG_ACTIVATE = {"bot_profiles_transition"}
for kind in ("benchmarks", "evaluators"):
    base = f"/bot/{kind}"
    prefix = f"bot_{kind}_"
    ROUTES.update(
        {
            prefix + "list": "GET " + base,
            prefix + "publish": "POST " + base,
            prefix + "show": "GET " + base + "/{name}",
            prefix + "version": "GET " + base + "/{name}/versions/{version}",
            prefix + "activate": "POST " + base + "/{name}:activate",
        }
    )
    CATALOG_PUBLISH.add(prefix + "publish")
    CATALOG_ACTIVATE.add(prefix + "activate")
ASYNC = {
    "dataset_create",
    "dataset_refresh",
    "run_create",
    "append",
    "retry",
    "clone",
    "cancel",
    "eval_retry",
    "eval_cancel",
}
CREATED = CATALOG_PUBLISH | {
    "preset_create",
    "preset_save",
    "upload",
    "publish",
    "version_create",
}


class InvalidRequest(Exception):
    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status, self.code = status, code


async def parse(request, op):
    if request.method in ("GET", "DELETE"):
        return {}, {}
    size = request.headers.get("content-length")
    if size is None or int(size) > LIMIT or "transfer-encoding" in request.headers:
        raise InvalidRequest(413, "bounded_upload_required")
    if int(size) == 0:
        return {}, {}
    kind = request.headers.get("content-type", "").split(";")[0]
    files = {}
    if kind == "multipart/form-data":
        fields = {}
        async with request.form(max_files=16, max_fields=2) as form:
            for k, v in form.multi_items():
                if k in fields or k in files:
                    raise InvalidRequest(422, "duplicate_part")
                if isinstance(v, UploadFile):
                    files[k] = (v.filename, await v.read())
                else:
                    fields[k] = v
        if op == "upload":
            return fields, files
        field = "spec" if op in ("run_create", "clone") else "manifest"
        if set(fields) != {field}:
            raise InvalidRequest(422, "missing_manifest")
        body = json.loads(fields[field])
    elif kind == "application/json":
        body = await request.json()
    else:
        raise InvalidRequest(415, "unsupported_media_type")
    if not isinstance(body, dict):
        raise InvalidRequest(422, "invalid_request")
    return body, files


def endpoint(op):
    async def handle(
        request: Request,
        response: Response,
        principal: Principal = Depends(require_principal),
        service: RsiControl = Injected(RsiControl),
    ):
        try:
            actor = Actor(resolve_avernet_tenant(request), caller_owner_id(principal))
            if not principal.has_user or principal.tenant != actor.tenant:
                raise InvalidRequest(403, "access_denied")
            body, files = await parse(request, op)
            result = await run_in_threadpool(
                service.execute_mounted_request,
                actor,
                op,
                request.path_params,
                dict(request.query_params),
                body,
                files,
                request.headers.get("idempotency-key", ""),
                request.headers.get("if-match", "").strip('"'),
            )
            logger.info(
                "rsi_api op=%s actor=%s tenant=%s", op, actor.owner, actor.tenant
            )
            response.headers["Cache-Control"] = "no-store"
            if result.get("etag"):
                response.headers["ETag"] = '"' + result["etag"] + '"'
            if op in ASYNC:
                if "version_id" in result:
                    response.headers["Location"] = (
                        "/openapi/v1/rsi/datasets/"
                        + result["dataset_id"]
                        + "/versions/"
                        + result["version_id"]
                    )
                elif "evaluation_id" in result:
                    response.headers["Location"] = (
                        "/openapi/v1/rsi/evaluations/" + result["evaluation_id"]
                    )
                elif "run_id" in result:
                    response.headers["Location"] = (
                        "/openapi/v1/rsi/runs/" + result["run_id"]
                    )
                return accepted(result, request)
            return (
                created(result, request) if op in CREATED else envelope(result, request)
            )
        except Rejected as exc:
            status, code = HTTP_STATUS[exc.failure], exc.code
        except InvalidRequest as exc:
            status, code = exc.status, exc.code
        except (ValueError, UnicodeError):
            status, code = 422, "invalid_request"
        except Exception as exc:
            logger.warning("rsi_api op=%s exception=%s", op, type(exc).__name__)
            status, code = 503, "executor_unavailable"
        response.status_code = status
        return envelope(None, request, code=status, message=code)

    return handle


def describe(op, method, path):
    params = [
        {"name": name, "in": "path", "required": True, "schema": {"type": "string"}}
        for name in re.findall(r"{(\w+)}", path)
    ]
    if method != "GET" and op != "task_preview":
        params.append(
            {
                "name": "Idempotency-Key",
                "in": "header",
                "required": True,
                "schema": {"type": "string", "maxLength": 160},
            }
        )
    if op in CATALOG_PUBLISH | CATALOG_ACTIVATE or op in (
        "version_create",
        "rollback",
        "preset_save",
    ):
        params.append(
            {
                "name": "If-Match",
                "in": "header",
                "required": op in CATALOG_ACTIVATE or op in ("rollback", "preset_save"),
                "schema": {"type": "string"},
            }
        )
    if op == "compare_tasks":
        params.append(
            {
                "in": "query",
                "name": "ids",
                "required": True,
                "schema": {"type": "string"},
                "description": "Two to ten distinct root task IDs, comma separated. The first is the reference.",
            }
        )
    if op in ("tasks", "presets", "preset_versions"):
        for key in (
            ("cursor", "limit", "status", "kind")
            if op == "tasks"
            else ("cursor", "limit")
        ):
            params.append(
                {
                    "in": "query",
                    "name": key,
                    "required": False,
                    "schema": {"type": "string"},
                }
            )
    if op == "feedback":
        params.append(
            {
                "in": "query",
                "name": "document",
                "schema": {"type": "string"},
                "description": "Read one document listed in this evaluation feedback snapshot.",
            }
        )
    extra = {"parameters": params}
    content = {}
    if op in ("preset_create", "preset_save"):
        content["application/json"] = {
            "schema": {
                "type": "object",
                "required": ["name", "config"],
                "properties": {
                    "name": {"type": "string", "maxLength": 100},
                    "config": {
                        "type": "object",
                        "description": "Standard task V1 configuration",
                    },
                },
            }
        }
    if op == "dataset_create":
        content["application/json"] = {
            "schema": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "source"],
                "properties": {
                    "name": {"type": "string", "maxLength": 160},
                    "source": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["kind", "repository", "ref", "path"],
                        "properties": {
                            "kind": {"enum": ["git"]},
                            "repository": {
                                "type": "string",
                                "description": "Approved HTTPS Git clone URL or legacy alias",
                            },
                            "ref": {
                                "type": "string",
                                "description": "Approved branch name",
                            },
                            "path": {
                                "type": "string",
                                "description": "Repository-relative dataset directory",
                                "example": "tasks",
                            },
                        },
                    },
                },
            }
        }
    if op in CATALOG_PUBLISH | CATALOG_ACTIVATE or op in (
        "publish",
        "version_create",
        "run_create",
        "clone",
        "review",
        "append",
        "enable",
        "disable",
        "rollback",
    ):
        content["application/json"] = {"schema": {"type": "object"}}
    if op == "bot_profiles_create":
        content["application/json"]["schema"] = {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "evaluation_id": {"type": "string"},
                "evaluation": {"type": "object"},
            },
            "oneOf": [{"required": ["evaluation_id"]}, {"required": ["evaluation"]}],
        }
    if op == "bot_profiles_transition":
        content["application/json"]["schema"] = {
            "type": "object",
            "additionalProperties": False,
            "required": ["status", "reason"],
            "properties": {
                "status": {"enum": ["active", "approved", "disabled"]},
                "reason": {"type": "string", "minLength": 1, "maxLength": 512},
            },
        }
    if op == "task_preview":
        content["application/json"] = {"schema": {"type": "object"}}
    if op in ("run_create", "clone", "task_preview"):
        content["application/json"]["schema"]["properties"] = {
            "early_stop": {
                "type": "object",
                "description": "Bot and repository strategy_and_eval runs. No-change rounds consume the round budget.",
                "additionalProperties": False,
                "properties": {
                    "consecutive_no_change": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 10,
                        "default": 2,
                    },
                    "stop_on_all_passed": {"type": "boolean", "default": True},
                },
            },
            "delivery": {
                "type": "object",
                "description": "Gain thresholds never authorize publication. Automatic draft delivery is Bot-only.",
                "additionalProperties": False,
                "properties": {
                    "auto_apply_best_to_draft": {"type": "boolean", "default": False},
                    "min_passed_gain": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 10000,
                        "default": 1,
                    },
                    "max_regressions": {
                        "type": "integer",
                        "minimum": 0,
                        "maximum": 10000,
                        "default": 0,
                        "description": "Repository only. Cannot override a failed gate.",
                    },
                    "min_judge_gain": {
                        "description": "Bot Judge only. Either gain threshold may qualify if neither metric declines.",
                        "type": "number",
                        "exclusiveMinimum": 0,
                        "maximum": 9,
                        "default": 0.5,
                    },
                },
            },
            "budget": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "max_rounds": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 10,
                        "default": 1,
                        "description": "Total rounds including the first. Multiple rounds require strategy_and_eval and evaluation.feedback@1. Linked repository strategies also require repos.readonly@1. Bot rounds inherit the previous candidate without publishing it.",
                    },
                    "max_strategy_wakeups": {
                        "type": "integer",
                        "minimum": 0,
                        "maximum": 3,
                        "default": 1,
                        "description": "Repository targets only. Maximum follow-ups in a verified idle strategy session. Zero disables follow-ups.",
                    },
                    "strategy_timeout_s": {
                        "type": "integer",
                        "minimum": 180,
                        "description": "Per-round strategy timeout, subject to the deployment limit.",
                    },
                },
            },
            "feedback": {
                "type": "object",
                "additionalProperties": False,
                "required": ["evaluation_id"],
                "properties": {
                    "evaluation_id": {
                        "type": "string",
                        "description": "One completed evaluation owned by the caller. Requires evaluation.feedback@1.",
                    }
                },
            },
            "target": {
                "type": "object",
                "properties": {
                    "kind": {"enum": ["bot", "repo"]},
                    "repos": {
                        "type": "array",
                        "description": "Use approved URLs on every entry for independent strategy_only targets. Omit all URLs for linked targets.",
                        "items": {
                            "type": "object",
                            "required": ["name", "ref", "allowlist"],
                            "properties": {
                                "name": {
                                    "type": "string",
                                    "description": "Unique SDK alias",
                                },
                                "repository": {
                                    "type": "string",
                                    "description": "Approved HTTPS clone URL",
                                },
                                "ref": {
                                    "type": "string",
                                    "description": "Approved branch or exact commit",
                                },
                                "allowlist": {
                                    "type": "array",
                                    "minItems": 1,
                                    "items": {"type": "string"},
                                },
                            },
                        },
                    },
                },
            },
        }
    if op in ("run_create", "task_preview"):
        schema = content["application/json"]["schema"]
        fields = schema["properties"]
        if op == "task_preview":
            schema["required"] = ["config_version", "target"]
            schema["description"] = (
                "Read-only resolution. Submit the original v1 configuration to POST /runs."
            )
            del fields["feedback"]
            fields["target"] = {
                "type": "object",
                "required": ["type"],
                "properties": {},
            }
        fields.update(
            config_version={
                "type": "integer",
                "enum": [1],
                "description": "Select a standard task using GET /task-templates/{kind}.",
            },
            name={"type": "string", "maxLength": 160},
            strategy={
                "type": "object",
                "properties": {
                    "ref": {"type": "string"},
                    "goal": {"type": "string"},
                    "params": {"type": "object"},
                },
            },
            evaluation={
                "type": "object",
                "properties": {
                    "enabled": {"type": "boolean"},
                    "profile_ref": {"type": "string"},
                    "mode": {"type": "string"},
                },
            },
        )
        inputs = {
            "type": "object",
            "properties": {
                "dataset": {"oneOf": [{"type": "string"}, {"type": "object"}]},
                "evaluation_id": {"type": "string"},
                "bindings": {"type": "array", "items": {"type": "object"}},
                **{
                    key: {"type": "boolean"}
                    for key in (
                        "include_sessions",
                        "include_feedback",
                        "include_candidates",
                    )
                },
            },
        }
        fields["inputs"] = (
            inputs
            if op == "task_preview"
            else {"oneOf": [inputs, {"type": "array", "items": {"type": "object"}}]}
        )
        paths = {"type": "array", "minItems": 1, "items": {"type": "string"}}
        fields["target"]["properties"].update(
            type={"enum": ["bot", "aicoding"]},
            bot_id={"type": "string"},
            version={"type": "string"},
            scope={
                "description": "* matches within a segment and ** matches zero or more segments.",
                "oneOf": [paths, {"type": "object", "additionalProperties": paths}],
            },
        )
        fields["delivery"]["properties"]["create_pr_after_approval"] = {
            "type": "boolean",
            "default": False,
            "description": "Only for v1 paired repository tasks. Human approval queues PR creation, never merge.",
        }
    if op in ("upload", "publish", "version_create", "run_create", "clone"):
        name = {
            "upload": "name",
            "publish": "manifest",
            "version_create": "manifest",
        }.get(op, "spec")
        part = {"name": "file", "manifest": "bundle"}.get(name, "inputs")
        content["multipart/form-data"] = {
            "schema": {
                "type": "object",
                "required": [name] + (["file"] if op == "upload" else []),
                "properties": {
                    name: {"type": "string"},
                    part: {"type": "string", "format": "binary"},
                },
            }
        }
    if content:
        extra["requestBody"] = {"required": True, "content": content}
    return extra


for operation, route in ROUTES.items():
    method, path = route.split()
    router.add_api_route(
        path,
        endpoint(operation),
        name="rsi_" + operation,
        operation_id="rsi_" + operation,
        methods=[method],
        openapi_extra=describe(operation, method, path),
        status_code=202 if operation in ASYNC else 201 if operation in CREATED else 200,
    )
