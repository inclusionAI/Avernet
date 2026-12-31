# httpx send-hook wrapper errors

Use this page when a bot-runtime HTTP call fails with the opaque httpx
send-hook wrapper — ``HttpxCallingException('Error in httpx send hook')`` —
or the same text on any error type that hides the real transport failure. In deployments
where httpx is patched through a tracer send hook, every transport failure
(``ReadError``, ``RemoteProtocolError``, ``ConnectTimeout``, …) is re-raised
as this single message. The text alone therefore identifies neither the
failing call path nor the failure class: the same wrapper text surfaces on
MCP device sync, engine access through the BaaS invoke-http proxy,
engine file reads/writes, and the bot dormant health check. Classify by the
request behind the error before merging incidents or choosing a fix.

## Establish the request

Record the failing operation (engine config read/write, file access, MCP
device sync, container result delivery), environment, request/trace
identifiers, Bot ID and owner. The wrapped cause usually survives on
``__cause__`` / ``__context__`` and the request may carry its URL; surface
both instead of trusting the wrapper text — see ``_exc_detail`` in the
[harness LLM service](../../src/agentclaw/community/core/harness/services/llm.py)
and the wrapper resolution note in the
[agentswarm OpenAI client](../../src/agentclaw/community/plugins/local/agentswarm/llm_openai.py).
The request URL is the primary discriminator between the paths below.

## Distinguish candidate causes

| Observation | Evidence to obtain | Next action |
| --- | --- | --- |
| Wrapper error behind an MCP device sync | Resolve the targeted engine from the device's conn_info and confirm the request path ends with ``/api/mcp`` (Arca/local: engine ``{url}/api/mcp``; BaaS: the invoke-http route computed by ``mcp_base_url_from_conn_info`` in the [MCP transport](../../src/agentclaw/community/core/devices/services/mcp_device_transport.py)). | Follow that transport's retry semantics (500/502/503/504 and transport failures retried with 1/2/4s backoff) and confirm whether retries were exhausted before escalating the failure. |
| Wrapper error behind an engine file API call | Filesystem log context (``[TeclawDeviceFileSystem.*]``) and the request path (``/api/v1/file/read``, ``/api/v1/file/remove``, …) in the [Teclaw filesystem](../../src/agentclaw/community/core/devices/services/teclaw_device_filesystem.py). | Check the transport leg and the read semantics before concluding the file is absent: ``read_file`` returns ``None`` both for a 404 and for a transport/timeout failure unless ``preserve_read_errors`` is set. For ``delete_tree``/``delete_file`` a 2xx counts as success, and the engine's own not-found 404 that names the requested path as a whole path token also counts as success on any attempt (an unambiguously absent target, per the idempotent delete contract); any other 404 (generic route-miss, unreadable body, naming a child/superstring/other path) fails closed as ``False``. A read that timed out can therefore present exactly like a missing file — a 404-shaped result is not evidence of absence. |
| Wrapper error behind engine access through the BaaS invoke-http proxy | Request URL of the shape ``{baas_base}/api/v1/bots/{tenant}/{bot_uuid}/invoke-http/{port}{path}`` built by the [invoke-http transports](../../src/agentclaw/community/core/devices/services/baas_invoke_transport.py); on cloud the BaaS container is reached through the agentclawproxy gateway instead, with a ``/proxypass/{target}@{port}{path}`` URL authenticated by the ``x-proxypass-token`` header (a missing gateway token is answered with 401). | Determine which leg failed: a 401 means a stale token (refresh-and-retry), while other transport failures point at the BaaS gateway or the engine behind the softlink; keep the proxypass gateway leg in scope when the URL is cloud-shaped. |
| Wrapper error behind the bot dormant health check | Request URL ending in ``/internal/bot-health-checker/alive`` from ``BaasDormantClient.check_alive`` in the [bot dormant BaaS client](../../src/agentclaw/community/core/bot_dormant/baas_client.py); in production this leg presents the same send-hook text. | Treat it as the BaaS-internal health-check leg, not an engine path: after the client's own bounded retries are exhausted it reports ``unknown`` aliveness rather than a verdict, so the wrapper text here does not mean the bot is down — investigate the BaaS gateway or network leg separately from engine transports. |
| Wrapper error behind a scheduled todo auto-import dispatch | The scheduler log prefix ``[todo][auto-import] rule=… dispatch failed:`` followed by the bare wrapper text, produced by the dispatch-failure branch in the [auto-import scheduler](../../src/agentclaw/community/core/task/todos/auto_import_scheduler.py); the request behind it is the ``POST /openapi/v1/messages`` leg built by [OpenApiBotAdapter.send_message](../../src/agentclaw/community/core/task/task_runner/client/open_api_bot_adapter.py). | The scheduler's failure log now prints the full cause chain plus the request URL (``_dispatch_exc_detail``), and the adapter classifies a wrapper carrying an httpx error as ``send_message transport failed`` via the same neutral cause-chain walk the delivery seam uses — classify by the surfaced underlying transport class, and rely on the next cron/interval slot to re-run the rule (a rule state of ``failed`` is still due again at its next slot; the wrapper only delays one scan). |
| Same wrapper text on different incidents | Request URL and entry operation for each incident. | Do not merge or deduplicate incidents by error text; the paths above have different owners and different fixes. |

## Follow the owning boundary

- Device access, filesystem semantics and transport selection belong to the
  [devices layer](../../src/agentclaw/community/core/devices/README.md); the
  invoke-http strategy is documented in
  [baas_invoke_transport.py](../../src/agentclaw/community/core/devices/services/baas_invoke_transport.py).
- Wrapper-classification helpers are consumer-side: they surface causes, they
  do not change them. Treat the send-hook wrapper itself as a deployment
  fact, not a code path in this repository.
- For runtime selection and binding failures (a different failure family that
  also ends in timeouts), start from
  [Runtime target diagnostics](runtime-targeting.md) instead.

## Evidence and verification

Classify by the observations above, then verify against the affected
contract: filesystem behavior via the device filesystem tests, MCP delivery
via the transport tests, and softlink behavior via the invoke-http transport
tests. Record repository revisions, the discriminating request URL, and
remaining gaps. An unclassified wrapper error stays unknown; it does not
default to "file missing" or "engine down". The wrapper itself rewrites every
transport failure identically, so reproducing the underlying class requires
the cause chain, not the message text.

Source-verified on the Avernet `dev` branch (2026-11-12): llm.py cause-chain
surfacing, llm_openai.py wrapper resolution, mcp_device_transport.py retry
semantics, teclaw_device_filesystem.py read/404 semantics,
baas_invoke_transport.py URL shape (direct and agentclawproxy forms), and
bot_dormant/baas_client.py alive-check path.

Source-verified on the Avernet `dev` branch (2026-12-20): the todo auto-import
dispatch leg (scheduler `_dispatch_exc_detail` full-chain surfacing and the
`send_message` neutral wrapper classification in open_api_bot_adapter.py),
with behavior pinned by test_todo_auto_import_scheduler.py and
integration test_open_api_bot_adapter.py.
