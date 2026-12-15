# HITL (`hitl_request`) engine support

`hitl_request` is a **platform capability**, not a user-installed MCP. The
platform ships a reserved `hitl` MCP server in the engine image and composes it
from a platform-owned launch instruction. This page is the repository-side
source of truth for the per-engine status and the feedback entry; the user-facing
manual is the Yuque doc `543813684` ("TeamClaw HITL（Human In The Loop）使用方式").

## Status matrix

| Engine | Status | Delivery | Evidence |
| --- | --- | --- | --- |
| OpenClaw | Native | Plugin-declared `hitl_request` tool (also exposed through MCP) | `engine/plugins/packages/openclaw-channel-bcn-internal/src/hitl.ts` |
| Claude Code | Native | Local MCP server + mcporter | `engine/bootloader/resources/hitl/hitl_mcp_server.py`, `configs/local-mcp-servers.yaml` |
| AiCoding | Native | Local MCP server + mcporter | `configs/local-mcp-servers.yaml`, default MCP roster |
| Hermes | Native | Platform-owned local MCP server, auto-composed and protected | `native_hitl.py`, `configs/local-mcp-servers.yaml`, Hermes `mcporter` service |
| TeClaw | Native | Platform-owned local MCP server shipped at `/usr/local/bin/teclaw_hitl_mcp_server.py` | `configs/local-mcp-servers.yaml` (`engineType: teclaw`) |
| DSH (`deepseek_harness`) | Not integrated | — | not in `NATIVE_HITL_ENGINE_TYPES` |
| Moltis | Not integrated | — | not in `NATIVE_HITL_ENGINE_TYPES` |

## Capability verdict rules

1. The verdict comes from `NATIVE_HITL_ENGINE_TYPES` in
   `agentclaw.community.core.mcp.services.native_hitl`. It is **not** derived from
   a Bot's installed MCP list, an MCP Center record, or a tool-name scan.
2. `hitl` is a reserved `server_code`. For a native engine the platform always
   composes its own launch instruction, replacing any caller-supplied remote or
   local definition under that code. For a non-native engine the reserved code
   is dropped rather than presented as the platform capability.
3. A third-party MCP named `hitl` (or exposing a `hitl_request` tool) is **not**
   evidence of engine support and must not be described as such.
4. `GET /api/mcp/hitl-capability?engine_type=<engine>` exposes the same verdict
   machine-readably. Unsupported engines carry the standard feedback text.

## Missing-capability feedback

If a Bot cannot find `hitl_request`, the platform states the engine type and the
capability gap, then routes the request to the manual owner:

> `hitl_request` 尚未在 `<engine>` 引擎中接入（平台能力缺口）。请联系
> `@卓人(hx410025/410025)` 反馈需求，并说明当前使用的引擎类型：`<engine>`。
> 同名 MCP 不代表引擎已支持，请以平台接入状态为准。

Do not tell the user to install a same-named MCP as a substitute.

## Verification boundary

The repository changes establish the **mechanism**: platform-owned injection,
reserved-code protection, capability verdict, and unit/integration coverage of
the compose path. Actual DingTalk card delivery and result write-back per engine
still require the deployed runtime and human card interaction, and remain
UNVERIFIED until that runtime evidence exists.
