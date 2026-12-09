# Diagnostic navigation

Start with [Publish Failures](publish-failures.md) when applicable. Start with the symptom and preserve the target revision, environment and evidence. These routes identify investigation starting points, not proven root causes.

| Symptom | First evidence to distinguish | Existing guidance |
| --- | --- | --- |
| Unexpected provider or plugin | Compare the selected plugin configuration with the registered SPI implementation and bootstrap wiring. | [Reference](../adr/0003-spi-plugin-backend-selection.md) |
| Local Kubernetes Provider readback returns 502 after deletion | Check for remaining Pods, Deployment, Service, or ConfigMap and for Kubernetes lookup errors. | [Provider device readback](../../src/secbaas/community/plugins/sandbox/arca/local_k8s/README.md#provider-device-readback) |
| Outbound-rule update fails with 502 or 503 | Join the response detail to the same provider attempt and verify the running revision. | [Outbound-rule failure](publish-failures.md#outbound-rule-failure) |
| Bot, device or publish state differs | Compare the observed state and transition with the applicable contract and tests; do not infer a historical transition from the current state. | [Reference](../adr/0004-lifecycle-state-machines.md) |
| BCN interaction or SSE fails | Identify the request, interaction and transport stage before inspecting the associated source and tests. | [Reference](../adr/0012-sse-bcn-downlink-interactions.md) |
| Bot is always `live` or never becomes `idle` | Compare `lastSessionTime` with `ccLatest`/`dbLatest`, and `hasEnabledCron` with the enabled job names and built-in prefixes; confirm `provider_type=ARCA`. | [AICoding alive check](alive-check.md) |

Keep credentials, private runtime data and raw sessions out of repository knowledge. Add a topic page only when a supported, reusable diagnosis is missing.

## Record and exclude

Record symptoms, competing causes, distinguishing evidence, next actions and limits. Do not store secrets, raw private incident records or unverified conclusions.

For the wider inventory of existing app documentation and domain context, see the [existing knowledge catalog](../agents/existing-knowledge.md). Check each entry's status and target version.
