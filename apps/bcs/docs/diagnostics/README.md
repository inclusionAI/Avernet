# Diagnostic navigation

Start with [Session Delete](session-delete.md) when applicable. Start with the symptom and preserve the target revision, environment and evidence. These routes identify investigation starting points, not proven root causes.

| Symptom | First evidence to distinguish | Existing guidance |
| --- | --- | --- |
| Unit-test CI fails at child startup or coverage gates | Inspect the executable path, JUnit failures and the three separate coverage-gate verdicts. | [Unit-test CI](unit-test-ci.md) |
| Creating a Session returns `404 bot_not_found` | Check the configured state-machine driver and initial node assignees, or the context lead (Driver/Manager) for a nondeleted registration in the current environment. Being offline alone is not a missing registration. | [Session facade](../../crates/application/v1/bcs-app-session/CONTEXT.md) |
| Local Bot delivery reports `Provider route unavailable` after restart | Check the current Provider mode and binding. A saved affiliation is not a delivery endpoint; restore the binding rather than switching transport to WebSocket. | [Bot routing](../../crates/services/bcs-bot/CONTEXT.md) |
| Session deletion fails or differs across clients | Compare the caller and request with the protocol compatibility and conformance sections. | [Reference](../session-delete-protocol.md) |
| Authentication or principal mismatch | Determine the authentication path and compare its inputs with the applicable contract; inspect the gateway principal contract for gateway calls. | [Reference](../../api-contracts/v1/authentication/contract.md) |
| CLI friend request is pending but the notification center is empty | Check `friend_work_order_base_url`, applicant Owner resolution and the `friend connect notification failed; continuing without it` log with the request ID. The request persists even when work-order delivery fails; duplicate creates do not resend it. | [Legacy Bot work-order delivery](../../crates/bootstrap/bcs/CONTEXT.md#legacy-bot-friend-work-order-delivery) |
| Service or provider selection is unclear | Trace the adapter, service API and selected provider through the documented crate boundaries and tests. | [Reference](../../README.md) |
| A distributed task stays `WORKING` before downstream acceptance | Look up the Worker by Task ID, then follow the Dispatch ID and command entry across Worker and Connector at INFO. | [Dispatch log correlation](../../crates/services/bcs-dist-store/src/dispatch/README.md#dispatch-log-correlation) |
| Idle stream reads repeat too often | Compare elapsed time with the server wait, inspect cancellations and distinguish group takeover from new reads. | [Worker](../../crates/services/bcs-dist-worker/README.md#shard-wake-reads), [Connector](../../crates/services/bcs-dist-store/src/dispatch/README.md#command-read-lifetime), [Follow](../../crates/services/bcs-dist-store/src/task_feed/README.md#live-follow) |
| A Provider cannot parse a caller IAM token in preproduction | Inspect the exact outbound value and correlate the run and HTTP message IDs. | [Temporary diagnostic](preproduction-caller-token.md) |

Keep credentials, private runtime data and raw sessions out of repository knowledge. Add a topic page only when a supported, reusable diagnosis is missing.

## Record and exclude

Record symptoms, competing causes, distinguishing evidence, next actions and limits. Do not store secrets, raw private incident records or unverified conclusions.

For the wider inventory of existing app documentation and domain context, see the [existing knowledge catalog](../agents/existing-knowledge.md). Check each entry's status and target version.

- [Edge relationship logs](../observability/edge-grant-logging.md): request/caller/trace attribution, committed-write limits and dedicated output routing.
