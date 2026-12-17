# Server rollout helpers

These delivery/bootstrap helpers are available through the existing
`@avernet/clawweb/server/*` package export; no manifest changes are needed.

## Shutdown ownership and ordering

`registerShutdown(lifecycle, hooks)` from `@avernet/clawweb/server/shutdown`
registers the CLI's single shared SIGINT/SIGTERM handler and returns a listener
disposer. `hooks` supplies `signals.on/off`, `exit(code)`, and `logError(error)`
so callers can test without touching process signals or exiting the process.
It waits for the optional `ClawWebLifecycle.stop()` before exiting 0. A thrown
or rejected stop is logged and exits 1. Repeated signals do not start another
stop or bypass a pending drain. Bootstraps return their cleanup as `stop()`;
they must not install independent process signal handlers.

`closeHttpServer(server, timeoutMs = 10_000): Promise<void>` from the same
module waits for the Node HTTP server's close callback. Callback and synchronous
errors reject. On the deadline it calls `closeAllConnections()` and rejects;
a forced close never reports success. The helper does not exit the process.
The public bootstrap clears its polling timer, awaits HTTP drain, then stops
its module and closes the database. Failures propagate to the CLI; dependent
cleanup is not advanced while a successful HTTP drain is still pending.

## Static frontend contract

`mountStaticFrontend(app: Express, staticDir: string): void` from
`@avernet/clawweb/server/static-frontend` mounts after application API routes.
It serves HTML with `Cache-Control: no-cache`, including `/`, `/index.html`,
and non-API SPA navigation. Existing `/assets` build files are immutable for
one year (HTML remains no-cache). Asset misses return a no-store 404, never the
SPA entrypoint. Missing file-like paths outside `/assets` also return no-store
404s instead of HTML. Unknown `/api` routes return JSON 404s, including when the
frontend directory is absent. Earlier API handlers retain precedence. The
helper does not configure an external asset store or start business services.

## Internal engine request limits

In the standalone public host, the signature-protected approval-card, run,
bot-workflow-permission, and node result-save routes share a rate limit per
process and socket peer (IPv6 `/56` subnet). Forwarded IP headers do not select
the quota. Up to 120 in-flight or HTTP 401/403 requests count toward the
60-second window. Completed responses with other statuses release their slot,
so normal engine traffic does not accumulate against the authentication budget.

Over-limit requests receive HTTP 429 with `Retry-After` before engine
authentication or the endpoint handler runs. This is a transport rejection,
not a result-save receipt or authorization to re-execute a node. Deployments
behind a proxy share the socket peer's quota and still need ingress protection.

## Task Guard diagnostics

See [Task Guard API logging](../../../modules/workflow/server/routes/README.md)
for workflow API severity, exception stacks, and the non-Task-Guard boundary.

## Workflow overview reads

A host embedding `createClawWebBootstrap` can supply
`resolveVerifiedWorkflowOverviewPrincipal(request)`. Verify the browser session
server-side and return `{ actorId, isAdmin }`, or `null` for an unauthenticated
request. Do not derive either field from client-supplied identity headers or a
display cookie. Without a verifier these reads return 401, including on loopback.

This option applies only to `GET /api/workflows/:workflowId/` followed by
`health`, `success-trend`, `node-stats`, or `node-stats/error-breakdown`.
Each non-admin request resolves its current run-view grant before querying
production runs. An absent grant returns 403. It does not grant snapshot,
version-comparison, run-detail, or write access. See the
[run overview statistics contract](../../../modules/workflow/docs/workflow-access.md#run-overview-statistics)
for the time window and the source of the in-flight counts.

## Shared background coordination

The [Shared database lease service](../../../shared/README.md) owns reusable
cross-instance background-work coordination and its independent v158 lock table.
Session recovery adopts it through public assembly; deployment must provision
the table before rolling out consumers.

## Terminal callback compensation

The optional `callbackCompensation` host for `createClawWebBootstrap` provides
verified administrator identity and exact trusted browser origins. Recovery
reuses the existing `http_callback_configs` URL/secret. Time-range selection only
offers terminal runs without a `workflow_succeeded`, `workflow_failed`, or
`workflow_cancelled` log for that workflow/run. Explicit run-ID selection also
allows deliberate terminal callback resend when a log already exists, including
a prior HTTP 2xx receipt without downstream business persistence. The selected
configuration must remain enabled and valid; compensation does not require the
mapped event in normal `notify_on` subscriptions. Both modes preserve terminal,
trial, ownership and snapshot checks, and append each actual attempt to existing
`http_callback_logs`. Missing logs do not prove non-delivery, and resends can
duplicate notifications; receiver-side idempotency is outside this recovery path.
No ClawMind call, compensation manifest, extra protection key, or protected
evidence file is required.

The runtime mounts its security guard before generic CORS/body logging. Each
execute request attempts one synchronous callback and appends its outcome; there
is no persistent compensation worker or automatic retry. Shutdown waits for
in-flight requests before closing the database. See the
[Service API and rollout contract](../../../modules/workflow/docs/callback-compensation.md).
